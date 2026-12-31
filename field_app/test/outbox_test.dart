import 'dart:convert';
import 'dart:typed_data';

import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/models.dart';
import 'package:creditnexa_field/src/outbox.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// Behaves like /field/api/v1/ for captures: client_uid de-duplication, offsets, checksums, states.
class FakeServer {
  final Map<String, Map<String, dynamic>> byId = {};
  final Map<String, String> byUid = {};
  final Map<String, BytesBuilder> bytes = {};
  bool offline = false;
  bool keyRevoked = false;
  int dropAfterPieces = -1; // simulate the signal dropping after N pieces
  int pieces = 0;
  int creates = 0;
  String Function(Map<String, dynamic> capture) importAs = (_) => 'queued';

  http.Client client() => MockClient((req) async {
        if (offline) throw http.ClientException('no network');
        if (keyRevoked) return _json(401, {'ok': false, 'error': 'This phone was revoked.'});
        final path = req.url.path;
        if (req.method == 'POST' && path.endsWith('/captures/')) {
          final body = jsonDecode(req.body) as Map<String, dynamic>;
          final uid = body['client_uid'] as String;
          if (byUid.containsKey(uid)) return _json(200, {'ok': true, 'capture': byId[byUid[uid]]});
          if (body['loan_id'] == 999) {
            return _json(409, {'ok': false, 'error': 'This item is not on your field list any more.'});
          }
          creates++;
          final id = 'srv-${byId.length + 1}';
          final isPhoto = body['kind'] == 'photo';
          byId[id] = {
            'id': id, 'client_uid': uid, 'status': isPhoto ? 'receiving' : importAs(body), 'detail': '',
            'received': 0, 'size': isPhoto ? body['photo']['size'] : 0, 'sha256': isPhoto ? body['photo']['sha256'] : '',
          };
          byUid[uid] = id;
          return _json(201, {'ok': true, 'capture': byId[id]});
        }
        if (req.method == 'PUT' && path.contains('/photo/')) {
          final id = path.split('/captures/')[1].split('/')[0];
          final c = byId[id]!;
          if (dropAfterPieces >= 0 && pieces >= dropAfterPieces) throw http.ClientException('signal lost');
          final offset = int.parse(req.url.queryParameters['offset']!);
          if (offset != c['received']) return _json(409, {'ok': false, 'error': 'Wrong offset', 'capture': c});
          pieces++;
          (bytes[id] ??= BytesBuilder()).add(req.bodyBytes);
          c['received'] = (c['received'] as int) + req.bodyBytes.length;
          if (c['received'] == c['size']) {
            final got = sha256.convert(bytes[id]!.toBytes()).toString();
            if (got != c['sha256']) {
              c['received'] = 0;
              bytes[id] = BytesBuilder();
              return _json(422, {'ok': false, 'error': 'damaged', 'capture': c});
            }
            c['status'] = 'queued';
          }
          return _json(200, {'ok': true, 'capture': c});
        }
        if (req.method == 'GET' && path.endsWith('/captures/')) {
          final ids = req.url.queryParameters['ids']!.split(',');
          return _json(200, {'ok': true, 'captures': [for (final i in ids) if (byId[i] != null) byId[i]]});
        }
        return _json(404, {'ok': false, 'error': 'not found'});
      });

  http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});
}

Capture make(String kind, {Uint8List? photo, int loanId = 1, int minutes = 0}) => Capture(
      clientUid: '$kind-$minutes-$loanId',
      loanId: loanId,
      subjectKind: 'building',
      subjectId: 5,
      kind: kind,
      fields: kind == 'photo' ? {'photo_type': 'front'} : {'lat': '13.5', 'lon': '39.4', 'accuracy_m': '5'},
      capturedAt: DateTime(2026, 12, 31, 9, minutes),
      photoPath: photo == null ? '' : 'mem://$kind-$minutes',
      photoSize: photo?.length ?? 0,
      photoSha256: photo == null ? '' : sha256.convert(photo).toString(),
    );

