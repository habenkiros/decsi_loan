"""
Field API v1 — what the phone app talks to (on the front; on a single server, beside the Hub).

Every call sends ``Authorization: Device <key>`` (the key from the Hub's pairing QR code).

  GET  /field/api/v1/hello/                  no key: which CreditNexa this is (server_id), for finding it on Wi-Fi
  POST /field/api/v1/pair/                   first use of a new key (within 15 minutes)
  GET  /field/api/v1/me/                     who this phone belongs to
  GET  /field/api/v1/visits/                 open field visits + the forms to fill
  POST /field/api/v1/captures/               one capture (JSON, see below); repeats are safe
  PUT  /field/api/v1/captures/<id>/photo/?offset=N   photo bytes, in pieces; resume from `received`
  GET  /field/api/v1/captures/<id>/          state of one capture
  GET  /field/api/v1/captures/?ids=a,b,c     state of several (up to 200)

Capture body:
  {"client_uid": "<unique per phone>", "loan_id": 12, "subject_kind": "building|land|other",
   "subject_id": 5, "kind": "site|details|photo|note", "captured_at": "2026-12-31T09:15:00Z",
   "fields": {...}, "photo": {"size": 123456, "sha256": "<hex>", "name": "IMG_1.jpg"}}

  site    fields: lat, lon, accuracy_m, weak_ack, attestation_note
  details fields: any of the names in /visits/ forms.<kind>.fields
  photo   fields: photo_type, lat, lon, accuracy_m, weak_ack, attestation_note, caption
  note    fields: text

Capture states: receiving → queued → imported | review | refused (with `detail`).
"""

from __future__ import annotations

import hashlib
import json
import os
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from fieldapi import front_side
from fieldapi.models import FieldCapture
import re

from fieldapi.spec import BOQ_KEY_RE, DETAIL_FIELDS, MAX_BOQ_LINES, MAX_VALUE, SUBJECT_KINDS, VALUE_FIELDS
from frontlink import roles
from frontlink.serial import to_datetime

API_VERSION = '1'
RATE_LIMIT = 1200        # requests per device per window
RATE_WINDOW = 600        # seconds
MAX_FIELDS_BYTES = 20_000
MAX_CHUNK = 5 * 1024 * 1024


def max_photo_bytes() -> int:
    return int(getattr(settings, 'FIELD_PHOTO_MAX_MB', 15) or 15) * 1024 * 1024


def _error(message, status=400, **extra):
    return JsonResponse({'ok': False, 'error': message, **extra}, status=status)


def device_endpoint(*, require_active=True):
    def deco(view):
        @csrf_exempt
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if roles.is_core():
                raise Http404()  # phones talk to the front
            device, reason = front_side.authenticate(request.headers.get('Authorization', ''))
            if device is None:
                return _error(reason, 401)
            count_key = f'fieldapi:rate:{device.device_id}'
            count = cache.get_or_set(count_key, 0, RATE_WINDOW)
            try:
                count = cache.incr(count_key)
            except ValueError:
                cache.set(count_key, 1, RATE_WINDOW)
                count = 1
            if count > RATE_LIMIT:
                return _error('Too many requests from this phone. Wait a few minutes.', 429)
            if require_active and not device.activated_at:
                return _error('Pair this phone first (POST /field/api/v1/pair/).', 403)
            now = timezone.now()
            if not device.last_seen_at or (now - device.last_seen_at).total_seconds() > 60:
                device.last_seen_at = now
                device.save(update_fields=['last_seen_at', 'updated_at'])
            request.field_device = device
            from fieldapi.devices import remember_seen_address

            remember_seen_address(request)
            return view(request, *args, **kwargs)
        return wrapper
    return deco


def server_id() -> str:
    """A fixed, public name for this CreditNexa server (derived from SECRET_KEY, reveals nothing).
    A phone remembers it when it pairs, so when the server's address changes (a test PC on a new IP)
    it can search its Wi-Fi network and recognise this server before sending its key anywhere."""
    return hashlib.sha256(f'creditnexa-field-server:{settings.SECRET_KEY}'.encode()).hexdigest()[:20]


@csrf_exempt
def hello(request):
    """No key needed: 'is this CreditNexa, and which one?' (GET /field/api/v1/hello/)."""
    if roles.is_core():
        raise Http404()
    from fieldapi.devices import remember_seen_address

    remember_seen_address(request)
    response = JsonResponse({'ok': True, 'app': 'creditnexa-field', 'server_id': server_id(),
                             'api_version': API_VERSION})
    response['Cache-Control'] = 'no-store'
    return response


def _me(device):
    return {'ok': True, 'api_version': API_VERSION, 'server_id': server_id(), 'device': {
        'id': str(device.device_id), 'name': device.name, 'expires_at': device.expires_at.isoformat(),
    }, 'user': {'name': device.user_name, 'role': device.user_role}}


