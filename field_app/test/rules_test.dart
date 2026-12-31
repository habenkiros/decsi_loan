import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/forms.dart';
import 'package:creditnexa_field/src/models.dart';
import 'package:creditnexa_field/src/progress.dart';
import 'package:flutter_test/flutter_test.dart';

Map<String, dynamic> listJson() => {
      'visits': [
        {
          'loan_id': 7, 'loan_code': 'LR-7', 'applicant': 'Abeba', 'branch': 'Mekelle',
          'items': [
            {'kind': 'building', 'id': 5, 'label': 'House', 'site_gps': null, 'values': {'floors': 1},
              'photos': 2, 'min_photos': 5, 'photo_types_present': ['front'], 'required_photo_types': []},
            {'kind': 'other', 'id': 9, 'label': 'Truck', 'site_gps': {'lat': '13.5', 'lon': '39.4'}, 'values': {},
              'photos': 1, 'min_photos': 3, 'photo_types_present': ['plate'],
              'required_photo_types': ['plate', 'asset', 'serial_label']},
          ],
        }
      ],
      'forms': {
        'building': {
          'fields': [
            {'name': 'floors', 'label': 'Floors', 'type': 'integer'},
            {'name': 'condition', 'label': 'Condition', 'type': 'choice',
              'choices': [{'value': 'good', 'label': 'Good'}, {'value': 'poor', 'label': 'Poor'}]},
            {'name': 'owner_name', 'label': 'Owner name', 'type': 'text', 'max_length': 5},
          ]
        }
      },
      'gps_weak_threshold_m': '100',
    };

Capture cap(String kind, String subjectKind, int id, {String status = Status.local, String type = '', DateTime? at}) =>
    Capture(clientUid: '$kind$id$type$status', loanId: 7, subjectKind: subjectKind, subjectId: id, kind: kind,
        fields: {'photo_type': type}, capturedAt: DateTime(2026), status: status, updatedAt: at);

void main() {
  final fetched = DateTime(2026, 12, 31, 8);
  final list = WorkList(listJson(), fetched);
  final house = list.visits.first.items[0];
  final truck = list.visits.first.items[1];

  test('offline work counts in the checklist straight away', () {
    var p = progressFor(house, [], fetched);
    expect(p.checks.firstWhere((c) => c.key == 'site_gps').ok, isFalse);
    expect(p.checks.firstWhere((c) => c.key == 'photos').detail, '2 / 5');
    final caps = [
      cap('site', 'building', 5),
      cap('photo', 'building', 5, type: 'side'),
      cap('photo', 'building', 5, type: 'rear', status: Status.queued),
      cap('photo', 'building', 5, type: 'roof', status: Status.receiving),
      cap('photo', 'building', 5, type: 'x', status: Status.refused), // never counts
    ];
    p = progressFor(house, caps, fetched);
    expect(p.checks.firstWhere((c) => c.key == 'site_gps').ok, isTrue);
    expect(p.checks.firstWhere((c) => c.key == 'photos').detail, '5 / 5');
    expect((p.waitingOnPhone, p.refused), (4, 1));
  });

  test('imported photos are not counted twice once the list is refreshed', () {
    final before = cap('photo', 'building', 5, status: Status.imported, at: fetched.subtract(const Duration(hours: 1)));
    final after = cap('photo', 'building', 5, status: Status.imported, at: fetched.add(const Duration(minutes: 5)));
    expect(progressFor(house, [before], fetched).checks[1].detail, '2 / 5');
    expect(progressFor(house, [after], fetched).checks[1].detail, '3 / 5');
  });

  test('vehicles list the photo types still missing', () {
    expect(missingPhotoTypes(truck, [], fetched), ['asset', 'serial_label']);
    expect(missingPhotoTypes(truck, [cap('photo', 'other', 9, type: 'asset')], fetched), ['serial_label']);
    final all = [cap('photo', 'other', 9, type: 'asset'), cap('photo', 'other', 9, type: 'serial_label')];
    expect(missingPhotoTypes(truck, all, fetched), isEmpty);
  });

  test('detail forms come from the Hub and send only what changed', () {
    final specs = specsFrom(list.form('building'));
    expect(specs.map((s) => s.name), ['floors', 'condition', 'owner_name']);
    expect(validate(specs, {'floors': 'two', 'condition': 'bad', 'owner_name': 'Too long'}).length, 3);
    final changed = changedValues(specs, house.values, {'floors': '1', 'condition': 'good', 'owner_name': ''});
    expect(changed, {'condition': 'good'});
    expect(changedValues(specs, house.values, {'floors': '3'}), {'floors': 3});
  });

  test('pairing QR codes and typed addresses', () {
    const key = '0f8b6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b.Abc_def-GHIjklMNOpqrSTUvwx';
    final p = Pairing.parse('{"v":1,"app":"creditnexa-field","url":"https://apply.decsi.test/field/api/v1/","key":"$key"}');
    expect((p!.baseUrl, p.key), ('https://apply.decsi.test/field/api/v1/', key));
    // The QR code: the setup page with the key in the fragment.
    final q = Pairing.parse('https://apply.decsi.test/field/api/v1/setup/#k=$key');
    expect((q!.baseUrl, q.key), ('https://apply.decsi.test/field/api/v1/', key));
    final lan = Pairing.parse('http://10.0.0.5:8000/field/api/v1/setup/#k=$key');
    expect(lan!.baseUrl, 'http://10.0.0.5:8000/field/api/v1/');
    // The setup page's Connect link.
    final c = Pairing.parse('creditnexa-field://pair?u=${Uri.encodeComponent('https://apply.decsi.test/field/api/v1/')}&k=$key');
    expect((c!.baseUrl, c.key), ('https://apply.decsi.test/field/api/v1/', key));
    expect(Pairing.parse('https://apply.decsi.test/field/api/v1/setup/'), isNull); // no key
    expect(Pairing.parse('https://apply.decsi.test/field/api/v1/setup/#k=short'), isNull);
    expect(Pairing.parse('{"app":"other"}'), isNull);
    expect(Pairing.parse('not json'), isNull);
    expect(Pairing.normaliseUrl('apply.decsi.test'), 'https://apply.decsi.test/field/api/v1/');
  });
}
