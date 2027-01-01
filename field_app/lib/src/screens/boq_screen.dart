import 'package:flutter/material.dart';

import '../boq.dart';
import '../l10n.dart';
import '../models.dart';
import '../session.dart';
import 'common.dart';

/// Bill of quantities for one building, with live line and building totals. Works without signal:
/// the catalog came with the visit list, and Save keeps the quantities on the phone until sent.
class BoqScreen extends StatefulWidget {
  const BoqScreen(this.session, this.item, {super.key});

  final Session session;
  final FieldItem item;

  @override
  State<BoqScreen> createState() => _BoqScreenState();
}

class _BoqScreenState extends State<BoqScreen> {
  int? _city; // woreda whose prices apply
  bool _cityFixed = false; // CreditNexa already has the woreda
  int? _region, _zone;
  List<BoqRow> _rows = [];
  final Map<String, TextEditingController> _qty = {};
  late Map<String, String> _shown; // what the screen opened with
  String _q = '';
  bool _enteredOnly = false;
  bool _saving = false;

  Session get s => widget.session;

  @override
  void initState() {
    super.initState();
    final hub = s.current(widget.item);
    final latest = s.latestBoq(widget.item);
    _cityFixed = hub.cityId != null;
    _shown = Map.of(latest.lines);
    for (final e in latest.lines.entries) {
      _qty[e.key] = TextEditingController(text: _plain(e.value));
    }
    _setCity(latest.city);
    final geo = s.list.geo;
    if (_city != null && geo != null) {
      _zone = geo.woredas.where((c) => c.id == _city).map((c) => c.parent).firstOrNull;
      _region = geo.zones.where((z) => z.id == _zone).map((z) => z.parent).firstOrNull;
    }
  }

  @override
  void dispose() {
    for (final c in _qty.values) {
      c.dispose();
    }
    super.dispose();
  }

  static String _plain(String v) {
    final d = double.tryParse(v);
    if (d == null) return v;
    return d == d.roundToDouble() ? d.toStringAsFixed(0) : d.toString();
  }

  void _setCity(int? city) {
    _city = city;
    _rows = s.list.catalog(city);
  }

  TextEditingController _ctl(String key) => _qty.putIfAbsent(key, () => TextEditingController());

  Map<String, String> get _entered => {for (final e in _qty.entries) e.key: e.value.text};