@device_endpoint(require_active=False)
def pair(request):
    if request.method != 'POST':
        return _error('POST only', 405)
    if not front_side.activate(request.field_device):
        return _error('This pairing code has run out (15 minutes). Make a new one in CreditNexa.', 403)
    return JsonResponse(_me(request.field_device))


@device_endpoint()
def me(request):
    return JsonResponse(_me(request.field_device))


@device_endpoint()
def visits(request):
    data = front_side.worklist_for(request.field_device)
    data.pop('user_ref', None)
    return JsonResponse({'ok': True, **data})


def capture_json(c: FieldCapture) -> dict:
    return {
        'id': str(c.pk), 'client_uid': c.client_uid, 'kind': c.kind, 'loan_id': c.loan_id,
        'subject_kind': c.subject_kind, 'subject_id': c.subject_id, 'status': c.status,
        'status_label': c.get_status_display(), 'detail': c.detail,
        'received': c.received_size, 'size': c.photo_size,
    }


def _num(value, lo, hi):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def _clean_fields(kind, subject_kind, fields):
    """Returns (clean fields, error)."""
    if not isinstance(fields, dict):
        return None, 'fields must be an object.'
    if len(json.dumps(fields)) > MAX_FIELDS_BYTES:
        return None, 'fields too large.'
    if kind in (FieldCapture.KIND_SITE, FieldCapture.KIND_PHOTO):
        lat, lon = fields.get('lat'), fields.get('lon')
        if kind == FieldCapture.KIND_SITE or lat not in (None, '') or lon not in (None, ''):
            if _num(lat, -90, 90) is None or _num(lon, -180, 180) is None:
                return None, 'lat and lon must be valid coordinates.'
        if fields.get('accuracy_m') not in (None, '') and _num(fields.get('accuracy_m'), 0, 100000) is None:
            return None, 'accuracy_m must be a number of metres.'
    if kind == FieldCapture.KIND_DETAILS:
        allowed = set(DETAIL_FIELDS[subject_kind])
        unknown = sorted(set(fields) - allowed)
        if unknown:
            return None, f'Not a {subject_kind} field: {", ".join(unknown)}.'
        if not fields:
            return None, 'No details sent.'
    if kind == FieldCapture.KIND_NOTE and not str(fields.get('text') or '').strip():
        return None, 'A note needs text.'
    if kind == FieldCapture.KIND_BOQ:
        if subject_kind != 'building':
            return None, 'A bill of quantities is for buildings only.'
        lines, city = fields.get('lines'), fields.get('city')
        if not isinstance(lines, dict) or not lines:
            return None, 'No quantities sent.'
        if len(lines) > MAX_BOQ_LINES:
            return None, f'At most {MAX_BOQ_LINES} lines at a time.'
        for key, qty in lines.items():
            if not re.match(BOQ_KEY_RE, str(key)):
                return None, f'Not a work item: {str(key)[:40]}.'
            if _num(qty, 0, 10 ** 9) is None:
                return None, 'Quantities must be numbers of 0 or more.'
        if city not in (None, '') and _num(city, 1, 10 ** 9) is None:
            return None, 'city must be a woreda id.'
        return fields, ''
    if kind == FieldCapture.KIND_VALUE:
        if subject_kind not in VALUE_FIELDS:
            return None, 'Buildings get their value from the bill of quantities.'
        allowed = set(VALUE_FIELDS[subject_kind]) | ({'reason'} if subject_kind == 'land' else set())
        unknown = sorted(set(fields) - allowed)
        if unknown:
            return None, f'Not a {subject_kind} value: {", ".join(unknown)}.'
        sent = [k for k in VALUE_FIELDS[subject_kind] if fields.get(k) not in (None, '')]
        if not sent:
            return None, 'No value sent.'
        for k in sent:
            if _num(fields[k], 0, MAX_VALUE) is None:
                return None, 'Values must be numbers of 0 or more.'
        if len(str(fields.get('reason') or '')) > 300:
            return None, 'The reason is too long (300 characters at most).'
        return fields, ''
    for k, v in fields.items():
        if isinstance(v, str) and len(v) > 4000:
            return None, f'{k} is too long.'
    return fields, ''


