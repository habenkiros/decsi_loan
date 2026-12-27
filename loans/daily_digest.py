"""Daily digest: each morning, what is waiting on each staff member (and, for managers, their area).

Sent once a day per person from the hourly job (tick_sla_alerts), at the hour set in
Settings → Daily digest, as an in-app notification and an email. The same content is
always live on the "My day" page.
"""
from __future__ import annotations

import datetime
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from django.conf import settings
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

# Stages a role works as a desk (not only files assigned by name).
STAGES_FOR_ROLE = {
    'cooperative_manager': {'intake'},
    'branch_manager': {'assign'},
    'district_manager': {'assign'},
    'credit_head': {'assign'},
    'risk_compliance': {'risk'},
    'legal_officer': {'legal'},
    'finance_manager': {'disbursement'},
    'engineering_head': {'engineering'},
}
# Roles that also get a summary of their whole area (branch, district or organisation).
AREA_ROLES = {
    'branch_manager', 'district_manager', 'credit_head', 'cooperative_manager', 'engineering_head',
    'finance_manager', 'risk_compliance', 'ceo', 'vp', 'vp_operations', 'vp_customer_service',
    'superadmin',
}
MAX_ITEMS = 10
WEEKDAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


# --------------------------------------------------------------------------- what is waiting
def waiting_rows(user) -> List:
    """Open files waiting on this user now (own assignments, delegated work, desk queue,
    committee votes), most overdue first."""
    from loans.committee import committee_queue_queryset
    from loans.delegation import SCOPE_APPRAISAL, principals_for
    from loans.loan_age import ageing_rows, open_loans_queryset, waiting_on_users
    from loans.models import LoanRequest

    me_and_principals = [user.pk] + [p.pk for p in principals_for(user, SCOPE_APPRAISAL)]
    q = Q(assigned_loan_officer_id__in=me_and_principals) | Q(assigned_engineer=user)
    stages = STAGES_FOR_ROLE.get(getattr(user, 'role', ''), set())
    if stages:
        q |= Q(age_stage__in=stages)
        if 'engineering' in stages:
            q |= Q(sent_to_engineering_at__isnull=False)
    if not (user.is_superuser or user.role in ('admin', 'superadmin')):
        committee_ids = list(committee_queue_queryset(user).values_list('pk', flat=True)[:200])
        if committee_ids:
            q |= Q(pk__in=committee_ids)
    candidates = open_loans_queryset(LoanRequest.objects.filter(q)).order_by('age_stage_since')[:200]
    rows = []
    for row in ageing_rows(LoanRequest.objects.filter(pk__in=[c.pk for c in candidates])):
        if user in waiting_on_users(row.loan, row.stage):
            rows.append(row)
    return rows


# --------------------------------------------------------------------------- digest content
@dataclass
class Digest:
    user: object
    date: datetime.date
    waiting: List = field(default_factory=list)
    late_count: int = 0
    area_label: str = ''
    area_open: int = 0
    area_late: int = 0
    area_escalated: int = 0
    area_worst_stages: List = field(default_factory=list)  # [(label, late count)]
    area_escalated_rows: List = field(default_factory=list)
    moved_yesterday: int = 0
    disbursed_yesterday: int = 0
    has_area: bool = False

    @property
    def more_count(self) -> int:
        return max(0, len(self.waiting) - MAX_ITEMS)

    @property
    def is_empty(self) -> bool:
        return not self.waiting and not self.area_late and not self.area_escalated

    @property
    def headline(self) -> str:
        if self.waiting:
            h = f'{len(self.waiting)} file{"s" if len(self.waiting) != 1 else ""} waiting on you'
            if self.late_count:
                h += f', {self.late_count} late'
            return h
        if self.has_area and (self.area_late or self.area_escalated):
            return f'{self.area_label}: {self.area_late} late file{"s" if self.area_late != 1 else ""}'
        return 'Nothing is waiting on you'

    def lines(self) -> List[str]:
        """Plain-text body (in-app notification and the email's text part)."""
        out = []
        if self.waiting:
            out.append(f'Waiting on you ({len(self.waiting)}), most overdue first:')
            for r in self.waiting[:MAX_ITEMS]:
                status = {'escalated': 'ESCALATED', 'overdue': 'overdue', 'due_soon': 'due soon'}.get(r.status, 'on time')
                out.append(f'- {r.loan.loan_request_id} {r.loan.applicant_name}: {r.label}, '
                           f'day {r.days} of {r.limit} ({status})')
            if len(self.waiting) > MAX_ITEMS:
                out.append(f'… and {len(self.waiting) - MAX_ITEMS} more.')
        else:
            out.append('Nothing is waiting on you right now.')
        if self.has_area:
            out.append('')
            out.append(f'{self.area_label}: {self.area_open} open, {self.area_late} late, '
                       f'{self.area_escalated} escalated.')
            if self.area_worst_stages:
                out.append('Most late at: ' + ', '.join(f'{lbl} ({n})' for lbl, n in self.area_worst_stages) + '.')
            out.append(f'Yesterday: {self.moved_yesterday} stage moves, {self.disbursed_yesterday} disbursed.')
        return out


