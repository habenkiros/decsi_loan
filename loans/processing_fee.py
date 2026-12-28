"""Loan processing fee collection through Ado Pay.

One set of rules for both channels:
  * branch loans (LoanRequest) — fee set from LoanCategory.processing_fee_etb
  * Digital Apply (OnlineApplication) — fee from the Digital Apply settings

Two ways to pay:
  * push      — the hub sends a payment prompt to the customer's Ado Pay app,
                then confirms by webhook or by checking status;
  * reference — the customer pays DECSI's merchant code in Ado Pay and staff
                (or the applicant) enter the transaction reference, which the
                hub looks up before accepting.

An Ado Pay transaction can pay only one fee (DB constraint + pre-check).
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Optional, Tuple

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from loans.models import LoanRequest, ProcessingFeePayment
from loans.services import adopay

logger = logging.getLogger(__name__)


def _is_online(target) -> bool:
    from applicant_portal.models import OnlineApplication

    return isinstance(target, OnlineApplication)


def fee_due(target) -> Decimal:
    return Decimal(target.processing_fee_amount or 0)


def fee_satisfied(target) -> bool:
    if _is_online(target):
        return target.payment_satisfied()
    return target.processing_fee_satisfied()


def _target_kwargs(target) -> dict:
    return {'online_application': target} if _is_online(target) else {'loan_request': target}


def payments_for(target):
    return ProcessingFeePayment.objects.filter(**_target_kwargs(target))


def latest_pending_push(target) -> Optional[ProcessingFeePayment]:
    return (
        payments_for(target)
        .filter(status=ProcessingFeePayment.STATUS_PENDING, method=ProcessingFeePayment.METHOD_PUSH)
        .order_by('-created_at')
        .first()
    )


def pending_pushes(target):
    return payments_for(target).filter(
        status=ProcessingFeePayment.STATUS_PENDING, method=ProcessingFeePayment.METHOD_PUSH,
    ).order_by('created_at')


def resend_after_minutes() -> int:
    return int(getattr(settings, 'ADOPAY_RESEND_AFTER_MINUTES', 5) or 0)


def payment_problem(result: adopay.AdoPayResult, due: Decimal) -> str:
    """Why a reply that says "paid" still cannot settle a fee of `due`; '' when it can.

    Ado Pay's status alone is not enough: the amount must be reported and cover
    the fee, in our currency, paid to DECSI's merchant account.
    """
    due = Decimal(due or 0)
    if result.amount is None:
        if result.mock:
            return ''  # the mock does not report amounts
        return ('Ado Pay did not report the amount paid, so the payment cannot be accepted. '
                'Check the transaction in Ado Pay.')
    if result.amount < due:
        return f'Ado Pay shows {result.amount} {adopay.currency()} paid; the fee is {due}.'
    if result.currency and result.currency.upper() != adopay.currency().upper():
        return f'Ado Pay shows the payment in {result.currency}; the fee is in {adopay.currency()}.'
    ours = adopay.merchant_ids()
    if result.merchant and ours and result.merchant.lower() not in ours:
        return 'This Ado Pay payment went to a different merchant, not DECSI.'
    return ''


def _lock(target):
    """Lock the loan / application row so two clicks cannot both create payments.

    Refreshes the caller's own object, so later saves do not overwrite newer values.
    """
    type(target).objects.select_for_update().filter(pk=target.pk).first()
    target.refresh_from_db()
    return target


def make_tx_ref(target) -> str:
    prefix = 'DA' if _is_online(target) else 'LR'
    return f'{prefix}-{uuid.uuid4().hex[:16]}'.upper()


def _description(target) -> str:
    if _is_online(target):
        return f'DECSI loan processing fee (application {target.public_id.hex[:8].upper()})'
    return f'DECSI loan processing fee {target.loan_request_id}'


def _set_target_pending(target, tx_ref: str) -> None:
    if _is_online(target):
        target.payment_status = target.PAY_PENDING
        target.payment_method = 'adopay'
        target.payment_reference = tx_ref[:64]
        target.save(update_fields=['payment_status', 'payment_method', 'payment_reference', 'updated_at'])
    else:
        target.processing_fee_status = LoanRequest.FEE_PENDING
        target.save(update_fields=['processing_fee_status'])


def _reset_target_if_nothing_pending(target) -> None:
    if fee_satisfied(target) or latest_pending_push(target):
        return
    if _is_online(target):
        target.payment_status = target.PAY_FAILED
        target.save(update_fields=['payment_status', 'updated_at'])
    else:
        target.processing_fee_status = LoanRequest.FEE_UNPAID
        target.save(update_fields=['processing_fee_status'])


def _apply_paid_to_target(target, payment: ProcessingFeePayment) -> None:
    ref = (payment.provider_reference or payment.tx_ref)[:64]
    paid_at = payment.paid_at or timezone.now()
    if not _is_online(target):
        target.processing_fee_status = LoanRequest.FEE_PAID
        target.processing_fee_reference = ref
        target.processing_fee_paid_at = paid_at
        target.save(update_fields=[
            'processing_fee_status', 'processing_fee_reference', 'processing_fee_paid_at',
        ])
        return

    target.payment_status = target.PAY_PAID
    target.payment_method = 'adopay'
    target.payment_reference = ref
    target.payment_paid_at = paid_at
    if target.status in (target.STATUS_DOCUMENTS, target.STATUS_DRAFT):
        target.status = target.STATUS_PAYMENT
    target.save(update_fields=[
        'payment_status', 'payment_method', 'payment_reference', 'payment_paid_at',
        'status', 'updated_at',
    ])
    try:
        from django.utils.translation import gettext as _

        from applicant_portal.language import customer_language
        from applicant_portal.notify import notify_applicant

        with customer_language(getattr(target.applicant, 'preferred_language', None)):
            notify_applicant(
                target.applicant,
                title=_('Processing fee paid'),
                message=_('Ado Pay payment confirmed. Reference: %(ref)s.') % {'ref': ref},
                kind='success',
                application=target,
                also_sms=True,
            )
    except Exception:
        logger.exception('Fee-paid notice failed for %s', target.public_id)

    if getattr(settings, 'DECSI_AUTO_QUEUE_ON_PAID', True) and not target.loan_request_id:
        try:
            from applicant_portal.services import can_submit, submit_online_application

            ok, _reason = can_submit(target)
            if ok:
                submit_online_application(target)
        except Exception:
            logger.exception('Auto-queue after Ado Pay payment failed for %s', target.public_id)


def _fail(payment: ProcessingFeePayment, message: str, result: Optional[adopay.AdoPayResult] = None) -> None:
    payment.status = ProcessingFeePayment.STATUS_FAILED
    payment.message = message[:255]
    if result is not None and result.raw:
        payment.raw_response = result.raw
    payment.save(update_fields=['status', 'message', 'raw_response', 'updated_at'])


def _settle(payment: ProcessingFeePayment, result: adopay.AdoPayResult) -> bool:
    """Accept a "paid" reply for a pushed request, after checking it. Call inside a transaction."""
    target = _lock(payment.online_application or payment.loan_request)
    problem = payment_problem(result, payment.amount)
    if not problem and fee_satisfied(target):
        problem = ('Duplicate: the fee was already settled by another payment. '
                   'Refund this one to the customer.')
    if problem:
        _fail(payment, problem, result)
        logger.warning('Ado Pay payment %s not accepted: %s', payment.tx_ref, problem)
        _reset_target_if_nothing_pending(target)
        return False
    _mark_paid(payment, result)
    return True


def _mark_paid(payment: ProcessingFeePayment, result: adopay.AdoPayResult) -> None:
    payment.status = ProcessingFeePayment.STATUS_PAID
    if result.provider_reference:
        payment.provider_reference = result.provider_reference[:64]
    payment.message = (result.message or 'Paid')[:255]
    payment.raw_response = result.raw or payment.raw_response
    payment.paid_at = timezone.now()
    payment.save()
    target = payment.online_application or payment.loan_request
    _apply_paid_to_target(target, payment)


def request_fee_payment(target, *, phone: str, user=None) -> Tuple[bool, str, Optional[ProcessingFeePayment]]:
    """Push a payment prompt to the customer's Ado Pay app."""
    if fee_satisfied(target):
        return True, 'The processing fee is already settled.', None
    amount = fee_due(target)
    if amount <= 0:
        return True, 'No processing fee is due.', None

    with transaction.atomic():
        target = _lock(target)
        # A request already on the customer's phone: check it before sending another,
        # so repeated clicks do not create (and the customer approve) several payments.
        for waiting in pending_pushes(target):
            refresh_payment(waiting)
        if fee_satisfied(target):
            return True, 'Ado Pay confirmed the payment.', None
        waiting = latest_pending_push(target)
        if waiting and waiting.created_at > timezone.now() - timedelta(minutes=resend_after_minutes()):
            sent = timezone.localtime(waiting.created_at).strftime('%H:%M')
            return True, (
                f'A payment request sent at {sent} is still waiting on the customer\'s phone. '
                f'Ask them to approve it; you can send a new one after {resend_after_minutes()} minutes.'
            ), waiting
        return _send_request(target, phone=phone, amount=amount, user=user)


