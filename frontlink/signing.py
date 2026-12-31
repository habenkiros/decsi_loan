"""
Signed requests between the core and the front.

The core signs every request with the shared secret:

    signature = HMAC-SHA256(secret, METHOD \\n PATH \\n TIMESTAMP \\n NONCE \\n SHA256(BODY))

The front refuses a request that is unsigned, signed with another key, more than
FRONTLINK_MAX_SKEW seconds old or new, or whose nonce it has already seen.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import time
from datetime import timedelta
from typing import Dict, Tuple

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

H_KEY = 'X-CN-Key'
H_TS = 'X-CN-Timestamp'
H_NONCE = 'X-CN-Nonce'
H_SIG = 'X-CN-Signature'


def key_id() -> str:
    return (getattr(settings, 'FRONTLINK_KEY_ID', '') or 'core').strip()


def secret() -> bytes:
    return (getattr(settings, 'FRONTLINK_SECRET', '') or '').encode('utf-8')


def configured() -> bool:
    return len(secret()) >= 32


def max_skew() -> int:
    return int(getattr(settings, 'FRONTLINK_MAX_SKEW', 300) or 300)


def _message(method: str, path: str, ts: str, nonce: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body or b'').hexdigest()
    return '\n'.join([method.upper(), path, ts, nonce, digest]).encode('utf-8')


def sign(method: str, path: str, body: bytes = b'', *, now=None) -> Dict[str, str]:
    ts = str(int(now if now is not None else time.time()))
    nonce = secrets.token_hex(16)
    sig = hmac.new(secret(), _message(method, path, ts, nonce, body), hashlib.sha256).hexdigest()
    return {H_KEY: key_id(), H_TS: ts, H_NONCE: nonce, H_SIG: sig}


def client_ip(request) -> str:
    # X-Real-IP is set by our own nginx from the TCP peer (a client cannot forge it the way
    # it can prepend to X-Forwarded-For); gunicorn is not reachable except through nginx.
    return (request.META.get('HTTP_X_REAL_IP') or request.META.get('REMOTE_ADDR') or '').strip()


def ip_allowed(ip: str) -> bool:
    raw = (getattr(settings, 'FRONTLINK_ALLOWED_IPS', '') or '').strip()
    if not raw:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for part in raw.split(','):
        part = part.strip()
        if not part:
            continue
        try:
            if addr in ipaddress.ip_network(part, strict=False):
                return True
        except ValueError:
            continue
    return False


def verify(request) -> Tuple[bool, str]:
    """Check a request's signature on the front. Returns (ok, reason)."""
    from frontlink.models import SyncNonce

    if not configured():
        return False, 'Front link secret is not set (FRONTLINK_SECRET, at least 32 characters).'
    if not ip_allowed(client_ip(request)):
        return False, f'Address {client_ip(request)} is not in FRONTLINK_ALLOWED_IPS.'
    kid = request.headers.get(H_KEY, '')
    ts = request.headers.get(H_TS, '')
    nonce = request.headers.get(H_NONCE, '')
    sig = request.headers.get(H_SIG, '')
    if not (kid and ts and nonce and sig):
        return False, 'Unsigned request.'
    if not hmac.compare_digest(kid, key_id()):
        return False, 'Unknown key.'
    try:
        age = abs(time.time() - int(ts))
    except ValueError:
        return False, 'Bad timestamp.'
    if age > max_skew():
        return False, 'Request too old or clock out of step (check both servers keep time).'
    if len(nonce) < 16 or len(nonce) > 64:
        return False, 'Bad nonce.'
    expected = hmac.new(
        secret(),
        _message(request.method, request.get_full_path(), ts, nonce, request.body),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return False, 'Bad signature.'
    try:
        with transaction.atomic():
            SyncNonce.objects.create(nonce=nonce)
    except IntegrityError:
        return False, 'Replayed request.'
    return True, ''


def prune_nonces() -> int:
    from frontlink.models import SyncNonce

    cutoff = timezone.now() - timedelta(seconds=max_skew() * 3)
    deleted, _ = SyncNonce.objects.filter(created_at__lt=cutoff).delete()
    return deleted
