import 'dart:ui';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:local_auth/local_auth.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:workmanager/workmanager.dart';

import 'src/api.dart';
import 'src/l10n.dart';
import 'src/outbox.dart';
import 'src/screens/common.dart';
import 'src/screens/pair_screen.dart';
import 'src/screens/visits_screen.dart';
import 'src/session.dart';
import 'src/store.dart';

const lockAfter = Duration(minutes: 5);
const backgroundTask = 'creditnexa-field-send';

/// Runs every ~15 minutes in the background (Android's minimum) to send what is waiting.
@pragma('vm:entry-point')
void callbackDispatcher() {
  Workmanager().executeTask((task, _) async {
    WidgetsFlutterBinding.ensureInitialized();
    final pairing = await const KeyVault().read();
    final prefs = await SharedPreferences.getInstance();
    if (pairing == null || prefs.getString('key_problem') != null) return true;
    final store = await SqliteStore.open();
    await Outbox(store, FieldApi(pairing.baseUrl, pairing.key)).run();
    return true;
  });
}

/// The setup page's "Connect this phone" link (creditnexa-field://pair?...), from MainActivity.
const _links = MethodChannel('creditnexa-field');

Future<void> _takeLink(Session session) async {
  try {
    final link = await _links.invokeMethod<String>('takeLink');
    if (link != null) session.offer(link);
  } catch (_) {}
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  // A fault in one screen must not take the app down: log it, show a short message instead.
  PlatformDispatcher.instance.onError = (error, stack) {
    debugPrint('Unhandled: $error\n$stack');
    return true;
  };
  if (kReleaseMode) {
    ErrorWidget.builder = (details) => const Material(
          child: Center(
              child: Padding(
                  padding: EdgeInsets.all(24),
                  child: Text('This part of the screen could not be shown. Go back and try again.',
                      textAlign: TextAlign.center))),
        );
  }
  final prefs = await SharedPreferences.getInstance();
  L.current.value = prefs.getString('lang') ?? 'en';
  final session = Session(await SqliteStore.open());
  await session.load();
  try {
    await Workmanager().initialize(callbackDispatcher);
    await Workmanager().registerPeriodicTask(backgroundTask, backgroundTask,
        frequency: const Duration(minutes: 15),
        constraints: Constraints(networkType: NetworkType.connected),
        existingWorkPolicy: ExistingPeriodicWorkPolicy.keep);
  } catch (_) {}
  _links.setMethodCallHandler((call) async {
    if (call.method == 'link') await _takeLink(session);
  });
  await _takeLink(session);
  runApp(FieldApp(session));
}

class FieldApp extends StatelessWidget {
  const FieldApp(this.session, {super.key});

  final Session session;

  @override
  Widget build(BuildContext context) => ValueListenableBuilder<String>(
        valueListenable: L.current,
        builder: (context, lang, _) => MaterialApp(
          title: 'CreditNexa Field',
          debugShowCheckedModeBanner: false,
          theme: ThemeData(colorSchemeSeed: brandGreen, useMaterial3: true),
          home: LockGate(
            session: session,
            child: ListenableBuilder(
              listenable: session,
              builder: (context, _) => session.paired
                  ? VisitsScreen(session, key: ValueKey('visits-$lang'))
                  : PairScreen(session),
            ),
          ),
        ),
      );
}

/// Asks for the phone's PIN or fingerprint when the app returns after 5 minutes away.
class LockGate extends StatefulWidget {
  const LockGate({required this.child, required this.session, super.key});

  final Widget child;
  final Session session;

  @override
  State<LockGate> createState() => _LockGateState();
}

class _LockGateState extends State<LockGate> with WidgetsBindingObserver {
  final _auth = LocalAuthentication();
  DateTime? _leftAt;
  bool _locked = false;
  bool _hasLock = true;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _auth.isDeviceSupported().then((v) {
      if (mounted) setState(() => _hasLock = v);
    }, onError: (_) {});
    widget.session.startTimer();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    widget.session.stopTimer();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused) {
      _leftAt = DateTime.now();
      widget.session.stopTimer();
    } else if (state == AppLifecycleState.resumed) {
      widget.session.startTimer();
      widget.session.sync();
      if (_hasLock && widget.session.pairing != null && _leftAt != null &&
          DateTime.now().difference(_leftAt!) > lockAfter) {
        setState(() => _locked = true);
        _unlock();
      }
    }
  }

  Future<void> _unlock() async {
    try {
      final ok = await _auth.authenticate(localizedReason: L.current.value == 'ti' ? 'ክፈት' : 'Unlock CreditNexa Field');
      if (ok && mounted) setState(() => _locked = false);
    } catch (_) {
      if (mounted) setState(() => _locked = false); // no lock set on the phone
    }
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    if (_locked) {
      return Scaffold(
        body: Center(
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Image.asset('assets/logo.png', height: 120, semanticLabel: 'CreditNexa'),
            const SizedBox(height: 16),
            const Icon(Icons.lock, size: 40, color: brandGreen),
            const SizedBox(height: 12),
            Text(l.t('locked')),
            const SizedBox(height: 12),
            FilledButton(onPressed: _unlock, child: Text(l.t('unlock'))),
          ]),
        ),
      );
    }
    if (!_hasLock && widget.session.pairing != null) {
      return Column(children: [
        Expanded(child: widget.child),
        Material(
            color: Colors.orange.shade100,
            child: SafeArea(top: false, child: Padding(padding: const EdgeInsets.all(8), child: Text(l.t('no_lock'))))),
      ]);
    }
    return widget.child;
  }
}
