import 'package:flutter/material.dart';

import '../boq.dart';
import '../l10n.dart';
import '../models.dart';
import '../session.dart';
import '../value.dart';
import 'common.dart';

/// The value of a plot (size × price per m², with CreditNexa's suggested price) or of a vehicle or
/// machine, with the loan's coverage as it would be. Works offline; Save keeps it until sent.
class ValueScreen extends StatefulWidget {
  const ValueScreen(this.session, this.item, {super.key});

  final Session session;
  final FieldItem item;

  @override
  State<ValueScreen> createState() => _ValueScreenState();
}

class _ValueScreenState extends State<ValueScreen> {
  final Map<String, TextEditingController> _c = {};
  final _reason = TextEditingController();
  bool _saving = false;

  Session get s => widget.session;
  FieldItem get item => s.current(widget.item);
  bool get _land => widget.item.kind == 'land';

  @override
  void initState() {
    super.initState();
    _load();
  }

  void _load() {
    for (final e in latestValue(item, s.captures, s.list.fetchedAt).entries) {
      _c[e.key] = TextEditingController(text: _plain(e.value));
    }
  }

  @override
  void didUpdateWidget(ValueScreen old) {
    super.didUpdateWidget(old);
    // The same screen reused for another item: start from that item's values.
    if (old.item.kind != widget.item.kind || old.item.id != widget.item.id) {
      for (final c in _c.values) {
        c.dispose();
      }
      _c.clear();
      _reason.clear();
      _load();
    }
  }

  @override
  void dispose() {
    for (final c in _c.values) {
      c.dispose();
    }
    _reason.dispose();
    super.dispose();
  }

  static String _plain(String v) {
    final d = double.tryParse(v);
    if (d == null) return v;
    return d == d.roundToDouble() ? d.toStringAsFixed(0) : d.toString();
  }

  Map<String, String> get _entered => {for (final e in _c.entries) e.key: e.value.text};

  double? get _price => parseAmount(_c['unit_price_per_sqm']?.text ?? '');

  bool get _reasonNeeded => _land && needsReason(item.suggested.value, _price, item.tolerancePct);

  Future<void> _save() async {
    if (_saving) return;
    final l = L.of(context);
    final entered = _entered;
    if (entered.values.any((v) => parseAmount(v)?.isNaN ?? false)) {
      toast(context, l.t('bad_amount'));
      return;
    }
    // Everything that differs from CreditNexa, so a value from a refused earlier save is not lost.
    final fields = <String, dynamic>{...changedValues(item.valueFields, entered)};
    if (fields.isEmpty) {
      toast(context, l.t('nothing_changed'));
      Navigator.pop(context);
      return;
    }
    if (_reasonNeeded && _reason.text.trim().length < 5) {
      toast(context, l.t('reason_needed'));
      return;
    }
    if (_land && _reason.text.trim().isNotEmpty) fields['reason'] = _reason.text.trim();
    setState(() => _saving = true);
    try {
      await s.add(item: item, kind: 'value', fields: fields);
    } catch (e) {
      if (mounted) {
        setState(() => _saving = false);
        toast(context, l.t('failed', {'why': '$e'}));
      }
      return;
    }
    if (!mounted) return;
    toast(context, l.t('saved'));
    Navigator.pop(context);
  }

  Widget _field(String key, String label, {String? suffix, String? prefix}) {
    final v = parseAmount(_c[key]!.text);
    return TextField(
      key: Key('value-$key'),
      controller: _c[key],
      keyboardType: const TextInputType.numberWithOptions(decimal: true),
      decoration: InputDecoration(
        labelText: label,
        suffixText: suffix,
        prefixText: prefix,
        errorText: (v?.isNaN ?? false) ? L.of(context).t('bad_amount') : null,
      ),
      onChanged: (_) => setState(() {}),
    );
  }

