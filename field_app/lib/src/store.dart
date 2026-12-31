// Where captures and the visit list live on the phone. SqliteStore in the app, MemoryStore in tests.
import 'dart:convert';
import 'dart:io';

import 'package:path/path.dart' as p;
import 'package:sqflite/sqflite.dart';

import 'models.dart';

abstract class Store {
  Future<List<Capture>> captures({int? loanId, String? subjectKind, int? subjectId});
  Future<Capture> insert(Capture c);
  Future<void> update(Capture c);
  Future<void> delete(Capture c);
  Future<WorkList> workList();
  Future<void> saveWorkList(WorkList w);
  Future<void> wipe();

  /// Unsent captures first, oldest first: the order the outbox sends them.
  Future<List<Capture>> outboxOrder() async {
    final all = await captures();
    all.sort((a, b) => a.capturedAt.compareTo(b.capturedAt));
    return all;
  }
}

Future<void> deletePhoto(Capture c) async {
  if (c.photoPath.isEmpty) return;
  try {
    await File(c.photoPath).delete();
  } catch (_) {}
  c.photoPath = '';
}

class MemoryStore extends Store {
  final List<Capture> _rows = [];
  WorkList _work = WorkList.empty();
  int _next = 1;

  @override
  Future<List<Capture>> captures({int? loanId, String? subjectKind, int? subjectId}) async => _rows
      .where((c) =>
          (loanId == null || c.loanId == loanId) &&
          (subjectKind == null || c.subjectKind == subjectKind) &&
          (subjectId == null || c.subjectId == subjectId))
      .toList();

  @override
  Future<Capture> insert(Capture c) async {
    c.id = _next++;
    _rows.add(c);
    return c;
  }

  @override
  Future<void> update(Capture c) async {
    c.updatedAt = DateTime.now();
  }

  @override
  Future<void> delete(Capture c) async => _rows.removeWhere((r) => r.id == c.id);

  @override
  Future<WorkList> workList() async => _work;

  @override
  Future<void> saveWorkList(WorkList w) async => _work = w;

  @override
  Future<void> wipe() async {
    _rows.clear();
    _work = WorkList.empty();
  }
}

class SqliteStore extends Store {
  SqliteStore._(this._db);

  final Database _db;

  static Future<SqliteStore> open() async {
    final dir = await getDatabasesPath();
    final db = await openDatabase(p.join(dir, 'creditnexa_field.db'), version: 1, onCreate: (db, v) async {
      await db.execute('''CREATE TABLE captures(
        id INTEGER PRIMARY KEY AUTOINCREMENT, client_uid TEXT UNIQUE, loan_id INTEGER, subject_kind TEXT,
        subject_id INTEGER, kind TEXT, fields TEXT, captured_at TEXT, label TEXT, photo_path TEXT,
        photo_size INTEGER, photo_sha256 TEXT, server_id TEXT, received INTEGER, status TEXT, detail TEXT,
        attempts INTEGER, updated_at TEXT)''');
      await db.execute('CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)');
    });
    return SqliteStore._(db);
  }

  @override
  Future<List<Capture>> captures({int? loanId, String? subjectKind, int? subjectId}) async {
    final where = <String>[];
    final args = <Object>[];
    if (loanId != null) {
      where.add('loan_id = ?');
      args.add(loanId);
    }
    if (subjectKind != null) {
      where.add('subject_kind = ?');
      args.add(subjectKind);
    }
    if (subjectId != null) {
      where.add('subject_id = ?');
      args.add(subjectId);
    }
    final rows = await _db.query('captures',
        where: where.isEmpty ? null : where.join(' AND '), whereArgs: args, orderBy: 'captured_at');
    return rows.map(Capture.fromRow).toList();
  }

  @override
  Future<Capture> insert(Capture c) async {
    c.id = await _db.insert('captures', c.toRow());
    return c;
  }

  @override
  Future<void> update(Capture c) async {
    c.updatedAt = DateTime.now();
    await _db.update('captures', c.toRow(), where: 'id = ?', whereArgs: [c.id]);
  }

  @override
  Future<void> delete(Capture c) async {
    await deletePhoto(c);
    await _db.delete('captures', where: 'id = ?', whereArgs: [c.id]);
  }

  @override
  Future<WorkList> workList() async {
    final rows = await _db.query('kv', where: 'k = ?', whereArgs: ['worklist']);
    if (rows.isEmpty) return WorkList.empty();
    final data = jsonDecode(rows.first['v'] as String) as Map<String, dynamic>;
    return WorkList(Map<String, dynamic>.from(data['json'] as Map), DateTime.parse(data['at'] as String));
  }

  @override
  Future<void> saveWorkList(WorkList w) async {
    await _db.insert('kv', {'k': 'worklist', 'v': jsonEncode({'json': w.json, 'at': w.fetchedAt.toIso8601String()})},
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  @override
  Future<void> wipe() async {
    for (final c in await captures()) {
      await deletePhoto(c);
    }
    await _db.delete('captures');
    await _db.delete('kv');
  }
}
