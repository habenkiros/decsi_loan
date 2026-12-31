"""
Front: apply what the core sends back.

  apply_result  — the core's answer for an item it collected (submit, withdraw, lookup)
  apply_message — a message the core pushed (reference data, a notice, a status snapshot)
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Dict

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# After this many failed tries the item stays waiting but shows as stuck on the Hub page.
STUCK_AFTER_ATTEMPTS = 10


def _purge_files(application) -> int:
    """Delete the front's copies of documents once the core holds them (keep the list)."""
    removed = 0
    for doc in application.documents.all():
        if doc.file:
            try:
                doc.file.delete(save=False)
            except Exception:
                logger.warning('Could not delete front copy of document %s', doc.pk)
            doc.file = ''
            doc.save(update_fields=['file'])
            removed += 1
    for g in application.guarantors.all():
        if g.guarantee_document:
            try:
                g.guarantee_document.delete(save=False)
            except Exception:
                logger.warning('Could not delete front copy of guarantor file %s', g.pk)
            g.guarantee_document = ''
            g.save(update_fields=['guarantee_document'])
            removed += 1
    return removed


def _notify(application, title, message, kind='warn'):
    from applicant_portal.language import customer_language
    from applicant_portal.notify import notify_applicant

    account = application.applicant
    with customer_language(getattr(account, 'preferred_language', None)):
        notify_applicant(
            account, title=str(title), message=str(message), kind=kind, application=application,
        )


def _store_snapshot(application, data: Dict[str, Any]) -> list:
    fields = []
    snapshot = data.get('snapshot')
    if isinstance(snapshot, dict) and snapshot:
        application.core_snapshot = snapshot
        application.core_snapshot_at = timezone.now()
        fields += ['core_snapshot', 'core_snapshot_at']
    qid = (data.get('queue_id') or '').strip()
    if qid and application.queue_id != qid:
        application.queue_id = qid[:22]
        fields.append('queue_id')
    return fields


@transaction.atomic
def apply_result(item, *, ok: bool, permanent: bool, result: Dict[str, Any], error: str) -> str:
    """Returns the item's new status."""
    from applicant_portal.models import OnlineApplication
    from django.utils.translation import gettext as _
    from frontlink.models import FrontOutbox

    item = FrontOutbox.objects.select_for_update().get(pk=item.pk)
    if item.status in (FrontOutbox.ST_DONE, FrontOutbox.ST_FAILED):
        return item.status  # already answered (a repeat ack)
    result = result or {}
    now = timezone.now()

    if not ok and not permanent:
        # Try again later, waiting longer each time (10 s, 20 s, 40 s … up to 10 minutes),
        # so one broken item cannot keep the link busy.
        delay = min(10 * (2 ** max((item.attempts or 1) - 1, 0)), 600)
        item.status = FrontOutbox.ST_PENDING
        item.lease_until = now + timedelta(seconds=delay)
        item.error = (error or 'Core could not process it yet.')[:2000]
        item.save(update_fields=['status', 'lease_until', 'error'])
        return item.status

    app = None
    if item.kind in (FrontOutbox.KIND_SUBMIT, FrontOutbox.KIND_WITHDRAW):
        app = (
            OnlineApplication.objects.select_for_update()
            .select_related('applicant').filter(public_id=item.ref).first()
        )

    if item.kind == FrontOutbox.KIND_SUBMIT and app is not None:
        if ok:
            fields = _store_snapshot(app, result)
            app.front_state = OnlineApplication.FRONT_RECEIVED
            app.front_error = ''
            app.status = OnlineApplication.STATUS_SUBMITTED
            app.save(update_fields=list({*fields, 'front_state', 'front_error', 'status', 'updated_at'}))
            _purge_files(app)
        else:
            app.front_state = OnlineApplication.FRONT_FAILED
            app.front_error = (error or '')[:500]
            app.submitted_at = None
            app.status = (
                OnlineApplication.STATUS_PAYMENT
                if app.processing_fee_amount > 0 else OnlineApplication.STATUS_DOCUMENTS
            )
            app.save(update_fields=['front_state', 'front_error', 'submitted_at', 'status', 'updated_at'])
            _notify(
                app,
                _('Application not accepted yet'),
                _('DECSI could not accept your application: %(why)s Fix it and submit again.')
                % {'why': error or _('unknown problem.')},
            )

    elif item.kind == FrontOutbox.KIND_WITHDRAW and app is not None:
        app.withdraw_requested_at = None
        fields = ['withdraw_requested_at', 'updated_at'] + _store_snapshot(app, result)
        if ok:
            app.status = OnlineApplication.STATUS_CANCELLED
            app.withdrawn_at = app.withdrawn_at or now
            app.withdraw_reason = ((item.payload or {}).get('reason') or 'Withdrawn by applicant')[:255]
            fields += ['status', 'withdrawn_at', 'withdraw_reason']
        app.save(update_fields=list(set(fields)))
        if not ok:
            _notify(app, _('Withdrawal not possible'), error or _('Contact your branch.'))

    if item.kind == 'field.capture':
        from fieldapi.front_side import apply_capture_result
        from fieldapi.models import FieldCapture

        capture = FieldCapture.objects.select_for_update().filter(pk=item.ref).first()
        if capture is not None:
            apply_capture_result(capture, ok=ok, permanent=permanent, result=result, error=error)

    item.status = FrontOutbox.ST_DONE if ok else FrontOutbox.ST_FAILED
    item.result = result if item.kind == FrontOutbox.KIND_RPC else {}
    item.error = (error or '')[:2000]
    item.done_at = now
    item.lease_until = None
    if item.kind != FrontOutbox.KIND_RPC:
        item.payload = {k: v for k, v in (item.payload or {}).items() if k == 'reason'}
    item.save(update_fields=['status', 'result', 'error', 'done_at', 'lease_until', 'payload'])
    return item.status


