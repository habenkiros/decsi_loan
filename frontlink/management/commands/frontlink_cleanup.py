"""Link housekeeping (hourly). Front: old lookups, nonces, abandoned drafts. Core: old sent messages."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from frontlink import roles


class Command(BaseCommand):
    help = 'Front housekeeping: expired lookups, used nonces, old unfinished drafts and answered items.'

    def handle(self, *args, **options):
        from applicant_portal.models import OnlineApplication
        from frontlink.models import AppliedMessage, FrontOutbox, LinkLog
        from frontlink.remote import prune_lookups
        from frontlink.signing import prune_nonces

        out = {'lookups': prune_lookups(), 'nonces': prune_nonces()}
        now = timezone.now()
        old_done = FrontOutbox.objects.filter(
            status__in=[FrontOutbox.ST_DONE, FrontOutbox.ST_FAILED], done_at__lt=now - timedelta(days=30),
        )
        out['items'] = old_done.delete()[0]
        out['applied'] = AppliedMessage.objects.filter(applied_at__lt=now - timedelta(days=30)).delete()[0]
        out['log'] = LinkLog.objects.filter(created_at__lt=now - timedelta(days=180)).delete()[0]
        if roles.is_core():
            from frontlink.models import CoreOutbox, ProcessedItem

            out['sent'] = CoreOutbox.objects.filter(
                status=CoreOutbox.ST_SENT, sent_at__lt=now - timedelta(days=30)).delete()[0]
            out['processed'] = ProcessedItem.objects.filter(
                acked=True, processed_at__lt=now - timedelta(days=90)).delete()[0]
        if roles.is_front():
            days = int(getattr(settings, 'FRONTLINK_DRAFT_RETENTION_DAYS', 90) or 90)
            stale = OnlineApplication.objects.filter(
                front_state__in=[OnlineApplication.FRONT_LOCAL, OnlineApplication.FRONT_FAILED],
                updated_at__lt=now - timedelta(days=days),
            ).exclude(status=OnlineApplication.STATUS_SUBMITTED).exclude(
                # A paid or paying draft keeps its payment trail: the branch sorts those out.
                payment_status__in=[OnlineApplication.PAY_PAID, OnlineApplication.PAY_PENDING],
            )
            removed = 0
            for app in stale:
                for doc in app.documents.all():
                    if doc.file:
                        doc.file.delete(save=False)
                for g in app.guarantors.all():
                    if g.guarantee_document:
                        g.guarantee_document.delete(save=False)
                app.delete()
                removed += 1
            out['drafts'] = removed
        self.stdout.write(str(out))
