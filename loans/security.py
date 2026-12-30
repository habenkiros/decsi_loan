"""Staff auth hardening: lockout, TOTP MFA, security audit helpers."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from datetime import timedelta
from typing import Any, Optional

import pyotp
from django.conf import settings
from django.utils import timezone

from .models import CustomUser, IpLoginThrottle, SecurityAuditLog

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover
    Fernet = None
    InvalidToken = Exception


SESSION_MFA_USER_ID = 'mfa_pending_user_id'
SESSION_MFA_BACKEND = 'mfa_pending_backend'
SESSION_MFA_SETUP_SECRET = 'mfa_setup_secret_plain'


def client_ip(request) -> Optional[str]:
    forwarded = (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
    return forwarded or request.META.get('REMOTE_ADDR') or None


def client_user_agent(request) -> str:
    return (request.META.get('HTTP_USER_AGENT') or '')[:512]


def log_security_event(
    event_type: str,
    *,
    request=None,
    user: Optional[CustomUser] = None,
    username: str = '',
    detail: Optional[dict] = None,
) -> SecurityAuditLog:
    ip = client_ip(request) if request is not None else None
    ua = client_user_agent(request) if request is not None else ''
    uname = username or (getattr(user, 'username', '') if user else '')
    entry = SecurityAuditLog.objects.create(
        event_type=event_type,
        username=uname or '',
        user=user if getattr(user, 'pk', None) else None,
        ip_address=ip,
        user_agent=ua,
        detail=detail or {},
    )
    _emit_audit_line(entry)
    return entry


audit_logger = logging.getLogger('decsi.security_audit')


def _emit_audit_line(entry: SecurityAuditLog) -> None:
    """Copy the event to the log stream as one JSON line, for DECSI's SIEM.

    The database row stays the record the auditor screen reads; this copy leaves the
    server (container logs or syslog) so it cannot be quietly changed afterwards.
    """
    try:
        audit_logger.info(json.dumps({
            'type': 'security_audit',
            'id': entry.pk,
            'at': entry.created_at.isoformat() if getattr(entry, 'created_at', None) else timezone.now().isoformat(),
            'event': entry.event_type,
            'username': entry.username,
            'user_id': entry.user_id,
            'ip': entry.ip_address,
            'user_agent': (entry.user_agent or '')[:200],
            'detail': entry.detail or {},
        }, default=str, ensure_ascii=False))
    except Exception:  # logging must never break sign-in
        logging.getLogger(__name__).exception('security audit log line failed')


SESSION_READ_LOG_KEY = 'read_log_seen'
READ_LOG_REPEAT_MINUTES = 30


def _read_seen_recently(request, key: str) -> bool:
    """True if this user already logged `key` in this session within the repeat window.

    Keeps page reloads, PDF viewers and photo thumbnails from flooding the log.
    """
    session = getattr(request, 'session', None)
    if session is None:
        return False
    now = int(timezone.now().timestamp())
    window = READ_LOG_REPEAT_MINUTES * 60
    seen = session.get(SESSION_READ_LOG_KEY) or {}
    if not isinstance(seen, dict):
        seen = {}
    last = seen.get(key)
    if isinstance(last, int) and now - last < window:
        return True
    seen = {k: v for k, v in seen.items() if isinstance(v, int) and now - v < window}
    seen[key] = now
    session[SESSION_READ_LOG_KEY] = seen
    return False


def _loan_detail(loan) -> dict:
    if loan is None:
        return {}
    return {'loan_id': loan.pk, 'loan_ref': getattr(loan, 'loan_request_id', '') or ''}


def log_loan_viewed(request, loan) -> Optional[SecurityAuditLog]:
    """Record that a staff user opened a loan file (at most once per 30 min per loan)."""
    user = getattr(request, 'user', None)
    if not loan or not getattr(user, 'is_authenticated', False):
        return None
    if _read_seen_recently(request, f'loan:{loan.pk}'):
        return None
    return log_security_event(
        SecurityAuditLog.EVT_LOAN_VIEWED,
        request=request,
        user=user,
        detail={**_loan_detail(loan), 'path': request.path[:255]},
    )


def log_file_opened(
    request,
    kind: str,
    *,
    loan=None,
    ref: str = '',
    name: str = '',
    download: bool = False,
) -> Optional[SecurityAuditLog]:
    """Record a document / photo / export being served to a staff user."""
    user = getattr(request, 'user', None)
    if not getattr(user, 'is_authenticated', False):
        return None
    key = f'file:{kind}:{ref or name}:{int(bool(download))}'
    if _read_seen_recently(request, key):
        return None
    detail = {'kind': kind, **_loan_detail(loan)}
    if ref:
        detail['ref'] = str(ref)[:120]
    if name:
        detail['name'] = str(name)[:200]
    if download:
        detail['download'] = True
    return log_security_event(
        SecurityAuditLog.EVT_FILE_OPENED, request=request, user=user, detail=detail,
    )


def max_failed_attempts() -> int:
    return int(getattr(settings, 'LOGIN_MAX_FAILED_ATTEMPTS', 5) or 5)


def lockout_minutes() -> int:
    return int(getattr(settings, 'LOGIN_LOCKOUT_MINUTES', 15) or 15)


def get_mfa_policy():
    """The hub's two-factor policy row, or an unsaved default (adds nothing)."""
    from loans.models import StaffMfaPolicy

    return StaffMfaPolicy.objects.order_by('pk').first() or StaffMfaPolicy()


