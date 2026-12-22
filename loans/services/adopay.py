"""Ado Pay adapter — DECSI's mobile wallet, used for every loan processing fee.

DECSI has not yet published the Ado Pay merchant API contract, so this adapter:
  * keeps endpoint paths in settings (ADOPAY_*_PATH) so they can be pointed at the
    real API without code changes once DECSI shares it;
  * parses responses defensively and normalises status to paid / pending / failed;
  * runs in mock mode until ADOPAY_BASE_URL and ADOPAY_API_KEY are set (or
    ADOPAY_FORCE_MOCK=True), so demos and tests work end to end.

Three operations:
  request_payment  — push a payment prompt to the customer's Ado Pay app
  check_status     — poll a pushed request by our tx_ref
  lookup_reference — verify a transaction the customer paid to the merchant code
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

STATUS_PAID = 'paid'
STATUS_PENDING = 'pending'
STATUS_FAILED = 'failed'

_PAID = {'paid', 'success', 'successful', 'succeeded', 'completed', 'complete', 'approved'}
_FAILED = {'failed', 'failure', 'cancelled', 'canceled', 'declined', 'rejected', 'expired', 'error', 'reversed'}


@dataclass
class AdoPayResult:
    ok: bool
    status: str = STATUS_FAILED
    message: str = ''
    provider_reference: str = ''
    amount: Optional[Decimal] = None
    raw: Dict[str, Any] = field(default_factory=dict)
    mock: bool = False
    # As reported by Ado Pay; blank when the reply does not say.
    currency: str = ''
    merchant: str = ''


def _setting(name: str, default: Any = '') -> Any:
    return getattr(settings, name, default)


def adopay_live_enabled() -> bool:
    if _setting('ADOPAY_FORCE_MOCK', False):
        return False
    return bool(_setting('ADOPAY_BASE_URL', '') and _setting('ADOPAY_API_KEY', ''))


def merchant_code() -> str:
    return (_setting('ADOPAY_MERCHANT_CODE', '') or '').strip()


def merchant_ids() -> set:
    """DECSI's own merchant identifiers, as configured (code and/or id)."""
    return {
        str(v).strip().lower()
        for v in (_setting('ADOPAY_MERCHANT_CODE', ''), _setting('ADOPAY_MERCHANT_ID', ''))
        if str(v or '').strip()
    }


def currency() -> str:
    return (_setting('ADOPAY_CURRENCY', 'ETB') or 'ETB').strip()


def normalize_phone(raw: str) -> str:
    """Ethiopian mobile → 2519XXXXXXXX / 2517XXXXXXXX. Returns '' when invalid."""
    digits = re.sub(r'\D', '', raw or '')
    if digits.startswith('251'):
        digits = digits[3:]
    elif digits.startswith('0'):
        digits = digits[1:]
    if len(digits) == 9 and digits[0] in '79':
        return '251' + digits
    return ''


def normalize_status(value: Any) -> str:
    text = str(value or '').strip().lower()
    if text in _PAID:
        return STATUS_PAID
    if text in _FAILED:
        return STATUS_FAILED
    # Unknown wording is never treated as paid: keep it pending for a re-check.
    return STATUS_PENDING


def _url(path_setting: str, **kwargs) -> str:
    base = (_setting('ADOPAY_BASE_URL', '') or '').rstrip('/')
    path = _setting(path_setting, '') or ''
    for key, val in kwargs.items():
        path = path.replace('{' + key + '}', requests.utils.quote(str(val), safe=''))
    return f'{base}/{path.lstrip("/")}'


def _headers() -> Dict[str, str]:
    headers = {
        'Authorization': f'Bearer {_setting("ADOPAY_API_KEY", "")}',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }
    merchant = _setting('ADOPAY_MERCHANT_ID', '')
    if merchant:
        headers['X-Merchant-Id'] = merchant
    return headers


def _payload(data: Any) -> Dict[str, Any]:
    """Unwrap a common {data: {...}} envelope."""
    if not isinstance(data, dict):
        return {}
    inner = data.get('data')
    return inner if isinstance(inner, dict) else data


def _amount(value: Any) -> Optional[Decimal]:
    try:
        return Decimal(str(value)) if value not in (None, '') else None
    except (InvalidOperation, ValueError):
        return None


def _result_from_response(resp, *, default_status: str) -> AdoPayResult:
    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {}
    body = _payload(data)
    status_value = body.get('status') or body.get('payment_status') or body.get('state')
    status = normalize_status(status_value) if status_value else default_status
    if resp.status_code >= 400:
        status = STATUS_FAILED
    message = str(data.get('message') or body.get('message') or '')[:240]
    ref = str(
        body.get('transaction_id') or body.get('reference') or body.get('provider_reference') or '',
    )[:64]
    return AdoPayResult(
        ok=resp.status_code < 400 and status != STATUS_FAILED,
        status=status,
        message=message or (f'Ado Pay HTTP {resp.status_code}' if resp.status_code >= 400 else ''),
        provider_reference=ref,
        amount=_amount(body.get('amount')),
        raw=data if isinstance(data, dict) else {},
        currency=str(body.get('currency') or '').strip()[:3],
        merchant=str(
            body.get('merchant_code') or body.get('merchant_id') or body.get('merchant') or ''
        ).strip()[:64],
    )


