import 'package:flutter/material.dart';

import '../forms.dart';
import '../l10n.dart';
import '../models.dart';
import '../session.dart';
import 'common.dart';

/// A form built from the field list CreditNexa sends, so it follows the Hub's own fields.
class DetailsScreen extends StatefulWidget {
  const DetailsScreen(this.session, this.item, {super.key});

  final Session session;
  final FieldItem item;

  @override
  State<DetailsScreen> createState() => _DetailsScreenState();
}

class _DetailsScreenState extends State<DetailsScreen> {
  late final List<FormFieldSpec> _fields;
  final Map<String, TextEditingController> _text = {};
  final Map<String, String?> _choice = {};
  late final Map<String, dynamic> _shown; // what the form opened with
  bool _saving = false;
  bool _phoneValues = false; // the form shows values saved on the phone, not yet in CreditNexa's list

  @override
  void initState() {
    super.initState();
    _fields = specsFrom(widget.session.list.form(widget.item.kind));
    final hub = widget.session.current(widget.item).values;
    final values = widget.session.latestValues(widget.item);
    _shown = values;
    _phoneValues = _fields.any((f) => '${values[f.name] ?? ''}' != '${hub[f.name] ?? ''}');
    for (final f in _fields) {
      final v = values[f.name];
      if (f.type == 'choice') {
        _choice[f.name] = (v == null || '$v'.isEmpty) ? null : '$v';
      } else {
        _text[f.name] = TextEditingController(text: v == null ? '' : '$v');
      }
    }
  }

  Future<void> _save() async {
    if (_saving) return;
    final l = L.of(context);
    final entered = {
      for (final f in _fields) f.name: f.type == 'choice' ? (_choice[f.name] ?? '') : _text[f.name]!.text,
    };
    final problems = validate(_fields, entered);
    if (problems.isNotEmpty) {
      toast(context, problems.join('\n'));
      return;
    }
    if (changedValues(_fields, _shown, entered).isEmpty) {
      toast(context, l.t('nothing_changed'));
      Navigator.pop(context);
      return;
    }
    // Send everything that differs from CreditNexa, so a value from a refused earlier save is not lost.
    final changed = changedValues(_fields, widget.session.current(widget.item).values, entered);
    setState(() => _saving = true);
    try {
      await widget.session.add(item: widget.item, kind: 'details', fields: changed);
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

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    return Scaffold(
      appBar: AppBar(title: Text('${l.t('details')} · ${widget.item.label}')),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        if (_phoneValues)
          Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: Text(l.t('last_saved'), style: Theme.of(context).textTheme.bodySmall)),
        for (final f in _fields)
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: f.type == 'choice'
                ? DropdownButtonFormField<String>(
                    initialValue: f.choices.any((c) => c.value == _choice[f.name]) ? _choice[f.name] : null,
                    isExpanded: true,
                    decoration: InputDecoration(labelText: f.label),
                    hint: Text(l.t('choose')),
                    items: [for (final c in f.choices) DropdownMenuItem(value: c.value, child: Text(c.label))],
                    onChanged: (v) => setState(() => _choice[f.name] = v),
                  )
                : TextField(
                    controller: _text[f.name],
                    maxLength: f.maxLength,
                    maxLines: f.type == 'longtext' ? 4 : 1,
                    keyboardType: f.type == 'integer'
                        ? TextInputType.number
                        : f.type == 'decimal'
                            ? const TextInputType.numberWithOptions(decimal: true)
                            : TextInputType.text,
                    decoration: InputDecoration(labelText: f.label, counterText: ''),
                  ),
          ),
        FilledButton(
            onPressed: _saving ? null : _save,
            style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(52)),
            child: _saving
                ? const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2))
                : Text(l.t('save'))),
      ]),
    );
  }
}