def server_mfa_required_roles() -> set:
    """Roles required by the server setting MFA_REQUIRED_ROLES (can't be lifted in the hub)."""
    raw = getattr(settings, 'MFA_REQUIRED_ROLES', ()) or ()
    if isinstance(raw, str):
        raw = raw.split(',')
    return {str(r).strip() for r in raw if str(r).strip()}


def mfa_required() -> bool:
    """Everyone must use an authenticator: server MFA_REQUIRED, or switched on in the hub."""
    return bool(getattr(settings, 'MFA_REQUIRED', False)) or get_mfa_policy().require_everyone


def mfa_required_roles() -> set:
    """Server MFA_REQUIRED_ROLES plus the roles added under Settings → Two-factor sign-in."""
    return server_mfa_required_roles() | {str(r) for r in (get_mfa_policy().required_roles or []) if r}


def mfa_required_for(user) -> bool:
    """MFA is mandatory for everyone (MFA_REQUIRED) or for this user's role (MFA_REQUIRED_ROLES)."""
    if mfa_required():
        return True
    if not user or not getattr(user, 'pk', None):
        return False
    roles = mfa_required_roles()
    if not roles:
        return False
    if getattr(user, 'is_superuser', False) and 'superadmin' in roles:
        return True
    return getattr(user, 'role', None) in roles


def mfa_issuer() -> str:
    return getattr(settings, 'MFA_TOTP_ISSUER', 'DECSI Loan Hub') or 'DECSI Loan Hub'


