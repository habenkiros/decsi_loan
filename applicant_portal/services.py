"""Submit online applications into the core loan queue."""

from __future__ import annotations

from typing import Tuple

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from applicant_portal.security import portal_enabled, processing_fee_amount  # noqa: F401
from django.utils.translation import gettext as _, ngettext


def default_collateral_type():
    from loans.models import CollateralType

    obj, _created = CollateralType.objects.get_or_create(
        name='To be determined (online apply)',
    )
    return obj


def missing_required_documents(application) -> list:
    from loans.document_checklist import checklist_for_category, required_items

    if not application.category_id:
        return ['Loan product not selected']
    checklist = checklist_for_category(application.category)
    have = set(
        application.documents.values_list('document_type_id', flat=True),
    )
    return [i.name for i in required_items(checklist) if i.id not in have]


def missing_guarantor_count(application) -> int:
    from loans.guarantors import missing_guarantors

    if not application.category_id:
        return 0
    return missing_guarantors(application.category, application.guarantors.count())


def completeness(application) -> dict:
    """Checklist completeness for the documents step (not an authenticity score).

    Counts required documents uploaded plus guarantors named, against what the
    loan type needs. 100 when nothing is required.
    """
    from loans.document_checklist import checklist_for_category, required_items

    required_ids = []
    if application.category_id:
        required_ids = [i.id for i in required_items(checklist_for_category(application.category))]
    have_ids = set(application.documents.values_list('document_type_id', flat=True))
    docs_done = sum(1 for i in required_ids if i in have_ids)
    g_needed = getattr(application.category, 'guarantors_required', 0) if application.category_id else 0
    g_done = min(application.guarantors.count(), g_needed)
    total = len(required_ids) + g_needed
    done = docs_done + g_done
    return {
        'percent': 100 if not total else int(round(100 * done / total)),
        'done': done,
        'total': total,
        'docs_required': len(required_ids),
        'docs_done': docs_done,
        'required_doc_ids': required_ids,
        'guarantors_required': g_needed,
        'guarantors_done': g_done,
    }


def can_proceed_to_payment(application) -> Tuple[bool, str]:
    if not application.category_id or not application.branch_id:
        return False, _('Complete product, branch, and amount first.')
    if not application.collateral_id:
        return False, _('Select a collateral type.')
    if not application.amount_requested or application.amount_requested <= 0:
        return False, _('Enter a valid amount requested.')
    if not (application.applicant_name or '').strip():
        return False, _('Enter applicant name.')
    if not (application.phone_number or '').strip():
        return False, _('Enter phone number.')
    if not (application.reason or '').strip():
        return False, _('Enter loan purpose / reason.')
    missing = missing_required_documents(application)
    if missing:
        return False, _('Upload required documents: %(docs)s') % {'docs': ', '.join(missing)}
    short = missing_guarantor_count(application)
    if short:
        return False, ngettext('Add %(n)s more guarantor.', 'Add %(n)s more guarantors.', short) % {'n': short}
    return True, ''


def can_submit(application) -> Tuple[bool, str]:
    ok, reason = can_proceed_to_payment(application)
    if not ok:
        return False, reason
    if not application.payment_satisfied():
        return False, _('Pay the processing fee before submitting.')
    if application.in_bank:
        return False, _('Already submitted.')
    return True, ''


@transaction.atomic
def mark_fee_paid(
    application,
    *,
    method: str = 'demo',
    reference: str = '',
    waive: bool = False,
) -> None:
    if application.in_bank:
        raise ValueError(_('Application already submitted.'))
    if application.processing_fee_amount <= 0 or waive:
        application.payment_status = application.PAY_WAIVED
    else:
        application.payment_status = application.PAY_PAID
    application.payment_method = (method or 'demo')[:40]
    application.payment_reference = (reference or f'DEMO-{application.public_id.hex[:10].upper()}')[:64]
    application.payment_paid_at = timezone.now()
    if application.status in (application.STATUS_DOCUMENTS, application.STATUS_DRAFT):
        application.status = application.STATUS_PAYMENT
    application.save(update_fields=[
        'payment_status', 'payment_method', 'payment_reference', 'payment_paid_at',
        'status', 'updated_at',
    ])
    from django.conf import settings
    if getattr(settings, 'DECSI_AUTO_QUEUE_ON_PAID', True) and not application.in_bank:
        ok, _reason = can_submit(application)
        if ok:
            submit_online_application(application)


