"""
Field API housekeeping (hourly, from ops-tick / jobs):

  front, all — delete captures that CreditNexa answered more than FIELD_CAPTURE_RETENTION_DAYS ago,
               and photo uploads abandoned for 7 days
  all        — retry captures whose import hit a passing error (on a split setup the link retries)
  core, all  — expire field phones: refresh the phone list sent to the front
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from frontlink import roles


class Command(BaseCommand):
    help = 'Field API: retry, expire and clean up.'

    def handle(self, *args, **opts):
        from fieldapi.models import FieldCapture

        now = timezone.now()
        if not roles.is_core():
            from fieldapi.front_side import _discard_part

            keep = int(getattr(settings, 'FIELD_CAPTURE_RETENTION_DAYS', 30) or 30)
            answered = FieldCapture.objects.filter(
                status__in=(FieldCapture.ST_IMPORTED, FieldCapture.ST_REVIEW, FieldCapture.ST_REFUSED),
                updated_at__lt=now - timedelta(days=keep),
            )
            n_answered = answered.count()
            answered.delete()
            stale = list(FieldCapture.objects.filter(status=FieldCapture.ST_RECEIVING,
                                                     updated_at__lt=now - timedelta(days=7)))
            for c in stale:
                _discard_part(c)
                c.delete()
            self.stdout.write(f'Field captures removed: {n_answered} answered, {len(stale)} abandoned uploads')
        if roles.is_all():
            from fieldapi.bridge import queue_capture

            retried = 0
            for c in FieldCapture.objects.filter(status=FieldCapture.ST_QUEUED,
                                                 updated_at__lt=now - timedelta(minutes=1))[:500]:
                queue_capture(c)
                retried += 1
            self.stdout.write(f'Field captures retried: {retried}')
        if not roles.is_front():
            from fieldapi.devices import publish_devices

            publish_devices()
