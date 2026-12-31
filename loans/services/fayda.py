"""Fayda National ID eKYC — staff intake, Digital Apply, and Sheet 1.

Ethiopia's Fayda Identification Number (FIN) is a 12-digit national ID.
Live path is a partner eKYC gateway (REST) or MOSIP-style OTP eKYC after
NIDP relying-party onboarding (VeriFayda / eSignet). Until FAYDA_BASE_URL
is set, a deterministic mock catalog is used (same people as mock CBS).

  GET  {FAYDA_BASE_URL}{FAYDA_EKYC_PATH}   path may include {fin}
  POST {FAYDA_BASE_URL}{FAYDA_OTP_SEND_PATH}
  POST {FAYDA_BASE_URL}{FAYDA_OTP_VERIFY_PATH}
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from loans.services.mock_fayda import (
    MOCK_OTP,
    SAMPLE_FIN,
    build_mock_kyc_body,
)

logger = logging.getLogger(__name__)

SESSION_KEY = 'fayda_kyc_verified'
OTP_CACHE_PREFIX = 'fayda_otp:'
OTP_TTL_SECONDS = 300
SESSION_TTL_MINUTES = 30

STATUS_NONE = 'none'
STATUS_PENDING = 'pending'
STATUS_VERIFIED = 'verified'
STATUS_FAILED = 'failed'
STATUS_MISMATCH = 'mismatch'


def _digits_only(value: str) -> str:
    return ''.join(ch for ch in str(value or '') if ch.isdigit())


def normalize_fin(value: str) -> str:
    return _digits_only(value)


def validate_fin(value: str) -> str:
    """Return a 12–16 digit FIN or raise ValueError."""
    fin = normalize_fin(value)
    if len(fin) < 12 or len(fin) > 16:
        raise ValueError('Enter a valid Fayda ID (12-digit FIN).')
    return fin


def _front():
    from frontlink.roles import is_front

    return is_front()


def fayda_api_is_live() -> bool:
    if _front():
        from frontlink.remote import capability

        return bool(capability('fayda_live'))
    base = (getattr(settings, 'FAYDA_BASE_URL', None) or '').strip()
    force_mock = getattr(settings, 'FAYDA_FORCE_MOCK', False)
    enabled = getattr(settings, 'FAYDA_ENABLED', True)
    return bool(enabled and base) and not force_mock


def fayda_otp_required() -> bool:
    """Live eKYC should challenge OTP unless the partner gateway allows lookup."""
    if _front():
        from frontlink.remote import capability

        return bool(capability('fayda_otp_required'))
    if getattr(settings, 'FAYDA_REQUIRE_OTP', None) is True:
        return True
    if getattr(settings, 'FAYDA_REQUIRE_OTP', None) is False:
        return False
    if getattr(settings, 'FAYDA_ALLOW_LOOKUP_WITHOUT_OTP', False):
        return False
    return fayda_api_is_live()


def profile_data_source(profile: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not profile:
        return {'code': 'none', 'label': 'No Fayda record', 'tone': 'muted'}
    provider = (profile.get('provider') or '').strip().lower()
    if provider in ('fayda', 'nidp', 'esignet', 'live'):
        return {'code': 'live', 'label': 'Live Fayda eKYC', 'tone': 'ok'}
    if provider in ('mock_fallback',) or profile.get('live_attempted'):
        return {
            'code': 'fallback',
            'label': 'Mock — live Fayda failed',
            'tone': 'warn',
        }
    return {'code': 'mock', 'label': 'Demo Fayda ID', 'tone': 'muted'}


def _normalize_et_mobile(raw_phone: str) -> str:
    digits = _digits_only(raw_phone)
    if not digits:
        return ''
    if digits.startswith('251') and len(digits) >= 12:
        digits = digits[3:]
    if len(digits) == 9 and digits[0] in ('9', '7'):
        return '0' + digits
    if len(digits) == 10 and digits[0] == '0' and digits[1] in ('9', '7'):
        return digits
    return digits


def mask_phone(phone: str) -> str:
    digits = _digits_only(phone)
    if len(digits) < 6:
        return '•••'
    return digits[:2] + '****' + digits[-3:]


def parse_dob(raw: str) -> Optional[date]:
    s = str(raw or '').strip()
    if not s:
        return None
    digits = _digits_only(s)
    for fmt, src in (
        ('%Y-%m-%d', s[:10]),
        ('%Y/%m/%d', s[:10]),
        ('%d-%m-%Y', s[:10]),
        ('%d/%m/%Y', s[:10]),
        ('%Y%m%d', digits[:8] if len(digits) >= 8 else ''),
    ):
        if not src:
            continue
        try:
            return datetime.strptime(src, fmt).date()
        except ValueError:
            continue
    return None


def age_from_dob(raw: str) -> str:
    dob = parse_dob(raw)
    if not dob:
        return ''
    today = date.today()
    years = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    if years < 0 or years > 120:
        return ''
    return str(years)


def _pick_lang_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and value:
        eng = next(
            (x.get('value') for x in value if isinstance(x, dict) and str(x.get('language') or '').lower().startswith('en')),
            '',
        )
        if eng:
            return str(eng).strip()
        first = value[0]
        if isinstance(first, dict):
            return str(first.get('value') or '').strip()
        return str(first).strip()
    if isinstance(value, dict):
        return str(value.get('value') or value.get('eng') or value.get('en') or '').strip()
    return ''


def _build_address(raw: Dict[str, Any]) -> str:
    addr = raw.get('address')
    if isinstance(addr, str) and addr.strip():
        return addr.strip()
    if isinstance(addr, dict):
        formatted = str(addr.get('formatted') or '').strip()
        if formatted:
            return formatted
        parts = [
            addr.get('street_address') or addr.get('street'),
            addr.get('locality') or addr.get('woreda') or addr.get('kebele'),
            addr.get('region') or addr.get('zone'),
            addr.get('country'),
        ]
        out = []
        for p in parts:
            s = str(p or '').strip()
            if s and s.upper() not in ('NULL', 'NONE', 'ET') and s not in out:
                out.append(s)
        if out:
            return ', '.join(out)
    parts = []
    for key in (
        'fullAddress', 'addressLine1', 'street', 'kebele', 'woreda',
        'zone', 'region', 'home_address',
    ):
        val = _pick_lang_value(raw.get(key)) if not isinstance(raw.get(key), str) else str(raw.get(key) or '').strip()
        if val and val.upper() not in ('NULL', 'NONE', 'N/A') and val not in parts:
            parts.append(val)
    return ', '.join(parts)


def _split_name(name: str) -> Tuple[str, str, str]:
    parts = [p for p in (name or '').split() if p]
    return (
        parts[0] if parts else '',
        parts[1] if len(parts) > 1 else '',
        parts[2] if len(parts) > 2 else '',
    )


def normalize_kyc_profile(raw: Dict[str, Any], *, fin: str = '') -> Dict[str, Any]:
    """Normalize MOSIP / eSignet / partner-gateway payloads into a stable KYC dict."""
    if not raw:
        return {}
    identity = raw.get('identity') if isinstance(raw.get('identity'), dict) else raw
    if not isinstance(identity, dict):
        identity = raw

    fin = str(
        identity.get('individualId')
        or identity.get('individual_id')
        or identity.get('fin')
        or identity.get('fan')
        or identity.get('uin')
        or raw.get('individualId')
        or fin
        or ''
    ).strip()
    fin = normalize_fin(fin)

    name = _pick_lang_value(identity.get('name')) or str(
        identity.get('fullName') or identity.get('full_name') or ''
    ).strip()
    given = _pick_lang_value(identity.get('givenName') or identity.get('firstName'))
    middle = _pick_lang_value(identity.get('middleName') or identity.get('fatherName'))
    family = _pick_lang_value(identity.get('familyName') or identity.get('lastName') or identity.get('grandfatherName'))
    if not name:
        name = ' '.join(p for p in (given, middle, family) if p).strip()
    if name and not (given or middle or family):
        given, middle, family = _split_name(name)

    phone_raw = (
        identity.get('phone')
        or identity.get('phoneNumber')
        or identity.get('phone_number')
        or identity.get('mobile')
        or ''
    )
    phone = _normalize_et_mobile(str(_pick_lang_value(phone_raw) or phone_raw))
    gender = _pick_lang_value(identity.get('gender')) or str(identity.get('gender') or '').strip()
    dob = str(
        identity.get('birthdate')
        or identity.get('dateOfBirth')
        or identity.get('dob')
        or identity.get('date_of_birth')
        or ''
    ).strip()
    if _digits_only(dob) == dob and len(_digits_only(dob)) == 8:
        dob = f'{dob[0:4]}-{dob[4:6]}-{dob[6:8]}'
    elif '/' in dob and len(dob) >= 8:
        dob = dob.replace('/', '-')

    address = _build_address(identity) or _build_address(raw)
    nationality = str(
        identity.get('nationality') or identity.get('residenceStatus') or 'ET'
    ).strip() or 'ET'

    addr_obj = identity.get('address') if isinstance(identity.get('address'), dict) else {}
    photo = identity.get('picture') or identity.get('photo') or identity.get('face') or ''
    has_photo = bool(str(photo).strip()) and str(photo).strip().lower() not in ('null', 'none')

    profile = {
        'fin': fin,
        'name': name,
        'name_am': _pick_lang_value(
            next((identity.get(k) for k in ('name#am', 'fullNameAmh') if identity.get(k)), None)
        ),
        'given_name': given,
        'father_name': middle,
        'grandfather_name': family,
        'gender': gender,
        'date_of_birth': dob,
        'age': age_from_dob(dob) or str(identity.get('age') or '').strip(),
        'phone_number': phone,
        'nationality': nationality,
        'home_address': address,
        'region': str(addr_obj.get('region') or identity.get('region') or '').strip(),
        'woreda': str(addr_obj.get('locality') or identity.get('woreda') or '').strip(),
        'kebele': str(identity.get('kebele') or '').strip(),
        'has_photo': has_photo,
        'customer_number': str(identity.get('customer_number') or raw.get('customer_number') or '').strip(),
        'provider': raw.get('provider') or identity.get('provider') or 'fayda',
        'verified': True,
    }
    ds = profile_data_source(profile)
    profile['data_source'] = ds
    return profile if profile.get('name') or profile.get('fin') else {}


def compact_kyc_profile(profile: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Staff-safe subset (no photo blob)."""
    if not profile:
        return {}
    out: Dict[str, str] = {}
    key_order = (
        ('fin', 'Fayda FIN'),
        ('name', 'Name'),
        ('name_am', 'Name (Amharic)'),
        ('gender', 'Gender'),
        ('date_of_birth', 'Date of birth'),
        ('age', 'Age'),
        ('phone_number', 'Phone'),
        ('home_address', 'Address'),
        ('father_name', 'Father'),
        ('grandfather_name', 'Grandfather'),
        ('nationality', 'Nationality'),
        ('region', 'Region'),
        ('customer_number', 'CBS customer no.'),
        ('provider', 'Source'),
    )
    for key, _label in key_order:
        val = profile.get(key)
        if val is None or val == '':
            continue
        s = str(val).strip()
        if not s or s.upper() in ('NULL', 'NONE', 'N/A'):
            continue
        out[key] = s[:500]
    if profile.get('has_photo'):
        out['has_photo'] = 'yes'
    ds = profile.get('data_source')
    if isinstance(ds, dict) and ds.get('label'):
        out['data_source_label'] = str(ds['label'])[:120]
        if ds.get('code'):
            out['data_source_code'] = str(ds['code'])[:40]
    elif profile.get('provider'):
        meta = profile_data_source(profile)
        out['data_source_label'] = meta['label']
        out['data_source_code'] = meta['code']
    if profile.get('verified_at'):
        out['verified_at'] = str(profile['verified_at'])[:40]
    out['verified'] = 'true' if profile.get('verified') else 'false'
    return out


