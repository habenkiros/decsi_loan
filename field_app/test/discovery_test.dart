// The PC got a new IP: the phone finds the same CreditNexa on its Wi-Fi by itself.
import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/discovery.dart';
import 'package:creditnexa_field/src/session.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'move_test.dart' show MemoryVault, fakeApi, key;

/// 10.0.0.9 is our CreditNexa; 10.0.0.20 is another CreditNexa; nothing else answers.
Future<String?> fakeHello(Uri url) async {
  if (url.toString() == 'http://10.0.0.9:8000/field/api/v1/hello/') return 'our-server';
  if (url.host == '10.0.0.20') return 'someone-else';
  return null;
}

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({'server_id': 'our-server'}));

  test('only private addresses are searched around', () {
    expect(isPrivateIPv4('192.168.1.4'), isTrue);
    expect(isPrivateIPv4('10.132.215.168'), isTrue);
    expect(isPrivateIPv4('172.20.0.3'), isTrue);
    expect(isPrivateIPv4('8.8.8.8'), isFalse);
    expect(isPrivateIPv4('localhost'), isFalse);
    expect(subnetHosts('10.0.0.5'), hasLength(253));
  });

  test('discover keeps scheme and port and recognises the server by its id', () async {
    final found = await discover(
        current: Uri.parse('http://10.10.80.76:8000/field/api/v1/'),
        serverId: 'our-server',
        localIps: ['10.0.0.5'],
        probe: fakeHello);
    expect(found, 'http://10.0.0.9:8000/field/api/v1/');
  });

  test('another CreditNexa on the same Wi-Fi is not taken', () async {
    final found = await discover(
        current: Uri.parse('http://10.10.80.76:8000/field/api/v1/'),
        serverId: 'other-id',
        localIps: ['10.0.0.5'],
        probe: fakeHello);
    expect(found, isNull);
  });

  test('when the saved address stops answering, refresh finds and moves to the new one', () async {
    final vault = MemoryVault()..saved = Pairing('http://10.10.80.76:8000/field/api/v1/', key);
    final s = Session(MemoryStore(),
        vault: vault, apiFor: fakeApi, hello: fakeHello, localIps: () async => ['10.0.0.5']);
    await s.load();
    await s.refresh();
    await Future<void>.delayed(const Duration(milliseconds: 50)); // moveTo's own refresh
    expect(s.pairing!.baseUrl, 'http://10.0.0.9:8000/field/api/v1/');
    expect(s.pairing!.key, key);
    expect(vault.saved!.baseUrl, 'http://10.0.0.9:8000/field/api/v1/');
    expect(s.offline, isFalse);
  });

  test('a phone that never learned the server id does not search', () async {
    SharedPreferences.setMockInitialValues({});
    final vault = MemoryVault()..saved = Pairing('http://10.10.80.76:8000/field/api/v1/', key);
    final s = Session(MemoryStore(),
        vault: vault, apiFor: fakeApi, hello: fakeHello, localIps: () async => ['10.0.0.5']);
    await s.load();
    expect(await s.findServer(force: true), isFalse);
    expect(s.pairing!.baseUrl, 'http://10.10.80.76:8000/field/api/v1/');
  });

  test('a code made on "localhost" still pairs: the phone finds CreditNexa on its Wi-Fi', () async {
    SharedPreferences.setMockInitialValues({});
    final vault = MemoryVault();
    final s = Session(MemoryStore(),
        vault: vault, apiFor: fakeApi, hello: fakeHello, localIps: () async => ['10.0.0.5']);
    await s.load();
    expect(await s.pair(Pairing('http://localhost:8000/field/api/v1/', key)), isNull);
    expect(vault.saved!.baseUrl, 'http://10.0.0.9:8000/field/api/v1/');
  });

  test('"localhost" with no CreditNexa on the Wi-Fi explains what to do', () async {
    SharedPreferences.setMockInitialValues({});
    final s = Session(MemoryStore(),
        vault: MemoryVault(), apiFor: fakeApi, hello: (_) async => null, localIps: () async => ['10.0.0.5']);
    await s.load();
    final err = await s.pair(Pairing('http://localhost:8000/field/api/v1/', key));
    expect(err, contains('only works on the computer itself'));
  });
}
