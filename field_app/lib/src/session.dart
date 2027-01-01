// The paired phone: its key (in Android's keystore), the local store, and sending.
import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:uuid/uuid.dart';

import 'api.dart';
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
  Session(this.store, {this.vault = const KeyVault(), this.apiFor = FieldApi.new});

  final Store store;
  final KeyVault vault;
  final FieldApi Function(String baseUrl, String key) apiFor;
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
  Future<String?> pair(Pairing p) async {
    final test = apiFor(p.baseUrl, p.key);
    Map<String, dynamic> res;
    try {
      res = await test.pair();
    } on ApiException catch (e) {
      return e.message;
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
        _connect();
        unawaited(refresh());
        return null;
      } on ApiException catch (e) {
        if (!e.offline) error = e.message; // reached a server: its answer says more
      }
    }
    return error;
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
    busy = true;
    notifyListeners();
    try {
      try {
        final data = await api!.visits();
        list = WorkList(data, DateTime.now());
        await store.saveWorkList(list);
        await _forgetClosedLoans();
        offline = false;
      } on ApiException catch (e) {
        offline = e.offline;
        if (e.keyRejected) await _keyRejected(e.message);
      }
      await sync();
    } finally {
      busy = false;
      captures = await store.captures();
      notifyListeners();
    }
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