@transaction.atomic
def submit_online_application(application) -> object:
    """Create LoanRequest + copy documents; return loan.

    On the external front there is no loan record here: the application is queued
    for the core, which collects it and creates the loan. Returns None then.
    """
    from frontlink.roles import is_front

    if is_front():
        _send_to_core(application)
        return None
    from loans.models import LoanRequest, LoanRequestDocument
    from loans.services.document_auth import run_automated_document_checks
    from loans.ids import generate_incremental_loan_request_id
    from applicant_portal.notify import (
        assign_default_officer,
        notify_applicant_loan_event,
        notify_staff_online_intake,
    )

    ok, reason = can_submit(application)
    if not ok:
        raise ValueError(reason)

    application = type(application).objects.select_for_update().get(pk=application.pk)
    application = (
        type(application).objects
        .select_related('category', 'branch', 'collateral', 'applicant')
        .get(pk=application.pk)
    )
    if application.loan_request_id:
        return application.loan_request

    branch = application.branch
    collateral = application.collateral or default_collateral_type()
    loan_id = generate_incremental_loan_request_id()

    loan = LoanRequest(
        loan_request_id=loan_id,
        applicant_name=(application.applicant_name or application.applicant.full_name).strip(),
        applicant_name_en=(application.applicant_name_en or '').strip(),
        phone_number=(application.phone_number or application.applicant.phone_number).strip()[:15],
        email=(application.email or application.applicant.email or None) or None,
        customer_number=(application.customer_number or None) or None,
        category=application.category,
        collateral=collateral,
        amount_requested=application.amount_requested,
        reason=application.reason.strip(),
        branch=branch,
        district=getattr(branch, 'district', None),
        origin_level=LoanRequest.ORIGIN_BRANCH,
        customer_history=application.customer_history or 'new',
        source_channel=LoanRequest.SOURCE_ONLINE,
        operation_manager_approval=False,
        queue_approved=False,
    )
    # The fee was settled on Digital Apply (Ado Pay or waived): carry it to the branch file.
    loan.processing_fee_amount = application.processing_fee_amount or 0
    if loan.processing_fee_amount <= 0:
        loan.processing_fee_status = LoanRequest.FEE_NOT_REQUIRED
    elif application.payment_status == application.PAY_WAIVED:
        loan.processing_fee_status = LoanRequest.FEE_WAIVED
    else:
        loan.processing_fee_status = LoanRequest.FEE_PAID
    loan.processing_fee_reference = (application.payment_reference or '')[:64]
    loan.processing_fee_paid_at = application.payment_paid_at
    # Carry core-banking snapshot onto the staff loan when present
    profile = {}
    if application.applicant_id and getattr(application.applicant, 'customer_profile_snapshot', None):
        profile = application.applicant.customer_profile_snapshot or {}
    if profile.get('home_address'):
        loan.declared_address_text = str(profile['home_address'])[:2000]
        loan.declared_address_source = 'home'
    if profile.get('name') and not (application.applicant_name or '').strip():
        loan.applicant_name = str(profile['name'])[:255]
    from loans.services.customer import attach_profile_snapshot_to_loan
    attach_profile_snapshot_to_loan(loan, profile)
    acct = application.applicant if application.applicant_id else None
    if acct and getattr(acct, 'fayda_fin', ''):
        loan.fayda_fin = (acct.fayda_fin or '')[:20]
        loan.fayda_status = acct.fayda_status or LoanRequest.FAYDA_VERIFIED
        loan.fayda_kyc_snapshot = acct.fayda_kyc_snapshot or {}
        loan.fayda_verified_at = acct.fayda_verified_at
        snap = acct.fayda_kyc_snapshot or {}
        if snap.get('home_address') and not loan.declared_address_text:
            loan.declared_address_text = str(snap['home_address'])[:2000]
            loan.declared_address_source = 'home'
        if snap.get('name') and not (application.applicant_name or '').strip():
            loan.applicant_name = str(snap['name'])[:255]
    loan.save()
    if loan.fayda_kyc_snapshot:
        try:
            from loans.models import LoanRequestBasicInfo
            from loans.services.appraisal_prefill import apply_fayda_profile
            bi, _created = LoanRequestBasicInfo.objects.get_or_create(loan_request=loan)
            apply_fayda_profile(loan, bi, loan.fayda_kyc_snapshot, only_empty=True)
        except Exception:
            pass
    assign_default_officer(loan)

    for online_doc in application.documents.select_related('document_type'):
        if not online_doc.file:
            continue
        online_doc.file.open('rb')
        try:
            raw = online_doc.file.read()
        finally:
            online_doc.file.close()
        name = online_doc.original_filename or online_doc.file.name.split('/')[-1]
        doc = LoanRequestDocument(
            loan_request=loan,
            document_type=online_doc.document_type,
            original_filename=name,
            file_size=online_doc.file_size or len(raw),
            uploaded_by=None,
        )
        doc.file.save(name, ContentFile(raw), save=False)
        doc.save()
        try:
            run_automated_document_checks(doc)
        except Exception:
            pass

    from loans.guarantors import copy_application_guarantors
    copy_application_guarantors(application, loan)

    try:
        from loans.services.document_extraction_defaults import sync_sheet1_from_documents
        sync_sheet1_from_documents(loan, only_empty=True)
    except Exception:
        pass

    application.loan_request = loan
    application.queue_id = loan.loan_request_id
    application.status = application.STATUS_SUBMITTED
    application.submitted_at = timezone.now()
    application.save(update_fields=[
        'loan_request', 'queue_id', 'status', 'submitted_at', 'updated_at',
    ])

    try:
        from loans.compliance.case_engine import screen_loan_and_open_case
        from loans.models import ComplianceCase
        screen_loan_and_open_case(
            loan,
            source=ComplianceCase.SOURCE_DIGITAL_APPLY,
        )
    except Exception:
        pass

    try:
        notify_staff_online_intake(loan)
    except Exception:
        pass
    try:
        notify_applicant_loan_event(loan, event='requested')
    except Exception:
        pass
    return loan


