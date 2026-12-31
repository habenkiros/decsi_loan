"""
Front link records. Both servers run the same migrations; each side uses its own tables:

  front: FrontOutbox (work waiting for the core), SyncNonce, AppliedMessage
  core:  CoreOutbox (messages waiting for the front), ProcessedItem, SyncHash
  both:  LinkState (health), LinkLog (audit of every exchange)
"""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone


class FrontOutbox(models.Model):
    """On the front: one piece of work for the core to collect."""

    KIND_SUBMIT = 'application.submit'
    KIND_WITHDRAW = 'application.withdraw'
    KIND_RPC = 'rpc'
    KIND_CHOICES = [
        (KIND_SUBMIT, 'Submitted application'),
        (KIND_WITHDRAW, 'Withdrawal request'),
        (KIND_RPC, 'Lookup'),
        ('field.capture', 'Field capture from a phone'),
        ('field.activated', 'Phone paired'),
    ]

    ST_PENDING = 'pending'
    ST_LEASED = 'leased'
    ST_DONE = 'done'
    ST_FAILED = 'failed'
    STATUS_CHOICES = [
        (ST_PENDING, 'Waiting'),
        (ST_LEASED, 'Collected, waiting for answer'),
        (ST_DONE, 'Done'),
        (ST_FAILED, 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=40, choices=KIND_CHOICES, db_index=True)
    ref = models.CharField(max_length=64, blank=True, db_index=True,
                           help_text='Application public id, or the lookup name.')
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=ST_PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    lease_until = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.kind} {self.ref} ({self.status})'


class CoreOutbox(models.Model):
    """On the core: one message for the front (reference data, a notice, a status snapshot…)."""

    KIND_REFERENCE = 'reference'
    KIND_NOTICE = 'notice'
    KIND_SNAPSHOT = 'snapshot'
    KIND_CHOICES = [
        (KIND_REFERENCE, 'Reference data and settings'),
        (KIND_NOTICE, 'Message to an applicant'),
        (KIND_SNAPSHOT, 'Application status'),
        ('field.devices', 'Field phones'),
        ('field.worklist', 'Field visit list'),
        ('field.status', 'Field capture outcome'),
    ]

    ST_PENDING = 'pending'
    ST_SENT = 'sent'
    ST_FAILED = 'failed'
    STATUS_CHOICES = [
        (ST_PENDING, 'Waiting'),
        (ST_SENT, 'Sent'),
        (ST_FAILED, 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, db_index=True)
    # Messages with the same key replace each other while still waiting (latest wins).
    dedupe_key = models.CharField(max_length=80, blank=True, db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=ST_PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.kind} {self.dedupe_key} ({self.status})'


class ProcessedItem(models.Model):
    """On the core: a front item already handled, so a repeat delivery is answered, not redone."""

    item_id = models.UUIDField(unique=True)
    kind = models.CharField(max_length=40)
    ref = models.CharField(max_length=64, blank=True, db_index=True)
    ok = models.BooleanField(default=False)
    permanent = models.BooleanField(default=False)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    acked = models.BooleanField(default=False)
    processed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-processed_at']


class AppliedMessage(models.Model):
    """On the front: a core message already applied (a resend must not notify twice)."""

    message_id = models.UUIDField(unique=True)
    kind = models.CharField(max_length=20)
    applied_at = models.DateTimeField(default=timezone.now, db_index=True)


class SyncNonce(models.Model):
    """On the front: signed requests seen in the last minutes (a replay is refused)."""

    nonce = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)


class SyncHash(models.Model):
    """On the core: fingerprint of what the front last received, per key."""

    key = models.CharField(max_length=80, unique=True)
    value = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)


class LinkState(models.Model):
    """One row per server: health of the link as this side sees it."""

    last_contact_at = models.DateTimeField(null=True, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    # Front: what the core says is live (customer API, Fayda…). Core: the front's last health.
    capabilities = models.JSONField(default=dict, blank=True)
    remote_health = models.JSONField(default=dict, blank=True)
    reference_received_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls) -> 'LinkState':
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class LinkLog(models.Model):
    """Audit: every exchange over the link, on both sides."""

    DIR_PULL = 'pull'
    DIR_ACK = 'ack'
    DIR_PUSH = 'push'
    DIR_FILE = 'file'
    DIR_HEALTH = 'health'
    DIR_REFUSED = 'refused'

    direction = models.CharField(max_length=12, db_index=True)
    kind = models.CharField(max_length=40, blank=True)
    ok = models.BooleanField(default=True)
    count = models.PositiveIntegerField(default=0)
    detail = models.CharField(max_length=500, blank=True)
    remote_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at']

    @classmethod
    def note(cls, direction, *, kind='', ok=True, count=0, detail='', remote_ip=None):
        try:
            return cls.objects.create(
                direction=direction, kind=kind[:40], ok=ok, count=count,
                detail=(detail or '')[:500], remote_ip=remote_ip or None,
            )
        except Exception:
            return None