def _send_request(target, *, phone: str, amount: Decimal, user=None):
    tx_ref = make_tx_ref(target)
    result = adopay.request_payment(
        phone=phone, amount=amount, tx_ref=tx_ref, description=_description(target),
    )
    payment = ProcessingFeePayment.objects.create(
        method=ProcessingFeePayment.METHOD_PUSH,
        amount=amount,
        currency=adopay.currency(),
        phone_number=adopay.normalize_phone(phone) or (phone or '')[:20],
        tx_ref=tx_ref,
        provider_reference='' if result.mock else (result.provider_reference or '')[:64],
        status=ProcessingFeePayment.STATUS_PENDING if result.ok else ProcessingFeePayment.STATUS_FAILED,
        message=(result.message or '')[:255],
        raw_response=result.raw,
        is_mock=result.mock,
        requested_by=user if getattr(user, 'is_authenticated', False) else None,
        **_target_kwargs(target),
    )
    if not result.ok:
        return False, result.message or 'Ado Pay did not accept the payment request.', payment
    _set_target_pending(target, tx_ref)
    if result.status == adopay.STATUS_PAID:
        if _settle(payment, result):
            return True, 'Ado Pay confirmed the payment.', payment
        return False, payment.message, payment
    return True, 'Payment request sent. Approve it in the Ado Pay app to pay the fee.', payment