@device_endpoint()
def captures(request):
    device = request.field_device
    if request.method == 'GET':
        ids = [i for i in (request.GET.get('ids') or '').split(',') if i.strip()][:200]
        rows = []
        for cid in ids:
            try:
                c = FieldCapture.objects.filter(pk=cid.strip(), device=device).first()
            except Exception:
                c = None
            if c is not None:
                rows.append(capture_json(_retry_if_stuck(c)))
        return JsonResponse({'ok': True, 'captures': rows})
    if request.method != 'POST':
        return _error('GET or POST only', 405)
    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return _error('Send JSON.')
    client_uid = str(body.get('client_uid') or '').strip()[:80]
    if not client_uid:
        return _error('client_uid is required (unique per capture on this phone).')
    existing = FieldCapture.objects.filter(device=device, client_uid=client_uid).first()
    if existing is not None:
        return JsonResponse({'ok': True, 'capture': capture_json(existing)})
    kind = body.get('kind')
    subject_kind = body.get('subject_kind')
    if kind not in FieldCapture.KINDS:
        return _error('kind must be site, details, photo, note or boq.')
    if subject_kind not in SUBJECT_KINDS:
        return _error('subject_kind must be building, land or other.')
    try:
        loan_id, subject_id = int(body.get('loan_id')), int(body.get('subject_id'))
    except (TypeError, ValueError):
        return _error('loan_id and subject_id must be numbers.')
    if front_side.find_item(device, loan_id, subject_kind, subject_id) is None:
        return _error('This item is not on your field list any more (submitted or reassigned).', 409)
    fields, problem = _clean_fields(kind, subject_kind, body.get('fields') or {})
    if problem:
        return _error(problem)
    photo = body.get('photo') or {}
    size, digest = 0, ''
    if kind == FieldCapture.KIND_PHOTO:
        try:
            size = int(photo.get('size') or 0)
        except (TypeError, ValueError):
            size = 0
        digest = str(photo.get('sha256') or '').lower()
        if size <= 0 or size > max_photo_bytes():
            return _error(f'Photo size must be 1 byte to {max_photo_bytes() // (1024 * 1024)} MB.')
        if len(digest) != 64:
            return _error('photo.sha256 (64 hex characters) is required.')
    try:
        with transaction.atomic():
            c = FieldCapture.objects.create(
                device=device, client_uid=client_uid, user_ref=device.user_ref, loan_id=loan_id,
                subject_kind=subject_kind, subject_id=subject_id, kind=kind, fields=fields,
                captured_at=to_datetime(body.get('captured_at')),
                photo_name=os.path.basename(str(photo.get('name') or 'photo.jpg'))[:120],
                photo_size=size, photo_sha256=digest,
                status=FieldCapture.ST_RECEIVING if kind == FieldCapture.KIND_PHOTO else FieldCapture.ST_QUEUED,
            )
    except IntegrityError:  # the same capture sent twice at once
        c = FieldCapture.objects.get(device=device, client_uid=client_uid)
        return JsonResponse({'ok': True, 'capture': capture_json(c)})
    if c.status == FieldCapture.ST_QUEUED:
        from fieldapi.bridge import queue_capture
        queue_capture(c)
        c.refresh_from_db()
    return JsonResponse({'ok': True, 'capture': capture_json(c)}, status=201)


def _retry_if_stuck(c: FieldCapture) -> FieldCapture:
    """Single server: a capture whose import hit a passing error is retried when the phone asks."""
    if roles.is_all() and c.status == FieldCapture.ST_QUEUED and (
            timezone.now() - c.updated_at).total_seconds() > 30:
        from fieldapi.bridge import queue_capture
        queue_capture(c)
        c.refresh_from_db()
    return c


@device_endpoint()
def capture_detail(request, capture_id):
    c = FieldCapture.objects.filter(pk=capture_id, device=request.field_device).first()
    if c is None:
        return _error('No such capture.', 404)
    return JsonResponse({'ok': True, 'capture': capture_json(_retry_if_stuck(c))})


def _looks_like_image(path) -> bool:
    with open(path, 'rb') as fh:
        head = fh.read(12)
    return head.startswith(b'\xff\xd8\xff') or head.startswith(b'\x89PNG\r\n\x1a\n') or (
        head[:4] == b'RIFF' and head[8:12] == b'WEBP') or head[4:12] in (b'ftypheic', b'ftypheix', b'ftypmif1')


