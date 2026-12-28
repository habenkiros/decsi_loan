"""Loan age alerts: a day limit for every stage, with escalation.

Each open loan has one main stage (intake → assign officer → appraisal → risk →
committee level → post-approval → legal → disbursement). The loan's stage clock
(``age_stage`` / ``age_stage_since``) records which stage it is in and since when;
it is refreshed on every save and by the hourly tick. Collateral valuation runs
alongside appraisal, so it has its own clock from ``sent_to_engineering_at``.

Past a stage's limit the people the file is waiting on get an alert. At
``escalate_after_multiple`` × the limit (default double) the stage's escalation
roles are told too. Each person hears about a given stage at most once a day.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_noop

ENGINEERING = 'engineering'
DEDUPE_HOURS = 24

# Roles whose users are matched to the loan's branch / district; others are organisation-wide.
BRANCH_ROLES = ('branch_manager', 'accountant', 'loan_officer')
DISTRICT_ROLES = ('district_manager',)


def _env_days(name: str, default: int) -> int:
    try:
        return max(1, int(getattr(settings, name, default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class StageDef:
    key: str
    label: str
    days: int
    escalate: Tuple[str, ...]
    waiting_on: str  # plain words for the ageing list


def base_stages() -> List[StageDef]:
    """Fixed stages in workflow order (committee levels are added from the committee setup)."""
    return [
        StageDef('intake', gettext_noop('Cooperative intake'), 3, ('vp_operations',), 'Branch Cooperative Manager'),
        StageDef('assign', gettext_noop('Assign a loan officer'), 2, ('district_manager',), 'Branch manager'),
        StageDef('appraisal', gettext_noop('Appraisal'), _env_days('CI_AGING_APPRAISAL_DAYS', 7), ('branch_manager',), 'Loan officer'),
        StageDef(ENGINEERING, gettext_noop('Collateral valuation'), 5, ('engineering_head',), 'Engineer'),
        StageDef('risk', gettext_noop('Risk sign-off'), 3, ('ceo',), 'Risk & Compliance'),
        StageDef('returned', gettext_noop('Returned to officer'), 3, ('branch_manager',), 'Loan officer'),
        StageDef('post_approval', gettext_noop('Conditions and agreement'), 7, ('branch_manager',), 'Loan officer'),
        StageDef('legal', gettext_noop('Legal clearance'), 5, ('credit_head',), 'Legal officer'),
        StageDef('disbursement', gettext_noop('Disbursement'), 2, ('vp_operations',), 'Finance manager'),
    ]


# Default escalation per standard committee level (DECSI escalation chain).
COMMITTEE_ESCALATE = {
    'branch': ('district_manager',),
    'district': ('credit_head',),
    'head_office': ('vp_operations',),
    'management': ('ceo',),
}
COMMITTEE_DAYS = {'branch': 3, 'district': 3}


def committee_stages() -> List[StageDef]:
    from loans.models import ApprovalCommitteeLevel

    out = []
    default_days = _env_days('CI_COMMITTEE_SLA_DAYS', 5)
    for level in ApprovalCommitteeLevel.objects.filter(is_active=True).order_by('sequence_order', 'id'):
        out.append(StageDef(
            f'committee:{level.key}', level.name or level.get_key_display(),
            COMMITTEE_DAYS.get(level.key, default_days),
            COMMITTEE_ESCALATE.get(level.key, ('credit_head',)),
            'Committee members',
        ))
    return out


def all_stage_defs() -> List[StageDef]:
    """Stages in workflow order, committee levels placed after risk."""
    base = base_stages()
    i = next(n for n, s in enumerate(base) if s.key == 'risk') + 1
    return base[:i] + committee_stages() + base[i:]


def get_age_policy():
    from loans.models import LoanAgePolicy

    return LoanAgePolicy.objects.order_by('pk').first() or LoanAgePolicy()


@dataclass
class StageRule:
    key: str
    label: str
    days: int
    escalate: List[str]
    waiting_on: str


def stage_rules(policy=None) -> Dict[str, StageRule]:
    """Effective limits: the defaults, overridden by Settings → Loan age alerts."""
    policy = policy or get_age_policy()
    saved = policy.limits or {}
    rules = {}
    for d in all_stage_defs():
        o = saved.get(d.key) or {}
        try:
            days = max(1, int(o.get('days', d.days)))
        except (TypeError, ValueError):
            days = d.days
        esc = o.get('escalate', list(d.escalate))
        rules[d.key] = StageRule(d.key, d.label, days, [r for r in esc if r], d.waiting_on)
    return rules


# --------------------------------------------------------------------------- stage
def _policy_flags() -> Tuple[bool, bool]:
    """(risk sign-off required before committee, legal clearance required)."""
    try:
        from loans.process_policy import get_process_policy
        from loans.models import LoanAnalysisPolicyConfig

        legal = bool(getattr(get_process_policy(), 'require_legal_clearance', False))
        analysis = LoanAnalysisPolicyConfig.objects.order_by('pk').first() or LoanAnalysisPolicyConfig()
        risk = bool(getattr(analysis, 'require_risk_review_before_committee', False))
        return risk, legal
    except Exception:
        return False, False


def is_closed(loan) -> bool:
    from loans.models import LoanRequest

    if (loan.status or '').lower() == 'rejected':
        return True
    if loan.committee_status == LoanRequest.COMMITTEE_DECLINED:
        return True
    if loan.disbursement_status in (LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL):
        return True
    if getattr(loan, 'writeoff_status', ''):
        return True
    return False


def current_stage(loan, flags: Optional[Tuple[bool, bool]] = None) -> str:
    """The loan's main workflow stage key ('' when closed)."""
    from loans.models import LoanRequest

    if is_closed(loan):
        return ''
    risk_required, legal_required = flags if flags is not None else _policy_flags()
    if (loan.status or '').lower() == 'pending':
        return 'intake'
    cs = loan.committee_status or ''
    if cs == LoanRequest.COMMITTEE_APPROVED:
        if loan.ready_for_disbursement_at or loan.disbursement_status == LoanRequest.DISBURSE_READY:
            return 'disbursement'
        if legal_required and not loan.legal_cleared_at:
            return 'legal'
        return 'post_approval'
    if cs == LoanRequest.COMMITTEE_PENDING:
        level = getattr(loan, 'current_approval_level', None) if loan.current_approval_level_id else None
        return f'committee:{level.key}' if level else 'committee:branch'
    if cs == LoanRequest.COMMITTEE_RETURNED:
        return 'returned'
    if not loan.assigned_loan_officer_id:
        return 'assign'
    if loan.appraisal_completed_at and risk_required and not loan.risk_reviewed_at:
        return 'risk'
    return 'appraisal'


