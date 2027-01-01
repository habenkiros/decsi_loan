// The paired phone: its key (in Android's keystore), the local store, and sending.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:uuid/uuid.dart';

import 'api.dart';
import 'discovery.dart' as discovery;
import 'models.dart';
import 'outbox.dart';
import 'store.dart';

class KeyVault {
  const KeyVault();

  static const _s = FlutterSecureStorage();

  Future<Pairing?> read() async {
    final url = await _s.read(key: 'url');
    final key = await _s.read(key: 'key');
    return (url == null || key == null) ? null : Pairing(url, key);
  }

  Future<void> write(Pairing p) async {
    await _s.write(key: 'url', value: p.baseUrl);
    await _s.write(key: 'key', value: p.key);
  }

  Future<void> clear() => _s.deleteAll();
}

class Session extends ChangeNotifier {
  Session(this.store,
      {this.vault = const KeyVault(),
      this.apiFor = FieldApi.new,
      this.hello = helloProbe,
      this.localIps = discovery.localIPv4});

  final Store store;
  final KeyVault vault;
  final FieldApi Function(String baseUrl, String key) apiFor;
  final discovery.HelloProbe hello; // GET …/hello/ → server_id, for finding CreditNexa on Wi-Fi
  final Future<List<String>> Function() localIps;
  String serverId = ''; // which CreditNexa this phone is paired with (public, from me/pair)
  bool searching = false; // looking for CreditNexa on the Wi-Fi after its address stopped answering
  DateTime? _lastSearch;
  Pairing? pairing;
  FieldApi? api;
  Outbox? outbox;
  Map<String, dynamic> me = {};
  WorkList list = WorkList.empty();
  List<Capture> captures = [];
  String? keyProblem; // set when CreditNexa refuses the key (revoked/expired)
  bool offline = false;
  bool busy = false;
  Pairing? offered; // from the setup page's "Connect this phone" link, waiting to be used
  String? offeredAddress; // from the setup page's "Use this address" link, waiting for the officer
  Timer? _timer;

  bool get paired => pairing != null && keyProblem == null;
  int get waiting => captures.where((c) => Status.pending.contains(c.status)).length;

  Future<void> load() async {
    pairing = await vault.read();
    final prefs = await SharedPreferences.getInstance();
    me = {'user': prefs.getString('user_name') ?? '', 'expires_at': prefs.getString('expires_at') ?? ''};
    keyProblem = prefs.getString('key_problem');
    serverId = prefs.getString('server_id') ?? '';
    if (pairing != null) _connect();
    list = await store.workList();
    captures = await store.captures();
    notifyListeners();
  }

  void _connect() {
    api = apiFor(pairing!.baseUrl, pairing!.key);
    outbox = Outbox(store, api!);
  }

  /// Returns an error message, or null when paired.
  /// An address the phone cannot reach ("localhost" from a QR made on the computer itself, or an
  /// old IP) is not the end: the phone looks on its Wi-Fi for CreditNexa and pairs with the one
  /// that accepts this key.
  Future<String?> pair(Pairing p) async {
    Map<String, dynamic> res;
    final host = Uri.tryParse(p.baseUrl)?.host ?? '';
    try {
      if (discovery.isLoopback(host)) throw ApiException(0, 'No connection to CreditNexa.');
      res = await apiFor(p.baseUrl, p.key).pair();
    } on ApiException catch (e) {
      if (!e.offline) return e.message;
      final found = await _pairOnWifi(p);
      if (found == null) {
        return discovery.isLoopback(host)
            ? 'The code has the address "$host", which only works on the computer itself, and CreditNexa '
                'was not found on this Wi-Fi. Connect the phone to the same Wi-Fi as the computer and try '
                'again, or type the computer\'s address (for example 192.168.1.20:8000).'
            : e.message;
      }
      (p, res) = found;
    }
    final prefs = await SharedPreferences.getInstance();
    final name = '${(res['user'] ?? {})['name'] ?? ''}';
    if ((prefs.getString('user_name') ?? '') != name) {
      await store.wipe(); // another person's phone data never carries over
    }
    await vault.write(p);
    await prefs.setString('user_name', name);
    await prefs.setString('expires_at', '${(res['device'] ?? {})['expires_at'] ?? ''}');
    await prefs.remove('key_problem');
    await _rememberServer(res);
    pairing = p;
    offered = null;
    keyProblem = null;
    me = {'user': name, 'expires_at': prefs.getString('expires_at')};
    _connect();
    await refresh();
    return null;
  }