def mock_fetch_kyc(fin: str) -> Optional[Dict[str, Any]]:
    try:
        fin = validate_fin(fin)
    except ValueError:
        return None
    body = build_mock_kyc_body(fin)
    if not body:
        return None
    profile = normalize_kyc_profile(body, fin=fin)
    profile['provider'] = 'mock'
    profile['data_source'] = profile_data_source(profile)
    return profile


def _auth_headers() -> Dict[str, str]:
    headers = {'Accept': 'application/json'}
    api_key = (getattr(settings, 'FAYDA_API_KEY', '') or '').strip()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
        headers['X-API-Key'] = api_key
    partner = (getattr(settings, 'FAYDA_PARTNER_ID', '') or '').strip()
    if partner:
        headers['X-Partner-Id'] = partner
    client_id = (getattr(settings, 'FAYDA_CLIENT_ID', '') or '').strip()
    if client_id:
        headers['X-Client-Id'] = client_id
    return headers


def live_fetch_kyc(fin: str, *, otp: str = '') -> Optional[Dict[str, Any]]:
    """Partner-gateway eKYC. MOSIP encrypted IDA is out of scope here."""
    base = (getattr(settings, 'FAYDA_BASE_URL', None) or '').rstrip('/')
    if not base:
        return None
    try:
        fin = validate_fin(fin)
    except ValueError:
        return None
    timeout = getattr(settings, 'FAYDA_TIMEOUT', 12)
    path = getattr(settings, 'FAYDA_EKYC_PATH', '/ekyc/{fin}') or '/ekyc/{fin}'
    url = f'{base}{path.format(fin=fin)}'
    payload = {'individualId': fin, 'fin': fin}
    if otp:
        payload['otp'] = otp.strip()
    try:
        if (getattr(settings, 'FAYDA_EKYC_METHOD', 'GET') or 'GET').upper() == 'POST':
            response = requests.post(url, json=payload, timeout=timeout, headers=_auth_headers())
        else:
            response = requests.get(url, params=payload if otp else None, timeout=timeout, headers=_auth_headers())
    except requests.RequestException as exc:
        logger.warning('Fayda eKYC failed for FIN …%s: %s', fin[-4:], exc)
        return None
    if response.status_code != 200:
        logger.info('Fayda eKYC HTTP %s for FIN …%s', response.status_code, fin[-4:])
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    body = data.get('identity') or data.get('kyc') or data.get('data') or data.get('userinfo') or data
    if isinstance(body, list):
        body = body[0] if body else {}
    if not isinstance(body, dict):
        return None
    status = str(data.get('status') or data.get('responseStatus') or '').lower()
    if status in ('error', 'fail', 'failed', 'not_found'):
        return None
    profile = normalize_kyc_profile(body, fin=fin)
    if not profile:
        profile = normalize_kyc_profile(data, fin=fin)
    if not profile:
        return None
    profile['provider'] = 'fayda'
    profile['data_source'] = profile_data_source(profile)
    return profile


