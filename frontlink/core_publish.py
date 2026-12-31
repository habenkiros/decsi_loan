"""
Core: queue messages for the front.

  queue_notice     — an applicant message (the front shows it and sends email/SMS)
  queue_snapshot   — fresh status for one application (after any applicant event)
  refresh_reference — reference data + capabilities, when they changed (or hourly)
  sweep_snapshots  — status for every open online application, when it changed
"""

from __future__ import annotations

import json
import hashlib
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from frontlink.models import CoreOutbox, SyncHash

FULL_REFERENCE_EVERY = timedelta(hours=1)
# Applications whose loan finished longer ago than this are no longer refreshed.
SNAPSHOT_HORIZON_DAYS = 400


def _enqueue(kind: str, payload: dict, *, dedupe_key: str = '') -> CoreOutbox:
    if dedupe_key:
        waiting = (
            CoreOutbox.objects.select_for_update()
            .filter(kind=kind, dedupe_key=dedupe_key, status=CoreOutbox.ST_PENDING)
            .first()
        )
        if waiting is not None:
            waiting.payload = payload
            waiting.save(update_fields=['payload'])
            return waiting
    return CoreOutbox.objects.create(kind=kind, payload=payload, dedupe_key=dedupe_key)


def queue_notice(account, *, title, message, kind='info', application=None, also_sms=False):
    with transaction.atomic():
        _enqueue(CoreOutbox.KIND_NOTICE, {
            'account': str(account.public_id),
            'application': str(application.public_id) if application is not None else '',
            'title': str(title)[:160],
            'message': str(message),
            'kind': kind or 'info',
            'also_sms': bool(also_sms),
        })
    if application is not None and getattr(application, 'pk', None):
        # Whatever happened is worth a fresh status on the front too.
        transaction.on_commit(lambda: queue_snapshot(application, force=True))


def _digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode('utf-8')).hexdigest()


def queue_snapshot(application, *, force: bool = False) -> bool:
    """Queue the application's status when it differs from what the front last got."""
    from applicant_portal.models import OnlineApplication
    from frontlink.snapshot import message_payload

    app = (
        OnlineApplication.objects
        .select_related('loan_request', 'loan_request__category', 'loan_request__branch',
                        'loan_request__assigned_loan_officer', 'applicant', 'category', 'branch')
        .filter(pk=application.pk).first()
    )
    if app is None or not app.loan_request_id:
        return False
    payload = message_payload(app)
    key = f'snapshot:{app.public_id}'
    digest = _digest(payload)
    with transaction.atomic():
        row = SyncHash.objects.select_for_update().filter(key=key).first()
        if row is not None and row.value == digest and not force:
            return False
        _enqueue(CoreOutbox.KIND_SNAPSHOT, payload, dedupe_key=key)
        if row is None:
            SyncHash.objects.create(key=key, value=digest)
        else:
            row.value = digest
            row.save(update_fields=['value', 'updated_at'])
    return True


def sweep_snapshots(limit: int = 500) -> int:
    """Refresh status for open online applications (cheap when nothing changed)."""
    from applicant_portal.models import OnlineApplication

    now = timezone.now()
    since = now - timedelta(days=SNAPSHOT_HORIZON_DAYS)
    qs = (
        OnlineApplication.objects.filter(loan_request__isnull=False, updated_at__gte=since)
        # Nothing changes for the applicant once withdrawn, or well after disbursement.
        .exclude(status=OnlineApplication.STATUS_CANCELLED, updated_at__lt=now - timedelta(days=30))
        .exclude(loan_request__disbursed_at__lt=now - timedelta(days=60))
        .order_by('-updated_at')[:limit]
    )
    queued = 0
    for app in qs:
        try:
            if queue_snapshot(app):
                queued += 1
        except Exception:
            continue
    return queued


def refresh_reference(*, force: bool = False) -> bool:
    from frontlink.reference import build_payload, fingerprint

    payload = build_payload()
    digest = fingerprint(payload)
    with transaction.atomic():
        row = SyncHash.objects.select_for_update().filter(key='reference').first()
        stale = row is None or row.updated_at < timezone.now() - FULL_REFERENCE_EVERY
        if row is not None and row.value == digest and not force and not stale:
            return False
        _enqueue(CoreOutbox.KIND_REFERENCE, payload, dedupe_key='reference')
        if row is None:
            SyncHash.objects.create(key='reference', value=digest)
        else:
            row.value = digest
            row.save(update_fields=['value', 'updated_at'])
    return True