def build_digest(user, *, today: Optional[datetime.date] = None) -> Digest:
    from loans.loan_age import ageing_rows
    from loans.models import LoanStageEvent
    from loans.reporting import report_scope_label, reporting_base_queryset, user_can_access_reports

    today = today or timezone.localdate()
    d = Digest(user=user, date=today)
    d.waiting = waiting_rows(user)
    d.late_count = sum(1 for r in d.waiting if r.status in ('overdue', 'escalated'))

    role = 'superadmin' if user.is_superuser else getattr(user, 'role', '')
    if role in AREA_ROLES and user_can_access_reports(user):
        d.has_area = True
        scope = reporting_base_queryset(user)
        d.area_label = report_scope_label(user)
        rows = ageing_rows(scope)
        d.area_open = len(rows)
        late = [r for r in rows if r.status in ('overdue', 'escalated')]
        d.area_late = len(late)
        d.area_escalated_rows = [r for r in rows if r.status == 'escalated'][:5]
        d.area_escalated = sum(1 for r in rows if r.status == 'escalated')
        d.area_worst_stages = Counter(r.label for r in late).most_common(3)
        start = timezone.make_aware(datetime.datetime.combine(today - datetime.timedelta(days=1), datetime.time.min))
        end = start + datetime.timedelta(days=1)
        d.moved_yesterday = LoanStageEvent.objects.filter(
            loan_request__in=scope, ended_at__gte=start, ended_at__lt=end).count()
        d.disbursed_yesterday = scope.filter(disbursed_at__gte=start, disbursed_at__lt=end).count()
    return d


# --------------------------------------------------------------------------- sending
def _site(path: str) -> str:
    site = (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
    return f'{site}{path}' if site else path


def digest_recipients():
    from django.contrib.auth import get_user_model

    from loans.agent_permissions import _all_staff_roles

    User = get_user_model()
    return User.objects.filter(is_active=True).filter(Q(role__in=_all_staff_roles()) | Q(is_superuser=True))


def send_digest(user, *, today=None, policy=None, force: bool = False) -> Optional[str]:
    """Send one person's digest. Returns 'sent', 'empty' or None (already sent today)."""
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string

    from loans.models import DailyDigestLog, LoanNotification

    policy = policy or get_digest_policy()
    today = today or timezone.localdate()
    if not force and DailyDigestLog.objects.filter(user=user, date=today).exists():
        return None
    digest = build_digest(user, today=today)
    if digest.is_empty and policy.skip_empty and not force:
        DailyDigestLog.objects.update_or_create(user=user, date=today, defaults={'items': 0, 'skipped': True})
        return 'empty'

    url = reverse('my_day')
    body = '\n'.join(digest.lines())
    LoanNotification.objects.create(
        user=user, kind=LoanNotification.KIND_DAILY_DIGEST, url=url,
        title=f'Your day: {digest.headline}', message=body,
    )
    emailed = False
    if policy.send_email and user.email:
        ctx = {'d': digest, 'my_day_url': _site(url), 'site': _site(''), 'max_items': MAX_ITEMS,
               'weekday': WEEKDAY_NAMES[today.weekday()]}
        try:
            msg = EmailMultiAlternatives(
                subject=f'DECSI Loan Hub — {digest.headline}',
                body=render_to_string('emails/daily_digest.txt', ctx),
                from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@decsi.local'),
                to=[user.email],
            )
            msg.attach_alternative(render_to_string('emails/daily_digest.html', ctx), 'text/html')
            msg.send(fail_silently=False)
            emailed = True
        except Exception:
            logger.exception('daily digest email failed for user %s', user.pk)
    DailyDigestLog.objects.update_or_create(
        user=user, date=today, defaults={'items': len(digest.waiting), 'emailed': emailed, 'skipped': False})
    return 'sent'


def get_digest_policy():
    from loans.models import DailyDigestPolicy

    obj, _ = DailyDigestPolicy.objects.get_or_create(pk=1)
    return obj


def due_today(policy, now=None) -> bool:
    now = timezone.localtime(now or timezone.now())
    return policy.enabled and now.weekday() in (policy.days or []) and now.hour >= policy.send_hour


def send_daily_digests(*, now=None, force: bool = False) -> Dict[str, int]:
    """Hourly: once the send hour has passed on a sending day, send everyone's digest once."""
    policy = get_digest_policy()
    counts = {'sent': 0, 'empty': 0, 'already': 0}
    if not force and not due_today(policy, now):
        return counts
    today = timezone.localtime(now or timezone.now()).date()
    for user in digest_recipients().iterator(chunk_size=100):
        try:
            result = send_digest(user, today=today, policy=policy, force=force)
        except Exception:
            logger.exception('daily digest failed for user %s', user.pk)
            continue
        counts[result or 'already'] += 1
    return counts