def fetch_kyc(fin: str, *, otp: str = '') -> Optional[Dict[str, Any]]:
    """Lookup KYC. Live when FAYDA_BASE_URL is set; otherwise mock catalog."""
    if _front():
        from frontlink import remote

        try:
            return remote.call('fayda.fetch_kyc', fin=fin, otp=otp) or None
        except remote.CoreUnavailable:
            return None
    enabled = getattr(settings, 'FAYDA_ENABLED', True)
    if not enabled:
        return None
    force_mock = getattr(settings, 'FAYDA_FORCE_MOCK', False)
    base = (getattr(settings, 'FAYDA_BASE_URL', None) or '').strip()
    if base and not force_mock:
        if fayda_otp_required() and not (otp or '').strip():
            return None
        profile = live_fetch_kyc(fin, otp=otp)
        if profile:
            return profile
        if not getattr(settings, 'FAYDA_FALLBACK_MOCK', True):
            return None
        mock = mock_fetch_kyc(fin)
        if mock:
            mock['provider'] = 'mock_fallback'
            mock['live_attempted'] = True
            mock['data_source'] = profile_data_source(mock)
        return mock
    return mock_fetch_kyc(fin)


def _otp_hash(fin: str, otp: str) -> str:
    secret = getattr(settings, 'SECRET_KEY', 'fayda')[:40]
    raw = f'{secret}:{fin}:{otp}'.encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def send_otp(fin: str) -> Tuple[bool, str, Dict[str, Any]]:
    """Send (or mock) OTP to the phone registered on Fayda. Returns (ok, message, extra)."""
    if _front():
        from frontlink import remote

        try:
            ok, msg, extra = remote.call('fayda.send_otp', fin=fin)
        except remote.CoreUnavailable as exc:
            return False, str(exc), {}
        return bool(ok), msg or '', extra or {}
    try:
        fin = validate_fin(fin)
    except ValueError as exc:
        return False, str(exc), {}
    extra: Dict[str, Any] = {'fin': fin, 'otp_required': True}

    if fayda_api_is_live():
        base = (getattr(settings, 'FAYDA_BASE_URL', '') or '').rstrip('/')
        path = getattr(settings, 'FAYDA_OTP_SEND_PATH', '/otp/send') or '/otp/send'
        url = f'{base}{path.format(fin=fin)}'
        timeout = getattr(settings, 'FAYDA_TIMEOUT', 12)
        try:
            response = requests.post(
                url,
                json={'individualId': fin, 'fin': fin, 'otpChannel': ['PHONE']},
                timeout=timeout,
                headers=_auth_headers(),
            )
        except requests.RequestException as exc:
            logger.warning('Fayda OTP send failed for …%s: %s', fin[-4:], exc)
            if getattr(settings, 'FAYDA_FALLBACK_MOCK', True):
                return _mock_send_otp(fin, extra, live_attempted=True)
            return False, 'Could not send Fayda OTP. Try again.', extra
        if response.status_code not in (200, 201, 202):
            if getattr(settings, 'FAYDA_FALLBACK_MOCK', True):
                return _mock_send_otp(fin, extra, live_attempted=True)
            return False, 'Fayda did not accept the OTP request. Check the FIN.', extra
        challenge_id = str(uuid.uuid4())
        cache.set(OTP_CACHE_PREFIX + challenge_id, {'fin': fin, 'live': True}, OTP_TTL_SECONDS)
        extra['challenge_id'] = challenge_id
        extra['masked_phone'] = ''
        try:
            body = response.json()
            extra['masked_phone'] = str((body or {}).get('maskedMobile') or (body or {}).get('masked_phone') or '')
        except ValueError:
            pass
        extra['expires_in'] = OTP_TTL_SECONDS
        return True, 'OTP sent to the mobile registered on Fayda.', extra

    return _mock_send_otp(fin, extra)