def _send_to_core(application) -> None:
    """Front: mark as sent and queue it for the core (one queued copy at a time)."""
    from frontlink.models import FrontOutbox

    ok, reason = can_submit(application)
    if not ok:
        raise ValueError(reason)
    application = type(application).objects.select_for_update().get(pk=application.pk)
    if application.in_bank:
        return
    application.status = application.STATUS_SUBMITTED
    application.front_state = application.FRONT_SENDING
    application.front_error = ''
    application.submitted_at = timezone.now()
    application.save(update_fields=[
        'status', 'front_state', 'front_error', 'submitted_at', 'updated_at',
    ])
    FrontOutbox.objects.filter(
        kind=FrontOutbox.KIND_SUBMIT, ref=str(application.public_id),
        status__in=[FrontOutbox.ST_PENDING, FrontOutbox.ST_LEASED],
    ).delete()
    FrontOutbox.objects.create(kind=FrontOutbox.KIND_SUBMIT, ref=str(application.public_id))


def _request_withdraw_from_core(application, reason: str) -> None:
    from frontlink.models import FrontOutbox

    if application.front_state == application.FRONT_SENDING:
        raise ValueError(_(
            'Your application is still being delivered to DECSI. Try again in a minute.'
        ))
    if application.withdraw_requested_at:
        raise ValueError(_('Withdrawal already requested. DECSI will confirm shortly.'))
    application.withdraw_requested_at = timezone.now()
    application.save(update_fields=['withdraw_requested_at', 'updated_at'])
    FrontOutbox.objects.create(
        kind=FrontOutbox.KIND_WITHDRAW, ref=str(application.public_id),
        payload={'public_id': str(application.public_id), 'reason': (reason or '')[:255]},
    )


def withdraw_application(application, *, reason: str = '') -> None:
    from applicant_portal.notify import cancel_submitted_application, notify_applicant
    from frontlink.roles import is_front

    if is_front() and application.in_bank:
        # The core decides (it knows whether the branch has started work).
        _request_withdraw_from_core(application, reason)
        return

    if application.loan_request_id:
        loan = application.loan_request
        advanced = bool(
            loan
            and (
                loan.queue_approved
                or loan.appraisal_completed_at
                or getattr(loan, 'collateral_submitted_at', None)
                or loan.disbursed_at
            )
        )
        if advanced:
            raise ValueError(_(
                'This application is already being processed and cannot be withdrawn online. '
                'Contact your branch.'
            ))
    cancel_submitted_application(application, reason=reason or 'Withdrawn by applicant')
    try:
        from applicant_portal.language import customer_language

        with customer_language(getattr(application.applicant, 'preferred_language', None)):
            notify_applicant(
                application.applicant,
                title=_('Application withdrawn'),
                message=reason or _('You withdrew this application.'),
                kind='warn',
                application=application,
            )
    except Exception:
        pass
