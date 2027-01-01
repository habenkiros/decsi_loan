"""
Core: pairing phones to staff members.

A new device gets a random key, shown once in the Hub as a QR code. Only its
SHA-256 hash is stored (here and on the front). The phone must use it within
15 minutes; after that the key works for FIELD_DEVICE_DAYS (default 90) unless
revoked. Staff passwords never leave the Hub.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from typing import Tuple

from django.conf import settings
from django.utils import timezone

from fieldapi.models import FieldDevice

PAIRING_WINDOW = timedelta(minutes=15)
PAIR_ROLES = {'loan_officer', 'credit_loan_officer', 'engineer', 'engineering_head', 'branch_manager'}
MAX_LIVE_DEVICES = 3


def device_days() -> int:
    return int(getattr(settings, 'FIELD_DEVICE_DAYS', 90) or 90)


def hash_secret(secret: str) -> str:
    return hashlib.sha256((secret or '').encode('utf-8')).hexdigest()


def split_key(key: str) -> Tuple[str, str]:
    device_id, _, secret = (key or '').strip().partition('.')
    return device_id, secret


def secret_matches(secret: str, key_hash: str) -> bool:
    return bool(secret) and hmac.compare_digest(hash_secret(secret), key_hash or '')


def can_pair(user) -> bool:
    if not user or not user.is_authenticated or not user.is_active:
        return False
    return bool(user.is_superuser) or getattr(user, 'role', None) in PAIR_ROLES


def can_manage_all(user) -> bool:
    return bool(user and user.is_authenticated and (
        user.is_superuser or getattr(user, 'role', None) in ('admin', 'superadmin')))


def live_devices(user):
    return [d for d in FieldDevice.objects.filter(user=user).exclude(status=FieldDevice.ST_REVOKED) if d.live]


def create_device(user, *, name: str, created_by=None) -> Tuple[FieldDevice, str]:
    """Returns (device, key). The key is shown once and never stored."""
    if not can_pair(user):
        raise ValueError('This role does not do field visits.')
    if len(live_devices(user)) >= MAX_LIVE_DEVICES:
        raise ValueError(f'At most {MAX_LIVE_DEVICES} phones per person. Revoke an old one first.')
    now = timezone.now()
    secret = secrets.token_urlsafe(32)
    device = FieldDevice.objects.create(
        user=user, name=(name or 'Phone').strip()[:80] or 'Phone', key_hash=hash_secret(secret),
        activate_by=now + PAIRING_WINDOW, expires_at=now + timedelta(days=device_days()),
        created_by=created_by or user,
    )
    publish_devices()
    return device, f'{device.pk}.{secret}'


def revoke(device: FieldDevice, *, by, reason: str = '') -> None:
    if device.status == FieldDevice.ST_REVOKED:
        return
    device.status = FieldDevice.ST_REVOKED
    device.revoked_at = timezone.now()
    device.revoked_by = by
    device.revoke_reason = (reason or '')[:200]
    device.save(update_fields=['status', 'revoked_at', 'revoked_by', 'revoke_reason'])
    publish_devices()


_LOOPBACK = {'localhost', '127.0.0.1', '::1', '0.0.0.0'}


def is_loopback(host: str) -> bool:
    host = (host or '').strip('[]').lower()
    return host in _LOOPBACK or host.startswith('127.') or host.endswith('.localhost')


def _host_of(url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(url).hostname or '' if url else ''


def _configured_base() -> str:
    from frontlink import roles

    if roles.is_core():
        base = (getattr(settings, 'FRONTLINK_PUBLIC_URL', '') or getattr(settings, 'FRONTLINK_URL', '') or '')
    else:
        base = getattr(settings, 'SITE_URL', '') or ''
    return base.strip().rstrip('/')


def address_editable() -> bool:
    """The phone address can be set in the Hub only on a test machine (SITE_URL empty or localhost).
    A real server's address comes from SITE_URL."""
    from frontlink import roles

    return not roles.is_core() and is_loopback(_host_of(_configured_base()) or 'localhost')