def _mock_send_otp(fin: str, extra: Dict[str, Any], *, live_attempted: bool = False) -> Tuple[bool, str, Dict[str, Any]]:
    profile = mock_fetch_kyc(fin)
    if not profile:
        return False, 'Fayda ID not found. Check the 12-digit FIN.', extra
    challenge_id = str(uuid.uuid4())
    otp = str(getattr(settings, 'FAYDA_MOCK_OTP', MOCK_OTP) or MOCK_OTP)
    cache.set(
        OTP_CACHE_PREFIX + challenge_id,
        {'fin': fin, 'otp_hash': _otp_hash(fin, otp), 'live': False},
        OTP_TTL_SECONDS,
    )
    extra.update({
        'challenge_id': challenge_id,
        'masked_phone': mask_phone(profile.get('phone_number') or ''),
        'expires_in': OTP_TTL_SECONDS,
        'demo_otp': otp,
        'live_attempted': live_attempted,
    })
    msg = f'OTP sent to {extra["masked_phone"]} (demo code {otp}).'
    return True, msg, extra


def verify_otp(fin: str, otp: str, *, challenge_id: str = '') -> Tuple[Optional[Dict[str, Any]], str]:
    if _front():
        from frontlink import remote

        try:
            profile, msg = remote.call('fayda.verify_otp', fin=fin, otp=otp, challenge_id=challenge_id)
        except remote.CoreUnavailable as exc:
            return None, str(exc)
        return (profile or None), msg or ''
    try:
        fin = validate_fin(fin)
    except ValueError as exc:
        return None, str(exc)
    otp = (otp or '').strip()
    if len(otp) < 4:
        return None, 'Enter the OTP sent to the Fayda-registered mobile.'

    if fayda_api_is_live():
        profile = live_fetch_kyc(fin, otp=otp)
        if profile:
            profile['verified'] = True
            profile['verified_at'] = timezone.now().isoformat()
            return profile, 'Fayda identity verified.'
        if getattr(settings, 'FAYDA_FALLBACK_MOCK', True):
            mock = _verify_mock_otp(fin, otp, challenge_id)
            if mock:
                mock['provider'] = 'mock_fallback'
                mock['live_attempted'] = True
                mock['data_source'] = profile_data_source(mock)
                return mock, 'Live Fayda OTP failed — demo identity loaded. Confirm before relying on it.'
        return None, 'OTP did not match. Request a new code.'

    profile = _verify_mock_otp(fin, otp, challenge_id)
    if not profile:
        return None, 'OTP did not match. Demo code is 123456.'
    return profile, 'Fayda identity verified (demo).'


