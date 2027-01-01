// End-to-end against a running CreditNexa (single-server mode), using the app's own API client and outbox.
//
//   CN_E2E_URL=http://localhost:8000/field/api/v1/ CN_E2E_KEY=<key from My field phones>
//   CN_E2E_PHOTO=/path/to/photo-over-512KB.jpg [CN_E2E_LOAN=<loan id>] flutter test test/e2e_test.dart
//
// Covers: hello/server_id, pairing, the visit list, site GPS, details, a photo resumed after a lost
// signal, a note, and the bill of quantities (woreda, a new line, then a changed quantity for review).
//
// Skipped when CN_E2E_URL is not set.
import 'dart:io';

import 'dart:convert';

import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/boq.dart';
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
  final loanId = int.tryParse(Platform.environment['CN_E2E_LOAN'] ?? '');

  test('pair, list, send site + details + photo (with a resume) to CreditNexa', () async {
    final flaky = FlakyClient(1);
    final api = FieldApi(url!, key, client: flaky);
    final me = await api.pair();
    expect(me['ok'], isTrue);
    final hello = jsonDecode((await http.get(Uri.parse('${url}hello/'))).body) as Map;
    expect(hello['app'], 'creditnexa-field');
    expect(me['server_id'], hello['server_id']);
    final list = WorkList(await api.visits(), DateTime.now());
    expect(list.visits, isNotEmpty, reason: 'the test officer needs an open field visit');
    final visit = list.visits.firstWhere((v) => loanId == null || v.loanId == loanId);
    final item = visit.items.firstWhere((i) => i.kind == 'building');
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
    FieldItem fresh(WorkList l) =>
        [for (final v in l.visits) ...v.items].firstWhere((i) => i.id == item.id && i.kind == 'building');
    expect(fresh(after).photos, item.photos + 1);

    // A note for the engineer.
    final note = await store.insert(make('note', {'text': 'E2E: cracks on the north wall'}));
    await outbox.run();
    expect(note.status, Status.imported, reason: note.detail);

    // BOQ: the woreda (picked on the phone when CreditNexa has none), a new line, then a change.
    final city = item.cityId ?? list.geo!.woredas.firstWhere((w) => list.catalog(w.id).isNotEmpty).id;
    final rows = list.catalog(city);
    expect(rows, isNotEmpty, reason: 'the woreda needs unit prices');
    final boq1 = await store.insert(make('boq', {'city': item.cityId == null ? '$city' : '', 'lines': {rows.first.key: '3'}}));
    await outbox.run();
    expect(boq1.status, Status.imported, reason: boq1.detail);
    final withBoq = fresh(WorkList(await api.visits(), DateTime.now()));
    expect(withBoq.cityId, city);
    expect(sameQty(withBoq.boqLines[rows.first.key] ?? '', '3'), isTrue);
    final boq2 = await store.insert(make('boq', {'city': '', 'lines': {rows.first.key: '5'}}));
    await outbox.run();
    expect(boq2.status, Status.review, reason: boq2.detail);
    stderr.writeln('note: ${note.detail}\nboq: ${boq1.detail}\nboq change: ${boq2.detail}');
  }, skip: url == null ? 'CN_E2E_URL not set' : false, timeout: const Timeout(Duration(minutes: 3)));
}
