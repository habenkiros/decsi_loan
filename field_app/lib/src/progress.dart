// The checklist per collateral item: what CreditNexa already has plus what is on the phone.
// This is what fixes "GPS ✗, photos 0/5" after the work was done offline.
import 'models.dart';

class Check {
  Check(this.key, this.ok, this.detail);

  final String key; // site_gps / photos / photo_types / details / boq / value
  final bool ok;
  final String detail;
}

class Progress {
  Progress(this.checks, this.waitingOnPhone, this.refused, this.inReview);

  final List<Check> checks;
  final int waitingOnPhone; // captures not yet in CreditNexa
  final int refused;
  final int inReview;

  bool get done => checks.every((c) => c.ok);
  int get okCount => checks.where((c) => c.ok).length;
}

/// A capture counts toward the checklist while it is on its way, or once imported
/// after the visit list was last downloaded (before that, the list itself counts it).
bool counts(Capture c, DateTime listFetchedAt) {
  if (c.status == Status.refused) return false;
  if (Status.pending.contains(c.status) || c.status == Status.review) return true;
  return c.updatedAt.isAfter(listFetchedAt);
}

Progress progressFor(FieldItem item, List<Capture> captures, DateTime listFetchedAt) {
  final mine = captures.where((c) => c.subjectKind == item.kind && c.subjectId == item.id).toList();
  final counted = mine.where((c) => counts(c, listFetchedAt)).toList();

  final siteOnPhone = counted.any((c) => c.kind == 'site');
  final siteOk = item.siteGps != null || siteOnPhone;

  final photosOnPhone = counted.where((c) => c.isPhoto).toList();
  final photoTotal = item.photos + photosOnPhone.length;
  final checks = <Check>[
    Check('site_gps', siteOk, siteOk ? (item.siteGps != null ? 'in CreditNexa' : 'on phone') : ''),
    Check('photos', photoTotal >= item.minPhotos, '$photoTotal / ${item.minPhotos}'),
  ];
  if (item.requiredTypes.isNotEmpty) {
    final have = {...item.typesPresent, for (final c in photosOnPhone) c.photoType};
    final missing = item.requiredTypes.where((t) => !have.contains(t)).toList();
    checks.add(Check('photo_types', missing.isEmpty, missing.join(',')));
  }
  final detailsSent =
      item.values.values.any((v) => v != null && '$v'.isNotEmpty) || counted.any((c) => c.kind == 'details');
  checks.add(Check('details', detailsSent, ''));
  if (item.kind == 'building') {
    final lines = Map<String, dynamic>.from((item.json['boq'] ?? {})['lines'] ?? {});
    final boqOk = lines.isNotEmpty || counted.any((c) => c.kind == 'boq');
    checks.add(Check('boq', boqOk, ''));
  }
  // Only when CreditNexa sends values (an older server has no value step).
  if ((item.kind == 'land' || item.kind == 'other') && item.json['value'] != null) {
    final v = Map<String, dynamic>.from(item.json['value'] ?? {});
    final hubOk = item.kind == 'land'
        ? '${v['price_per_sqm'] ?? ''}'.isNotEmpty && '${v['size_sqm'] ?? ''}'.isNotEmpty
        : '${v['estimated'] ?? ''}'.isNotEmpty;
    checks.add(Check('value', hubOk || counted.any((c) => c.kind == 'value'), ''));
  }

  return Progress(
    checks,
    mine.where((c) => Status.pending.contains(c.status)).length,
    mine.where((c) => c.status == Status.refused).length,
    mine.where((c) => c.status == Status.review).length,
  );
}

/// Photo types still needed for vehicles/machinery (empty when none are required).
List<String> missingPhotoTypes(FieldItem item, List<Capture> captures, DateTime listFetchedAt) {
  final p = progressFor(item, captures, listFetchedAt);
  final c = p.checks.where((c) => c.key == 'photo_types');
  if (c.isEmpty || c.first.ok) return [];
  return c.first.detail.split(',');
}
