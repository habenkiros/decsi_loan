"""
Core: handle one item collected from the front.

Returns (ok, permanent, result, error):
  ok=True                — done; `result` goes back to the front
  ok=False, permanent    — refused for good (the applicant is told why)
  ok=False, not permanent — try again later (link trouble, a file did not arrive…)
"""

from __future__ import annotations

import hashlib
import logging
from datetime import timedelta
from typing import Any, Callable, Dict, Tuple

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from frontlink.serial import jsonable, to_datetime, to_decimal

logger = logging.getLogger(__name__)

Outcome = Tuple[bool, bool, Dict[str, Any], str]

# A lookup older than this is not answered: the applicant's page stopped waiting.
RPC_MAX_AGE = timedelta(seconds=60)


class TransientError(Exception):
    pass


# --------------------------------------------------------------------------- lookups

def _rpc_customer_lookup(customer_number='', require=None):
    from loans.services.customer import portal_customer_lookup

    profile, msg = portal_customer_lookup(customer_number, require=require)
    return [profile, msg]


def _rpc_fetch_kyc(fin='', otp=''):
    from loans.services.fayda import fetch_kyc

    return fetch_kyc(fin, otp=otp)


def _rpc_send_otp(fin=''):
    from loans.services.fayda import send_otp

    ok, msg, extra = send_otp(fin)
    return [ok, msg, extra]


def _rpc_verify_otp(fin='', otp='', challenge_id=''):
    from loans.services.fayda import verify_otp

    profile, msg = verify_otp(fin, otp, challenge_id=challenge_id)
    return [profile, msg]


RPC: Dict[str, Callable[..., Any]] = {
    'customer.lookup': _rpc_customer_lookup,
    'fayda.fetch_kyc': _rpc_fetch_kyc,
    'fayda.send_otp': _rpc_send_otp,
    'fayda.verify_otp': _rpc_verify_otp,
}


def process_rpc(item: Dict[str, Any]) -> Outcome:
    payload = item.get('payload') or {}
    name = payload.get('name') or ''
    fn = RPC.get(name)
    if fn is None:
        return False, True, {'ok': False, 'error': 'Unknown lookup.'}, f'unknown lookup {name!r}'
    created = to_datetime(item.get('created_at'))
    if created and timezone.now() - created > RPC_MAX_AGE:
        return False, True, {'ok': False, 'error': 'Lookup expired.'}, 'expired'
    args = payload.get('args') or {}
    try:
        value = fn(**{k: v for k, v in args.items() if isinstance(k, str)})
    except TypeError as exc:
        return False, True, {'ok': False, 'error': 'Bad lookup.'}, str(exc)
    except Exception as exc:
        logger.exception('Front lookup %s failed', name)
        return False, True, {'ok': False, 'error': 'Lookup failed inside DECSI. Try again.'}, str(exc)
    return True, False, {'ok': True, 'value': jsonable(value)}, ''


# --------------------------------------------------------------------------- submit

def _account(data: Dict[str, Any]):
    from applicant_portal.models import ApplicantAccount

    pid = data.get('public_id')
    account = ApplicantAccount.objects.filter(public_id=pid).first()
    if account is None:
        # An account made here before the portal moved out: adopt it under the front's id.
        phone = data.get('phone_number') or ''
        cn = data.get('customer_number') or ''
        account = ApplicantAccount.objects.filter(phone_number=phone).first() if phone else None
        if account is None and cn:
            account = ApplicantAccount.objects.filter(customer_number__iexact=cn).first()
    if account is None:
        account = ApplicantAccount(password_hash='!front')  # never signs in here
    account.public_id = pid
    for name in ('full_name', 'phone_number', 'email', 'preferred_language', 'fayda_fin', 'fayda_status'):
        if name in data:
            setattr(account, name, data.get(name) or '')
    account.customer_number = data.get('customer_number') or ''
    account.is_active = bool(data.get('is_active', True))
    account.terms_accepted_at = to_datetime(data.get('terms_accepted_at'))
    account.fayda_verified_at = to_datetime(data.get('fayda_verified_at'))
    account.customer_profile_snapshot = data.get('customer_profile_snapshot') or {}
    account.fayda_kyc_snapshot = data.get('fayda_kyc_snapshot') or {}
    account.preferred_branch_id = data.get('preferred_branch_id') or None
    account.save()
    return account


