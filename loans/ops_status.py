"""Hub go-live / integration status for DECSI IT (config only, no live CBS calls)."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from django.conf import settings


def _check(id: str, label: str, ok: bool, detail: str, severity: str = 'high') -> Dict[str, Any]:
    return {
        'id': id,
        'label': label,
        'ok': bool(ok),
        'detail': detail,
        'severity': severity if not ok else 'ok',
    }


def _last_backup_detail() -> str:
    roots = [
        Path('/backups'),
        Path(settings.BASE_DIR) / 'backups',
    ]
    newest = None
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.glob('*.tar.gz'):
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime)
            except OSError:
                continue
            if newest is None or mtime > newest[0]:
                newest = (mtime, path.name, root)
    if not newest:
        return 'No backup archives found under /backups or ./backups.'
    mtime, name, root = newest
    return f'{name} · {mtime.strftime("%Y-%m-%d %H:%M")} · {root}'


def _esign_check(debug: bool) -> Dict[str, Any]:
    from loans.esign import qualified_status

    st = qualified_status()
    if st['unknown']:
        return _check('esign', 'Qualified e-sign provider', False,
                      f'ESIGN_QUALIFIED_PROVIDER={st["key"]} is not a known provider', 'high')
    if st['is_test']:
        return _check('esign', 'Qualified e-sign provider', debug,
                      'Test signing service is on — not legally qualified. Unset ESIGN_QUALIFIED_PROVIDER.',
                      'blocker')
    if st['enabled']:
        return _check('esign', 'Qualified e-sign provider', True, st['label'], 'medium')
    return _check('esign', 'Signing methods', True,
                  'Signature pad and SMS OTP (no qualified e-sign vendor chosen yet)', 'medium')


def collect_go_live_checks() -> List[Dict[str, Any]]:
    debug = bool(getattr(settings, 'DEBUG', False))
    mfa = bool(getattr(settings, 'MFA_REQUIRED', False))
    middleware = list(getattr(settings, 'MIDDLEWARE', []) or [])
    mw_blob = ' '.join(middleware)
    idle_wired = 'IdleSessionMiddleware' in mw_blob
    mfa_wired = 'EnforceMfaMiddleware' in mw_blob
    use_gunicorn = os.getenv('USE_GUNICORN', '0').strip() == '1'
    tz = getattr(settings, 'TIME_ZONE', '')
    hosts = list(getattr(settings, 'ALLOWED_HOSTS', []) or [])
    from loans.services.adopay import adopay_live_enabled
    adopay_live = adopay_live_enabled()
    from loans.services.cbs_client import LEDGER_LIVE, LEDGER_MANUAL, cbs_ledger_mode
    ledger_mode = cbs_ledger_mode()
    cbs_url = bool((getattr(settings, 'DECSI_BASE_URL', '') or '').strip())
    customer_fallback = bool(getattr(settings, 'DECSI_CUSTOMER_FALLBACK_MOCK', True))
    sms = bool((getattr(settings, 'APPLICANT_SMS_URL', '') or '').strip())
    email_backend = (getattr(settings, 'EMAIL_BACKEND', '') or '')
    sanctions = (getattr(settings, 'SANCTIONS_PROVIDER', 'mock') or 'mock').lower()

    from loans.licensing import get_license_status
    license_status = get_license_status()

    from applicant_portal.email_health import email_delivery_status
    email = email_delivery_status()

    checks = [
        _check(
            'debug',
            'DEBUG is off',
            not debug,
            'DEBUG=False' if not debug else 'DEBUG=True — not a production process',
            'blocker',
        ),
        _check(
            'hosts',
            'ALLOWED_HOSTS is explicit',
            '*' not in hosts,
            ', '.join(hosts) if hosts else '(empty)',
            'blocker',
        ),
        _check(
            'timezone',
            'TIME_ZONE is Africa/Addis_Ababa',
            tz == 'Africa/Addis_Ababa',
            tz or '(unset)',
        ),
        _check(
            'mfa_policy',
            'MFA_REQUIRED is on',
            mfa,
            'Staff must enroll TOTP' if mfa else 'MFA_REQUIRED=False — set True for go-live',
            'blocker',
        ),
        _check(
            'mfa_middleware',
            'EnforceMfaMiddleware registered',
            mfa_wired,
            'loans.middleware.EnforceMfaMiddleware' if mfa_wired else 'Missing from MIDDLEWARE',
            'blocker',
        ),
        _check(
            'idle_middleware',
            'IdleSessionMiddleware registered',
            idle_wired,
            'loans.middleware.IdleSessionMiddleware' if idle_wired else 'Missing from MIDDLEWARE',
            'blocker',
        ),
        _check(
            'gunicorn',
            'USE_GUNICORN=1',
            use_gunicorn or debug,
            'Gunicorn entrypoint' if use_gunicorn else (
                'Dev runserver is expected while DEBUG=True' if debug
                else 'Container is still on runserver — set USE_GUNICORN=1'
            ),
            'high',
        ),
        _check(
            'license',
            'Product license active',
            bool(license_status.ok_to_run),
            license_status.message,
            'blocker',
        ),
        _check(
            'cbs_url',
            'Customer API set (DECSI_BASE_URL)',
            cbs_url,
            getattr(settings, 'DECSI_BASE_URL', '') or 'Empty — customer lookup uses demo customers',
            'high',
        ),
        _check(
            'cbs_ledger',
            'CBS ledger: manual booking or live API (not demo)',
            ledger_mode in (LEDGER_MANUAL, LEDGER_LIVE),
            {
                LEDGER_MANUAL: 'Manual — CBS team books in Temenos; officer records the loan account',
                LEDGER_LIVE: 'Live Temenos booking API',
            }.get(ledger_mode, 'Demo ledger — set DECSI_CBS_LEDGER_MODE=manual for DECSI production'),
            'high',
        ),
        _check(
            'cbs_fallback',
            'No silent customer mock fallback',
            not customer_fallback or not cbs_url,
            'Fail-closed' if not customer_fallback else 'DECSI_CUSTOMER_FALLBACK_MOCK=True',
            'high',
        ),
        _check(
            'adopay',
            'Ado Pay live fee collection',
            adopay_live,
            'Connected, mock off' if adopay_live else (
                'ADOPAY_FORCE_MOCK=True or ADOPAY_BASE_URL / ADOPAY_API_KEY empty — processing fees are simulated'
            ),
            'high',
        ),
        _check(
            'email',
            'SMTP email (not console)',
            bool(email.get('production_ready')),
            email.get('hint') or email_backend,
            'high',
        ),
        _check(
            'sms',
            'Applicant SMS gateway',
            sms,
            'APPLICANT_SMS_URL set' if sms else 'OTP / status SMS will stay in the outbox log',
            'medium',
        ),
        _check(
            'sanctions',
            'Sanctions provider is not demo mock',
            sanctions not in ('mock', ''),
            f'SANCTIONS_PROVIDER={sanctions}',
            'medium',
        ),
        _esign_check(debug),
        _check(
            'backup',
            'Nightly backup archive present',
            'No backup archives' not in _last_backup_detail(),
            _last_backup_detail(),
            'medium',
        ),
    ]
    return checks


def go_live_summary(checks: List[Dict[str, Any]] = None) -> Dict[str, Any]:
    rows = checks if checks is not None else collect_go_live_checks()
    blockers = [c for c in rows if not c['ok'] and c.get('severity') == 'blocker']
    highs = [c for c in rows if not c['ok'] and c.get('severity') == 'high']
    return {
        'checks': rows,
        'ok_count': sum(1 for c in rows if c['ok']),
        'total': len(rows),
        'blocker_count': len(blockers),
        'high_count': len(highs),
        'ready': not blockers and not highs,
    }
