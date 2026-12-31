// Client for the CreditNexa Field API v1 (see fieldapi/api.py in the Hub).
import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

class ApiException implements Exception {
  ApiException(this.status, this.message, [this.body = const {}]);

  /// HTTP status; 0 when the server could not be reached.
  final int status;
  final String message;
  final Map<String, dynamic> body;

  bool get offline => status == 0;
  bool get keyRejected => status == 401;
  bool get transient => status == 0 || status == 429 || status >= 500;

  @override
  String toString() => 'ApiException($status, $message)';
}

/// What the QR code on "My field phones" holds.
class Pairing {
  Pairing(this.baseUrl, this.key);

  final String baseUrl; // ends with /field/api/v1/
  final String key; // <device id>.<secret>

  /// Reads any of: the setup link in the QR code (https://host/field/api/v1/setup/#k=KEY),
  /// the setup page's Connect link (creditnexa-field://pair?u=URL&k=KEY), or the older JSON code.
  static Pairing? parse(String raw) {
    final text = raw.trim();
    try {
      final data = jsonDecode(text);
      if (data is Map && data['app'] == 'creditnexa-field' && data['url'] is String && data['key'] is String) {
        return _checked(normaliseUrl(data['url'] as String), data['key'] as String);
      }
    } catch (_) {}
    final uri = Uri.tryParse(text);
    if (uri == null) return null;
    if (uri.scheme == 'creditnexa-field' && uri.host == 'pair') {
      final u = uri.queryParameters['u'] ?? '';
      final k = uri.queryParameters['k'] ?? '';
      if (u.isEmpty) return null;
      return _checked(normaliseUrl(u), k);
    }
    if ((uri.scheme == 'https' || uri.scheme == 'http') && uri.path.contains('/field/api/v1/setup')) {
      final k = Uri.splitQueryString(uri.fragment)['k'] ?? '';
      final base = uri.replace(path: uri.path.substring(0, uri.path.indexOf('/field/api/v1/')), fragment: '', query: '');
      return _checked(normaliseUrl(base.toString().replaceAll(RegExp(r'[?#]+$'), '')), k);
    }
    return null;
  }

  static Pairing? _checked(String url, String key) {
    final k = key.trim();
    return RegExp(r'^[0-9a-fA-F-]{36}\.[A-Za-z0-9_\-]{16,}$').hasMatch(k) ? Pairing(url, k) : null;
  }

  static String normaliseUrl(String url) {
    var u = url.trim();
    if (!u.startsWith('http://') && !u.startsWith('https://')) u = 'https://$u';
    if (!u.contains('/field/api/v1')) u = '${u.replaceAll(RegExp(r'/+$'), '')}/field/api/v1/';
    if (!u.endsWith('/')) u = '$u/';
    return u;
  }
}

class CaptureState {
  CaptureState(this.json);

  final Map<String, dynamic> json;

  String get id => json['id'] as String;
  String get clientUid => (json['client_uid'] ?? '') as String;
  String get status => (json['status'] ?? '') as String;
  String get detail => (json['detail'] ?? '') as String;
  int get received => (json['received'] ?? 0) as int;
}

class FieldApi {
  FieldApi(this.baseUrl, this.key, {http.Client? client, this.timeout = const Duration(seconds: 30)})
      : _http = client ?? http.Client();

  final String baseUrl;
  final String key;
  final Duration timeout;
  final http.Client _http;

  Uri _u(String path, [Map<String, String>? query]) => Uri.parse(baseUrl + path).replace(queryParameters: query);

  Map<String, String> get _headers => {'Authorization': 'Device $key', 'Accept': 'application/json'};

  Future<Map<String, dynamic>> _send(Future<http.Response> Function() call) async {
    http.Response res;
    try {
      res = await call().timeout(timeout);
    } catch (e) {
      throw ApiException(0, 'No connection to CreditNexa.');
    }
    Map<String, dynamic> body = {};
    try {
      final decoded = jsonDecode(utf8.decode(res.bodyBytes));
      if (decoded is Map<String, dynamic>) body = decoded;
    } catch (_) {}
    if (res.statusCode >= 200 && res.statusCode < 300) return body;
    throw ApiException(res.statusCode, (body['error'] ?? 'Error ${res.statusCode}').toString(), body);
  }

  Future<Map<String, dynamic>> pair() => _send(() => _http.post(_u('pair/'), headers: _headers));

  Future<Map<String, dynamic>> me() => _send(() => _http.get(_u('me/'), headers: _headers));

  Future<Map<String, dynamic>> visits() => _send(() => _http.get(_u('visits/'), headers: _headers));

  Future<CaptureState> createCapture(Map<String, dynamic> body) async {
    final res = await _send(() => _http.post(_u('captures/'),
        headers: {..._headers, 'Content-Type': 'application/json'}, body: jsonEncode(body)));
    return CaptureState(Map<String, dynamic>.from(res['capture'] as Map));
  }

  /// One piece of a photo. A 409 (wrong offset) or 422 (damaged) carries the capture's state.
  Future<CaptureState> uploadPiece(String captureId, int offset, Uint8List bytes) async {
    final res = await _send(() => _http.put(_u('captures/$captureId/photo/', {'offset': '$offset'}),
        headers: {..._headers, 'Content-Type': 'application/octet-stream'}, body: bytes));
    return CaptureState(Map<String, dynamic>.from(res['capture'] as Map));
  }

  Future<List<CaptureState>> states(List<String> ids) async {
    if (ids.isEmpty) return [];
    final res = await _send(() => _http.get(_u('captures/', {'ids': ids.join(',')}), headers: _headers));
    return [for (final c in (res['captures'] as List? ?? [])) CaptureState(Map<String, dynamic>.from(c as Map))];
  }

  Future<Map<String, dynamic>> appLatest() => _send(() => _http.get(_u('app/')));
}