def _download(client, item_id: str, entry: Dict[str, Any]) -> bytes:
    raw = client.fetch_file(item_id, entry['key'])
    if entry.get('sha256') and hashlib.sha256(raw).hexdigest() != entry['sha256']:
        raise TransientError(f'File {entry.get("name")!r} arrived damaged (checksum differs).')
    return raw


def _mirror_application(item: Dict[str, Any], client):
    """Recreate the front's application here, exactly as submitted."""
    from applicant_portal.models import (
        OnlineApplication,
        OnlineApplicationDocument,
        OnlineApplicationGuarantor,
    )
    from loans.models import ProcessingFeePayment

    payload = item['payload']
    data = payload.get('application') or {}
    files = {f['key']: f for f in payload.get('files') or []}
    # Download first, outside the transaction (it is the slow part).
    blobs = {key: _download(client, item['id'], entry) for key, entry in files.items()}

    with transaction.atomic():
        account = _account(payload.get('account') or {})
        app = OnlineApplication.objects.select_for_update().filter(public_id=data.get('public_id')).first()
        if app is not None and app.loan_request_id:
            return app
        if app is None:
            app = OnlineApplication(public_id=data.get('public_id'), applicant=account)
        app.applicant = account
        for name in ('applicant_name', 'applicant_name_en', 'phone_number', 'email',
                     'customer_number', 'customer_history', 'reason', 'payment_status',
                     'payment_reference', 'payment_method'):
            setattr(app, name, data.get(name) or '')
        app.category_id = data.get('category_id')
        app.collateral_id = data.get('collateral_id')
        app.branch_id = data.get('branch_id')
        app.amount_requested = to_decimal(data.get('amount_requested'))
        app.processing_fee_amount = to_decimal(data.get('processing_fee_amount')) or 0
        app.payment_paid_at = to_datetime(data.get('payment_paid_at'))
        app.status = OnlineApplication.STATUS_PAYMENT
        app.save()
        if data.get('created_at'):
            OnlineApplication.objects.filter(pk=app.pk).update(created_at=to_datetime(data['created_at']))

        app.documents.all().delete()
        for row in payload.get('documents') or []:
            doc = OnlineApplicationDocument(
                application=app,
                document_type_id=row.get('document_type_id'),
                original_filename=row.get('original_filename') or '',
                file_size=row.get('file_size'),
                uploaded_at=to_datetime(row.get('uploaded_at')) or timezone.now(),
            )
            key = row.get('file_key')
            if key and key in blobs:
                doc.file.save(files[key]['name'] or 'document', ContentFile(blobs[key]), save=False)
            doc.save()

        app.guarantors.all().delete()
        for row in payload.get('guarantors') or []:
            g = OnlineApplicationGuarantor(
                application=app,
                full_name=row.get('full_name') or '',
                full_name_en=row.get('full_name_en') or '',
                phone_number=row.get('phone_number') or '',
                relationship=row.get('relationship') or 'other',
                id_number=row.get('id_number') or '',
                address=row.get('address') or '',
                monthly_income_etb=to_decimal(row.get('monthly_income_etb')),
                guarantee_document_name=row.get('guarantee_document_name') or '',
                created_at=to_datetime(row.get('created_at')) or timezone.now(),
            )
            key = row.get('file_key')
            if key and key in blobs:
                g.guarantee_document.save(files[key]['name'] or 'guarantee', ContentFile(blobs[key]), save=False)
            g.save()

        for row in payload.get('payments') or []:
            if not row.get('tx_ref'):
                continue
            ProcessingFeePayment.objects.update_or_create(
                tx_ref=row['tx_ref'],
                defaults={
                    'online_application': app,
                    'provider': row.get('provider') or '',
                    'method': row.get('method') or '',
                    'amount': to_decimal(row.get('amount')) or 0,
                    'currency': row.get('currency') or 'ETB',
                    'phone_number': row.get('phone_number') or '',
                    'provider_reference': row.get('provider_reference') or '',
                    'status': row.get('status') or '',
                    'message': (row.get('message') or '')[:255],
                    'raw_response': row.get('raw_response') or {},
                    'is_mock': bool(row.get('is_mock')),
                    'paid_at': to_datetime(row.get('paid_at')),
                },
            )
    return app