def apply_message(message_id: str, kind: str, payload: Dict[str, Any]) -> bool:
    """Apply one pushed message once. Returns True when applied (or already applied)."""
    from frontlink.models import AppliedMessage, CoreOutbox

    if AppliedMessage.objects.filter(message_id=message_id).exists():
        return True
    with transaction.atomic():
        if kind == CoreOutbox.KIND_REFERENCE:
            from frontlink.reference import apply_payload
            apply_payload(payload)
        elif kind == CoreOutbox.KIND_NOTICE:
            _apply_notice(payload)
        elif kind == CoreOutbox.KIND_SNAPSHOT:
            _apply_snapshot(payload)
        elif kind.startswith('field.'):
            from fieldapi.front_side import apply_message as apply_field_message
            apply_field_message(kind, payload)
        else:
            raise ValueError(f'Unknown message kind {kind!r}')
        AppliedMessage.objects.create(message_id=message_id, kind=kind)
    return True


def _apply_notice(payload):
    from applicant_portal.models import ApplicantAccount, OnlineApplication
    from applicant_portal.notify import notify_applicant

    account = ApplicantAccount.objects.filter(public_id=payload.get('account')).first()
    if account is None:
        return  # account removed on the front: nothing to tell
    app = None
    if payload.get('application'):
        app = OnlineApplication.objects.filter(public_id=payload['application'], applicant=account).first()
    notify_applicant(
        account,
        title=payload.get('title') or '',
        message=payload.get('message') or '',
        kind=payload.get('kind') or 'info',
        application=app,
        also_sms=bool(payload.get('also_sms')),
    )


def _apply_snapshot(payload):
    from applicant_portal.models import OnlineApplication

    app = OnlineApplication.objects.filter(public_id=payload.get('application')).first()
    if app is None:
        return
    fields = _store_snapshot(app, payload)
    if app.front_state in (OnlineApplication.FRONT_SENDING, OnlineApplication.FRONT_LOCAL) and payload.get('queue_id'):
        app.front_state = OnlineApplication.FRONT_RECEIVED
        fields.append('front_state')
    core_status = payload.get('status') or ''
    if core_status == OnlineApplication.STATUS_CANCELLED and app.status != OnlineApplication.STATUS_CANCELLED:
        app.status = OnlineApplication.STATUS_CANCELLED
        app.withdrawn_at = app.withdrawn_at or timezone.now()
        app.withdraw_reason = (payload.get('withdraw_reason') or app.withdraw_reason or '')[:255]
        app.withdraw_requested_at = None
        fields += ['status', 'withdrawn_at', 'withdraw_reason', 'withdraw_requested_at']
    if fields:
        app.save(update_fields=list({*fields, 'updated_at'}))
