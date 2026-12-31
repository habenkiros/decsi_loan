// Taking a photo for an item, safe against Android closing the app while the camera is open
// (common on phones with little memory): what the photo is for is written down first, and the
// photo is picked up again the next time the app starts.
import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import 'device.dart';
import 'models.dart';
import 'session.dart';

const _pendingKey = 'pending_photo';

/// Opens the camera and saves the capture. False when the officer cancelled.
Future<bool> capturePhoto(Session session, FieldItem item, Map<String, dynamic> fields) async {
  final prefs = await SharedPreferences.getInstance();
  await prefs.setString(_pendingKey, jsonEncode({'kind': item.kind, 'id': item.id, 'fields': fields}));
  try {
    final shot = await pickPhoto();
    if (shot == null) return false;
    final photo = await keepPhoto(shot);
    await session.add(item: item, kind: 'photo', fields: fields, photoPath: photo.path,
        photoSize: photo.size, photoSha256: photo.sha256);
    return true;
  } finally {
    await prefs.remove(_pendingKey);
  }
}

/// After a restart: saves the photo the camera took before Android closed the app. True if one was saved.
Future<bool> recoverLostPhoto(Session session) async {
  final prefs = await SharedPreferences.getInstance();
  final raw = prefs.getString(_pendingKey);
  final shot = await lostPhoto();
  await prefs.remove(_pendingKey);
  if (raw == null || shot == null) return false;
  final what = Map<String, dynamic>.from(jsonDecode(raw) as Map);
  final item = session.find('${what['kind']}', what['id'] as int);
  if (item == null) return false;
  final photo = await keepPhoto(shot);
  await session.add(item: item, kind: 'photo', fields: Map<String, dynamic>.from(what['fields'] as Map),
      photoPath: photo.path, photoSize: photo.size, photoSha256: photo.sha256);
  return true;
}