def refresh_payment(payment: ProcessingFeePayment) -> ProcessingFeePayment:
    """Ask Ado Pay for the status of a pending push request."""
    if payment.status != ProcessingFeePayment.STATUS_PENDING or payment.method != ProcessingFeePayment.METHOD_PUSH:
        return payment
    result = adopay.check_status(payment.tx_ref)
    if result.status == adopay.STATUS_PAID:
        try:
            with transaction.atomic():
                payment = ProcessingFeePayment.objects.select_for_update().get(pk=payment.pk)
                if payment.status != ProcessingFeePayment.STATUS_PENDING:
                    return payment  # a webhook and a status check arrived together
                _settle(payment, result)
        except IntegrityError:
            payment.refresh_from_db()
            payment.status = ProcessingFeePayment.STATUS_FAILED
            payment.message = 'Ado Pay reference already used for another fee.'
            payment.save(update_fields=['status', 'message', 'updated_at'])
    elif result.status == adopay.STATUS_FAILED:
        payment.status = ProcessingFeePayment.STATUS_FAILED
        payment.message = (result.message or 'Customer did not approve the payment.')[:255]
        payment.raw_response = result.raw or payment.raw_response
        payment.save(update_fields=['status', 'message', 'raw_response', 'updated_at'])
        _reset_target_if_nothing_pending(payment.online_application or payment.loan_request)
    return payment