  /// The server moved (a new IP address on a test PC, a new domain): keep this phone's key and
  /// its unsent work, and only change where it is sent. The new address must know this very device.
  /// Returns an error message, or null when moved.
  Future<String?> moveTo(String address) async {
    final current = pairing;
    if (current == null) return 'This phone is not paired.';
    final typed = address.trim();
    if (typed.isEmpty) return 'Type the address.';
    final hasScheme = typed.startsWith('http://') || typed.startsWith('https://');
    final candidates = hasScheme
        ? [Pairing.normaliseUrl(typed)]
        : [Pairing.normaliseUrl('https://$typed'), Pairing.normaliseUrl('http://$typed')];
    String error = 'No CreditNexa at this address.';
    for (final url in candidates) {
      try {
        final res = await apiFor(url, current.key).me().timeout(const Duration(seconds: 12),
            onTimeout: () => throw ApiException(0, 'No connection to CreditNexa.'));
        final deviceId = '${(res['device'] ?? {})['id'] ?? ''}';
        if (deviceId.isEmpty || !current.key.startsWith('$deviceId.')) {
          return 'This address is a different CreditNexa.';
        }
        final moved = Pairing(url, current.key);
        await vault.write(moved);
        pairing = moved;
        keyProblem = null;
        final prefs = await SharedPreferences.getInstance();
        await prefs.remove('key_problem');
        await _rememberServer(res);
        _connect();
        unawaited(refresh());
        return null;
      } on ApiException catch (e) {
        if (!e.offline) error = e.message; // reached a server: its answer says more
      }
    }
    return error;
  }

  Future<(Pairing, Map<String, dynamic>)?> _pairOnWifi(Pairing p) async {
    searching = true;
    notifyListeners();
    try {
      final bases = await discovery.discoverAll(
          current: Uri.parse(p.baseUrl), localIps: await localIps(), probe: hello);
      for (final base in bases) {
        try {
          final res = await apiFor(base, p.key).pair();
          return (Pairing(base, p.key), res);
        } on ApiException catch (_) {
          continue; // another CreditNexa, or this key is not for it
        }
      }
      return null;
    } finally {
      searching = false;
      notifyListeners();
    }
  }

  Future<void> _rememberServer(Map<String, dynamic> res) async {
    final id = '${res['server_id'] ?? ''}';
    if (id.isEmpty || id == serverId) return;
    serverId = id;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('server_id', id);
  }

  /// The saved address does not answer: look on the phone's Wi-Fi for the same CreditNexa
  /// (same server_id) and move there. At most once every 2 minutes. Returns true when moved.
  Future<bool> findServer({bool force = false}) async {
    final current = pairing;
    if (current == null || serverId.isEmpty || searching || keyProblem != null) return false;
    final now = DateTime.now();
    if (!force && _lastSearch != null && now.difference(_lastSearch!) < const Duration(minutes: 2)) return false;
    _lastSearch = now;
    searching = true;
    notifyListeners();
    try {
      final found = await discovery.discover(
          current: Uri.parse(current.baseUrl), serverId: serverId, localIps: await localIps(), probe: hello);
      if (found == null || found == current.baseUrl) return false;
      return await moveTo(found) == null;
    } finally {
      searching = false;
      notifyListeners();
    }
  }

  Future<void> _keyRejected(String why) async {
    keyProblem = why;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('key_problem', why);
    notifyListeners();
  }

  /// Download the visit list, then send and follow captures.
  Future<void> refresh() async {
    if (api == null || busy) return;
    var moved = false;
    busy = true;
    notifyListeners();
    try {
      try {
        final data = await api!.visits();
        list = WorkList(data, DateTime.now());
        await store.saveWorkList(list);
        await _forgetClosedLoans();
        offline = false;
        if (serverId.isEmpty) {
          try {
            await _rememberServer(await api!.me()); // phones paired before server_id existed
          } on ApiException catch (_) {}
        }
      } on ApiException catch (e) {
        offline = e.offline;
        if (e.keyRejected) await _keyRejected(e.message);
        moved = e.offline && await findServer(); // CreditNexa has a new address on this Wi-Fi
      }
      if (!moved) await sync();
    } finally {
      busy = false;
      captures = await store.captures();
      notifyListeners();
    }
    if (moved) await refresh(); // again, from the new address
  }

  Future<void> sync() async {
    if (outbox == null || keyProblem != null) return;
    final r = await outbox!.run();
    offline = r.offline;
    if (r.keyRejected) await _keyRejected(r.error ?? '');
    captures = await store.captures();
    notifyListeners();
  }

  /// A creditnexa-field://pair link (or scanned setup link) arrived.
  void offer(String link) {
    final uri = Uri.tryParse(link.trim());
    if (uri != null && uri.scheme == 'creditnexa-field' && uri.host == 'address') {
      // "Use this address": only means something to a paired phone, and only if it is a new address.
      final u = uri.queryParameters['u'] ?? '';
      if (u.isEmpty || !paired) return;
      final url = Pairing.normaliseUrl(u);
      if (url == pairing!.baseUrl) return;
      offeredAddress = url;
      notifyListeners();
      return;
    }
    final p = Pairing.parse(link);
    if (p == null) return;
    if (paired && pairing?.key == p.key) {
      if (pairing?.baseUrl != p.baseUrl) unawaited(moveTo(p.baseUrl)); // same key, the server moved
      return;
    }
    offered = p;
    notifyListeners();
  }

