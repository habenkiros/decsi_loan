"""Remote OTP agreement signing (SMS link + 6-digit code)."""

from __future__ import annotations

import base64
import secrets
from datetime import timedelta
from typing import Optional, Tuple

from django.contrib.auth.hashers import check_password, make_password
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

OTP_MINUTES = 30

# Minimal 1×1 PNG placeholder when no pad drawing (remote OTP).
_PLACEHOLDER_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
)


def _client_ip(request) -> Optional[str]:
    if request is None:
        return None
    forwarded = (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
    return forwarded or request.META.get('REMOTE_ADDR')


def _signer_language(agreement) -> str:
    """The borrower's Digital Apply language when the loan came online; else the customer default."""
    try:
        from applicant_portal.notify import linked_online_application
        app = linked_online_application(agreement.loan_request)
        if app and app.applicant_id:
            return app.applicant.preferred_language
    except Exception:
        pass
    return ''


def issue_remote_sign_challenge(
    agreement,
    *,
    role: str,
    signer_name: str,
    signer_phone: str,
    signer_id_number: str = '',
    created_by=None,
    request=None,
    guarantor_id: Optional[int] = None,
) -> Tuple[object, str, str]:
    """
    Create challenge + send OTP SMS.
    Returns (challenge, raw_otp, public_url_path).
    """
    from loans.agreement_signing import hash_body, resolve_signer_guarantor
    from loans.models import LoanAgreement, LoanAgreementRemoteChallenge, LoanAgreementSignature
    from applicant_portal.notify import deliver_sms

    if agreement.status == LoanAgreement.STATUS_VOID:
        raise ValueError(_('This agreement was voided — generate a new one.'))
    if agreement.content_hash != hash_body(agreement.body_text):
        raise ValueError(_('Agreement text hash mismatch — regenerate the agreement.'))

    valid_roles = {c[0] for c in LoanAgreementSignature.ROLE_CHOICES}
    if role not in valid_roles:
        raise ValueError(_('Invalid signer role.'))

    required_map = {
        LoanAgreementSignature.ROLE_BORROWER: agreement.require_borrower,
        LoanAgreementSignature.ROLE_GUARANTOR: agreement.require_guarantor,
        LoanAgreementSignature.ROLE_OFFICER: agreement.require_officer,
        LoanAgreementSignature.ROLE_BRANCH_MANAGER: agreement.require_branch_manager,
    }
    if not required_map.get(role):
        raise ValueError(_('This signer role is not required on this agreement.'))

    guarantor = resolve_signer_guarantor(agreement, role, guarantor_id)
    name = (signer_name or '').strip() or (guarantor.full_name if guarantor else '')
    phone = (signer_phone or '').strip() or (guarantor.phone_number if guarantor else '')
    if len(name) < 2:
        raise ValueError(_('Enter the full name of the person signing.'))
    if len(phone) < 9:
        raise ValueError(_('Enter a mobile number for the OTP SMS.'))

    id_no = (signer_id_number or '').strip()
    if role in (
        LoanAgreementSignature.ROLE_BORROWER,
        LoanAgreementSignature.ROLE_GUARANTOR,
    ) and len(id_no) < 3:
        raise ValueError(_('Record the borrower’s / guarantor’s ID number.'))

    # Invalidate open challenges for the same slot
    LoanAgreementRemoteChallenge.objects.filter(
        agreement=agreement, role=role, guarantor=guarantor, consumed_at__isnull=True,
    ).update(consumed_at=timezone.now())

    code = f'{secrets.randbelow(1_000_000):06d}'
    token = secrets.token_urlsafe(24)
    challenge = LoanAgreementRemoteChallenge.objects.create(
        agreement=agreement,
        role=role,
        guarantor=guarantor,
        token=token,
        otp_hash=make_password(code),
        signer_name=name[:255],
        signer_phone=phone[:30],
        signer_id_number=id_no[:80],
        content_hash=agreement.content_hash,
        expires_at=timezone.now() + timedelta(minutes=OTP_MINUTES),
        created_by=created_by,
        request_ip=_client_ip(request),
    )
    path = reverse('remote_agreement_sign', args=[token])
    from applicant_portal.language import customer_language

    with customer_language(_signer_language(agreement)):
        body = _(
            'DECSI loan agreement OTP: %(code)s. '
            'Valid %(minutes)s min. Open the sign link from your officer to finish.'
        ) % {'code': code, 'minutes': OTP_MINUTES}
    deliver_sms(phone, body, subject='Agreement OTP')
    return challenge, code, path


def complete_remote_sign(
    challenge,
    *,
    otp: str,
    declaration_accepted: bool,
    request=None,
) -> object:
    """Verify OTP and record a remote_otp signature bound to content_hash."""
    from loans.agreement_signing import hash_body
    from loans.models import LoanAgreement, LoanAgreementSignature

    if challenge.consumed_at:
        raise ValueError(_('This sign link was already used.'))
    if challenge.expires_at <= timezone.now():
        raise ValueError(_('This OTP has expired. Ask the branch to send a new link.'))
    if not declaration_accepted:
        raise ValueError(_('You must confirm you have read the agreement and intend to be bound.'))
    if not check_password((otp or '').strip(), challenge.otp_hash):
        raise ValueError(_('Incorrect OTP. Check the SMS and try again.'))

    agreement = challenge.agreement
    if agreement.status == LoanAgreement.STATUS_VOID:
        raise ValueError(_('This agreement was voided.'))
    if agreement.content_hash != challenge.content_hash:
        raise ValueError(_('Agreement changed after the OTP was sent — request a new link.'))
    if agreement.content_hash != hash_body(agreement.body_text):
        raise ValueError(_('Agreement text hash mismatch — contact the branch.'))

    from loans.agreement_signing import invalidate_previous, per_guarantor

    guarantor = challenge.guarantor if per_guarantor(agreement) else None
    if per_guarantor(agreement) and challenge.role == LoanAgreementSignature.ROLE_GUARANTOR and guarantor is None:
        raise ValueError(_('This sign link is no longer valid. Ask the branch to send a new link.'))
    invalidate_previous(agreement, challenge.role, guarantor)

    import hashlib
    image_sha = hashlib.sha256(_PLACEHOLDER_PNG).hexdigest()
    sig = LoanAgreementSignature(
        agreement=agreement,
        role=challenge.role,
        guarantor=guarantor,
        signer_name=challenge.signer_name,
        typed_name=challenge.signer_name,
        signer_id_number=challenge.signer_id_number,
        declaration_accepted=True,
        signer_user=None,
        signature_method=LoanAgreementSignature.METHOD_REMOTE_OTP,
        signature_image_sha256=image_sha,
        content_hash_at_sign=agreement.content_hash,
        ip_address=_client_ip(request),
        user_agent=((request.META.get('HTTP_USER_AGENT') if request else '') or '')[:512],
        notes='Remote OTP acceptance',
        is_valid=True,
    )
    filename = f'agr{agreement.pk}_{challenge.role}_otp_{timezone.now().strftime("%Y%m%d%H%M%S")}.png'
    sig.signature_image.save(filename, ContentFile(_PLACEHOLDER_PNG), save=False)
    sig.save()

    challenge.consumed_at = timezone.now()
    challenge.save(update_fields=['consumed_at'])
    LoanAgreementRemoteChallenge = challenge.__class__
    LoanAgreementRemoteChallenge.objects.filter(
        agreement=agreement, role=challenge.role, guarantor=challenge.guarantor, consumed_at__isnull=True,
    ).exclude(pk=challenge.pk).update(consumed_at=timezone.now())

    agreement.refresh_status()
    return sig
