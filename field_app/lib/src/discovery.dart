// Finding CreditNexa again when its address changed (a test PC that got a new IP on the Wi-Fi).
//
// The phone remembers the server's public server_id from pairing. When the saved address stops
// answering, it asks every address on its own Wi-Fi subnet for GET /field/api/v1/hello/ (no key
// is sent) and takes the one that answers with the same server_id. Only then is the key used,
// by Session.moveTo, which also checks that the server knows this very device.
import 'dart:io';

typedef HelloProbe = Future<String?> Function(Uri helloUrl);

/// 10.x, 172.16–31.x, 192.168.x: the only addresses worth searching around.
bool isPrivateIPv4(String host) {
  final p = host.split('.');
  if (p.length != 4) return false;
  final n = p.map(int.tryParse).toList();
  if (n.any((x) => x == null || x < 0 || x > 255)) return false;
  return n[0] == 10 || (n[0] == 172 && n[1]! >= 16 && n[1]! <= 31) || (n[0] == 192 && n[1] == 168);
}

/// The other addresses of ip's /24 (x.y.z.1–254).
List<String> subnetHosts(String ip) {
  final p = ip.split('.');
  final base = '${p[0]}.${p[1]}.${p[2]}';
  return [for (var i = 1; i <= 254; i++) if ('$base.$i' != ip) '$base.$i'];
}

/// The phone's own private IPv4 addresses (Wi-Fi, hotspot).
Future<List<String>> localIPv4() async {
  try {
    final interfaces = await NetworkInterface.list(type: InternetAddressType.IPv4, includeLoopback: false);
    return [
      for (final i in interfaces)
        for (final a in i.addresses)
          if (isPrivateIPv4(a.address)) a.address
    ];
  } catch (_) {
    return [];
  }
}

/// A phone can never reach these: the computer's own name for itself.
bool isLoopback(String host) =>
    host == 'localhost' || host == '::1' || host == '[::1]' || host == '0.0.0.0' || host.startsWith('127.');

/// Every CreditNexa on the phone's Wi-Fi (any server_id), as API base URLs, nearest guess first.
/// Used when pairing with an address the phone cannot reach (a QR code made on "localhost").
Future<List<String>> discoverAll({
  required Uri current,
  required List<String> localIps,
  required HelloProbe probe,
  int parallel = 48,
}) async {
  final hosts = <String>[];
  for (final ip in localIps) {
    hosts.addAll(subnetHosts(ip).where((h) => !hosts.contains(h)));
  }
  final found = <String>[];
  var next = 0;
  Future<void> worker() async {
    while (next < hosts.length) {
      final host = hosts[next++];
      final base = current.replace(host: host, path: '/field/api/v1/', query: null, fragment: null);
      try {
        if (await probe(base.resolve('hello/')) != null) found.add(base.toString());
      } catch (_) {}
    }
  }

  await Future.wait([for (var i = 0; i < parallel; i++) worker()]);
  return found;
}

/// Searches for the server with [serverId]; returns its API base URL (…/field/api/v1/) or null.
/// [current] is the saved base URL: its scheme and port are kept, its host is tried first.
Future<String?> discover({
  required Uri current,
  required String serverId,
  required List<String> localIps,
  required HelloProbe probe,
  int parallel = 48,
}) async {
  if (serverId.isEmpty) return null;
  final oldHost = current.host;
  final lastOctet = oldHost.split('.').last;
  final hosts = <String>[oldHost];
  for (final ip in localIps) {
    final around = subnetHosts(ip)
      // The PC often keeps the same last number on the new network: try that first.
      ..sort((a, b) => (a.split('.').last == lastOctet ? 0 : 1).compareTo(b.split('.').last == lastOctet ? 0 : 1));
    hosts.addAll(around.where((h) => !hosts.contains(h)));
  }
  String? found;
  var next = 0;
  Future<void> worker() async {
    while (found == null && next < hosts.length) {
      final host = hosts[next++];
      final base = current.replace(host: host, path: '/field/api/v1/', query: null, fragment: null);
      String? id;
      try {
        id = await probe(base.resolve('hello/'));
      } catch (_) {}
      if (id == serverId && found == null) found = base.toString();
    }
  }

  await Future.wait([for (var i = 0; i < parallel; i++) worker()]);
  return found;
}