def engineering_since(loan):
    """Start of the valuation clock, or None when valuation isn't pending."""
    if is_closed(loan) or not loan.sent_to_engineering_at or loan.collateral_engineering_reviewed_at:
        return None
    return loan.sent_to_engineering_at


def _best_guess_since(loan, stage: str):
    """When a loan with no clock yet probably entered its stage (first tick after deploy)."""
    guess = {
        'intake': loan.date_requested,
        'assign': loan.date_requested,
        'appraisal': loan.documents_reviewed_at or loan.date_requested,
        'risk': loan.appraisal_completed_at,
        'returned': loan.committee_returned_at,
        'post_approval': loan.committee_decided_at,
        'legal': loan.committee_decided_at,
        'disbursement': loan.ready_for_disbursement_at or loan.committee_decided_at,
    }.get(stage)
    if stage.startswith('committee:'):
        guess = loan.submitted_to_committee_at
    return guess or loan.date_requested or timezone.now()


def sync_stage_clock(loan, *, flags=None, now=None, guess_if_new: bool = False) -> bool:
    """Update the loan's stage clock if its stage changed. Returns True when it changed.

    Writes with a queryset update so it works however the loan was saved.
    """
    from loans.models import LoanRequest

    stage = current_stage(loan, flags)
    if stage == (loan.age_stage or '') and (loan.age_stage_since or not stage):
        return False
    now = now or timezone.now()
    if not stage:
        since = None
    elif guess_if_new and not loan.age_stage:
        since = _best_guess_since(loan, stage)
    else:
        since = now
    previous = loan.age_stage or ''
    LoanRequest.objects.filter(pk=loan.pk).update(age_stage=stage, age_stage_since=since)
    loan.age_stage, loan.age_stage_since = stage, since
    record_stage_change(loan, previous, stage, since, now=now, estimated=bool(guess_if_new and not previous))
    return True


# --------------------------------------------------------------------------- history
def _close_event(event, ended_at, ended_by=None) -> None:
    ended_at = max(ended_at, event.started_at)
    days = Decimal(str(round((ended_at - event.started_at).total_seconds() / 86400, 2)))
    event.ended_at = ended_at
    event.days = days
    event.within_limit = (days <= event.limit_days) if event.limit_days else None
    event.ended_by = ended_by
    event.save(update_fields=['ended_at', 'days', 'within_limit', 'ended_by'])


def _open_event(loan, stage: str, started_at, rules, *, estimated=False):
    from loans.models import LoanStageEvent

    rule = rules.get(stage)
    return LoanStageEvent.objects.create(
        loan_request=loan, stage=stage, stage_label=rule.label if rule else stage,
        started_at=started_at, limit_days=rule.days if rule else None,
        branch_id=loan.branch_id, district_id=loan.district_id,
        loan_officer_id=loan.assigned_loan_officer_id, estimated=estimated,
    )


