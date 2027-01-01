// Bill of quantities for a building: CreditNexa's priced catalog for the building's woreda,
// the quantities CreditNexa has, and what the officer entered on the phone.
// The phone only enters quantities; unit prices always come from CreditNexa.
import 'models.dart';

class BoqRow {
  BoqRow(Map<String, dynamic> j)
      : key = '${j['key']}',
        label = '${j['label'] ?? j['key']}',
        unitPrice = double.tryParse('${j['unit_price'] ?? ''}') ?? 0,
        measure = '${j['unit_measure'] ?? ''}';

  final String key; // sub_work:5 / sub_sub_work:12
  final String label;
  final double unitPrice;
  final String measure;
}

class Place {
  Place(this.id, this.name, this.parent);

  final int id;
  final String name;
  final int? parent;
}

/// Region → zone → woreda, only the woredas that have prices.
class Geo {
  Geo(Map<String, dynamic> j)
      : regions = [for (final r in (j['regions'] as List? ?? [])) Place(r['id'] as int, '${r['name']}', null)],
        zones = [for (final z in (j['zones'] as List? ?? [])) Place(z['id'] as int, '${z['name']}', z['region_id'] as int?)],
        woredas = [for (final c in (j['cities'] as List? ?? [])) Place(c['id'] as int, '${c['name']}', c['zone_id'] as int?)];

  final List<Place> regions;
  final List<Place> zones;
  final List<Place> woredas;

  List<Place> zonesOf(int? region) => zones.where((z) => z.parent == region).toList();
  List<Place> woredasOf(int? zone) => woredas.where((c) => c.parent == zone).toList();
  String name(int id) => woredas.where((c) => c.id == id).map((c) => c.name).firstOrNull ?? '';
}

extension BoqOfList on WorkList {
  List<BoqRow> catalog(int? cityId) =>
      cityId == null ? [] : [for (final r in ((json['boq_catalog'] ?? {})['$cityId'] as List? ?? [])) BoqRow(Map<String, dynamic>.from(r))];

  Geo? get geo => json['boq_geo'] == null ? null : Geo(Map<String, dynamic>.from(json['boq_geo']));
}

extension BoqOfItem on FieldItem {
  Map<String, dynamic> get _boq => Map<String, dynamic>.from(json['boq'] ?? {});
  int? get cityId => _boq['city_id'] as int?;
  String get cityName => '${_boq['city_name'] ?? ''}';

  /// key → quantity as CreditNexa has it.
  Map<String, String> get boqLines => {for (final e in Map<String, dynamic>.from(_boq['lines'] ?? {}).entries) e.key: '${e.value}'};
}

double? parseQty(String s) {
  final t = s.trim().replaceAll(',', '');
  if (t.isEmpty) return null;
  final v = double.tryParse(t);
  return (v == null || v < 0 || v.isNaN || v.isInfinite) ? double.nan : v;
}

bool sameQty(String a, String b) {
  final x = parseQty(a) ?? 0, y = parseQty(b) ?? 0;
  return (x - y).abs() < 0.00005;
}

/// Sum of quantity × unit price over the lines with a quantity.
double boqTotal(List<BoqRow> rows, Map<String, String> qty) {
  var total = 0.0;
  for (final r in rows) {
    final q = parseQty(qty[r.key] ?? '');
    if (q != null && !q.isNaN) total += q * r.unitPrice;
  }
  return total;
}

/// Lines to send: each catalog line whose quantity differs from CreditNexa's ("0" removes a line).
Map<String, String> changedLines(List<BoqRow> rows, Map<String, String> hub, Map<String, String> entered) {
  final out = <String, String>{};
  for (final r in rows) {
    final now = (entered[r.key] ?? '').trim().replaceAll(',', '');
    final before = hub[r.key] ?? '';
    if (now.isEmpty && before.isEmpty) continue;
    if (sameQty(now, before)) continue;
    out[r.key] = now.isEmpty ? '0' : now;
  }
  return out;
}

/// 1234567.5 → "1,234,567.50"
String money(double v) {
  final fixed = v.toStringAsFixed(2);
  final parts = fixed.split('.');
  final neg = parts[0].startsWith('-');
  final digits = neg ? parts[0].substring(1) : parts[0];
  final b = StringBuffer();
  for (var i = 0; i < digits.length; i++) {
    if (i > 0 && (digits.length - i) % 3 == 0) b.write(',');
    b.write(digits[i]);
  }
  return '${neg ? '-' : ''}$b.${parts[1]}';
}