def process_submit(item: Dict[str, Any], client) -> Outcome:
    from applicant_portal.services import submit_online_application
    from frontlink.snapshot import message_payload

    if (item.get('payload') or {}).get('missing'):
        return False, True, {}, 'The application is no longer on the front.'
    try:
        app = _mirror_application(item, client)
    except TransientError as exc:
        return False, False, {}, str(exc)
    if not app.loan_request_id:
        try:
            submit_online_application(app)
        except ValueError as exc:
            return False, True, {}, str(exc)
        app.refresh_from_db()
    msg = message_payload(app)
    return True, False, {'queue_id': msg['queue_id'], 'snapshot': msg['snapshot']}, ''


# --------------------------------------------------------------------------- withdraw

def process_withdraw(item: Dict[str, Any]) -> Outcome:
    from applicant_portal.models import OnlineApplication
    from applicant_portal.services import withdraw_application
    from frontlink.snapshot import message_payload

    payload = item.get('payload') or {}
    app = OnlineApplication.objects.filter(public_id=payload.get('public_id') or item.get('ref')).first()
    if app is None:
        return False, True, {}, 'DECSI has no record of this application yet. Try again shortly.'
    if app.status != OnlineApplication.STATUS_CANCELLED:
        try:
            withdraw_application(app, reason=payload.get('reason') or '')
        except ValueError as exc:
            app.refresh_from_db()
            msg = message_payload(app)
            return False, True, {'snapshot': msg['snapshot']}, str(exc)
        app.refresh_from_db()
    msg = message_payload(app)
    return True, False, {'queue_id': msg['queue_id'], 'snapshot': msg['snapshot']}, ''


# --------------------------------------------------------------------------- entry

def process(item: Dict[str, Any], client) -> Outcome:
    from frontlink.models import FrontOutbox, ProcessedItem

    kind = item.get('kind')
    if kind == FrontOutbox.KIND_RPC:
        return process_rpc(item)

    done = ProcessedItem.objects.filter(item_id=item['id']).first()
    if done is not None and (done.ok or done.permanent):
        return done.ok, done.permanent, done.result or {}, done.error

    try:
        if kind == FrontOutbox.KIND_SUBMIT:
            outcome = process_submit(item, client)
        elif kind == FrontOutbox.KIND_WITHDRAW:
            outcome = process_withdraw(item)
        elif kind == 'field.capture':
            from fieldapi.importer import process_capture
            outcome = process_capture(item, client.fetch_file)
        elif kind == 'field.activated':
            from fieldapi.importer import process_activation
            process_activation(item.get('payload') or {})
            outcome = (True, False, {}, '')
        else:
            outcome = (False, True, {}, f'Unknown item kind {kind!r}')
    except Exception as exc:
        logger.exception('Front item %s (%s) failed', item.get('id'), kind)
        outcome = (False, False, {}, f'{type(exc).__name__}: {exc}')

    ok, permanent, result, error = outcome
    ProcessedItem.objects.update_or_create(
        item_id=item['id'],
        defaults={
            'kind': kind or '', 'ref': (item.get('ref') or '')[:64], 'ok': ok,
            'permanent': permanent, 'result': result if ok else {}, 'error': (error or '')[:2000],
            'attempts': int(item.get('attempts') or 1), 'processed_at': timezone.now(),
        },
    )
    return outcome