  /// The item as on the latest visit list (screens opened earlier hold an older copy).
  FieldItem current(FieldItem item) => find(item.kind, item.id) ?? item;

  FieldItem? find(String kind, int id) {
    for (final v in list.visits) {
      for (final i in v.items) {
        if (i.kind == kind && i.id == id) return i;
      }
    }
    return null;
  }

  /// CreditNexa's values with what this phone sent since (or has not sent yet) on top,
  /// so the form shows what the officer last saved.
  Map<String, dynamic> latestValues(FieldItem item) {
    final values = Map<String, dynamic>.from(current(item).values);
    final mine = captures
        .where((c) => c.subjectKind == item.kind && c.subjectId == item.id && c.kind == 'details')
        .where((c) => c.status != Status.refused && (!c.finished || c.updatedAt.isAfter(list.fetchedAt)))
        .toList()
      ..sort((a, b) => a.capturedAt.compareTo(b.capturedAt));
    for (final c in mine) {
      values.addAll(c.fields);
    }
    return values;
  }

  /// The building's woreda and quantities: CreditNexa's, with what this phone saved since on top.
  ({int? city, Map<String, String> lines}) latestBoq(FieldItem item) {
    final hub = current(item);
    final json = Map<String, dynamic>.from(hub.json['boq'] ?? {});
    int? city = json['city_id'] as int?;
    final lines = {for (final e in Map<String, dynamic>.from(json['lines'] ?? {}).entries) e.key: '${e.value}'};
    final mine = captures
        .where((c) => c.subjectKind == item.kind && c.subjectId == item.id && c.kind == 'boq')
        .where((c) => c.status != Status.refused && (!c.finished || c.updatedAt.isAfter(list.fetchedAt)))
        .toList()
      ..sort((a, b) => a.capturedAt.compareTo(b.capturedAt));
    for (final c in mine) {
      city ??= int.tryParse('${c.fields['city'] ?? ''}');
      for (final e in Map<String, dynamic>.from(c.fields['lines'] ?? {}).entries) {
        lines[e.key] = '${e.value}';
      }
    }
    return (city: city, lines: lines);
  }

  /// Loans that left the list (submitted, reassigned): drop their finished captures.
  Future<void> _forgetClosedLoans() async {
    final open = {for (final v in list.visits) v.loanId};
    for (final c in await store.captures()) {
      if (!open.contains(c.loanId) && c.finished) await store.delete(c);
    }
  }

  Future<Capture> add({
    required FieldItem item,
    required String kind,
    required Map<String, dynamic> fields,
    DateTime? capturedAt,
    String photoPath = '',
    int photoSize = 0,
    String photoSha256 = '',
  }) async {
    final c = await store.insert(Capture(
      clientUid: const Uuid().v4(),
      loanId: item.loan.loanId,
      subjectKind: item.kind,
      subjectId: item.id,
      kind: kind,
      fields: fields,
      capturedAt: capturedAt ?? DateTime.now(),
      label: '${item.loan.loanCode} · ${item.label}',
      photoPath: photoPath,
      photoSize: photoSize,
      photoSha256: photoSha256,
    ));
    captures = await store.captures();
    notifyListeners();
    unawaited(sync());
    return c;
  }

  Future<void> remove(Capture c) async {
    await store.delete(c);
    captures = await store.captures();
    notifyListeners();
  }

  Future<void> wipe() async {
    await store.wipe();
    await vault.clear();
    final prefs = await SharedPreferences.getInstance();
    await prefs.clear();
    pairing = null;
    api = null;
    outbox = null;
    keyProblem = null;
    me = {};
    list = WorkList.empty();
    captures = [];
    notifyListeners();
  }

  /// While the app is open: send every 30 seconds.
  void startTimer() {
    _timer?.cancel();
    _timer = Timer.periodic(const Duration(seconds: 30), (_) => sync());
  }

  void stopTimer() => _timer?.cancel();
}

/// GET …/hello/ with a short timeout; the server_id when it is CreditNexa, else null.
Future<String?> helloProbe(Uri url) async {
  final client = HttpClient()..connectionTimeout = const Duration(milliseconds: 1500);
  try {
    final req = await client.getUrl(url).timeout(const Duration(milliseconds: 2000));
    final res = await req.close().timeout(const Duration(milliseconds: 2500));
    if (res.statusCode != 200) return null;
    final body = await res.transform(utf8.decoder).join().timeout(const Duration(milliseconds: 2500));
    final data = jsonDecode(body);
    if (data is Map && data['app'] == 'creditnexa-field') return '${data['server_id'] ?? ''}';
    return null;
  } catch (_) {
    return null;
  } finally {
    client.close(force: true);
  }
}