def _verify_mock_otp(fin: str, otp: str, challenge_id: str) -> Optional[Dict[str, Any]]:
    expected = str(getattr(settings, 'FAYDA_MOCK_OTP', MOCK_OTP) or MOCK_OTP)
    if challenge_id:
        row = cache.get(OTP_CACHE_PREFIX + challenge_id) or {}
        if row.get('fin') != fin:
            return None
        if row.get('otp_hash') and row['otp_hash'] != _otp_hash(fin, otp):
            return None
    elif otp != expected:
        return None
    profile = mock_fetch_kyc(fin)
    if not profile:
        return None
    profile['verified'] = True
    profile['verified_at'] = timezone.now().isoformat()
    if challenge_id:
        cache.delete(OTP_CACHE_PREFIX + challenge_id)
    return profile


def store_verified_session(request, profile: Dict[str, Any]) -> None:
    compact = compact_kyc_profile(profile)
    compact['verified'] = 'true'
    compact['verified_at'] = profile.get('verified_at') or timezone.now().isoformat()
    request.session[SESSION_KEY] = compact
    request.session.modified = True


def get_verified_session(request, fin: str = '') -> Optional[Dict[str, Any]]:
    row = request.session.get(SESSION_KEY) or {}
    if not isinstance(row, dict) or not row.get('fin'):
        return None
    if fin and normalize_fin(fin) != normalize_fin(row.get('fin') or ''):
        return None
    verified_at = row.get('verified_at') or ''
    if verified_at:
        try:
            when = datetime.fromisoformat(str(verified_at).replace('Z', '+00:00'))
            if timezone.is_naive(when):
                when = timezone.make_aware(when, timezone.get_current_timezone())
            age = timezone.now() - when
            if age.total_seconds() > SESSION_TTL_MINUTES * 60:
                return None
        except (TypeError, ValueError):
            pass
    return row


