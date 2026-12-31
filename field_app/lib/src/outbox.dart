// Sends captures to CreditNexa in the order they were taken, and follows their state.
//
//  local ──POST captures/──▶ queued (or receiving for photos)
//  receiving ──PUT pieces from `received`──▶ queued
//  queued / review ──GET states──▶ imported | review | refused
//
// Repeats are safe: the server knows each capture by its client_uid, and photos
// resume from the byte offset the server reports.
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'api.dart';
import 'models.dart';
import 'store.dart';

const pieceSize = 512 * 1024;

typedef PhotoReader = Future<Uint8List> Function(String path, int offset, int length);

Future<Uint8List> readFilePiece(String path, int offset, int length) async {
  final f = await File(path).open();
  try {
    await f.setPosition(offset);
    return await f.read(length);
  } finally {
    await f.close();
  }
}

class SyncResult {
  int sent = 0;
  int updated = 0;
  bool offline = false;
  bool keyRejected = false;
  String? error;

  @override
  String toString() => 'sent=$sent updated=$updated offline=$offline keyRejected=$keyRejected error=$error';
}

class Outbox {
  Outbox(this.store, this.api, {this.readPiece = readFilePiece});

  final Store store;
  final FieldApi api;
  final PhotoReader readPiece;
  bool _running = false;

  /// One pass: send what is waiting, then ask for news on what was sent.
  Future<SyncResult> run() async {
    final result = SyncResult();
    if (_running) return result;
    _running = true;
    try {
      for (final c in await store.outboxOrder()) {
        if (c.status == Status.local || c.status == Status.receiving) {
          try {
            await _send(c);
            result.sent++;
          } on ApiException catch (e) {
            if (_stop(e, result)) return result;
            c.attempts++;
            c.detail = e.message;
            if (!e.transient) {
              // The front refused it outright (bad data, item no longer on the list).
              c.status = Status.refused;
              await deletePhoto(c);
            }
            await store.update(c);
          }
        }
      }
      await _refresh(result);
    } finally {
      _running = false;
    }
    return result;
  }

  bool _stop(ApiException e, SyncResult r) {
    if (e.offline) {
      r.offline = true;
      return true;
    }
    if (e.keyRejected) {
      r.keyRejected = true;
      r.error = e.message;
      return true;
    }
    if (e.status == 429 || e.status >= 500) {
      r.error = e.message;
      return true;
    }
    return false;
  }

  Future<void> _apply(Capture c, CaptureState s) async {
    c.serverId = s.id;
    c.status = s.status;
    c.detail = s.detail;
    c.received = s.received;
    if (c.status == Status.imported || (c.status == Status.refused && c.isPhoto)) {
      await deletePhoto(c); // CreditNexa has it (or will never take it)
    }
    await store.update(c);
  }

  Future<void> _send(Capture c) async {
    if (c.serverId.isEmpty || c.status == Status.local) {
      await _apply(c, await api.createCapture(c.requestBody()));
    }
    while (c.isPhoto && c.status == Status.receiving) {
      if (c.photoPath.isEmpty) {
        c.status = Status.refused;
        c.detail = 'The photo file is missing on this phone.';
        await store.update(c);
        return;
      }
      final length = min(pieceSize, c.photoSize - c.received);
      final bytes = await readPiece(c.photoPath, c.received, length);
      try {
        await _apply(c, await api.uploadPiece(c.serverId, c.received, bytes));
      } on ApiException catch (e) {
        final state = e.body['capture'];
        if ((e.status == 409 || e.status == 422) && state is Map) {
          // Wrong offset (resume where the server is) or damaged (start again).
          await _apply(c, CaptureState(Map<String, dynamic>.from(state)));
          if (e.status == 422 && ++c.attempts > 3) {
            c.status = Status.refused;
            c.detail = e.message;
            await store.update(c);
            return;
          }
          continue;
        }
        rethrow;
      }
    }
  }

  Future<void> _refresh(SyncResult result) async {
    final waiting = [
      for (final c in await store.captures())
        if (c.serverId.isNotEmpty && (c.status == Status.queued || c.status == Status.review)) c
    ];
    for (var i = 0; i < waiting.length; i += 100) {
      final batch = waiting.sublist(i, min(i + 100, waiting.length));
      List<CaptureState> states;
      try {
        states = await api.states([for (final c in batch) c.serverId]);
      } on ApiException catch (e) {
        _stop(e, result);
        return;
      }
      final byId = {for (final s in states) s.id: s};
      for (final c in batch) {
        final s = byId[c.serverId];
        if (s != null && (s.status != c.status || s.detail != c.detail)) {
          await _apply(c, s);
          result.updated++;
        }
      }
    }
  }
}
