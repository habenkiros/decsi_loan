"""
Field API records.

Core (the Hub, source of truth):
  FieldDevice     a phone paired by a staff member
  FieldReview     a field value that differs from the Hub, waiting for a decision
  CaptureImport   what the core did with each capture (audit, idempotency)
  FieldSetting    small values, e.g. the address phones use when SITE_URL is localhost

Front (where phones connect; on a single server these live beside the Hub):
  DeviceKey       the front's copy of a device: key hash and status only
  WorkList        a user's open field visits, as the core last sent them
  FieldCapture    one capture from a phone (GPS, details, a photo or a note)
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


# --------------------------------------------------------------------------- core

class FieldDevice(models.Model):
    ST_PENDING = 'pending'
    ST_ACTIVE = 'active'
    ST_REVOKED = 'revoked'
    STATUS_CHOICES = [
        (ST_PENDING, 'Waiting for the phone'),
        (ST_ACTIVE, 'Active'),
        (ST_REVOKED, 'Revoked'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='field_devices')
    name = models.CharField(max_length=80)
    key_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ST_PENDING, db_index=True)
    activate_by = models.DateTimeField()
    activated_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    revoke_reason = models.CharField(max_length=200, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} ({self.user})'

    @property
    def state(self) -> str:
        """pending / active / revoked / expired / unused (pairing window passed)."""
        now = timezone.now()
        if self.status == self.ST_REVOKED:
            return 'revoked'
        if self.expires_at and self.expires_at <= now:
            return 'expired'
        if self.status == self.ST_PENDING and self.activate_by <= now:
            return 'unused'
        return self.status

    @property
    def live(self) -> bool:
        return self.state in (self.ST_PENDING, self.ST_ACTIVE) and bool(self.user.is_active)


class FieldReview(models.Model):
    ST_PENDING = 'pending'
    ST_ACCEPTED = 'accepted'
    ST_KEPT = 'kept'
    ST_SEEN = 'seen'
    STATUS_CHOICES = [
        (ST_PENDING, 'Waiting'),
        (ST_ACCEPTED, 'Field value accepted'),
        (ST_KEPT, 'Hub value kept'),
        (ST_SEEN, 'Seen'),
    ]

    loan_request = models.ForeignKey('loans.LoanRequest', on_delete=models.CASCADE, related_name='field_reviews')
    subject_kind = models.CharField(max_length=10)
    subject_id = models.PositiveIntegerField()
    subject_label = models.CharField(max_length=200, blank=True)
    field = models.CharField(max_length=40)
    label = models.CharField(max_length=80)
    current_value = models.TextField(blank=True)
    proposed_value = models.TextField(blank=True)
    proposed = models.JSONField(default=dict, blank=True, help_text='What accepting applies.')
    capture_id = models.UUIDField(db_index=True)
    captured_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    captured_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ST_PENDING, db_index=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']

    @property
    def is_note(self) -> bool:
        return self.field == 'note'


class FieldSetting(models.Model):
    key = models.CharField(max_length=40, unique=True)
    value = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class CaptureImport(models.Model):
    capture_id = models.UUIDField(unique=True)
    device = models.ForeignKey(FieldDevice, on_delete=models.SET_NULL, null=True, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='+')
    loan_request = models.ForeignKey('loans.LoanRequest', on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='+')
    kind = models.CharField(max_length=10)
    subject_kind = models.CharField(max_length=10, blank=True)
    subject_id = models.PositiveIntegerField(null=True, blank=True)
    outcome = models.CharField(max_length=10)  # imported / review / refused
    detail = models.CharField(max_length=500, blank=True)
    applied = models.JSONField(default=list, blank=True)
    photo_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at']


# --------------------------------------------------------------------------- front

class DeviceKey(models.Model):
    device_id = models.UUIDField(unique=True)
    key_hash = models.CharField(max_length=64)
    user_ref = models.PositiveIntegerField(db_index=True)
    user_name = models.CharField(max_length=150, blank=True)
    user_role = models.CharField(max_length=40, blank=True)
    name = models.CharField(max_length=80, blank=True)
    activate_by = models.DateTimeField()
    activated_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class WorkList(models.Model):
    user_ref = models.PositiveIntegerField(unique=True)
    payload = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class FieldCapture(models.Model):
    KIND_SITE = 'site'
    KIND_DETAILS = 'details'
    KIND_PHOTO = 'photo'
    KIND_NOTE = 'note'
    KIND_BOQ = 'boq'  # building quantities: {"city": <woreda id or "">, "lines": {"sub_work:5": "12.5", …}}
    # Value on site: land {"land_size_sqm", "unit_price_per_sqm", "reason"}; movable {"estimated_value"}.
    KIND_VALUE = 'value'
    KINDS = (KIND_SITE, KIND_DETAILS, KIND_PHOTO, KIND_NOTE, KIND_BOQ, KIND_VALUE)

    ST_RECEIVING = 'receiving'  # photo bytes still arriving
    ST_QUEUED = 'queued'        # complete here, waiting for CreditNexa
    ST_IMPORTED = 'imported'
    ST_REVIEW = 'review'        # imported; some values wait for the engineer
    ST_REFUSED = 'refused'
    STATUS_CHOICES = [
        (ST_RECEIVING, 'Receiving photo'),
        (ST_QUEUED, 'Received, waiting for CreditNexa'),
        (ST_IMPORTED, 'In CreditNexa'),
        (ST_REVIEW, 'In CreditNexa, waiting for review'),
        (ST_REFUSED, 'Refused'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(DeviceKey, on_delete=models.CASCADE, related_name='captures')
    client_uid = models.CharField(max_length=80)
    user_ref = models.PositiveIntegerField()
    loan_id = models.PositiveIntegerField()
    subject_kind = models.CharField(max_length=10)
    subject_id = models.PositiveIntegerField()
    kind = models.CharField(max_length=10)
    fields = models.JSONField(default=dict, blank=True)
    captured_at = models.DateTimeField(null=True, blank=True)
    photo = models.FileField(upload_to='field_captures/%Y/%m/', blank=True)
    photo_name = models.CharField(max_length=120, blank=True)
    photo_size = models.PositiveIntegerField(default=0)
    photo_sha256 = models.CharField(max_length=64, blank=True)
    received_size = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ST_QUEUED, db_index=True)
    detail = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']
        constraints = [
            models.UniqueConstraint(fields=['device', 'client_uid'], name='fieldapi_capture_once_per_device'),
        ]