void main() {
  late FakeServer server;
  late MemoryStore store;
  late Map<String, Uint8List> files;
  late Outbox outbox;

  setUp(() {
    server = FakeServer();
    store = MemoryStore();
    files = {};
    final api = FieldApi('https://front.test/field/api/v1/', 'dev.secret', client: server.client());
    outbox = Outbox(store, api, readPiece: (path, offset, length) async {
      final all = files[path]!;
      return Uint8List.sublistView(all, offset, offset + length);
    });
  });

  Uint8List photoBytes(int n) => Uint8List.fromList(List.generate(n, (i) => i % 251));

  test('sends in capture order and follows state to imported', () async {
    final a = await store.insert(make('site', minutes: 2));
    final b = await store.insert(make('details', minutes: 1));
    final r = await outbox.run();
    expect(r.sent, 2);
    expect(server.byId['srv-1']!['client_uid'], b.clientUid); // oldest first
    expect(a.status, Status.queued);
    for (final c in server.byId.values) {
      c['status'] = 'imported';
    }
    final r2 = await outbox.run();
    expect(r2.updated, 2);
    expect(a.status, Status.imported);
  });

  test('a repeated send never creates a second capture', () async {
    final c = await store.insert(make('site'));
    await outbox.run();
    c.status = Status.local; // as if the phone lost the answer
    await outbox.run();
    expect(server.creates, 1);
    expect(c.serverId, 'srv-1');
  });

  test('photo upload resumes after the signal drops', () async {
    final raw = photoBytes(pieceSize * 2 + 1000);
    final c = await store.insert(make('photo', photo: raw));
    files[c.photoPath] = raw;
    server.dropAfterPieces = 1;
    final r = await outbox.run();
    expect(r.offline, isTrue);
    expect(c.status, Status.receiving);
    expect(c.received, pieceSize);
    server.dropAfterPieces = -1;
    await outbox.run();
    expect(c.status, Status.queued);
    expect(server.bytes['srv-1']!.toBytes(), raw);
    expect(server.pieces, 3);
  });

  test('wrong offset resumes from where the server is', () async {
    final raw = photoBytes(pieceSize + 10);
    final c = await store.insert(make('photo', photo: raw));
    files[c.photoPath] = raw;
    await outbox.run();
    expect(c.status, Status.queued);
    // The phone forgot how far it got: the server's answer puts it right.
    final raw2 = photoBytes(pieceSize + 20);
    final d = await store.insert(make('photo', photo: raw2, minutes: 5));
    files[d.photoPath] = raw2;
    server.dropAfterPieces = server.pieces + 1;
    await outbox.run();
    d.received = 0;
    server.dropAfterPieces = -1;
    await outbox.run();
    expect(d.status, Status.queued);
    expect(server.bytes['srv-2']!.toBytes(), raw2);
  });

  test('damaged photo is sent again, then given up after three tries', () async {
    final raw = photoBytes(1000);
    final c = await store.insert(make('photo', photo: raw));
    files[c.photoPath] = Uint8List.fromList([...raw]..[0] = 99); // file differs from its checksum
    await outbox.run();
    expect(c.status, Status.refused);
  });

  test('refusal by the front is final and keeps the reason', () async {
    final c = await store.insert(make('site', loanId: 999));
    await outbox.run();
    expect(c.status, Status.refused);
    expect(c.detail, contains('not on your field list'));
  });

  test('offline keeps everything waiting; a revoked key stops sending', () async {
    final c = await store.insert(make('site'));
    server.offline = true;
    expect((await outbox.run()).offline, isTrue);
    expect(c.status, Status.local);
    server.offline = false;
    server.keyRevoked = true;
    final r = await outbox.run();
    expect(r.keyRejected, isTrue);
    expect(c.status, Status.local);
  });

  test('review becomes imported once the engineer decides', () async {
    server.importAs = (_) => 'review';
    final c = await store.insert(make('details'));
    await outbox.run();
    expect(c.status, Status.review);
    server.byId['srv-1']!..['status'] = 'imported'..['detail'] = 'Reviewed: 1 accepted';
    await outbox.run();
    expect((c.status, c.detail), (Status.imported, 'Reviewed: 1 accepted'));
  });
}