def _stored_address() -> str:
    """The newer of: the address typed on My field phones, and the last address phones reached us on."""
    from fieldapi.models import FieldSetting

    row = FieldSetting.objects.filter(key__in=('phone_address', 'seen_address')).order_by('-updated_at').first()
    return row.value if row else ''


def set_phone_address(text: str) -> str:
    """Save the address phones use (test machine). Returns an error message, or ''."""
    from urllib.parse import urlsplit

    from fieldapi.models import FieldSetting

    text = (text or '').strip().rstrip('/')
    if not text:
        return 'Type the computer\'s address, for example 192.168.1.20:8000.'
    if '://' not in text:
        text = 'http://' + text
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        return 'The port is not a number.'
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return 'That is not an address, for example 192.168.1.20:8000.'
    if is_loopback(parts.hostname):
        return f'"{parts.hostname}" only works on the computer itself. Use its Wi-Fi address (for example 192.168.1.20).'
    value = f'{parts.scheme}://{parts.hostname}' + (f':{port}' if port else '')
    FieldSetting.objects.update_or_create(key='phone_address', defaults={'value': value})
    return ''


def remember_seen_address(request) -> None:
    """A phone reached us: keep that address for the QR codes made on a "localhost" Hub."""
    from django.core.cache import cache

    from fieldapi.models import FieldSetting

    if not address_editable():
        return
    try:
        base = request.build_absolute_uri('/').rstrip('/')
    except Exception:
        return
    if is_loopback(_host_of(base)) or cache.get('fieldapi:seen_address') == base:
        return
    FieldSetting.objects.update_or_create(key='seen_address', defaults={'value': base})
    cache.set('fieldapi:seen_address', base, 600)


def api_base_url(request=None) -> str:
    """Where phones reach the field API. A loopback address is useless to a phone, so on a test
    machine (SITE_URL=http://localhost...) it is, in order: the address the Hub was opened with,
    else the address typed on My field phones or last used by a phone (the newer)."""
    from frontlink import roles

    base = _configured_base()
    if roles.is_core() or not is_loopback(_host_of(base) or 'localhost'):
        return base
    opened = request.build_absolute_uri('/').rstrip('/') if request is not None else ''
    if opened and not is_loopback(_host_of(opened)):
        return opened
    return _stored_address() or opened or base


def phones_cannot_reach(request=None) -> bool:
    return is_loopback(_host_of(api_base_url(request)) or 'localhost')


def pairing_payload(key: str, request=None) -> str:
    """Old QR form (JSON); the app still reads it."""
    return json.dumps({'v': 1, 'app': 'creditnexa-field', 'url': api_base_url(request) + '/field/api/v1/',
                       'key': key}, separators=(',', ':'))


def setup_url(key: str, request=None) -> str:
    """What the QR code holds: the setup page, with the key in the #fragment (never sent to a server).
    The phone's camera opens it to download the app and connect; the app's own scanner reads it too."""
    from urllib.parse import quote

    return f'{api_base_url(request)}/field/api/v1/setup/#k={quote(key, safe="")}'


def qr_svg(text: str) -> str:
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    return img.to_string(encoding='unicode')


def devices_payload() -> dict:
    rows = []
    for d in FieldDevice.objects.select_related('user').exclude(status=FieldDevice.ST_REVOKED):
        if not d.live:
            continue
        rows.append({
            'device_id': str(d.pk), 'key_hash': d.key_hash, 'user_ref': d.user_id,
            'user_name': (d.user.get_full_name() or d.user.username)[:150],
            'user_role': getattr(d.user, 'role', '') or '', 'name': d.name,
            'activate_by': d.activate_by.isoformat(), 'expires_at': d.expires_at.isoformat(),
            'activated': d.status == FieldDevice.ST_ACTIVE,
        })
    return {'devices': rows}


def publish_devices(*, force: bool = False) -> bool:
    """Send the full device list to the front when it changed."""
    from fieldapi.bridge import MSG_DEVICES, publish
    from fieldapi.hashing import changed

    payload = devices_payload()
    if not changed('field.devices', payload, force=force):
        return False
    publish(MSG_DEVICES, payload, dedupe_key='field.devices')
    return True
