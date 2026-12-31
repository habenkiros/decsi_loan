import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../api.dart';
import '../l10n.dart';
import '../session.dart';

class PairScreen extends StatefulWidget {
  const PairScreen(this.session, {super.key});

  final Session session;

  @override
  State<PairScreen> createState() => _PairScreenState();
}

class _PairScreenState extends State<PairScreen> {
  final _url = TextEditingController();
  final _key = TextEditingController();
  bool _busy = false;
  String? _error;

  Future<void> _pair(Pairing p) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    final err = await widget.session.pair(p);
    if (!mounted) return;
    setState(() {
      _busy = false;
      _error = err;
    });
  }

  Future<void> _scan() async {
    final raw = await Navigator.of(context).push<String>(MaterialPageRoute(builder: (_) => const _Scanner()));
    if (raw == null) return;
    final p = Pairing.parse(raw);
    if (p == null) {
      setState(() => _error = 'This is not a CreditNexa pairing code.');
      return;
    }
    await _pair(p);
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final problem = widget.session.keyProblem;
    final offered = widget.session.offered;
    if (offered != null && !_busy) {
      // Opened from the setup page's "Connect this phone": connect straight away.
      widget.session.offered = null;
      WidgetsBinding.instance.addPostFrameCallback((_) => _pair(offered));
    }
    return Scaffold(
      appBar: AppBar(title: Text(l.t('pair_title'))),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        if (problem != null)
          Card(
              color: Colors.orange.shade50,
              child: Padding(
                  padding: const EdgeInsets.all(12), child: Text(l.t('not_paired', {'why': problem})))),
        Padding(
            padding: const EdgeInsets.fromLTRB(24, 0, 24, 20),
            child: Image.asset('assets/logo.png', height: 140, semanticLabel: 'CreditNexa')),
        Text(l.t('pair_help'), style: Theme.of(context).textTheme.bodyLarge),
        const SizedBox(height: 20),
        if (_busy) const Padding(padding: EdgeInsets.only(bottom: 12), child: LinearProgressIndicator()),
        FilledButton.icon(
            onPressed: _busy ? null : _scan,
            icon: const Icon(Icons.qr_code_scanner),
            label: Text(l.t('scan')),
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(56))),
        const SizedBox(height: 28),
        Text(l.t('type_in'), style: Theme.of(context).textTheme.titleSmall),
        TextField(controller: _url, decoration: InputDecoration(labelText: l.t('address')), keyboardType: TextInputType.url),
        TextField(controller: _key, decoration: InputDecoration(labelText: l.t('key'))),
        const SizedBox(height: 12),
        OutlinedButton(
            onPressed: _busy
                ? null
                : () => _pair(Pairing(Pairing.normaliseUrl(_url.text), _key.text.trim())),
            child: Text(_busy ? l.t('pairing') : l.t('pair'))),
        if (_error != null) ...[
          const SizedBox(height: 12),
          Text(_error!, style: const TextStyle(color: Colors.red)),
        ],
      ]),
    );
  }
}

class _Scanner extends StatefulWidget {
  const _Scanner();

  @override
  State<_Scanner> createState() => _ScannerState();
}

class _ScannerState extends State<_Scanner> {
  bool _done = false;

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(L.of(context).t('scan'))),
        body: MobileScanner(onDetect: (capture) {
          final raw = capture.barcodes.isEmpty ? null : capture.barcodes.first.rawValue;
          if (raw != null && !_done) {
            _done = true;
            Navigator.of(context).pop(raw);
          }
        }),
      );
}
