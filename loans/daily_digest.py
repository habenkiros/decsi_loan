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
from django.utils import translation
from django.utils.translation import gettext as _, gettext_noop, ngettext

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
WEEKDAY_NAMES = [gettext_noop('Monday'), gettext_noop('Tuesday'), gettext_noop('Wednesday'), gettext_noop('Thursday'), gettext_noop('Friday'), gettext_noop('Saturday'), gettext_noop('Sunday')]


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
    collections: Optional[Dict[str, int]] = None
    provisioning: Optional[Dict] = None
    early_warning: Optional[Dict] = None
    restructuring: Optional[Dict] = None
    writeoff: Optional[Dict] = None

    @property
    def more_count(self) -> int:
        return max(0, len(self.waiting) - MAX_ITEMS)

    @property
    def is_empty(self) -> bool:
        return (not self.waiting and not self.area_late and not self.area_escalated and not self.collections
                and not self.provisioning and not self.early_warning and not self.restructuring
                and not self.writeoff)

    @property
    def headline(self) -> str:
        if self.waiting:
            n = len(self.waiting)
            h = ngettext('%(n)s file waiting on you', '%(n)s files waiting on you', n) % {'n': n}
            if self.late_count:
                h += ', ' + _('%(n)s late') % {'n': self.late_count}
            return h
        if self.has_area and (self.area_late or self.area_escalated):
            return ngettext('%(area)s: %(n)s late file', '%(area)s: %(n)s late files', self.area_late) % {
                'area': self.area_label, 'n': self.area_late}
        return _('Nothing is waiting on you')

    def lines(self) -> List[str]:
        """Plain-text body (in-app notification and the email's text part)."""
        out = []
        if self.waiting:
            out.append(_('Waiting on you (%(n)s), most overdue first:') % {'n': len(self.waiting)})
            for r in self.waiting[:MAX_ITEMS]:
                status = {'escalated': _('ESCALATED'), 'overdue': _('overdue'), 'due_soon': _('due soon')}.get(
                    r.status, _('on time'))
                out.append('- ' + _('%(id)s %(name)s: %(stage)s, day %(days)s of %(limit)s (%(status)s)') % {
                    'id': r.loan.loan_request_id, 'name': r.loan.applicant_name, 'stage': _(r.label),
                    'days': r.days, 'limit': r.limit, 'status': status})
            if len(self.waiting) > MAX_ITEMS:
                out.append(_('… and %(n)s more.') % {'n': len(self.waiting) - MAX_ITEMS})
        else:
            out.append(_('Nothing is waiting on you right now.'))
        if self.collections:
            c = self.collections
            out.append('')
            out.append(_('Collections: %(all)s overdue loans, %(new)s new, %(late)s with a late action, '
                         '%(flagged)s with broken promises.') % c)
        if self.early_warning:
            w = self.early_warning
            out.append('')
            if 'area_high' in w:
                out.append(_('Early warning: %(n)s current loans in the High band.') % {'n': w['area_high']})
            else:
                out.append(_('Early warning: %(n)s loans went into High yesterday, %(late)s actions overdue.') % {
                    'n': len(w['new_high']), 'late': w['overdue']})
                for m in w['new_high']:
                    out.append('- ' + _('%(loan)s %(name)s (score %(score)s)') % m)
        if self.restructuring:
            r = self.restructuring
            out.append('')
            parts = []
            if r['to_decide']:
                parts.append(_('%(n)s to decide') % {'n': r['to_decide']})
            if r['returned']:
                parts.append(_('%(n)s sent back to you') % {'n': r['returned']})
            if r['to_sign']:
                parts.append(_('%(n)s waiting for the borrower to sign') % {'n': r['to_sign']})
            if r['to_book']:
                parts.append(_('%(n)s approved, to book in core banking') % {'n': r['to_book']})
            out.append(_('Restructuring: %(parts)s.') % {'parts': ', '.join(parts)})
        if self.writeoff:
            w = self.writeoff
            out.append('')
            parts = []
            for key, text in (('to_review', _('%(n)s to review for Risk')), ('to_decide', _('%(n)s to decide')),
                              ('returned', _('%(n)s sent back to you')),
                              ('to_book', _('%(n)s approved, to book in core banking')),
                              ('payments', _('%(n)s payments to record')),
                              ('overdue', _('%(n)s recovery actions overdue')),
                              ('closing', _('%(n)s cases to agree to close'))):
                if w.get(key):
                    parts.append(text % {'n': w[key]})
            out.append(_('Write-offs and recovery: %(parts)s.') % {'parts': ', '.join(parts)})
        if self.provisioning:
            p = self.provisioning
            out.append('')
            out.append(_('Loan classification: %(n)s loans moved into Substandard or worse yesterday.') % {
                'n': p['moved_count']})
            for m in p['moved']:
                out.append('- ' + _('%(loan)s %(name)s: %(from)s → %(to)s (%(days)s days past due)') % m)
            if p['change'] is not None:
                out.append(_('Provision change: ETB %(change)s.') % {'change': f"{p['change']:+,.0f}"})
        if self.has_area:
            out.append('')
            out.append(_('%(area)s: %(open)s open, %(late)s late, %(esc)s escalated.') % {
                'area': self.area_label, 'open': self.area_open, 'late': self.area_late, 'esc': self.area_escalated})
            if self.area_worst_stages:
                out.append(_('Most late at: %(stages)s.') % {
                    'stages': ', '.join(f'{_(lbl)} ({n})' for lbl, n in self.area_worst_stages)})
            out.append(_('Yesterday: %(moves)s stage moves, %(paid)s disbursed.') % {
                'moves': self.moved_yesterday, 'paid': self.disbursed_yesterday})
        return out


