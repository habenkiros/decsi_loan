"""CBS (Temenos) cutover checks: live settings for the target environment, and probes.

Two targets:
- live: production / UAT talking to a real CBS. Base URL (https), API key, mock ledger off,
  force-mock off, no silent mock fallback, book-on-disburse on, ledger adapter not stub.
- mock: local, CI and demo. Mock ledger on, mock lookup and mock booking still answer.

Settings checks never call the network. Probes (customer lookup, outstanding, test booking)
run only from the `cbs_cutover_check` command when asked.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from django.conf import settings

TARGET_LIVE = 'live'
TARGET_MOCK = 'mock'
TEST_HOST_MARKERS = ('test', 'uat', 'sandbox', 'staging', 'dev', 'sit', 'preprod')


def _row(id: str, label: str, ok: bool, detail: str, severity: str = 'high') -> Dict[str, Any]:
    return {'id': id, 'label': label, 'ok': bool(ok), 'detail': detail, 'severity': severity}


def _s(name: str, default=None):
    return getattr(settings, name, default)


def cbs_host() -> str:
    return urlparse((_s('DECSI_BASE_URL', '') or '').strip()).hostname or ''


def host_looks_like_test(host: Optional[str] = None) -> bool:
    host = (host if host is not None else cbs_host()).lower()
    labels = host.replace('-', '.').split('.')
    return any(m in labels or any(lbl.startswith(m) for lbl in labels) for m in TEST_HOST_MARKERS)


def detect_target() -> str:
    """live when a CBS base URL is configured and mock is not forced; else mock."""
    from loans.services.cbs_client import cbs_force_mock

    return TARGET_LIVE if (_s('DECSI_BASE_URL', '') or '').strip() and not cbs_force_mock() else TARGET_MOCK


def config_checks(target: Optional[str] = None) -> List[Dict[str, Any]]:
    """Settings checks for the target environment. No network calls."""
    from loans.services.cbs_client import cbs_enabled, cbs_force_mock

    target = target or detect_target()
    base = (_s('DECSI_BASE_URL', '') or '').strip()
    api_key = bool((_s('DECSI_CBS_API_KEY', '') or '').strip())
    mock_ledger = bool(_s('DECSI_CBS_USE_MOCK_LEDGER', True))
    force_mock = cbs_force_mock()
    fallback = bool(_s('DECSI_CUSTOMER_FALLBACK_MOCK', True))
    book_on_disburse = bool(_s('DECSI_CBS_BOOK_ON_DISBURSE', True))
    adapter = (_s('DECSI_LEDGER_ADAPTER', 'auto') or 'auto').strip().lower()
    timeout = int(_s('DECSI_CBS_TIMEOUT', 8) or 8)
    enabled = bool(_s('DECSI_CBS_ENABLED', True))

    if target == TARGET_MOCK:
        return [
            _row('cbs_enabled', 'CBS adapter enabled', enabled and cbs_enabled(),
                 'DECSI_CBS_ENABLED=True' if enabled else 'DECSI_CBS_ENABLED=False — disbursement booking is off'),
            _row('mock_ledger', 'Mock ledger on (non-production)', mock_ledger or force_mock,
                 'Mock outstanding and booking answer without a CBS' if (mock_ledger or force_mock)
                 else 'DECSI_CBS_USE_MOCK_LEDGER=False with no CBS URL — lookups and booking will fail'),
            _row('adapter', 'Ledger adapter is not stub', adapter != 'stub',
                 f'DECSI_LEDGER_ADAPTER={adapter}', 'medium'),
        ]

    parsed = urlparse(base)
    return [
        _row('base_url', 'CBS base URL set', bool(base), base or 'DECSI_BASE_URL is empty', 'blocker'),
        _row('https', 'CBS base URL uses https', parsed.scheme == 'https',
             f'scheme={parsed.scheme or "none"}', 'blocker'),
        _row('api_key', 'CBS API key set', api_key,
             'DECSI_CBS_API_KEY is set' if api_key else 'DECSI_CBS_API_KEY is empty', 'blocker'),
        _row('cbs_enabled', 'CBS adapter enabled', enabled,
             'DECSI_CBS_ENABLED=True' if enabled else 'DECSI_CBS_ENABLED=False', 'blocker'),
        _row('force_mock_off', 'Force-mock is off', not force_mock,
             'DECSI_CBS_FORCE_MOCK / DECSI_CUSTOMER_FORCE_MOCK off' if not force_mock
             else 'A force-mock flag is on — CBS calls are simulated', 'blocker'),
        _row('mock_ledger_off', 'Mock ledger is off', not mock_ledger,
             'DECSI_CBS_USE_MOCK_LEDGER=False' if not mock_ledger
             else 'DECSI_CBS_USE_MOCK_LEDGER=True — set False for cutover', 'blocker'),
        _row('fallback_off', 'No silent mock fallback', not fallback,
             'DECSI_CUSTOMER_FALLBACK_MOCK=False (fail closed)' if not fallback
             else 'DECSI_CUSTOMER_FALLBACK_MOCK=True — a CBS outage would book mock loans', 'blocker'),
        _row('book_on_disburse', 'Book in CBS on disburse', book_on_disburse,
             'DECSI_CBS_BOOK_ON_DISBURSE=True' if book_on_disburse
             else 'DECSI_CBS_BOOK_ON_DISBURSE=False — "Mark disbursed" will not book in CBS', 'blocker'),
        _row('adapter', 'Ledger adapter uses CBS', adapter in ('auto', 'cbs', 'decsi', 'temenos'),
             f'DECSI_LEDGER_ADAPTER={adapter}'),
        _row('timeout', 'CBS timeout 3–30 s', 3 <= timeout <= 30, f'DECSI_CBS_TIMEOUT={timeout}', 'medium'),
    ]


def summary(checks: List[Dict[str, Any]]) -> Dict[str, Any]:
    failed = [c for c in checks if not c['ok']]
    return {
        'checks': checks,
        'passed': len(checks) - len(failed),
        'total': len(checks),
        'failed': failed,
        'blockers': [c for c in failed if c['severity'] == 'blocker'],
        'ok': not [c for c in failed if c['severity'] in ('blocker', 'high')],
    }


# --------------------------------------------------------------------------- probes (command only)

def probe_customer(customer_number: str, target: str) -> List[Dict[str, Any]]:
    """Customer lookup + outstanding through the same code the app uses."""
    from loans.services.cbs_client import fetch_customer_outstanding
    from loans.services.customer import fetch_customer_by_number

    rows = []
    try:
        profile = fetch_customer_by_number(customer_number)
    except Exception as exc:  # pragma: no cover - network errors vary
        profile, err = None, str(exc)
    else:
        err = ''
    provider = (profile or {}).get('provider', '')
    expected_live = target == TARGET_LIVE
    ok = bool(profile) and ((provider not in ('mock', 'mock_fallback')) if expected_live else True)
    detail = err or (
        f'provider={provider or "?"}, name={(profile or {}).get("full_name") or (profile or {}).get("name") or "?"}'
        if profile else 'No customer returned'
    )
    rows.append(_row('probe_customer', f'Customer lookup {customer_number}', ok, detail, 'blocker'))

    try:
        out = fetch_customer_outstanding(customer_number)
    except Exception as exc:  # pragma: no cover
        out, err = None, str(exc)
    else:
        err = ''
    ok = out is not None and ((out.provider not in ('mock', 'mock_fallback')) if expected_live else True)
    detail = err or (f'provider={out.provider}, outstanding={out.total_outstanding}' if out else 'No outstanding answer')
    rows.append(_row('probe_outstanding', f'Outstanding for {customer_number}', ok, detail, 'high'))
    return rows


def probe_booking(customer_number: str, target: str, *, amount: float = 1.0) -> Dict[str, Any]:
    """Book a tiny test disbursement. The caller must make sure the CBS is a test system."""
    from django.utils import timezone

    from loans.services.cbs_client import book_disbursement

    stamp = timezone.now().strftime('%Y%m%d%H%M%S')
    payload = {
        'external_ref': f'CUTOVER-TEST-{stamp}',
        'loan_request_id': f'CUTOVER-TEST-{stamp}',
        'hub_loan_pk': 0,
        'customer_number': customer_number,
        'applicant_name': 'Cutover test',
        'amount': float(amount),
        'currency': 'ETB',
        'term_months': 1,
        'annual_rate_pct': 0.0,
        'branch_code': '',
        'branch_name': '',
        'officer_username': 'cbs_cutover_check',
        'notes': 'Loan Hub cutover test booking — reverse in CBS.',
        'requested_at': timezone.now().isoformat(),
    }
    result = book_disbursement(payload)
    expected_live = target == TARGET_LIVE
    ok = result.ok and ((result.provider not in ('mock', 'mock_fallback')) if expected_live else True)
    return _row(
        'probe_booking', 'Test disbursement booking', ok,
        f'provider={result.provider}, ref={result.booking_ref or "—"}, account={result.loan_account or "—"}, '
        f'{result.message}',
        'blocker',
    )