def record_stage_change(loan, previous: str, stage: str, since, *, now=None, estimated=False, rules=None) -> None:
    """Close the loan's open stay (main track) and open one for the new stage."""
    from loans.current_user import get_current_user
    from loans.models import LoanStageEvent

    now = now or timezone.now()
    actor = get_current_user()
    open_qs = LoanStageEvent.objects.filter(loan_request=loan, ended_at__isnull=True).exclude(stage=ENGINEERING)
    for ev in open_qs:
        _close_event(ev, since or now, actor)
    if stage:
        _open_event(loan, stage, since or now, rules or stage_rules(), estimated=estimated)
    sync_engineering_event(loan, rules=rules)


def sync_engineering_event(loan, *, rules=None) -> None:
    """Valuation runs alongside the main track: one stay per send to engineering."""
    from loans.models import LoanStageEvent

    sent = loan.sent_to_engineering_at
    if not sent:
        return
    ev = LoanStageEvent.objects.filter(loan_request=loan, stage=ENGINEERING, started_at=sent).first()
    if ev is None:
        ev = _open_event(loan, ENGINEERING, sent, rules or stage_rules())
    done = loan.collateral_engineering_reviewed_at
    if done and ev.ended_at is None and done >= sent:
        from loans.current_user import get_current_user
        _close_event(ev, done, get_current_user())


# --------------------------------------------------------------------------- who
def _role_users(roles: Iterable[str], loan) -> List:
    from django.db.models import Q
    from loans.models import CustomUser

    roles = [r for r in roles if r]
    if not roles:
        return []
    district_id = loan.district_id or (loan.branch.district_id if loan.branch_id else None)
    q = Q()
    for role in roles:
        if role in BRANCH_ROLES:
            if loan.branch_id:
                q |= Q(role=role, branch_id=loan.branch_id)
            elif district_id:
                q |= Q(role=role, district_id=district_id, branch__isnull=True)
        elif role in DISTRICT_ROLES:
            if district_id:
                q |= Q(role=role, district_id=district_id)
        else:
            q |= Q(role=role)
    if not q:
        return []
    return list(CustomUser.objects.filter(q, is_active=True).distinct())


def waiting_on_users(loan, stage: str) -> List:
    """People the file is waiting on at this stage (delegates included)."""
    from loans.delegation import (
        SCOPE_APPRAISAL, SCOPE_ASSIGN_OFFICER, SCOPE_COMMITTEE, SCOPE_COOPERATIVE, SCOPE_FINANCE,
        expand_users_with_delegates,
    )

    officer = [loan.assigned_loan_officer] if loan.assigned_loan_officer_id else []
    if stage == 'intake':
        return expand_users_with_delegates(_role_users(['cooperative_manager'], loan), SCOPE_COOPERATIVE)
    if stage == 'assign':
        people = _role_users(['branch_manager'], loan) or _role_users(['district_manager'], loan)
        if not loan.branch_id and not loan.district_id:
            people = _role_users(['credit_head'], loan)
        return expand_users_with_delegates(people, SCOPE_ASSIGN_OFFICER)
    if stage in ('appraisal', 'returned', 'post_approval'):
        return expand_users_with_delegates(officer, SCOPE_APPRAISAL)
    if stage == ENGINEERING:
        return [loan.assigned_engineer] if loan.assigned_engineer_id else _role_users(['engineering_head'], loan)
    if stage == 'risk':
        return _role_users(['risk_compliance'], loan)
    if stage == 'legal':
        return _role_users(['legal_officer'], loan)
    if stage == 'disbursement':
        return expand_users_with_delegates(_role_users(['finance_manager'], loan), SCOPE_FINANCE)
    if stage.startswith('committee:') and loan.current_approval_level_id:
        from loans.committee import get_eligible_voters

        level = loan.current_approval_level
        voted = set(loan.committee_votes.filter(approval_level=level).values_list('member_id', flat=True))
        people = [u for u in get_eligible_voters(loan, level) if u.pk not in voted]
        return expand_users_with_delegates(people, SCOPE_COMMITTEE)
    return []


# --------------------------------------------------------------------------- age rows
@dataclass
class AgeRow:
    loan: Any
    stage: str
    label: str
    since: Any
    days: int
    limit: int
    escalate_at: int
    waiting_on: str
    status: str = 'ok'  # ok | due_soon | overdue | escalated
    escalate_roles: List[str] = field(default_factory=list)

    @property
    def overdue_by(self) -> int:
        return max(0, self.days - self.limit)