def public_kyc_fields(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Applicant-safe fields (no raw provider dump)."""
    return {
        'fin': profile.get('fin') or '',
        'name': profile.get('name') or '',
        'phone_number': profile.get('phone_number') or '',
        'gender': profile.get('gender') or '',
        'date_of_birth': profile.get('date_of_birth') or '',
        'age': profile.get('age') or '',
        'home_address': profile.get('home_address') or '',
        'father_name': profile.get('father_name') or '',
        'nationality': profile.get('nationality') or '',
        'provider': profile.get('provider') or '',
        'verified': bool(profile.get('verified')),
    }


def _norm_name(value: str) -> set:
    return {t for t in str(value or '').lower().replace('-', ' ').split() if len(t) > 1}


def compare_fayda_to_cbs(fayda: Optional[Dict[str, Any]], cbs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Flag identity mismatches between Fayda KYC and core banking."""
    if not fayda or not cbs:
        return {'compared': False, 'match': None, 'fields': {}}
    fields = {}
    fayda_names = _norm_name(fayda.get('name') or '')
    cbs_names = _norm_name(cbs.get('name') or '')
    if fayda_names and cbs_names:
        name_ok = bool(fayda_names & cbs_names)
    else:
        name_ok = None
    fields['name'] = {
        'match': name_ok,
        'fayda': fayda.get('name') or '',
        'cbs': cbs.get('name') or '',
    }
    f_phone = _digits_only(fayda.get('phone_number') or '')[-9:]
    c_phone = _digits_only(cbs.get('phone_number') or cbs.get('phone_raw') or '')[-9:]
    phone_ok = bool(f_phone and c_phone and f_phone == c_phone) if (f_phone and c_phone) else None
    fields['phone'] = {
        'match': phone_ok,
        'fayda': fayda.get('phone_number') or '',
        'cbs': cbs.get('phone_number') or '',
    }
    f_dob = str(parse_dob(fayda.get('date_of_birth') or '') or '')
    c_dob = str(parse_dob(cbs.get('date_of_birth') or '') or '')
    dob_ok = bool(f_dob and c_dob and f_dob == c_dob) if (f_dob and c_dob) else None
    fields['date_of_birth'] = {
        'match': dob_ok,
        'fayda': fayda.get('date_of_birth') or '',
        'cbs': cbs.get('date_of_birth') or '',
    }
    active = [k for k, v in fields.items() if v.get('match') is not None]
    match = all(fields[k]['match'] for k in active) if active else None
    return {
        'compared': True,
        'match': match,
        'fields': fields,
        'summary': (
            'Fayda matches core banking'
            if match else
            'Fayda and core banking differ — review before continuing'
            if match is False else
            'Not enough overlapping fields to compare'
        ),
    }


def attach_kyc_to_loan(loan, profile: Optional[Dict[str, Any]]) -> bool:
    compact = compact_kyc_profile(profile)
    if not compact:
        return False
    loan.fayda_fin = (compact.get('fin') or '')[:20]
    loan.fayda_kyc_snapshot = compact
    loan.fayda_status = STATUS_VERIFIED
    loan.fayda_verified_at = timezone.now()
    return True
