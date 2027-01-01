import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../api.dart';
import '../l10n.dart';
import '../session.dart';
import 'common.dart';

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
    final searching = widget.session.searching;
    return Scaffold(
      body: ListView(padding: EdgeInsets.zero, children: [
        Container(
          padding: EdgeInsets.fromLTRB(24, MediaQuery.paddingOf(context).top + 28, 24, 28),
          decoration: const BoxDecoration(
            gradient: LinearGradient(colors: [brandGreen, brandGreenDark], begin: Alignment.topLeft, end: Alignment.bottomRight),
            borderRadius: BorderRadius.vertical(bottom: Radius.circular(28)),
          ),
          child: Column(children: [
            Container(
              padding: const EdgeInsets.all(14),
              decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(24)),
              child: Image.asset('assets/logo.png', height: 96, semanticLabel: 'CreditNexa'),
            ),
            const SizedBox(height: 16),
            const Text('CreditNexa Field',
                style: TextStyle(color: Colors.white, fontSize: 24, fontWeight: FontWeight.w800)),
            const SizedBox(height: 4),
            Text(l.t('pair_title'), style: const TextStyle(color: Color(0xFFCFE6D8))),
          ]),
        ),
        if (problem != null)
          Padding(
              padding: const EdgeInsets.only(top: 12),
              child: Notice(text: l.t('not_paired', {'why': problem}), tone: Tone.warn, icon: Icons.key_off_outlined)),
        if (searching) const Padding(padding: EdgeInsets.only(top: 12), child: _Searching()),
        Padding(
          padding: const EdgeInsets.fromLTRB(20, 20, 20, 0),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Text(l.t('pair_help'), style: Theme.of(context).textTheme.bodyLarge?.copyWith(height: 1.4)),
            const SizedBox(height: 20),
            FilledButton.icon(
                onPressed: _busy ? null : _scan,
                icon: _busy
                    ? const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white))
                    : const Icon(Icons.qr_code_scanner),
                label: Text(_busy ? l.t('pairing') : l.t('scan')),
                style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(58))),
            if (_error != null) ...[
              const SizedBox(height: 14),
              Notice(text: _error!, tone: Tone.bad, icon: Icons.error_outline),
            ],
            const SizedBox(height: 18),
            Card(
              margin: EdgeInsets.zero,
              child: ExpansionTile(
                leading: const Icon(Icons.keyboard_outlined),
                title: Text(l.t('type_in')),
                shape: const Border(),
                childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
                children: [
                  TextField(
                      controller: _url,
                      decoration: InputDecoration(labelText: l.t('address'), hintText: '192.168.1.20:8000'),
                      keyboardType: TextInputType.url,
                      autocorrect: false),
                  const SizedBox(height: 10),
                  TextField(controller: _key, decoration: InputDecoration(labelText: l.t('key')), autocorrect: false),
                  const SizedBox(height: 12),
                  SizedBox(
                    width: double.infinity,
                    child: OutlinedButton(
                        onPressed: _busy
                            ? null
                            : () => _pair(Pairing(Pairing.normaliseUrl(_url.text), _key.text.trim())),
                        child: Text(_busy ? l.t('pairing') : l.t('pair'))),
                  ),
                ],
              ),
            ),
          ]),
        ),
      ]),
    );
  }
}

class _Searching extends StatelessWidget {
  const _Searching();

  @override
  Widget build(BuildContext context) => Notice(text: L.of(context).t('searching_server'), tone: Tone.busy);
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
