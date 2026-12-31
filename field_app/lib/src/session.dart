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
  Session(this.store, {this.vault = const KeyVault()});

  final Store store;
  final KeyVault vault;
  Pairing? pairing;
  FieldApi? api;
  Outbox? outbox;
  Map<String, dynamic> me = {};
  WorkList list = WorkList.empty();
  List<Capture> captures = [];
  String? keyProblem; // set when CreditNexa refuses the key (revoked/expired)
  bool offline = false;
  bool busy = false;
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
    api = FieldApi(pairing!.baseUrl, pairing!.key);
    outbox = Outbox(store, api!);
  }

  /// Returns an error message, or null when paired.
  Future<String?> pair(Pairing p) async {
    final test = FieldApi(p.baseUrl, p.key);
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
    keyProblem = null;
    me = {'user': name, 'expires_at': prefs.getString('expires_at')};
    _connect();
    await refresh();
    return null;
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
