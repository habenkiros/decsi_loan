import 'dart:async';

import 'package:flutter/material.dart';
import 'package:geolocator/geolocator.dart';

import '../device.dart';
import '../l10n.dart';
import '../models.dart';
import '../session.dart';
import 'common.dart';

class SiteScreen extends StatefulWidget {
  const SiteScreen(this.session, this.item, {super.key});

  final Session session;
  final FieldItem item;

  @override
  State<SiteScreen> createState() => _SiteScreenState();
}

class _SiteScreenState extends State<SiteScreen> {
  StreamSubscription<Position>? _sub;
  Position? _best;
  String? _problem;
  bool _ack = false;
  bool _saving = false;
  final _note = TextEditingController();

  @override
  void initState() {
    super.initState();
    _start();
  }

  Future<void> _start() async {
    final problem = await locationProblem();
    if (!mounted) return;
    if (problem != null) {
      setState(() => _problem = problem);
      return;
    }
    _sub = positions().listen((p) {
      // Keep the most accurate fix while standing on site.
      if (_best == null || p.accuracy <= _best!.accuracy) setState(() => _best = p);
    });
  }

  @override
  void dispose() {
    _sub?.cancel();
    super.dispose();
  }

  bool get _weak => _best == null || _best!.accuracy > widget.session.list.weakGpsThreshold;

  Future<void> _save() async {
    if (_saving) return;
    setState(() => _saving = true);
    final b = _best!;
    final fields = <String, dynamic>{
      'lat': b.latitude.toStringAsFixed(6),
      'lon': b.longitude.toStringAsFixed(6),
      'accuracy_m': b.accuracy.toStringAsFixed(1),
      if (_weak) 'weak_ack': true,
      if (_weak) 'attestation_note': _note.text.trim(),
    };
    try {
      await widget.session.add(item: widget.item, kind: 'site', fields: fields, capturedAt: b.timestamp);
    } catch (e) {
      if (mounted) {
        setState(() => _saving = false);
        toast(context, L.of(context).t('failed', {'why': '$e'}));
      }
      return;
    }
    if (!mounted) return;
    toast(context, L.of(context).t('saved'));
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final threshold = widget.session.list.weakGpsThreshold.round();
    final canSave = _best != null && (!_weak || (_ack && _note.text.trim().length >= 10));
    return Scaffold(
      appBar: AppBar(title: Text('${l.t('site_gps')} · ${widget.item.label}')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        if (_problem != null) Text(l.t(_problem!), style: const TextStyle(color: Colors.red)),
        if (_problem == null && _best == null)
          Row(children: [const CircularProgressIndicator(), const SizedBox(width: 16), Text(l.t('waiting_fix'))]),
        if (_best != null) ...[
          Icon(_weak ? Icons.gps_not_fixed : Icons.gps_fixed, size: 64, color: _weak ? Colors.orange : brandGreen),
          const SizedBox(height: 8),
          Text(l.t('accuracy', {'m': _best!.accuracy.toStringAsFixed(0)}),
              textAlign: TextAlign.center, style: Theme.of(context).textTheme.headlineSmall),
          Text(_weak ? l.t('gps_weak', {'m': threshold}) : l.t('gps_good'), textAlign: TextAlign.center),
          Text('${_best!.latitude.toStringAsFixed(6)}, ${_best!.longitude.toStringAsFixed(6)}',
              textAlign: TextAlign.center),
          if (widget.item.siteGps != null)
            Text('${l.t('in_creditnexa')}: ${widget.item.siteGps!['lat']}, ${widget.item.siteGps!['lon']}',
                textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodySmall),
        ],
        if (_best != null && _weak) ...[
          const SizedBox(height: 16),
          CheckboxListTile(value: _ack, onChanged: (v) => setState(() => _ack = v ?? false), title: Text(l.t('weak_ack'))),
          TextField(
              controller: _note,
              maxLines: 3,
              onChanged: (_) => setState(() {}),
              decoration: InputDecoration(
                  hintText: l.t('weak_note'), helperText: l.t('note_min', {'n': _note.text.trim().length}))),
          if (!canSave) ...[
            const SizedBox(height: 8),
            Text(l.t('tick_ack'), style: TextStyle(color: Colors.orange.shade900)),
          ],
        ],
        const SizedBox(height: 20),
        FilledButton(
            onPressed: canSave && !_saving ? _save : null,
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(52)),
            child: _saving
                ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2))
                : Text(l.t('save'))),
      ]),
    );
  }
}