@device_endpoint()
def capture_photo(request, capture_id):
    if request.method not in ('PUT', 'POST'):
        return _error('PUT the photo bytes.', 405)
    with transaction.atomic():
        c = FieldCapture.objects.select_for_update().filter(pk=capture_id, device=request.field_device).first()
        if c is None or c.kind != FieldCapture.KIND_PHOTO:
            return _error('No such photo capture.', 404)
        if c.status != FieldCapture.ST_RECEIVING:
            return JsonResponse({'ok': True, 'capture': capture_json(c)})
        try:
            offset = int(request.GET.get('offset') or 0)
        except ValueError:
            return _error('offset must be a number.')
        if offset != c.received_size:
            return _error('Wrong offset: continue from `received`.', 409, capture=capture_json(c))
        chunk = request.body
        if not chunk or len(chunk) > MAX_CHUNK:
            return _error(f'Send 1 byte to {MAX_CHUNK // (1024 * 1024)} MB per piece.')
        if c.received_size + len(chunk) > c.photo_size:
            return _error('More bytes than the photo size you declared.', 400, capture=capture_json(c))
        path = front_side.part_path(c)
        mode = 'ab' if offset else 'wb'
        with open(path, mode) as fh:
            fh.write(chunk)
        c.received_size += len(chunk)
        if c.received_size < c.photo_size:
            c.save(update_fields=['received_size', 'updated_at'])
            return JsonResponse({'ok': True, 'capture': capture_json(c)})
        # Complete: check it is the photo the phone meant, then hand it over.
        digest = hashlib.sha256()
        with open(path, 'rb') as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != c.photo_sha256 or not _looks_like_image(path):
            os.remove(path)
            c.received_size = 0
            c.save(update_fields=['received_size', 'updated_at'])
            return _error('The photo arrived damaged or is not an image. Send it again from offset 0.', 422,
                          capture=capture_json(c))
        with open(path, 'rb') as fh:
            c.photo.save(c.photo_name or 'photo.jpg', ContentFile(fh.read()), save=False)
        os.remove(path)
        c.status = FieldCapture.ST_QUEUED
        c.save(update_fields=['photo', 'received_size', 'status', 'updated_at'])
    from fieldapi.bridge import queue_capture
    queue_capture(c)
    c.refresh_from_db()
    return JsonResponse({'ok': True, 'capture': capture_json(c)})


# --------------------------------------------------------------------------- app updates

#: CPU builds of the app. Most phones are arm64; older or "Go" phones need the 32-bit one.
ABIS = ('arm64', 'arm32')


def _release(abi: str = 'arm64'):
    """latest.json in FIELD_APP_DIR.

    {"version_code", "version_name", "min_version_code", "notes",
     "file", "sha256"                 (arm64, the main build)
     "file_arm32", "sha256_arm32"}    (optional 32-bit build)
    """
    folder = getattr(settings, 'FIELD_APP_DIR', '') or ''
    try:
        with open(os.path.join(folder, 'latest.json'), encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None, ''
    if not isinstance(data, dict):
        return None, ''
    key = 'file' if abi == 'arm64' else f'file_{abi}'
    name = os.path.basename(str(data.get(key) or ''))
    path = os.path.join(folder, name)
    if not name.endswith('.apk') or not os.path.isfile(path):
        return None, ''
    return data, path


def _builds(request) -> list[dict]:
    out = []
    for abi in ABIS:
        data, path = _release(abi)
        if data is None:
            continue
        url = request.build_absolute_uri(reverse('fieldapi:app_download'))
        out.append({
            'abi': abi, 'path': path, 'size': os.path.getsize(path),
            'sha256': str(data.get('sha256' if abi == 'arm64' else f'sha256_{abi}') or ''),
            'url': url if abi == 'arm64' else f'{url}?abi={abi}',
        })
    return out


def app_latest(request):
    """Newest field app (no key needed: the pairing screen checks too)."""
    if roles.is_core():
        raise Http404()
    data, _ = _release()
    builds = _builds(request)
    if data is None or not builds:
        return JsonResponse({'ok': True, 'available': False})
    main = builds[0]
    out = {
        'ok': True, 'available': True,
        'version_code': int(data.get('version_code') or 0), 'version_name': str(data.get('version_name') or ''),
        'min_version_code': int(data.get('min_version_code') or 0), 'sha256': main['sha256'],
        'size': main['size'], 'notes': str(data.get('notes') or '')[:2000],
        'download_url': main['url'],
    }
    for b in builds[1:]:
        out[f'download_url_{b["abi"]}'] = b['url']
        out[f'size_{b["abi"]}'] = b['size']
        out[f'sha256_{b["abi"]}'] = b['sha256']
    return JsonResponse(out)


def app_download(request):
    if roles.is_core():
        raise Http404()
    abi = request.GET.get('abi') or 'arm64'
    if abi not in ABIS:
        raise Http404()
    data, path = _release(abi)
    if data is None:
        raise Http404()
    from django.http import FileResponse

    return FileResponse(open(path, 'rb'), as_attachment=True, filename=os.path.basename(path),
                        content_type='application/vnd.android.package-archive')


def setup(request):
    """What the phone's own camera opens from the pairing QR code: download the app, then connect it.

    The key travels in the URL fragment (#k=...), which browsers never send to the server; the page's
    script hands it to the app through a creditnexa-field:// link.
    """
    if roles.is_core():
        raise Http404()
    from django.shortcuts import render

    data, _ = _release()
    builds = _builds(request)
    api_url = request.build_absolute_uri(reverse('fieldapi:pair')).rsplit('pair/', 1)[0]
    return render(request, 'fieldapi/setup.html', {
        'builds': builds, 'version': str((data or {}).get('version_name') or ''), 'api_url': api_url,
    })