def _days_between(since, now) -> int:
    if not since:
        return 0
    return max(0, int((now - since).total_seconds() // 86400))


def age_rows_for(loan, rules: Dict[str, StageRule], multiple: Decimal, now=None) -> List[AgeRow]:
    now = now or timezone.now()
    rows = []
    clocks = []
    if loan.age_stage and loan.age_stage in rules:
        clocks.append((loan.age_stage, loan.age_stage_since))
    eng = engineering_since(loan)
    if eng and ENGINEERING in rules:
        clocks.append((ENGINEERING, eng))
    for stage, since in clocks:
        rule = rules[stage]
        days = _days_between(since, now)
        escalate_at = max(rule.days + 1, math.ceil(rule.days * float(multiple)))
        if days >= escalate_at:
            status = 'escalated'
        elif days > rule.days:
            status = 'overdue'
        elif days >= max(1, rule.days - 1) and rule.days > 1:
            status = 'due_soon'
        else:
            status = 'ok'
        rows.append(AgeRow(loan, stage, rule.label, since, days, rule.days, escalate_at,
                           rule.waiting_on, status, rule.escalate))
    return rows


def open_loans_queryset(qs=None):
    from loans.models import LoanRequest

    qs = qs if qs is not None else LoanRequest.objects.all()
    return (
        qs.exclude(status__iexact='rejected')
        .exclude(committee_status=LoanRequest.COMMITTEE_DECLINED)
        .exclude(disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL))
        .filter(writeoff_status__in=('', None))
        .select_related('branch', 'branch__district', 'current_approval_level', 'assigned_loan_officer',
                        'assigned_engineer')
    )


def ageing_rows(qs=None, *, policy=None, now=None) -> List[AgeRow]:
    """Every open stage clock in the queryset, most overdue first."""
    policy = policy or get_age_policy()
    rules = stage_rules(policy)
    now = now or timezone.now()
    rows = []
    for loan in open_loans_queryset(qs):
        rows.extend(age_rows_for(loan, rules, policy.escalate_after_multiple, now))
    rank = {'escalated': 0, 'overdue': 1, 'due_soon': 2, 'ok': 3}
    rows.sort(key=lambda r: (rank[r.status], -(r.days / max(1, r.limit))))
    return rows


# --------------------------------------------------------------------------- tick
def _already_told(user, loan, kind: str, since) -> bool:
    from loans.models import LoanNotification

    cutoff = timezone.now() - timedelta(hours=DEDUPE_HOURS)
    if since and since > cutoff:
        cutoff = since
    return LoanNotification.objects.filter(user=user, loan_request=loan, kind=kind, created_at__gte=cutoff).exists()


def tick_loan_age_alerts(*, now=None) -> Dict[str, int]:
    """Hourly: refresh stage clocks, alert on overdue stages, escalate long-overdue ones."""
    from django.urls import reverse
    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    counts = {'clocks_updated': 0, 'overdue': 0, 'escalated': 0}
    now = now or timezone.now()
    flags = _policy_flags()
    policy = get_age_policy()
    for loan in open_loans_queryset().iterator(chunk_size=200):
        if sync_stage_clock(loan, flags=flags, now=now, guess_if_new=True):
            counts['clocks_updated'] += 1
    if not policy.enabled:
        return counts

    rules = stage_rules(policy)
    for row in ageing_rows(policy=policy, now=now):
        if row.status not in ('overdue', 'escalated'):
            continue
        loan = row.loan
        url = reverse('loan_request_detail', args=[loan.pk])
        people = [u for u in waiting_on_users(loan, row.stage)
                  if u and not _already_told(u, loan, LoanNotification.KIND_STAGE_OVERDUE, row.since)]
        if people:
            counts['overdue'] += notify_users(
                people, loan_request=loan, kind=LoanNotification.KIND_STAGE_OVERDUE, url=url,
                title=f'Overdue: {loan.loan_request_id} — {row.label}',
                message=(f'{loan.applicant_name} has been at "{row.label}" for {row.days} days '
                         f'(limit {row.limit}). Please move it on or note why it is held.'),
            )
        if row.status == 'escalated':
            waiting = waiting_on_users(loan, row.stage)
            names = ', '.join(sorted({(u.get_full_name() or u.username) for u in waiting})) or 'nobody assigned'
            bosses = [u for u in _role_users(rules[row.stage].escalate, loan)
                      if not _already_told(u, loan, LoanNotification.KIND_STAGE_ESCALATED, row.since)]
            if bosses:
                counts['escalated'] += notify_users(
                    bosses, loan_request=loan, kind=LoanNotification.KIND_STAGE_ESCALATED, url=url,
                    title=f'Escalated: {loan.loan_request_id} — {row.label} {row.days} days',
                    message=(f'{loan.applicant_name} ({loan.branch.name if loan.branch_id else "head office"}) '
                             f'has been at "{row.label}" for {row.days} days, limit {row.limit}. '
                             f'Waiting on: {names}.'),
                )
    return counts