  Widget _suggestion(L l) {
    final sug = item.suggested;
    if (sug.value == null) {
      return Notice(text: l.t('no_suggestion'), tone: Tone.info, icon: Icons.insights_outlined);
    }
    final few = sug.confidence != 'good';
    return Card(
      margin: const EdgeInsets.only(top: 12),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 8, 12),
        child: Row(children: [
          Icon(Icons.insights_outlined, color: few ? const Color(0xFFB26A00) : brandGreen),
          const SizedBox(width: 12),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(l.t('suggested_price'), style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
              Text('ETB ${money(sug.value!)} / m²', style: const TextStyle(fontWeight: FontWeight.w700)),
              Text(l.t(few ? 'suggested_few' : 'suggested_good', {'n': sug.count}),
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
            ]),
          ),
          TextButton(
            key: const Key('use-suggested'),
            onPressed: () => setState(() => _c['unit_price_per_sqm']!.text = _plain('${sug.value}')),
            child: Text(l.t('use')),
          ),
        ]),
      ),
    );
  }

  Widget _coverage(L l) {
    // The loan's coverage with what is on this screen now, before it is saved.
    final preview = Capture(
      clientUid: 'preview',
      loanId: item.loan.loanId,
      subjectKind: item.kind,
      subjectId: item.id,
      kind: 'value',
      fields: _entered,
      capturedAt: DateTime.now(),
      label: '',
    );
    final cov = coverageOf(item.loan, [...s.captures, preview], s.list.fetchedAt);
    if (cov == null || cov.pct == null) return const SizedBox.shrink();
    return CoverageCard(cov, key: const Key('value-coverage'));
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final total = valueOf(item.kind, _entered);
    return Scaffold(
      appBar: AppBar(title: Text('${l.t('value')} · ${item.label}')),
      body: Column(children: [
        Expanded(
          child: ListView(padding: const EdgeInsets.fromLTRB(16, 12, 16, 16), children: [
            Card(
              margin: EdgeInsets.zero,
              child: Padding(
                padding: const EdgeInsets.fromLTRB(16, 16, 16, 18),
                child: Column(children: [
                  if (_land) ...[
                    _field('land_size_sqm', l.t('land_size'), suffix: 'm²'),
                    const SizedBox(height: 14),
                    _field('unit_price_per_sqm', l.t('price_sqm'), prefix: 'ETB ', suffix: '/ m²'),
                  ] else
                    _field('estimated_value', l.t('estimated_value'), prefix: 'ETB '),
                  if (_reasonNeeded) ...[
                    const SizedBox(height: 14),
                    TextField(
                      key: const Key('value-reason'),
                      controller: _reason,
                      maxLength: 300,
                      decoration:
                          InputDecoration(labelText: l.t('reason'), helperText: l.t('reason_help'), helperMaxLines: 3),
                      onChanged: (_) => setState(() {}),
                    ),
                  ],
                ]),
              ),
            ),
            if (_land) _suggestion(l),
            const SizedBox(height: 4),
            _coverage(l),
          ]),
        ),
        DecoratedBox(
          decoration: const BoxDecoration(
            color: Colors.white,
            border: Border(top: BorderSide(color: Color(0xFFE2E8E4))),
            boxShadow: [BoxShadow(color: Color(0x14000000), blurRadius: 12, offset: Offset(0, -2))],
          ),
          child: SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 10),
              child: Row(children: [
                Expanded(
                  child:
                      Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                    Text(l.t(_land ? 'land_total' : 'item_value'), style: Theme.of(context).textTheme.bodySmall),
                    Text(total == null ? '—' : 'ETB ${money(total)}',
                        key: const Key('value-total'),
                        style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.bold)),
                  ]),
                ),
                FilledButton(
                    onPressed: _saving ? null : _save,
                    style: FilledButton.styleFrom(minimumSize: const Size(120, 48)),
                    child: _saving
                        ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2))
                        : Text(l.t('save'))),
              ]),
            ),
          ),
        ),
      ]),
    );
  }
}

/// "Loan covered 165% · minimum 100%" with a bar; amber below the minimum.
class CoverageCard extends StatelessWidget {
  const CoverageCard(this.cov, {super.key});

  final Coverage cov;

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final pct = cov.pct!;
    final ok = cov.enough;
    final color = ok ? brandGreen : const Color(0xFFB26A00);
    return Card(
      margin: const EdgeInsets.only(top: 8),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 14, 16, 14),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            Icon(ok ? Icons.verified_outlined : Icons.warning_amber_rounded, color: color, size: 20),
            const SizedBox(width: 8),
            Expanded(
              child: Text(l.t('covered', {'pct': pct.toStringAsFixed(0)}),
                  style: TextStyle(fontWeight: FontWeight.w700, color: color)),
            ),
            Text(l.t('min_cover', {'pct': cov.minPct.toStringAsFixed(0)}),
                style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
          ]),
          const SizedBox(height: 10),
          ClipRRect(
            borderRadius: BorderRadius.circular(6),
            child: LinearProgressIndicator(
              value: (pct / (cov.minPct <= 0 ? 100 : cov.minPct)).clamp(0.0, 1.0),
              minHeight: 8,
              color: color,
              backgroundColor: const Color(0xFFE6ECE8),
            ),
          ),
          const SizedBox(height: 8),
          Text(l.t('cover_of', {'total': money(cov.total), 'amount': money(cov.amount)}),
              style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
          if (cov.onPhone)
            Text(l.t('cover_on_phone'), style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
        ]),
      ),
    );
  }
}