  Future<void> _save() async {
    if (_saving) return;
    final l = L.of(context);
    if (_city == null) {
      toast(context, l.t('pick_woreda'));
      return;
    }
    final entered = _entered;
    if (_rows.any((r) => parseQty(entered[r.key] ?? '')?.isNaN ?? false)) {
      toast(context, l.t('bad_quantity'));
      return;
    }
    if (changedLines(_rows, _shown, entered).isEmpty) {
      toast(context, l.t('nothing_changed'));
      Navigator.pop(context);
      return;
    }
    // Everything that differs from CreditNexa, so a line from a refused earlier save is not lost.
    final lines = changedLines(_rows, s.current(widget.item).boqLines, entered);
    setState(() => _saving = true);
    try {
      await s.add(item: widget.item, kind: 'boq', fields: {
        'city': _cityFixed ? '' : '$_city',
        'lines': lines,
      });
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

  Widget _woredaPicker(L l) {
    final geo = s.list.geo;
    if (geo == null || geo.woredas.isEmpty) {
      return Notice(text: l.t('no_catalog'), tone: Tone.warn, icon: Icons.price_change_outlined);
    }
    DropdownButtonFormField<int> pick(String label, int? value, List<Place> places, ValueChanged<int?> on) =>
        DropdownButtonFormField<int>(
          key: ValueKey('$label-${places.map((p) => p.id).join(',')}-$value'),
          initialValue: places.any((p) => p.id == value) ? value : null,
          isExpanded: true,
          decoration: InputDecoration(labelText: label),
          hint: Text(l.t('choose')),
          items: [for (final p in places) DropdownMenuItem(value: p.id, child: Text(p.name))],
          onChanged: on,
        );
    return Card(
      margin: const EdgeInsets.fromLTRB(16, 12, 16, 4),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 14, 16, 16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Row(children: [
            Container(
              width: 38,
              height: 38,
              decoration: BoxDecoration(color: brandGreenSoft, borderRadius: BorderRadius.circular(10)),
              child: const Icon(Icons.place_outlined, color: brandGreen, size: 22),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(l.t('woreda'), style: Theme.of(context).textTheme.titleMedium),
                Text(l.t('pick_woreda'), style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
              ]),
            ),
          ]),
          const SizedBox(height: 18),
          pick(l.t('region'), _region, geo.regions, (v) => setState(() {
                _region = v;
                _zone = null;
                _setCity(null);
              })),
          const SizedBox(height: 14),
          pick(l.t('zone'), _zone, geo.zonesOf(_region), (v) => setState(() {
                _zone = v;
                _setCity(null);
              })),
          const SizedBox(height: 14),
          pick(l.t('woreda'), _city, geo.woredasOf(_zone), (v) => setState(() => _setCity(v))),
        ]),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final entered = _entered;
    final total = boqTotal(_rows, entered);
    final q = _q.trim().toLowerCase();
    final shown = _rows.where((r) {
      if (q.isNotEmpty && !r.label.toLowerCase().contains(q)) return false;
      if (_enteredOnly && (parseQty(entered[r.key] ?? '') ?? 0) == 0) return false;
      return true;
    }).toList();
    final enteredCount = _rows.where((r) => (parseQty(entered[r.key] ?? '') ?? 0) > 0).length;
    final hubCity = s.current(widget.item).cityName;
    return Scaffold(
      appBar: AppBar(title: Text('${l.t('boq')} · ${widget.item.label}')),
      body: Column(children: [
        if (_cityFixed)
          ListTile(dense: true, leading: const Icon(Icons.place_outlined), title: Text('${l.t('woreda')}: $hubCity'))
        else
          _woredaPicker(l),
        if (_city != null && _rows.isEmpty)
          Notice(text: l.t('no_catalog'), tone: Tone.warn, icon: Icons.price_change_outlined),
        if (_rows.isNotEmpty) ...[
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
            child: TextField(
                decoration: InputDecoration(prefixIcon: const Icon(Icons.search), hintText: l.t('search_work')),
                onChanged: (v) => setState(() => _q = v)),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12),
            child: Row(children: [
              FilterChip(
                  label: Text(l.t('entered_only')),
                  selected: _enteredOnly,
                  onSelected: (v) => setState(() => _enteredOnly = v)),
              const Spacer(),
              Text(l.t('lines_entered', {'n': '$enteredCount', 'of': '${_rows.length}'}),
                  style: Theme.of(context).textTheme.bodySmall),
            ]),
          ),
          Expanded(
            child: ListView.separated(
              padding: const EdgeInsets.only(bottom: 12),
              itemCount: shown.length,
              separatorBuilder: (_, __) => const Divider(height: 1),
              itemBuilder: (context, i) => _line(l, shown[i], entered),
            ),
          ),
        ] else
          const Spacer(),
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
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                    Text(l.t('building_total'), style: Theme.of(context).textTheme.bodySmall),
                    Text('ETB ${money(total)}',
                        key: const Key('boq-total'),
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

  Widget _line(L l, BoqRow r, Map<String, String> entered) {
    final qty = parseQty(entered[r.key] ?? '');
    final line = (qty == null || qty.isNaN) ? null : qty * r.unitPrice;
    final unit = r.measure.isEmpty ? '' : ' / ${r.measure}';
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 8, 12, 8),
      child: Row(crossAxisAlignment: CrossAxisAlignment.center, children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(r.label),
            Text('${money(r.unitPrice)}$unit', style: Theme.of(context).textTheme.bodySmall),
            if (line != null && line > 0)
              Text('= ${money(line)}', style: TextStyle(color: brandGreen, fontWeight: FontWeight.w600)),
          ]),
        ),
        SizedBox(
          width: 110,
          child: TextField(
            key: Key('qty-${r.key}'),
            controller: _ctl(r.key),
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            textAlign: TextAlign.end,
            decoration: InputDecoration(
              isDense: true,
              hintText: '0',
              suffixText: r.measure.isEmpty ? null : r.measure,
              errorText: (qty?.isNaN ?? false) ? '!' : null,
            ),
            onChanged: (_) => setState(() {}),
          ),
        ),
      ]),
    );
  }
}