def request_payment(*, phone: str, amount: Decimal, tx_ref: str, description: str) -> AdoPayResult:
    """Send a payment prompt to the customer's Ado Pay app."""
    msisdn = normalize_phone(phone)
    if not msisdn:
        return AdoPayResult(ok=False, message='Enter a valid Ethiopian mobile number (09… or 07…).')
    if not adopay_live_enabled():
        return AdoPayResult(
            ok=True,
            status=STATUS_PENDING,
            message='Mock Ado Pay: payment request simulated.',
            provider_reference=f'MOCK-ADO-{tx_ref[-10:]}',
            amount=Decimal(amount),
            raw={'mock': True, 'msisdn': msisdn},
            mock=True,
        )
    body = {
        'amount': f'{Decimal(amount):.2f}',
        'currency': currency(),
        'phone_number': msisdn,
        'reference': tx_ref,
        'description': (description or 'DECSI loan processing fee')[:100],
    }
    callback = (_setting('ADOPAY_CALLBACK_URL', '') or '').strip()
    if callback:
        body['callback_url'] = callback
    try:
        resp = requests.post(
            _url('ADOPAY_REQUEST_PATH'),
            json=body,
            headers=_headers(),
            timeout=_setting('ADOPAY_TIMEOUT', 20),
        )
    except requests.RequestException as exc:
        logger.warning('Ado Pay request_payment network error: %s', exc)
        return AdoPayResult(ok=False, message='Could not reach Ado Pay. Try again in a moment.')
    return _result_from_response(resp, default_status=STATUS_PENDING)


def check_status(tx_ref: str) -> AdoPayResult:
    """Status of a pushed request. Mock mode treats the customer as having approved."""
    if not adopay_live_enabled():
        return AdoPayResult(
            ok=True,
            status=STATUS_PAID,
            message='Mock Ado Pay: customer approved.',
            provider_reference=f'MOCK-ADO-{tx_ref[-10:]}',
            raw={'mock': True},
            mock=True,
        )
    try:
        resp = requests.get(
            _url('ADOPAY_STATUS_PATH', tx_ref=tx_ref),
            headers=_headers(),
            timeout=_setting('ADOPAY_TIMEOUT', 20),
        )
    except requests.RequestException as exc:
        logger.warning('Ado Pay check_status network error: %s', exc)
        return AdoPayResult(ok=False, status=STATUS_PENDING, message='Could not reach Ado Pay.')
    return _result_from_response(resp, default_status=STATUS_PENDING)


def lookup_reference(reference: str) -> AdoPayResult:
    """Look up a transaction the customer paid to DECSI's merchant code.

    Mock mode: any reference is paid unless it starts with FAIL (for testing).
    The caller must still compare the amount with the fee due.
    """
    reference = (reference or '').strip()
    if not reference:
        return AdoPayResult(ok=False, message='Enter the Ado Pay transaction reference.')
    if not adopay_live_enabled():
        if reference.upper().startswith('FAIL'):
            return AdoPayResult(ok=False, message='Mock Ado Pay: transaction not found.', mock=True)
        return AdoPayResult(
            ok=True,
            status=STATUS_PAID,
            message='Mock Ado Pay: reference accepted.',
            provider_reference=reference[:64],
            amount=None,  # mock: caller treats unknown amount as matching
            raw={'mock': True},
            mock=True,
        )
    try:
        resp = requests.get(
            _url('ADOPAY_LOOKUP_PATH', reference=reference),
            headers=_headers(),
            timeout=_setting('ADOPAY_TIMEOUT', 20),
        )
    except requests.RequestException as exc:
        logger.warning('Ado Pay lookup_reference network error: %s', exc)
        return AdoPayResult(ok=False, status=STATUS_PENDING, message='Could not reach Ado Pay.')
    result = _result_from_response(resp, default_status=STATUS_FAILED)
    if not result.provider_reference:
        result.provider_reference = reference[:64]
    return result


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    """HMAC-SHA256(body, ADOPAY_WEBHOOK_SECRET), hex. No secret configured = not verified."""
    secret = (_setting('ADOPAY_WEBHOOK_SECRET', '') or '').encode('utf-8')
    if not secret or not signature:
        return False
    expected = hmac.new(secret, raw_body or b'', hashlib.sha256).hexdigest()
    candidate = signature.strip()
    if candidate.lower().startswith('sha256='):
        candidate = candidate[7:]
    return hmac.compare_digest(expected, candidate.lower())
