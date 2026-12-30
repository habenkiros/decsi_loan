"""Qualified electronic signature (PKI) hook for loan agreements.

DECSI has not chosen a certificate authority or e-sign vendor yet, so branch pad
signing and remote SMS OTP stay the signing methods in use. This module is the
place a vendor plugs in:

- ESIGN_QUALIFIED_PROVIDER = ''      → off (default). Pad and OTP only.
- ESIGN_QUALIFIED_PROVIDER = 'mock'  → test provider for local / demo. Not legally qualified;
                                        the go-live check blocks it in production.
- A real vendor: subclass QualifiedSignProvider, add it to PROVIDERS, set its key.

Flow: staff start a qualified signature for one role → the provider sends the signer to
its own page or app (smart card, mobile ID) → the provider calls back → we check the
agreement text did not change and save a pki_qualified signature with certificate details.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.core.files.base import ContentFile
from django.utils import timezone

STATE_SALT = 'loans.esign.qualified'
STATE_MAX_AGE = 30 * 60  # seconds a started signature stays valid


@dataclass
class QualifiedSignResult:
    ok: bool
    message: str = ''
    certificate_serial: str = ''
    issuer: str = ''
    subject_name: str = ''
    signature_value: str = ''
    timestamp_token: str = ''
    provider_ref: str = ''
    signed_content_hash: str = ''
    raw: Dict[str, Any] = field(default_factory=dict)


class QualifiedSignProvider:
    key = ''
    label = ''
    is_test = False

    def start(self, *, agreement, role: str, signer_name: str, signer_id_number: str,
              callback_url: str, state: str) -> str:
        """Return the URL to send the signer to. The provider must return to callback_url?state=..."""
        raise NotImplementedError

    def complete(self, *, agreement, params: Dict[str, str]) -> QualifiedSignResult:
        """Check the provider's answer on the callback and return certificate details."""
        raise NotImplementedError


class MockQualifiedProvider(QualifiedSignProvider):
    """Stands in for a CA during development. Signs the content hash with an HMAC — not a real certificate."""

    key = 'mock'
    label = 'Test signing service (not legally qualified)'
    is_test = True

    def _sig(self, content_hash: str, ref: str) -> str:
        return hmac.new(settings.SECRET_KEY.encode(), f'{content_hash}:{ref}'.encode(), hashlib.sha256).hexdigest()

    def start(self, *, agreement, role, signer_name, signer_id_number, callback_url, state):
        ref = secrets.token_hex(8)
        return f'{callback_url}?{urlencode({"state": state, "ref": ref, "sig": self._sig(agreement.content_hash, ref)})}'

    def complete(self, *, agreement, params):
        ref = (params.get('ref') or '').strip()
        sig = (params.get('sig') or '').strip()
        if not ref or not hmac.compare_digest(sig, self._sig(agreement.content_hash, ref)):
            return QualifiedSignResult(ok=False, message='The signing service answer could not be verified.')
        return QualifiedSignResult(
            ok=True,
            certificate_serial=f'MOCK-{ref.upper()}',
            issuer='Loan Hub test CA (not qualified)',
            signature_value=sig,
            timestamp_token=timezone.now().isoformat(),
            provider_ref=ref,
            signed_content_hash=agreement.content_hash,
            message='Signed with the test signing service.',
        )


PROVIDERS = {MockQualifiedProvider.key: MockQualifiedProvider}


def provider_key() -> str:
    return (getattr(settings, 'ESIGN_QUALIFIED_PROVIDER', '') or '').strip().lower()


def get_provider() -> Optional[QualifiedSignProvider]:
    cls = PROVIDERS.get(provider_key())
    return cls() if cls else None


def qualified_status() -> Dict[str, Any]:
    key = provider_key()
    provider = get_provider()
    return {
        'enabled': provider is not None,
        'key': key,
        'label': provider.label if provider else '',
        'is_test': bool(provider and provider.is_test),
        'unknown': bool(key) and provider is None,
    }


# --------------------------------------------------------------------------- state

def make_state(agreement, *, role: str, signer_name: str, signer_id_number: str, user_id: Optional[int],
               guarantor_id: Optional[int] = None) -> str:
    return signing.dumps({
        'a': agreement.pk, 'h': agreement.content_hash, 'r': role,
        'n': signer_name[:255], 'i': signer_id_number[:80], 'u': user_id, 'g': guarantor_id,
    }, salt=STATE_SALT)


def read_state(state: str) -> Dict[str, Any]:
    try:
        return signing.loads(state or '', salt=STATE_SALT, max_age=STATE_MAX_AGE)
    except signing.SignatureExpired:
        raise ValueError('The signing session expired. Start the qualified signature again.')
    except signing.BadSignature:
        raise ValueError('Invalid signing session.')


# --------------------------------------------------------------------------- start / record

