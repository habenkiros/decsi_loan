// End-to-end against a running CreditNexa (single-server mode), using the app's own API client and outbox.
//
//   CN_E2E_URL=http://localhost:8000/field/api/v1/ CN_E2E_KEY=<key from My field phones>
//   CN_E2E_PHOTO=/path/to/photo-over-512KB.jpg flutter test test/e2e_test.dart
//
// Skipped when CN_E2E_URL is not set.
import 'dart:io';

import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/models.dart';
import 'package:creditnexa_field/src/outbox.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

/// Drops the connection after [allowPuts] photo pieces, like a signal lost on site.
class FlakyClient extends http.BaseClient {
  FlakyClient(this.allowPuts);

  int allowPuts;
  final _inner = http.Client();

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) {
    if (request.method == 'PUT') {
      if (allowPuts <= 0) throw http.ClientException('signal lost');
      allowPuts--;
    }
    return _inner.send(request);
  }
}

void main() {
  final url = Platform.environment['CN_E2E_URL'];
  final key = Platform.environment['CN_E2E_KEY'] ?? '';
  final photoPath = Platform.environment['CN_E2E_PHOTO'] ?? '';

  test('pair, list, send site + details + photo (with a resume) to CreditNexa', () async {
    final flaky = FlakyClient(1);
    final api = FieldApi(url!, key, client: flaky);
    final me = await api.pair();
    expect(me['ok'], isTrue);
    final list = WorkList(await api.visits(), DateTime.now());
    expect(list.visits, isNotEmpty, reason: 'the test officer needs an open field visit');
    final item = list.visits.first.items.firstWhere((i) => i.kind == 'building');
    final store = MemoryStore();
    final outbox = Outbox(store, api);
    Capture make(String kind, Map<String, dynamic> fields, {int size = 0, String sha = ''}) => Capture(
        clientUid: 'e2e-$kind-${DateTime.now().microsecondsSinceEpoch}', loanId: item.loan.loanId,
        subjectKind: item.kind, subjectId: item.id, kind: kind, fields: fields, capturedAt: DateTime.now(),
        photoPath: kind == 'photo' ? photoPath : '', photoSize: size, photoSha256: sha);

    final site = await store.insert(make('site', {'lat': '13.496700', 'lon': '39.475300', 'accuracy_m': '6'}));
    final details = await store.insert(make('details', {'floors': 4, 'kebele_or_site': 'Kebele 07'}));
    final raw = await File(photoPath).readAsBytes();
    expect(raw.length, greaterThan(pieceSize), reason: 'use a photo over 512 KB so it goes in pieces');
    final photo = await store.insert(
        make('photo', {'photo_type': 'front', 'lat': '13.496710', 'lon': '39.475310', 'accuracy_m': '6'},
            size: raw.length, sha: sha256.convert(raw).toString()));

    final first = await outbox.run();
    expect(first.offline, isTrue); // the signal dropped mid-photo
    expect(photo.status, Status.receiving);
    expect(photo.received, pieceSize);

    flaky.allowPuts = 100;
    await outbox.run();
    expect(site.status, anyOf(Status.imported, Status.review));
    expect(details.status, anyOf(Status.imported, Status.review));
    expect(photo.status, Status.imported, reason: photo.detail);
    stderr.writeln('site: ${site.status} ${site.detail}\ndetails: ${details.status} ${details.detail}'
        '\nphoto: ${photo.status} ${photo.detail}');

    final after = WorkList(await api.visits(), DateTime.now());
    final again = after.visits.first.items.firstWhere((i) => i.id == item.id && i.kind == 'building');
    expect(again.photos, item.photos + 1);
  }, skip: url == null ? 'CN_E2E_URL not set' : false, timeout: const Timeout(Duration(minutes: 3)));
}
