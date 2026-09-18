"""Offline Fayda National ID (FIN) catalog — aligned with mock CBS customers.

Demo FINs (12 digits). Last four digits match the DECSI customer number:

  214365870041  Tekeste Jigar Meles     (CBS 2000050041)
  214365870042  Samrawit Berhe Gebre    (CBS 2000050042)
  …

OTP in mock / UAT: 123456
Not found: 000000000000
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from loans.services.mock_customers import (
    SAMPLE_CUSTOMER_ID,
    build_mock_party_body,
    list_mock_customer_ids,
)

SAMPLE_FIN = '214365870041'
SAMRAWIT_FIN = '214365870042'
MISSING_FIN = '000000000000'
MOCK_OTP = '123456'


def fin_for_customer_number(customer_number: str) -> str:
    digits = ''.join(ch for ch in str(customer_number or '') if ch.isdigit())
    return '21436587' + digits[-4:].zfill(4)


def customer_number_for_fin(fin: str) -> str:
    digits = ''.join(ch for ch in str(fin or '') if ch.isdigit())
    if len(digits) >= 4:
        return '200005' + digits[-4:]
    return ''


def _split_ethiopian_name(name: str) -> tuple:
    parts = [p for p in (name or '').split() if p]
    first = parts[0] if parts else ''
    father = parts[1] if len(parts) > 1 else ''
    grandfather = parts[2] if len(parts) > 2 else ''
    return first, father, grandfather


def _iso_dob(raw: str) -> str:
    digits = ''.join(ch for ch in str(raw or '') if ch.isdigit())
    if len(digits) == 8:
        return f'{digits[0:4]}-{digits[4:6]}-{digits[6:8]}'
    return str(raw or '').strip()


def mock_kyc_body_for_customer(customer_number: str) -> Optional[Dict[str, Any]]:
    cid = (customer_number or '').strip()
    body = build_mock_party_body(cid)
    if not body:
        return None
    name = str(body.get('name') or '').strip()
    first, father, grandfather = _split_ethiopian_name(name)
    phone = str(body.get('phoneNumber') or body.get('sms') or '').strip()
    return {
        'individualId': fin_for_customer_number(cid),
        'name': name,
        'givenName': first,
        'middleName': father,
        'familyName': grandfather,
        'gender': body.get('gender') or '',
        'birthdate': _iso_dob(str(body.get('dateOfBirth') or '')),
        'phone': phone,
        'phoneNumber': phone,
        'nationality': 'ET',
        'address': {
            'formatted': ', '.join(
                p for p in (
                    str(body.get('street') or '').strip(),
                    str(body.get('suburbTown') or '').strip(),
                    str(body.get('cityMunicipal') or '').strip(),
                ) if p
            ),
            'region': str(body.get('suburbTown') or '').strip(),
            'locality': str(body.get('street') or '').strip(),
            'country': 'ET',
        },
        'customer_number': cid,
        'provider': 'mock',
    }


def build_mock_kyc_body(fin: str) -> Optional[Dict[str, Any]]:
    digits = ''.join(ch for ch in str(fin or '') if ch.isdigit())
    if not digits or digits in (MISSING_FIN, '0'):
        return None
    cid = customer_number_for_fin(digits)
    if cid in set(list_mock_customer_ids()):
        return mock_kyc_body_for_customer(cid)
    # Unknown FIN — no generic person (unlike CBS). Officers must use a catalog FIN in mock.
    return None


def list_mock_fins() -> list:
    return [fin_for_customer_number(cid) for cid in list_mock_customer_ids()]