def _check_role(agreement, role: str) -> None:
    from loans.models import LoanAgreement, LoanAgreementSignature

    if agreement.status == LoanAgreement.STATUS_VOID:
        raise ValueError('This agreement was voided — generate a new one.')
    required = {
        LoanAgreementSignature.ROLE_BORROWER: agreement.require_borrower,
        LoanAgreementSignature.ROLE_GUARANTOR: agreement.require_guarantor,
        LoanAgreementSignature.ROLE_OFFICER: agreement.require_officer,
        LoanAgreementSignature.ROLE_BRANCH_MANAGER: agreement.require_branch_manager,
    }
    if not required.get(role):
        raise ValueError('This signer role is not required on this agreement.')


def start_qualified_signature(agreement, *, role: str, signer_name: str, signer_id_number: str,
                              callback_url: str, user=None,
                              guarantor_id: Optional[int] = None) -> Tuple[str, QualifiedSignProvider]:
    from loans.agreement_signing import hash_body, resolve_signer_guarantor

    provider = get_provider()
    if provider is None:
        raise ValueError('Qualified e-signature is not set up. Use the signature pad or SMS OTP.')
    _check_role(agreement, role)
    if agreement.content_hash != hash_body(agreement.body_text):
        raise ValueError('Agreement text hash mismatch — regenerate the agreement.')
    guarantor = resolve_signer_guarantor(agreement, role, guarantor_id)
    name = (signer_name or '').strip() or (guarantor.full_name if guarantor else '')
    if len(name) < 2:
        raise ValueError('Enter the full name of the person signing.')
    state = make_state(agreement, role=role, signer_name=name, signer_id_number=(signer_id_number or '').strip(),
                       user_id=getattr(user, 'pk', None), guarantor_id=guarantor.pk if guarantor else None)
    url = provider.start(agreement=agreement, role=role, signer_name=name,
                         signer_id_number=signer_id_number or '', callback_url=callback_url, state=state)
    return url, provider


def complete_qualified_signature(agreement, *, params: Dict[str, str], request=None, user=None):
    """Verify the provider callback and save the signature. Returns the LoanAgreementSignature."""
    from loans.agreement_signing import _client_ip, hash_body, invalidate_previous, resolve_signer_guarantor
    from loans.models import LoanAgreementSignature
    from loans.remote_sign import _PLACEHOLDER_PNG

    data = read_state(params.get('state') or '')
    if data.get('a') != agreement.pk:
        raise ValueError('This signing session belongs to another agreement.')
    if data.get('h') != agreement.content_hash or agreement.content_hash != hash_body(agreement.body_text):
        raise ValueError('Agreement changed after signing started — start again.')
    role = data.get('r') or ''
    _check_role(agreement, role)
    guarantor = resolve_signer_guarantor(agreement, role, data.get('g'))
    provider = get_provider()
    if provider is None:
        raise ValueError('Qualified e-signature is not set up.')
    result = provider.complete(agreement=agreement, params=params)
    if not result.ok:
        raise ValueError(result.message or 'The signing service did not confirm the signature.')
    if result.signed_content_hash and result.signed_content_hash != agreement.content_hash:
        raise ValueError('The signed document does not match this agreement.')
    if agreement.signatures.filter(
        role=role, is_valid=True, signature_method=LoanAgreementSignature.METHOD_PKI_QUALIFIED,
        pki_provider_ref=result.provider_ref,
    ).exists():
        raise ValueError('This signature was already saved.')

    invalidate_previous(agreement, role, guarantor)
    sig = LoanAgreementSignature(
        agreement=agreement,
        role=role,
        guarantor=guarantor,
        signer_name=data.get('n') or '',
        typed_name=data.get('n') or '',
        signer_id_number=data.get('i') or '',
        declaration_accepted=True,
        signer_user=user if getattr(user, 'is_authenticated', False) else None,
        signature_method=LoanAgreementSignature.METHOD_PKI_QUALIFIED,
        signature_image_sha256=hashlib.sha256(_PLACEHOLDER_PNG).hexdigest(),
        content_hash_at_sign=agreement.content_hash,
        pki_certificate_serial=result.certificate_serial[:128],
        pki_issuer=result.issuer[:255],
        pki_provider=provider.key,
        pki_provider_ref=result.provider_ref[:128],
        pki_signature_value=result.signature_value,
        pki_timestamp_token=result.timestamp_token,
        ip_address=_client_ip(request) if request is not None else None,
        user_agent=((request.META.get('HTTP_USER_AGENT') if request is not None else '') or '')[:512],
        notes=(f'Qualified e-sign via {provider.label}')[:255],
        is_valid=True,
    )
    filename = f'agr{agreement.pk}_{role}_pki_{timezone.now().strftime("%Y%m%d%H%M%S")}.png'
    sig.signature_image.save(filename, ContentFile(_PLACEHOLDER_PNG), save=False)
    sig.save()
    agreement.refresh_status()
    return sig