def _fernet_for(secret_key: str) -> Optional[Any]:
    """Fernet cipher for MFA secrets, keyed from a Django SECRET_KEY."""
    if Fernet is None:
        return None
    digest = hashlib.sha256((secret_key or '').encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _fernet() -> Optional[Any]:
    return _fernet_for(settings.SECRET_KEY)


def encrypt_mfa_secret(plain: str) -> str:
    f = _fernet()
    if f is None:
        # Fallback: still store; infra should encrypt DB at rest.
        return plain
    return f.encrypt(plain.encode('utf-8')).decode('utf-8')


def decrypt_mfa_secret(blob: str) -> str:
    if not blob:
        return ''
    f = _fernet()
    if f is None:
        return blob
    try:
        return f.decrypt(blob.encode('utf-8')).decode('utf-8')
    except InvalidToken:
        # Allow reading legacy plaintext during migration window.
        return blob


_BASE32_SECRET = re.compile(r'^[A-Z2-7]{16,}=*$')


def _looks_like_totp_secret(value: str) -> bool:
    return bool(_BASE32_SECRET.match(value or ''))


def reencrypt_mfa_secrets(old_secret_key: str, *, apply: bool = False) -> dict:
    """Move every stored MFA secret from ``old_secret_key`` to the current SECRET_KEY.

    Used once when SECRET_KEY is rotated (Django 3.2 has no SECRET_KEY_FALLBACKS).
    Dry run unless ``apply``. Never returns or logs secret values.

    Each non-empty ``mfa_secret_encrypted`` is classed as:
      reencrypted  – readable with the old key → re-encrypted with the new key
      already_new  – already readable with the new key → left alone (safe to re-run)
      plaintext    – legacy unencrypted secret → encrypted with the new key
      unreadable   – none of the above (wrong old key?) → left alone, usernames reported
    """
    from django.db import transaction

    if Fernet is None:
        raise RuntimeError('The cryptography package is not installed.')
    if not old_secret_key:
        raise ValueError('The old SECRET_KEY is empty.')
    if old_secret_key == settings.SECRET_KEY:
        raise ValueError('The old SECRET_KEY is the same as the current SECRET_KEY.')
    old_f, new_f = _fernet_for(old_secret_key), _fernet()

    result = {'checked': 0, 'reencrypted': 0, 'already_new': 0, 'plaintext': 0,
              'unreadable': 0, 'unreadable_users': [], 'applied': bool(apply)}
    updates = []
    users = CustomUser.objects.exclude(mfa_secret_encrypted='').only('pk', 'username', 'mfa_secret_encrypted')
    for user in users.order_by('pk'):
        result['checked'] += 1
        blob = user.mfa_secret_encrypted.encode('utf-8')
        try:
            plain = old_f.decrypt(blob).decode('utf-8')
        except InvalidToken:
            plain = None
        if plain is not None and _looks_like_totp_secret(plain):
            result['reencrypted'] += 1
            updates.append((user, new_f.encrypt(plain.encode('utf-8')).decode('utf-8')))
            continue
        try:
            new_f.decrypt(blob)
            result['already_new'] += 1
            continue
        except InvalidToken:
            pass
        if _looks_like_totp_secret(user.mfa_secret_encrypted):
            result['plaintext'] += 1
            updates.append((user, new_f.encrypt(blob).decode('utf-8')))
            continue
        result['unreadable'] += 1
        result['unreadable_users'].append(user.username)

    if apply and updates:
        with transaction.atomic():
            for user, new_blob in updates:
                CustomUser.objects.filter(pk=user.pk).update(mfa_secret_encrypted=new_blob)
            log_security_event(
                SecurityAuditLog.EVT_MFA_KEY_ROTATED,
                username='system',
                detail={k: v for k, v in result.items() if k != 'unreadable_users'},
            )
    return result


def generate_mfa_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(user: CustomUser, secret: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(
        name=user.username,
        issuer_name=mfa_issuer(),
    )


def verify_totp(secret: str, code: str) -> bool:
    code = (code or '').strip().replace(' ', '')
    if not secret or not code.isdigit() or len(code) not in (6, 8):
        return False
    totp = pyotp.TOTP(secret)
    # valid_window=1 tolerates ±30s clock skew
    return bool(totp.verify(code, valid_window=1))


def user_mfa_secret(user: CustomUser) -> str:
    return decrypt_mfa_secret(user.mfa_secret_encrypted or '')


def clear_user_lockout(user: CustomUser) -> None:
    user.failed_login_attempts = 0
    user.lockout_until = None
    user.save(update_fields=['failed_login_attempts', 'lockout_until'])


def register_failed_login(user: Optional[CustomUser], request, username: str) -> bool:
    """
    Increment failure counters. Returns True if the account (or IP) is now locked.
    """
    locked = False
    detail = {'username': username}

    if user is not None:
        user.failed_login_attempts = int(user.failed_login_attempts or 0) + 1
        if user.failed_login_attempts >= max_failed_attempts():
            user.lockout_until = timezone.now() + timedelta(minutes=lockout_minutes())
            locked = True
            detail['lockout_until'] = user.lockout_until.isoformat()
        user.save(update_fields=['failed_login_attempts', 'lockout_until'])

    ip = client_ip(request)
    if ip:
        throttle, _ = IpLoginThrottle.objects.get_or_create(ip_address=ip)
        throttle.failed_attempts = int(throttle.failed_attempts or 0) + 1
        if throttle.failed_attempts >= max_failed_attempts():
            throttle.lockout_until = timezone.now() + timedelta(minutes=lockout_minutes())
            locked = True
            detail['ip_lockout_until'] = throttle.lockout_until.isoformat()
        throttle.save(update_fields=['failed_attempts', 'lockout_until', 'updated_at'])

    log_security_event(
        SecurityAuditLog.EVT_LOGIN_FAILED,
        request=request,
        user=user,
        username=username,
        detail=detail,
    )
    if locked:
        log_security_event(
            SecurityAuditLog.EVT_LOGIN_LOCKED,
            request=request,
            user=user,
            username=username,
            detail=detail,
        )
    return locked


def register_successful_password(user: CustomUser, request) -> None:
    user.failed_login_attempts = 0
    user.lockout_until = None
    user.save(update_fields=['failed_login_attempts', 'lockout_until'])
    ip = client_ip(request)
    if ip:
        IpLoginThrottle.objects.filter(ip_address=ip).update(
            failed_attempts=0,
            lockout_until=None,
        )


def is_ip_locked(request) -> bool:
    ip = client_ip(request)
    if not ip:
        return False
    row = IpLoginThrottle.objects.filter(ip_address=ip).first()
    return bool(row and row.is_locked())


def lockout_message() -> str:
    return (
        f'Too many failed login attempts. Try again in about '
        f'{lockout_minutes()} minutes, or contact an administrator.'
    )