def check_fee(target) -> Tuple[bool, str]:
    """Re-check the latest pending push request. Returns (paid, message)."""
    if fee_satisfied(target):
        return True, 'The processing fee is paid.'
    waiting = list(pending_pushes(target))
    if not waiting:
        return False, 'No pending Ado Pay request. Send a new one.'
    # Check every request still open (oldest first): the customer may approve an earlier one.
    for payment in waiting:
        payment = refresh_payment(payment)
        if payment.status == ProcessingFeePayment.STATUS_PAID:
            return True, 'Ado Pay confirmed the payment.'
    if payment.status == ProcessingFeePayment.STATUS_PAID:
        return True, 'Ado Pay confirmed the payment.'
    if payment.status == ProcessingFeePayment.STATUS_FAILED:
        return False, payment.message or 'The payment did not go through. Send a new request.'
    return False, 'Still waiting for the customer to approve in Ado Pay.'


def verify_reference(target, *, reference: str, user=None) -> Tuple[bool, str]:
    """Accept a transaction the customer paid to DECSI's Ado Pay merchant code."""
    if fee_satisfied(target):
        return True, 'The processing fee is already settled.'
    amount = fee_due(target)
    reference = (reference or '').strip()[:64]
    if not reference:
        return False, 'Enter the Ado Pay transaction reference.'
    if ProcessingFeePayment.objects.filter(
        provider=ProcessingFeePayment.PROVIDER_ADOPAY,
        provider_reference__iexact=reference,
        status=ProcessingFeePayment.STATUS_PAID,
    ).exists():
        return False, 'This Ado Pay reference was already used to pay a fee.'

    result = adopay.lookup_reference(reference)
    fail_msg = ''
    if not result.ok or result.status != adopay.STATUS_PAID:
        fail_msg = result.message or 'Ado Pay did not confirm this transaction.'
    else:
        fail_msg = payment_problem(result, amount)

    payment_kwargs = dict(
        method=ProcessingFeePayment.METHOD_REFERENCE,
        amount=amount,
        currency=adopay.currency(),
        tx_ref=make_tx_ref(target),
        raw_response=result.raw,
        is_mock=result.mock,
        requested_by=user if getattr(user, 'is_authenticated', False) else None,
        **_target_kwargs(target),
    )
    if fail_msg:
        ProcessingFeePayment.objects.create(
            status=ProcessingFeePayment.STATUS_FAILED,
            provider_reference='',
            message=f'{reference}: {fail_msg}'[:255],
            **payment_kwargs,
        )
        return False, fail_msg

    try:
        with transaction.atomic():
            target = _lock(target)
            if fee_satisfied(target):
                return True, 'The processing fee is already settled.'
            payment = ProcessingFeePayment.objects.create(
                status=ProcessingFeePayment.STATUS_PAID,
                provider_reference=(result.provider_reference or reference)[:64],
                message=(result.message or 'Reference verified')[:255],
                paid_at=timezone.now(),
                **payment_kwargs,
            )
    except IntegrityError:
        return False, 'This Ado Pay reference was already used to pay a fee.'
    _apply_paid_to_target(target, payment)
    return True, 'Ado Pay payment verified.'


def waive_fee(loan: LoanRequest, *, user, reason: str) -> Tuple[bool, str]:
    reason = (reason or '').strip()
    if not reason:
        return False, 'Give a reason for waiving the fee.'
    if loan.processing_fee_satisfied():
        return False, 'The processing fee is already settled.'
    loan.processing_fee_status = LoanRequest.FEE_WAIVED
    loan.processing_fee_waived_by = user
    loan.processing_fee_waive_reason = reason[:255]
    loan.processing_fee_paid_at = timezone.now()
    loan.save(update_fields=[
        'processing_fee_status', 'processing_fee_waived_by',
        'processing_fee_waive_reason', 'processing_fee_paid_at',
    ])
    return True, 'Processing fee waived.'


def user_can_waive_fee(user, loan: LoanRequest) -> bool:
    if getattr(user, 'is_superuser', False) or getattr(user, 'role', None) in ('superadmin', 'admin'):
        return True
    return getattr(user, 'role', None) == 'branch_manager' and user.branch_id == loan.branch_id


def handle_webhook(tx_ref: str) -> Optional[ProcessingFeePayment]:
    """Webhook only names the transaction; the hub re-checks status with Ado Pay."""
    payment = ProcessingFeePayment.objects.filter(tx_ref=(tx_ref or '').strip()).first()
    if not payment:
        return None
    return refresh_payment(payment)
