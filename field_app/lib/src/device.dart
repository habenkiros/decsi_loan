// Phone hardware: GPS and camera.
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_image_compress/flutter_image_compress.dart';
import 'package:geolocator/geolocator.dart';
import 'package:image_picker/image_picker.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import 'package:uuid/uuid.dart';

const maxPhotoBytes = 2 * 1024 * 1024;

/// null when location is usable, else 'gps_off' or 'gps_denied' (string keys in l10n).
Future<String?> locationProblem() async {
  if (!await Geolocator.isLocationServiceEnabled()) return 'gps_off';
  var perm = await Geolocator.checkPermission();
  if (perm == LocationPermission.denied) perm = await Geolocator.requestPermission();
  if (perm == LocationPermission.denied || perm == LocationPermission.deniedForever) return 'gps_denied';
  return null;
}

Stream<Position> positions() => Geolocator.getPositionStream(
      locationSettings: const LocationSettings(accuracy: LocationAccuracy.best, distanceFilter: 0),
    );

Future<Position?> quickPosition() async {
  try {
    return await Geolocator.getCurrentPosition(
        locationSettings: const LocationSettings(accuracy: LocationAccuracy.best, timeLimit: Duration(seconds: 20)));
  } catch (_) {
    return Geolocator.getLastKnownPosition();
  }
}

class TakenPhoto {
  TakenPhoto(this.path, this.size, this.sha256);

  final String path;
  final int size;
  final String sha256;
}

/// Opens the camera. The camera app resizes the photo (keeping its date and GPS), so a 50 MP
/// picture never has to fit in this app's memory.
Future<XFile?> pickPhoto() => ImagePicker().pickImage(
    source: ImageSource.camera, requestFullMetadata: true, maxWidth: 2400, maxHeight: 2400, imageQuality: 85);

/// A photo the camera took while Android closed this app to free memory (null if none).
Future<XFile?> lostPhoto() async {
  final r = await ImagePicker().retrieveLostData();
  if (r.isEmpty) return null;
  return r.file ?? ((r.files ?? []).isEmpty ? null : r.files!.first);
}

/// Moves the photo into the app's folder, reduced to at most 2 MB if needed.
Future<TakenPhoto> keepPhoto(XFile shot) async {
  final dir = Directory(p.join((await getApplicationDocumentsDirectory()).path, 'photos'));
  await dir.create(recursive: true);
  final out = p.join(dir.path, '${const Uuid().v4()}.jpg');
  Uint8List bytes = await shot.readAsBytes();
  var quality = 75;
  var minSide = 2000;
  while (bytes.length > maxPhotoBytes && quality >= 40) {
    final smaller = await FlutterImageCompress.compressWithFile(shot.path,
        quality: quality, minWidth: minSide, minHeight: minSide, keepExif: true);
    if (smaller == null) break;
    bytes = smaller;
    quality -= 10;
    minSide = (minSide * 0.85).round();
  }
  await File(out).writeAsBytes(bytes, flush: true);
  try {
    await File(shot.path).delete();
  } catch (_) {}
  return TakenPhoto(out, bytes.length, sha256.convert(bytes).toString());
}
