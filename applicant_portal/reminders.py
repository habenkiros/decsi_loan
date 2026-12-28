"""Remind Digital Apply applicants about documents they have not uploaded yet.

Timing comes from Applicant portal settings (first reminder after N hours of
no change, repeat gap, maximum count). Each send is recorded on the
application (last_reminder_at, reminder_count) so nobody is spammed.
"""
from __future__ import annotations

from datetime import timedelta
from typing import List, Optional

from django.conf import settings
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, ngettext

from applicant_portal.language import customer_language

from applicant_portal.models import OnlineApplication
from applicant_portal.notify import notify_applicant
from applicant_portal.security import get_portal_settings
from applicant_portal.services import missing_required_documents

OPEN_STATUSES = (
    OnlineApplication.STATUS_DRAFT,
    OnlineApplication.STATUS_DOCUMENTS,
    OnlineApplication.STATUS_PAYMENT,
)


def _continue_url(app: OnlineApplication) -> str:
    path = reverse('applicant_portal:apply_documents', kwargs={'public_id': app.public_id})
    site = (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
    return f'{site}{path}' if site else path


def reminder_text(app: OnlineApplication, missing: List[str]) -> str:
    product = app.category.name if app.category_id else _('loan')
    lines = [
        _('Dear %(name)s,') % {'name': app.applicant_name or _('applicant')},
        '',
        _('Your DECSI %(product)s application is not finished. Still missing:') % {'product': product},
        *[f'- {name}' for name in missing],
        '',
        _('Continue here: %(url)s') % {'url': _continue_url(app)},
    ]
    return '\n'.join(lines)


def sms_text(app: OnlineApplication, missing: List[str]) -> str:
    shown = ', '.join(missing[:3])
    if len(missing) > 3:
        extra = len(missing) - 3
        shown += ' ' + ngettext('and %(n)s more', 'and %(n)s more', extra) % {'n': extra}
    return _('DECSI: your loan application still needs: %(docs)s. Continue at %(url)s') % {
        'docs': shown, 'url': _continue_url(app),
    }


def due_applications(now=None, policy=None):
    now = now or timezone.now()
    policy = policy or get_portal_settings()
    if not policy.reminder_after_hours or not policy.reminder_max_count:
        return OnlineApplication.objects.none()
    return (
        OnlineApplication.objects.filter(
            status__in=OPEN_STATUSES,
            loan_request__isnull=True,
            applicant__isnull=False,
            applicant__is_active=True,
            updated_at__lte=now - timedelta(hours=policy.reminder_after_hours),
            reminder_count__lt=policy.reminder_max_count,
        )
        .filter(
            Q(last_reminder_at__isnull=True)
            | Q(last_reminder_at__lte=now - timedelta(hours=policy.reminder_repeat_hours))
        )
        .select_related('applicant', 'category')
        .order_by('updated_at')
    )


def send_reminder(app: OnlineApplication, *, now=None) -> Optional[List[str]]:
    """Send one reminder if documents are missing. Returns the missing list, or None if nothing sent."""
    missing = [m for m in missing_required_documents(app) if m != 'Loan product not selected']
    if not missing and app.category_id:
        return None
    sms_on = bool((getattr(settings, 'APPLICANT_SMS_URL', '') or '').strip())
    with customer_language(getattr(app.applicant, 'preferred_language', None)):
        if not app.category_id:
            missing = [_('Loan product and required documents')]
        notify_applicant(
            app.applicant,
            title=_('Your loan application is missing documents'),
            message=reminder_text(app, missing),
            kind='warn',
            application=app,
            also_sms=False,
        )
        if sms_on:
            from applicant_portal.notify import deliver_sms

            deliver_sms(app.phone_number or app.applicant.phone_number, sms_text(app, missing),
                        subject='Missing documents')
    # update() so updated_at (the applicant's last change) is not touched.
    OnlineApplication.objects.filter(pk=app.pk).update(
        last_reminder_at=now or timezone.now(),
        reminder_count=F('reminder_count') + 1,
    )
    return missing


def send_due_reminders(now=None) -> int:
    now = now or timezone.now()
    sent = 0
    for app in due_applications(now=now):
        if send_reminder(app, now=now) is not None:
            sent += 1
    return sent
