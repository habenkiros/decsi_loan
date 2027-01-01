// Value on site: land (size × price per m², with CreditNexa's suggested price) and a vehicle's or
// machine's estimate, plus how far the loan is covered. Buildings get their value from the BOQ.
import 'boq.dart';
import 'models.dart';

/// Price CreditNexa suggests from past accepted valuations at the branch.
class Suggested {
  Suggested(Map<String, dynamic> j)
      : value = double.tryParse('${j['value'] ?? ''}'),
        confidence = '${j['confidence'] ?? 'none'}',
        count = (j['count'] ?? 0) as int;

  final double? value;
  final String confidence; // good / low / none
  final int count;
}

extension ValueOfItem on FieldItem {
  Map<String, dynamic> get _value => Map<String, dynamic>.from(json['value'] ?? {});

  /// What CreditNexa has, as the fields a value capture sends.
  Map<String, String> get valueFields => kind == 'land'
      ? {'land_size_sqm': '${_value['size_sqm'] ?? ''}', 'unit_price_per_sqm': '${_value['price_per_sqm'] ?? ''}'}
      : {'estimated_value': '${_value['estimated'] ?? ''}'};

  Suggested get suggested => Suggested(Map<String, dynamic>.from(_value['suggested'] ?? {}));
  int get tolerancePct => (_value['tolerance_pct'] ?? 15) as int;
}

/// A number of 0 or more; null when empty; NaN when not a number.
double? parseAmount(String s) => parseQty(s);

/// The item's value from the fields (land: size × price). Null when not complete.
double? valueOf(String kind, Map<String, String> f) {
  if (kind == 'land') {
    final size = parseAmount(f['land_size_sqm'] ?? ''), price = parseAmount(f['unit_price_per_sqm'] ?? '');
    if (size == null || price == null || size.isNaN || price.isNaN) return null;
    return size * price;
  }
  final v = parseAmount(f['estimated_value'] ?? '');
  return (v == null || v.isNaN || v == 0) ? null : v;
}

/// The Hub's rule: a land price further from the suggestion than policy allows needs a reason.
bool needsReason(double? suggested, double? price, int tolerancePct) {
  if (suggested == null || suggested <= 0 || price == null || price.isNaN) return false;
  return (price - suggested).abs() * 100 / suggested > tolerancePct;
}

bool _counts(Capture c, DateTime fetchedAt) =>
    c.status != Status.refused && (!c.finished || c.updatedAt.isAfter(fetchedAt));

/// CreditNexa's value fields with this phone's later value captures laid over them.
Map<String, String> latestValue(FieldItem item, List<Capture> captures, DateTime fetchedAt) {
  final out = item.valueFields;
  final mine = captures
      .where((c) => c.subjectKind == item.kind && c.subjectId == item.id && c.kind == 'value')
      .where((c) => _counts(c, fetchedAt))
      .toList()
    ..sort((a, b) => a.capturedAt.compareTo(b.capturedAt));
  for (final c in mine) {
    for (final k in out.keys.toList()) {
      final v = '${c.fields[k] ?? ''}';
      if (v.isNotEmpty) out[k] = v;
    }
  }
  return out;
}

/// Value fields to send: those that differ from CreditNexa (a number the same as CreditNexa's is left out).
Map<String, String> changedValues(Map<String, String> hub, Map<String, String> entered) {
  final out = <String, String>{};
  for (final e in entered.entries) {
    final now = e.value.trim().replaceAll(',', '');
    if (now.isEmpty) continue;
    if ((hub[e.key] ?? '').isNotEmpty && sameQty(now, hub[e.key]!)) continue;
    out[e.key] = now;
  }
  return out;
}

class Coverage {
  Coverage({required this.amount, required this.total, required this.minPct, required this.onPhone});

  final double amount;
  final double total;
  final double minPct;
  final bool onPhone; // includes values not yet in CreditNexa

  double? get pct => amount > 0 ? total * 100 / amount : null;
  bool get enough => pct != null && pct! + 0.05 >= minPct;
}

/// Coverage as CreditNexa counts it, with land and movable values entered on this phone laid over.
Coverage? coverageOf(Visit visit, List<Capture> captures, DateTime fetchedAt) {
  final raw = visit.json['coverage'];
  if (raw == null) return null;
  final c = Map<String, dynamic>.from(raw);
  double? part(String k) => c[k] == null ? null : (double.tryParse('${c[k]}') ?? 0);
  var onPhone = false;
  double? recount(String kind, double? hubPart) {
    if (hubPart == null) return null; // this loan does not count that kind
    var sum = 0.0;
    for (final item in visit.items.where((i) => i.kind == kind)) {
      final mine = latestValue(item, captures, fetchedAt);
      final hub = item.valueFields;
      if (mine.entries.any((e) => !sameQty(e.value, hub[e.key] ?? ''))) onPhone = true;
      sum += valueOf(kind, mine) ?? 0;
    }
    return onPhone ? sum : hubPart;
  }

  final land = recount('land', part('land'));
  final other = recount('other', part('other'));
  final total = onPhone
      ? [part('buildings'), land, other, part('livestock')].whereType<double>().fold(0.0, (a, b) => a + b)
      : (double.tryParse('${c['total'] ?? ''}') ?? 0);
  return Coverage(
    amount: double.tryParse('${c['amount'] ?? ''}') ?? 0,
    total: total,
    minPct: double.tryParse('${c['min_pct'] ?? ''}') ?? 100,
    onPhone: onPhone,
  );
}
