// Detail forms come from the Hub (worklist forms.<kind>.fields), not from code.

class Choice {
  Choice(this.value, this.label);

  final String value;
  final String label;
}

class FormFieldSpec {
  FormFieldSpec(this.name, this.label, this.type, this.choices, this.maxLength);

  final String name;
  final String label;
  final String type; // text / longtext / integer / decimal / choice
  final List<Choice> choices;
  final int? maxLength;
}

List<FormFieldSpec> specsFrom(Map<String, dynamic> form) => [
      for (final f in (form['fields'] as List? ?? []))
        FormFieldSpec(
          '${f['name']}',
          '${f['label'] ?? f['name']}',
          '${f['type'] ?? 'text'}',
          [for (final c in (f['choices'] as List? ?? [])) Choice('${c['value']}', '${c['label']}')],
          f['max_length'] is int ? f['max_length'] as int : null,
        ),
    ];

/// Messages for values the Hub would refuse.
List<String> validate(List<FormFieldSpec> specs, Map<String, String> entered) {
  final out = <String>[];
  for (final f in specs) {
    final v = (entered[f.name] ?? '').trim();
    if (v.isEmpty) continue;
    if (f.type == 'integer' && int.tryParse(v) == null) out.add('${f.label}: whole number');
    if (f.type == 'decimal' && double.tryParse(v.replaceAll(',', '.')) == null) out.add('${f.label}: number');
    if (f.type == 'choice' && !f.choices.any((c) => c.value == v)) out.add('${f.label}: choose from the list');
    if (f.maxLength != null && v.length > f.maxLength!) out.add('${f.label}: at most ${f.maxLength} characters');
  }
  return out;
}

/// Only what the officer filled in or changed compared with CreditNexa is sent.
Map<String, dynamic> changedValues(List<FormFieldSpec> specs, Map<String, dynamic> hub, Map<String, String> entered) {
  final out = <String, dynamic>{};
  for (final f in specs) {
    final v = (entered[f.name] ?? '').trim();
    if (v.isEmpty) continue;
    final current = hub[f.name] == null ? '' : '${hub[f.name]}'.trim();
    if (_same(f, current, v)) continue;
    out[f.name] = switch (f.type) {
      'integer' => int.parse(v),
      'decimal' => v.replaceAll(',', '.'),
      _ => v,
    };
  }
  return out;
}

bool _same(FormFieldSpec f, String a, String b) {
  if (f.type == 'integer' || f.type == 'decimal') {
    final x = double.tryParse(a.replaceAll(',', '.'));
    final y = double.tryParse(b.replaceAll(',', '.'));
    return x != null && x == y;
  }
  return a.toLowerCase() == b.toLowerCase();
}