def build_digest(user, *, today: Optional[datetime.date] = None) -> Digest:
    from loans.loan_age import ageing_rows
    from loans.models import LoanStageEvent
    from loans.reporting import report_scope_label, reporting_base_queryset, user_can_access_reports

    today = today or timezone.localdate()
    d = Digest(user=user, date=today)
    d.waiting = waiting_rows(user)
    d.late_count = sum(1 for r in d.waiting if r.status in ('overdue', 'escalated'))
    from loans.collections_followup import digest_summary
    d.collections = digest_summary(user)
    from loans.provisioning import digest_summary as provisioning_summary
    d.provisioning = provisioning_summary(user, today=today)
    from loans.early_warning import digest_summary as warning_summary
    d.early_warning = warning_summary(user, today=today)
    from loans.restructuring import digest_summary as restructure_summary
    d.restructuring = restructure_summary(user)
    from loans.writeoff import digest_summary as writeoff_summary
    d.writeoff = writeoff_summary(user)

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
    # Each person's digest is written in their own hub language.
    with translation.override(getattr(user, 'preferred_language', '') or 'en'):
        return _send_digest(user, today=today, policy=policy, force=force)


def _send_digest(user, *, today, policy, force) -> Optional[str]:
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string

    from loans.models import DailyDigestLog, LoanNotification

    digest = build_digest(user, today=today)
    if digest.is_empty and policy.skip_empty and not force:
        DailyDigestLog.objects.update_or_create(user=user, date=today, defaults={'items': 0, 'skipped': True})
        return 'empty'

    url = reverse('my_day')
    body = '\n'.join(digest.lines())
    LoanNotification.objects.create(
        user=user, kind=LoanNotification.KIND_DAILY_DIGEST, url=url,
        title=_('Your day: %(headline)s') % {'headline': digest.headline}, message=body,
    )
    emailed = False
    if policy.send_email and user.email:
        ctx = {'d': digest, 'my_day_url': _site(url), 'site': _site(''), 'max_items': MAX_ITEMS,
               'weekday': _(WEEKDAY_NAMES[today.weekday()])}
        try:
            msg = EmailMultiAlternatives(
                subject=_('DECSI Loan Hub — %(headline)s') % {'headline': digest.headline},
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
