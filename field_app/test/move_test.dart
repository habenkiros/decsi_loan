// The PC's address changed: the phone keeps its key and unsent work, and only the address moves.
import 'dart:convert';

import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/session.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

class MemoryVault extends KeyVault {
  Pairing? saved;

  @override
  Future<Pairing?> read() async => saved;

  @override
  Future<void> write(Pairing p) async => saved = p;

  @override
  Future<void> clear() async => saved = null;
}

const deviceId = '0f8b6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b';
const key = '$deviceId.Abc_def-GHIjklMNOpqrSTUvwx';

/// A Hub at http://10.0.0.9:8000 that knows this device; nothing answers anywhere else.
FieldApi fakeApi(String url, String k, {String knownDevice = deviceId}) => FieldApi(url, k,
    client: MockClient((req) async {
      if (!req.url.toString().startsWith('http://10.0.0.9:8000/')) throw Exception('unreachable');
      if (req.url.path.endsWith('/me/')) {
        return http.Response(jsonEncode({'ok': true, 'device': {'id': knownDevice}, 'user': {'name': 'Alganesh'}}), 200);
      }
      return http.Response(jsonEncode({'ok': true, 'visits': [], 'forms': {}, 'captures': []}), 200);
    }));

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  test('typing the new IP without http:// finds the Hub and keeps the key', () async {
    final vault = MemoryVault()..saved = Pairing('http://10.10.80.76:8000/field/api/v1/', key);
    final s = Session(MemoryStore(), vault: vault, apiFor: fakeApi);
    await s.load();
    expect(await s.moveTo('10.0.0.9:8000'), isNull);
    expect(s.pairing!.baseUrl, 'http://10.0.0.9:8000/field/api/v1/');
    expect(s.pairing!.key, key);
    expect(vault.saved!.baseUrl, 'http://10.0.0.9:8000/field/api/v1/');
  });

  test('an address with nothing on it changes nothing', () async {
    final vault = MemoryVault()..saved = Pairing('http://10.10.80.76:8000/field/api/v1/', key);
    final s = Session(MemoryStore(), vault: vault, apiFor: fakeApi);
    await s.load();
    expect(await s.moveTo('10.0.0.50:8000'), 'No CreditNexa at this address.');
    expect(s.pairing!.baseUrl, 'http://10.10.80.76:8000/field/api/v1/');
  });

  test('a CreditNexa that does not know this phone is refused', () async {
    final vault = MemoryVault()..saved = Pairing('http://10.10.80.76:8000/field/api/v1/', key);
    final s = Session(MemoryStore(), vault: vault,
        apiFor: (u, k) => fakeApi(u, k, knownDevice: '11111111-2222-3333-4444-555555555555'));
    await s.load();
    expect(await s.moveTo('http://10.0.0.9:8000'), 'This address is a different CreditNexa.');
    expect(s.pairing!.baseUrl, 'http://10.10.80.76:8000/field/api/v1/');
  });
}
