// Local records: captures waiting on the phone, and the cached field visit list.
import 'dart:convert';

class Status {
  static const local = 'local'; // on the phone, not sent yet
  static const receiving = 'receiving'; // photo bytes being sent
  static const queued = 'queued'; // received by the front, waiting for CreditNexa
  static const imported = 'imported';
  static const review = 'review';
  static const refused = 'refused';

  static const finished = {imported, refused};
  static const pending = {local, receiving, queued};
}

class Capture {
  Capture({
    required this.clientUid,
    required this.loanId,
    required this.subjectKind,
    required this.subjectId,
    required this.kind,
    required this.fields,
    required this.capturedAt,
    this.label = '',
    this.photoPath = '',
    this.photoSize = 0,
    this.photoSha256 = '',
    this.serverId = '',
    this.received = 0,
    this.status = Status.local,
    this.detail = '',
    this.attempts = 0,
    DateTime? updatedAt,
    this.id,
  }) : updatedAt = updatedAt ?? DateTime.now();

  int? id;
  final String clientUid;
  final int loanId;
  final String subjectKind;
  final int subjectId;
  final String kind; // site / details / photo / note
  final Map<String, dynamic> fields;
  final DateTime capturedAt;
  final String label;
  String photoPath;
  final int photoSize;
  final String photoSha256;
  String serverId;
  int received;
  String status;
  String detail;
  int attempts;
  DateTime updatedAt;

  bool get isPhoto => kind == 'photo';
  bool get finished => Status.finished.contains(status);

  String get photoType => (fields['photo_type'] ?? '').toString();

  Map<String, dynamic> toRow() => {
        if (id != null) 'id': id,
        'client_uid': clientUid,
        'loan_id': loanId,
        'subject_kind': subjectKind,
        'subject_id': subjectId,
        'kind': kind,
        'fields': jsonEncode(fields),
        'captured_at': capturedAt.toUtc().toIso8601String(),
        'label': label,
        'photo_path': photoPath,
        'photo_size': photoSize,
        'photo_sha256': photoSha256,
        'server_id': serverId,
        'received': received,
        'status': status,
        'detail': detail,
        'attempts': attempts,
        'updated_at': updatedAt.toUtc().toIso8601String(),
      };

  static Capture fromRow(Map<String, Object?> r) => Capture(
        id: r['id'] as int?,
        clientUid: r['client_uid'] as String,
        loanId: r['loan_id'] as int,
        subjectKind: r['subject_kind'] as String,
        subjectId: r['subject_id'] as int,
        kind: r['kind'] as String,
        fields: Map<String, dynamic>.from(jsonDecode(r['fields'] as String) as Map),
        capturedAt: DateTime.parse(r['captured_at'] as String),
        label: (r['label'] ?? '') as String,
        photoPath: (r['photo_path'] ?? '') as String,
        photoSize: (r['photo_size'] ?? 0) as int,
        photoSha256: (r['photo_sha256'] ?? '') as String,
        serverId: (r['server_id'] ?? '') as String,
        received: (r['received'] ?? 0) as int,
        status: (r['status'] ?? Status.local) as String,
        detail: (r['detail'] ?? '') as String,
        attempts: (r['attempts'] ?? 0) as int,
        updatedAt: DateTime.parse(r['updated_at'] as String),
      );

  /// Body for POST captures/.
  Map<String, dynamic> requestBody() => {
        'client_uid': clientUid,
        'loan_id': loanId,
        'subject_kind': subjectKind,
        'subject_id': subjectId,
        'kind': kind,
        'captured_at': capturedAt.toUtc().toIso8601String(),
        'fields': fields,
        if (isPhoto)
          'photo': {'size': photoSize, 'sha256': photoSha256, 'name': 'IMG_$clientUid.jpg'},
      };
}

class FieldItem {
  FieldItem(this.loan, this.json);

  final Visit loan;
  final Map<String, dynamic> json;

  String get kind => json['kind'] as String;
  int get id => json['id'] as int;
  String get label => (json['label'] ?? '') as String;
  Map<String, dynamic>? get siteGps => json['site_gps'] == null ? null : Map<String, dynamic>.from(json['site_gps']);
  Map<String, dynamic> get values => Map<String, dynamic>.from(json['values'] ?? {});
  int get photos => (json['photos'] ?? 0) as int;
  int get minPhotos => (json['min_photos'] ?? 0) as int;
  List<String> get typesPresent => [for (final t in (json['photo_types_present'] as List? ?? [])) '$t'];
  List<String> get requiredTypes => [for (final t in (json['required_photo_types'] as List? ?? [])) '$t'];
}

class Visit {
  Visit(this.json);

  final Map<String, dynamic> json;

  int get loanId => json['loan_id'] as int;
  String get loanCode => (json['loan_code'] ?? '') as String;
  String get applicant => (json['applicant'] ?? '') as String;
  String get branch => (json['branch'] ?? '') as String;
  String get collateralType => (json['collateral_type'] ?? '') as String;
  List<FieldItem> get items => [for (final i in (json['items'] as List? ?? [])) FieldItem(this, Map<String, dynamic>.from(i))];
}

class WorkList {
  WorkList(this.json, this.fetchedAt);

  final Map<String, dynamic> json;
  final DateTime fetchedAt;

  List<Visit> get visits => [for (final v in (json['visits'] as List? ?? [])) Visit(Map<String, dynamic>.from(v))];

  Map<String, dynamic> form(String kind) => Map<String, dynamic>.from((json['forms'] ?? {})[kind] ?? {});

  double get weakGpsThreshold => double.tryParse('${json['gps_weak_threshold_m'] ?? ''}') ?? 100;

  static WorkList empty() => WorkList({'visits': [], 'forms': {}}, DateTime.fromMillisecondsSinceEpoch(0));
}
