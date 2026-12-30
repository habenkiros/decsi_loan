"""Loan classification and loan-loss provisioning.

Every disbursed loan still on the book gets a class each day from its days past due (CBS file,
else the arrears record in Loan Hub), using the bands and rates in Settings → Provisioning policy:

* Pass, Special Mention, Substandard, Doubtful, Loss by days past due;
* a rescheduled (workout approved) loan keeps at least the floor class until it has been current
  for the watch period;
* a written-off loan is Loss and is reported apart from the active book;
* Risk can move a loan to a worse class (with a reason), never to a better one than its days give.

Provision = (balance − optional collateral offset) × the class rate. A month-end run freezes the
figures with the movement against the last approved month; a second person approves and locks it.
Nothing is posted to the CBS general ledger: Finance books the monthly charge from the report.
"""
from __future__ import annotations

import calendar
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from loans.models import (
    CLASS_DOUBTFUL, CLASS_LOSS, CLASS_PASS, CLASS_SPECIAL, CLASS_SUBSTANDARD, LOAN_CLASS_CHOICES,
    LOAN_CLASS_ORDER,
)

logger = logging.getLogger(__name__)

CLASS_LABELS = dict(LOAN_CLASS_CHOICES)
NPL_RANK = LOAN_CLASS_ORDER.index(CLASS_SUBSTANDARD)  # Substandard or worse
CENT = Decimal('0.01')

VIEW_ROLES = {
    'admin', 'superadmin', 'finance_manager', 'risk_compliance', 'credit_head', 'ceo', 'vp', 'vp_operations',
    'vp_it', 'vp_customer_service', 'board_member', 'auditor', 'accountant', 'branch_manager',
    'district_manager',
}
RUN_ROLES = {'admin', 'superadmin', 'finance_manager', 'risk_compliance'}
POLICY_ROLES = {'admin', 'superadmin', 'credit_head', 'risk_compliance'}
DOWNGRADE_ROLES = {'admin', 'superadmin', 'credit_head', 'risk_compliance'}
DIGEST_ROLES = {'finance_manager', 'risk_compliance', 'credit_head', 'ceo', 'branch_manager', 'district_manager'}

# Hub arrears status → lowest days past due of the band (used when there are no CBS figures).
ARREARS_FROM_DAYS = {'current': 0, 'dpd_30': 1, 'dpd_60': 31, 'dpd_90': 61, 'npl': 91}
ARREARS_TO_DAYS = {'current': 0, 'dpd_30': 30, 'dpd_60': 60, 'dpd_90': 90, 'npl': None}


def rank(cls: str) -> int:
    try:
        return LOAN_CLASS_ORDER.index(cls)
    except ValueError:
        return 0


def worse(a: str, b: str) -> str:
    return a if rank(a) >= rank(b) else b


def get_policy():
    from loans.models import ProvisionPolicy

    return ProvisionPolicy.objects.first() or ProvisionPolicy.objects.create()


def _role(user) -> str:
    return 'superadmin' if getattr(user, 'is_superuser', False) else (getattr(user, 'role', '') or '')


def can_view(user) -> bool:
    return bool(user and user.is_authenticated and _role(user) in VIEW_ROLES)


def can_run(user) -> bool:
    return bool(user and user.is_authenticated and _role(user) in RUN_ROLES)


def can_edit_policy(user) -> bool:
    return bool(user and user.is_authenticated and _role(user) in POLICY_ROLES)


def can_downgrade(user) -> bool:
    return bool(user and user.is_authenticated and _role(user) in DOWNGRADE_ROLES)


def sees_runs(user) -> bool:
    """Month-end runs are for the whole organization."""
    from loans.reporting import is_org_wide_reporter

    return can_view(user) and (is_org_wide_reporter(user) or _role(user) == 'auditor')


def add_months(d: date, months: int) -> date:
    m = d.month - 1 + int(months)
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def policy_snapshot(policy) -> Dict[str, Any]:
    return {
        'bands': {CLASS_SPECIAL: policy.special_from_days, CLASS_SUBSTANDARD: policy.substandard_from_days,
                  CLASS_DOUBTFUL: policy.doubtful_from_days, CLASS_LOSS: policy.loss_from_days},
        'rates': {c: str(policy.rate_for(c)) for c in LOAN_CLASS_ORDER},
        'restructured_floor': policy.restructured_floor,
        'restructured_watch_months': policy.restructured_watch_months,
        'collateral_offset': policy.collateral_offset_percent if policy.collateral_offset_enabled else 0,
        'balance_basis': policy.balance_basis,
    }


def band_rows(policy) -> List[Dict[str, Any]]:
    """For the policy page and the report header: class, days range, rate."""
    starts = [0, policy.special_from_days, policy.substandard_from_days, policy.doubtful_from_days,
              policy.loss_from_days]
    rows = []
    for i, cls in enumerate(LOAN_CLASS_ORDER):
        end = starts[i + 1] - 1 if i + 1 < len(starts) else None
        rows.append({'code': cls, 'label': CLASS_LABELS[cls], 'from': starts[i], 'to': end,
                     'rate': policy.rate_for(cls)})
    return rows


# ---------------------------------------------------------------- the book

def book_queryset(base=None):
    """Disbursed loans still on the book (not repaid / closed). Written-off loans stay, flagged."""
    from loans.models import LoanRequest

    qs = base if base is not None else LoanRequest.objects.all()
    return (qs.filter(disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL))
            .exclude(collateral_aftercare__repaid_confirmed_at__isnull=False)
            .exclude(cbs_position__cbs_status='closed'))


def _has(obj, attr) -> bool:
    try:
        return getattr(obj, attr) is not None
    except Exception:
        return False


def days_past_due(loan, today: date) -> Tuple[int, str]:
    """(days, source): CBS file, else the Hub arrears status and how long the loan has been in it."""
    from loans.models import LoanArrearsEvent, LoanClassification

    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    if pos is not None and pos.days_past_due is not None:
        return int(pos.days_past_due), LoanClassification.SOURCE_CBS
    status = loan.arrears_status or 'current'
    low = ARREARS_FROM_DAYS.get(status, 0)
    if not low:
        return 0, LoanClassification.SOURCE_HUB
    since = (LoanArrearsEvent.objects.filter(loan_request=loan, to_status=status)
             .order_by('-changed_at').values_list('changed_at', flat=True).first())
    days = low
    if since:
        days = low + max(0, (today - timezone.localdate(since)).days)
    high = ARREARS_TO_DAYS.get(status)
    if high is not None:
        days = min(days, high)
    return days, LoanClassification.SOURCE_HUB


def balance_of(loan, policy) -> Tuple[Decimal, bool]:
    """(balance, from_cbs)."""
    from loans.repeat_loans import base_amount

    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    if pos is not None:
        v = pos.principal_outstanding if policy.balance_basis == policy.BALANCE_PRINCIPAL else pos.total_outstanding
        if v is None:
            v = pos.total_outstanding
        if v is not None:
            return Decimal(v), True
    return base_amount(loan), False


def is_written_off(loan) -> bool:
    from loans.models import LoanRequest

    if loan.writeoff_status == LoanRequest.WRITEOFF_APPROVED:
        return True
    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    return bool(pos is not None and pos.cbs_status == 'written_off')


def classify(loan, *, today: date, policy, row=None) -> Dict[str, Any]:
    """Class, reason and provision for one loan (does not save)."""
    from loans.models import LoanClassification, LoanRequest

    days, source = days_past_due(loan, today)
    days_class = policy.class_for_days(days)
    cls = days_class
    hub = ' (Loan Hub arrears record, no CBS figures)' if source == LoanClassification.SOURCE_HUB else ''
    reason = f'{days} days past due{hub}.'

    current_since = None
    if days == 0:
        current_since = (row.current_since if row is not None and row.current_since else None) or today
    watch_until = None
    cleared = row.watch_cleared_on if row is not None else None
    if loan.workout_status == LoanRequest.WORKOUT_APPROVED and loan.workout_decided_at:
        decided = timezone.localdate(loan.workout_decided_at)
        if cleared and cleared >= decided:
            pass  # watch period already passed after this reschedule
        else:
            cleared = None
            if current_since:
                watch_until = add_months(max(decided, current_since), policy.restructured_watch_months)
            if watch_until and today >= watch_until:
                cleared = today
                watch_until = None
            elif rank(policy.restructured_floor) > rank(cls):
                cls = policy.restructured_floor
                if watch_until:
                    reason = (f'Rescheduled on {decided:%d %b %Y}: at least {CLASS_LABELS[cls]} until current for '
                              f'{policy.restructured_watch_months} months ({watch_until:%d %b %Y}). {reason}')
                else:
                    reason = (f'Rescheduled on {decided:%d %b %Y} and not current: at least {CLASS_LABELS[cls]}. '
                              f'{reason}')

    written_off = is_written_off(loan)
    if written_off:
        cls = CLASS_LOSS
        reason = f'Written off. {reason}'

    manual = row.manual_class if row is not None else ''
    if manual and rank(manual) > rank(cls):
        cls = manual
        reason = f'Downgraded by Risk: {row.manual_reason} {reason}'.strip()

    balance, from_cbs = balance_of(loan, policy)
    if source == LoanClassification.SOURCE_CBS and not from_cbs:
        source = LoanClassification.SOURCE_HUB
    offset = Decimal('0')
    if policy.collateral_offset_enabled and cls != CLASS_LOSS and not written_off and balance > 0:
        from loans.repeat_loans import collateral_value
        value = collateral_value(loan)
        if value:
            offset = min(balance, (Decimal(value) * Decimal(policy.collateral_offset_percent) / 100).quantize(CENT))
    rate = Decimal(policy.rate_for(cls))
    provision = Decimal('0') if written_off else ((balance - offset) * rate / 100).quantize(CENT)
    return {
        'loan_class': cls, 'days_class': days_class, 'reason': reason[:255], 'days_past_due': days,
        'source': source, 'balance': balance.quantize(CENT), 'collateral_offset': offset, 'rate': rate,
        'provision': max(provision, Decimal('0')), 'written_off': written_off, 'current_since': current_since,
        'watch_until': watch_until, 'watch_cleared_on': cleared,
    }


def refresh(loan, *, today: Optional[date] = None, policy=None, by=None, note: str = ''):
    """Save today's class on the loan's LoanClassification row; record a class change."""
    from loans.models import LoanClassEvent, LoanClassification

    today = today or timezone.localdate()
    policy = policy or get_policy()
    row = LoanClassification.objects.filter(loan_request=loan).first()
    new = row is None
    if new:
        row = LoanClassification(loan_request=loan)
    before = '' if new else row.loan_class
    result = classify(loan, today=today, policy=policy, row=None if new else row)
    for k, v in result.items():
        setattr(row, k, v)
    row.worst_class = worse(row.worst_class or CLASS_PASS, row.loan_class)
    row.as_of_date = today
    row.save()
    if before != row.loan_class:
        LoanClassEvent.objects.create(
            loan_request=loan, on_date=today, from_class=before, to_class=row.loan_class,
            days_past_due=row.days_past_due, reason=(note or row.reason)[:255], by=by)
    return row


def refresh_all(*, today: Optional[date] = None) -> Dict[str, int]:
    from loans.models import ProvisionDailyTotal

    today = today or timezone.localdate()
    policy = get_policy()
    counts = {'loans': 0, 'changed': 0, 'failed': 0}
    by_branch: Dict[str, Decimal] = defaultdict(Decimal)
    total = Decimal('0')
    qs = book_queryset().select_related('cbs_position', 'collateral_aftercare', 'appraisal', 'category', 'branch',
                                      'classification')
    for loan in qs.iterator(chunk_size=200):
        try:
            before = getattr(getattr(loan, 'classification', None), 'loan_class', None) \
                if _has(loan, 'classification') else None
            row = refresh(loan, today=today, policy=policy)
        except Exception:
            counts['failed'] += 1
            logger.warning('classification failed for loan %s', loan.pk, exc_info=True)
            continue
        counts['loans'] += 1
        if before is not None and before != row.loan_class:
            counts['changed'] += 1
        if not row.written_off:
            total += row.provision
            by_branch[str(loan.branch_id or '')] += row.provision
    ProvisionDailyTotal.objects.update_or_create(
        on_date=today, defaults={'total': total, 'by_branch': {k: str(v) for k, v in by_branch.items()}})
    return counts


def refresh_loans(loan_ids) -> None:
    from loans.models import LoanRequest

    policy = get_policy()
    for loan in book_queryset(LoanRequest.objects.filter(pk__in=list(loan_ids))):
        try:
            refresh(loan, policy=policy)
        except Exception:
            logger.warning('classification failed for loan %s', loan.pk, exc_info=True)


# ---------------------------------------------------------------- manual downgrade

def set_manual(loan, user, cls: str, reason: str, review_on: Optional[date] = None):
    from loans.models import LoanClassification

    reason = (reason or '').strip()
    if cls not in LOAN_CLASS_ORDER:
        raise ValueError('Choose a class.')
    if not reason:
        raise ValueError('Give the reason for the downgrade.')
    row = LoanClassification.objects.filter(loan_request=loan).first() or refresh(loan)
    automatic = classify(loan, today=timezone.localdate(), policy=get_policy(),
                         row=_without_manual(row))['loan_class']
    if rank(cls) <= rank(automatic):
        raise ValueError(f'The loan is already {CLASS_LABELS[automatic]} from its days past due. '
                         f'A manual class can only be worse.')
    row.manual_class = cls
    row.manual_reason = reason[:255]
    row.manual_review_on = review_on
    row.manual_by = user
    row.manual_at = timezone.now()
    row.save(update_fields=['manual_class', 'manual_reason', 'manual_review_on', 'manual_by', 'manual_at'])
    return refresh(loan, by=user, note=f'Downgraded by {_name(user)}: {reason}')


def clear_manual(loan, user):
    from loans.models import LoanClassification

    row = LoanClassification.objects.filter(loan_request=loan).first()
    if row is None or not row.manual_class:
        raise ValueError('There is no manual class on this loan.')
    row.manual_class = ''
    row.manual_reason = ''
    row.manual_review_on = None
    row.manual_by = user
    row.manual_at = timezone.now()
    row.save(update_fields=['manual_class', 'manual_reason', 'manual_review_on', 'manual_by', 'manual_at'])
    return refresh(loan, by=user, note=f'Manual class removed by {_name(user)}.')


def _without_manual(row):
    from copy import copy

    clone = copy(row)
    clone.manual_class = ''
    return clone


def _name(user) -> str:
    return (user.get_full_name() or user.username) if user else 'system'


# ---------------------------------------------------------------- current book summaries

def _sum(field):
    return Coalesce(Sum(field), Value(Decimal('0')), output_field=DecimalField(max_digits=22, decimal_places=2))


def class_table(loan_qs) -> Dict[str, Any]:
    """Current book by class (active loans), plus written-off and not-classified counts."""
    from loans.models import LoanClassification

    book = book_queryset(loan_qs)
    rows_qs = LoanClassification.objects.filter(loan_request__in=book.values('pk'))
    active = rows_qs.filter(written_off=False)
    totals = active.aggregate(n=Count('id'), bal=_sum('balance'), prov=_sum('provision'))
    by = {r['loan_class']: r for r in active.order_by().values('loan_class').annotate(
        n=Count('id'), bal=_sum('balance'), prov=_sum('provision'))}
    rows = []
    for cls in LOAN_CLASS_ORDER:
        r = by.get(cls, {'n': 0, 'bal': Decimal('0'), 'prov': Decimal('0')})
        rows.append({'code': cls, 'label': CLASS_LABELS[cls], 'count': r['n'], 'balance': r['bal'],
                     'provision': r['prov'], 'share': _pct(r['bal'], totals['bal'])})
    npl = active.filter(loan_class__in=LOAN_CLASS_ORDER[NPL_RANK:]).aggregate(n=Count('id'), bal=_sum('balance'))
    wo = rows_qs.filter(written_off=True).aggregate(n=Count('id'), bal=_sum('balance'))
    return {
        'rows': rows, 'count': totals['n'], 'balance': totals['bal'], 'provision': totals['prov'],
        'coverage': _pct(totals['prov'], totals['bal']),
        'npl_count': npl['n'], 'npl_balance': npl['bal'], 'npl_rate': _pct(npl['bal'], totals['bal']),
        'written_off_count': wo['n'], 'written_off_balance': wo['bal'],
        'not_classified': book.filter(classification__isnull=True).count(),
        'manual': rows_qs.exclude(manual_class='').count(),
        'hub_source': active.filter(source=LoanClassification.SOURCE_HUB).count(),
    }


def _pct(part, whole) -> float:
    whole = Decimal(whole or 0)
    return round(float(Decimal(part or 0) / whole * 100), 2) if whole else 0.0


def group_table(loan_qs, key: str) -> List[Dict[str, Any]]:
    """Active book by branch or product: balance, NPL, provision."""
    from loans.models import LoanClassification

    field = {'branch': 'loan_request__branch__name', 'category': 'loan_request__category__name',
             'officer': 'loan_request__assigned_loan_officer__username'}[key]
    rows_qs = LoanClassification.objects.filter(loan_request__in=book_queryset(loan_qs).values('pk'),
                                                written_off=False)
    out = []
    for r in rows_qs.order_by().values(field).annotate(
            n=Count('id'), bal=_sum('balance'), prov=_sum('provision'),
            npl=_sum_filtered('balance', Q(loan_class__in=LOAN_CLASS_ORDER[NPL_RANK:]))).order_by(field):
        out.append({'label': r[field] or '—', 'count': r['n'], 'balance': r['bal'], 'provision': r['prov'],
                    'npl': r['npl'], 'npl_rate': _pct(r['npl'], r['bal']), 'coverage': _pct(r['prov'], r['bal'])})
    return out


def _sum_filtered(field, q):
    return Coalesce(Sum(field, filter=q), Value(Decimal('0')), output_field=DecimalField(max_digits=22, decimal_places=2))


def scoped_loans(user):
    from loans.reporting import reporting_base_queryset

    return reporting_base_queryset(user)


# ---------------------------------------------------------------- month-end run

def _line_from(loan, row):
    from loans.models import ProvisionRunLine

    return ProvisionRunLine(
        loan_request=loan, loan_ref=loan.loan_request_id or str(loan.pk), applicant_name=loan.applicant_name or '',
        branch_id=loan.branch_id, branch_name=getattr(loan.branch, 'name', '') or '',
        category_id=loan.category_id, category_name=getattr(loan.category, 'name', '') or '',
        loan_class=row.loan_class, days_past_due=row.days_past_due, source=row.source, balance=row.balance,
        collateral_offset=row.collateral_offset, rate=row.rate, provision=row.provision,
        written_off=row.written_off, reason=row.reason,
    )


def previous_approved(period_end: date):
    from loans.models import ProvisionRun

    return (ProvisionRun.objects.filter(status=ProvisionRun.STATUS_APPROVED, period_end__lt=period_end)
            .order_by('-period_end').first())


def compute_run(period_end: date, user=None, *, today: Optional[date] = None):
    """Create or recompute the draft run for a month end (refreshes every loan first)."""
    from loans.cbs_import import latest_applied
    from loans.models import LoanClassification, ProvisionRun, ProvisionRunLine

    run = ProvisionRun.objects.filter(period_end=period_end).first()
    if run is not None and run.is_locked:
        raise ValueError(f'The run for {period_end:%d %b %Y} is approved and locked.')
    today = today or timezone.localdate()
    refresh_all(today=today)
    policy = get_policy()
    with transaction.atomic():
        if run is None:
            run = ProvisionRun.objects.create(period_end=period_end, created_by=user)
        else:
            run.lines.all().delete()
            run.created_by = user
        lines = []
        rows = {r.loan_request_id: r for r in LoanClassification.objects.filter(
            loan_request__in=book_queryset().values('pk'))}
        for loan in book_queryset().select_related('branch', 'category'):
            row = rows.get(loan.pk)
            if row is not None:
                ln = _line_from(loan, row)
                ln.run = run
                lines.append(ln)
        ProvisionRunLine.objects.bulk_create(lines, batch_size=500)
        run.previous = previous_approved(period_end)
        run.policy = policy_snapshot(policy)
        run.totals = run_totals(lines)
        run.movement = movement(run.previous, lines)
        from loans.writeoff import recoveries_between
        run.movement['recovered'] = str(recoveries_between(
            run.previous.period_end if run.previous else add_months(period_end, -1), period_end))
        latest = latest_applied()
        run.cbs_as_of = latest.as_of_date if latest else None
        run.computed_at = timezone.now()
        run.save()
    return run


def run_totals(lines) -> Dict[str, Any]:
    by = {c: {'count': 0, 'balance': Decimal('0'), 'provision': Decimal('0')} for c in LOAN_CLASS_ORDER}
    wo = {'count': 0, 'balance': Decimal('0')}
    for ln in lines:
        if ln.written_off:
            wo['count'] += 1
            wo['balance'] += ln.balance
            continue
        slot = by[ln.loan_class]
        slot['count'] += 1
        slot['balance'] += ln.balance
        slot['provision'] += ln.provision
    bal = sum((v['balance'] for v in by.values()), Decimal('0'))
    prov = sum((v['provision'] for v in by.values()), Decimal('0'))
    npl = sum((by[c]['balance'] for c in LOAN_CLASS_ORDER[NPL_RANK:]), Decimal('0'))
    return {
        'classes': {c: {'count': v['count'], 'balance': str(v['balance']), 'provision': str(v['provision'])}
                    for c, v in by.items()},
        'count': sum(v['count'] for v in by.values()), 'balance': str(bal), 'provision': str(prov),
        'npl_balance': str(npl), 'npl_rate': _pct(npl, bal), 'coverage': _pct(prov, bal),
        'written_off_count': wo['count'], 'written_off_balance': str(wo['balance']),
    }


def movement(previous, lines) -> Dict[str, Any]:
    """Provision movement against the previous approved run."""
    prev = {}
    if previous is not None:
        for ln in previous.lines.all().only('loan_request_id', 'loan_class', 'provision', 'written_off'):
            if ln.loan_request_id:
                prev[ln.loan_request_id] = ln
    cur = {ln.loan_request_id: ln for ln in lines if ln.loan_request_id}
    m = {k: Decimal('0') for k in ('opening', 'new', 'increase', 'release', 'repaid', 'used', 'closing')}
    n = {k: 0 for k in ('new', 'repaid', 'written_off', 'worse', 'better')}
    matrix: Dict[str, Dict[str, int]] = {}
    for lid, p in prev.items():
        if not p.written_off:
            m['opening'] += p.provision
    for lid, c in cur.items():
        if c.written_off:
            p = prev.get(lid)
            if p is not None and not p.written_off:
                m['used'] += p.provision
                n['written_off'] += 1
            continue
        m['closing'] += c.provision
        p = prev.get(lid)
        if p is None or p.written_off:
            m['new'] += c.provision
            n['new'] += 1
            continue
        delta = c.provision - p.provision
        if delta > 0:
            m['increase'] += delta
        else:
            m['release'] += -delta
        if p.loan_class != c.loan_class:
            matrix.setdefault(p.loan_class, {}).setdefault(c.loan_class, 0)
            matrix[p.loan_class][c.loan_class] += 1
            n['worse' if rank(c.loan_class) > rank(p.loan_class) else 'better'] += 1
    for lid, p in prev.items():
        if lid not in cur and not p.written_off:
            m['repaid'] += p.provision
            n['repaid'] += 1
    charge = m['new'] + m['increase'] - m['release'] - m['repaid']
    return {**{k: str(v) for k, v in m.items()}, 'charge': str(charge), 'counts': n, 'matrix': matrix,
            'previous_period': previous.period_end.isoformat() if previous else ''}


def approve_run(run, user, note: str = ''):
    if run.is_locked:
        raise ValueError('This run is already approved.')
    if not can_run(user):
        raise ValueError('Only Finance, Risk and admins approve a provisioning run.')
    if run.created_by_id and run.created_by_id == user.pk:
        raise ValueError('A second person approves the run: you prepared it.')
    earlier = type(run).objects.filter(period_end__lt=run.period_end, status=run.STATUS_DRAFT).exists()
    if earlier:
        raise ValueError('Approve or delete the earlier draft run first.')
    prev = previous_approved(run.period_end)
    if (prev.pk if prev else None) != run.previous_id:
        raise ValueError('An earlier month was approved after this run was prepared. Recompute it first.')
    run.status = run.STATUS_APPROVED
    run.approved_by = user
    run.approved_at = timezone.now()
    if note:
        run.note = note
    run.save(update_fields=['status', 'approved_by', 'approved_at', 'note'])
    return run


def delete_run(run) -> None:
    if run.is_locked:
        raise ValueError('An approved run cannot be deleted.')
    run.delete()


def auto_month_end(*, today: Optional[date] = None):
    """On the last day of the month, prepare the draft run if nobody has."""
    from loans.models import ProvisionRun

    today = today or timezone.localdate()
    policy = get_policy()
    if not policy.auto_month_end_run or today != month_end(today):
        return None
    if ProvisionRun.objects.filter(period_end=today).exists():
        return None
    return compute_run(today, None, today=today)


def run_group(run, key: str) -> List[Dict[str, Any]]:
    field = {'branch': 'branch_name', 'category': 'category_name'}[key]
    out = []
    for r in (run.lines.filter(written_off=False).order_by().values(field)
              .annotate(n=Count('id'), bal=_sum('balance'), prov=_sum('provision'),
                        npl=_sum_filtered('balance', Q(loan_class__in=LOAN_CLASS_ORDER[NPL_RANK:])))
              .order_by(field)):
        out.append({'label': r[field] or '—', 'count': r['n'], 'balance': r['bal'], 'provision': r['prov'],
                    'npl': r['npl'], 'npl_rate': _pct(r['npl'], r['bal']), 'coverage': _pct(r['prov'], r['bal'])})
    return out


def run_class_rows(run) -> List[Dict[str, Any]]:
    t = run.totals or {}
    classes = t.get('classes', {})
    total = Decimal(t.get('balance') or 0)
    rate = (run.policy or {}).get('rates', {})
    rows = []
    for c in LOAN_CLASS_ORDER:
        v = classes.get(c, {})
        bal = Decimal(v.get('balance') or 0)
        rows.append({'code': c, 'label': CLASS_LABELS[c], 'count': v.get('count', 0), 'balance': bal,
                     'provision': Decimal(v.get('provision') or 0), 'rate': rate.get(c, ''),
                     'share': _pct(bal, total)})
    return rows


MOVEMENT_ROWS = (
    ('opening', 'Opening provision (last approved month)'),
    ('new', 'New loans'),
    ('increase', 'Increases on existing loans'),
    ('release', 'Releases on existing loans'),
    ('repaid', 'Released: loans repaid or closed'),
    ('used', 'Used by write-offs'),
    ('closing', 'Closing provision'),
    ('recovered', 'Memo: recovered on written-off loans in the month'),
)


def movement_rows(run) -> List[Tuple[str, Decimal]]:
    m = run.movement or {}
    return [(label, Decimal(m.get(key) or 0)) for key, label in MOVEMENT_ROWS]


# ---------------------------------------------------------------- exports

def workbook(run) -> BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from loans.reporting import _autosize, _write_header

    wb = Workbook()
    ws = wb.active
    ws.title = 'Summary'
    ws.append([f'DECSI — loan classification and provision, {run.period_end:%d %B %Y}'])
    ws['A1'].font = Font(bold=True, size=14)
    ws.append(['Status', run.get_status_display()])
    ws.append(['Prepared', f'{timezone.localtime(run.computed_at):%d %b %Y %H:%M}' if run.computed_at else '—',
               _name(run.created_by) if run.created_by else 'Scheduled run'])
    ws.append(['Approved', f'{timezone.localtime(run.approved_at):%d %b %Y %H:%M}' if run.approved_at else '—',
               _name(run.approved_by) if run.approved_by else ''])
    ws.append(['CBS figures as of', f'{run.cbs_as_of:%d %b %Y}' if run.cbs_as_of else 'No CBS file'])
    ws.append([])
    _write_header(ws, ['Class', 'Rate %', 'Loans', 'Balance (ETB)', 'Share %', 'Provision (ETB)'])
    for r in run_class_rows(run):
        ws.append([r['label'], float(r['rate'] or 0), r['count'], float(r['balance']), r['share'],
                   float(r['provision'])])
    t = run.totals or {}
    ws.append(['Total active book', '', t.get('count', 0), float(t.get('balance') or 0), 100,
               float(t.get('provision') or 0)])
    ws.append(['NPL (Substandard or worse) %', t.get('npl_rate', 0)])
    ws.append(['Provision coverage %', t.get('coverage', 0)])
    ws.append(['Written off (not in the active book)', '', t.get('written_off_count', 0),
               float(t.get('written_off_balance') or 0)])
    _autosize(ws, max_width=50)

    for key, title in (('branch', 'By branch'), ('category', 'By product')):
        ws = wb.create_sheet(title)
        _write_header(ws, [title[3:].title(), 'Loans', 'Balance (ETB)', 'NPL (ETB)', 'NPL %', 'Provision (ETB)',
                           'Coverage %'])
        for r in run_group(run, key):
            ws.append([r['label'], r['count'], float(r['balance']), float(r['npl']), r['npl_rate'],
                       float(r['provision']), r['coverage']])
        _autosize(ws)

    ws = wb.create_sheet('Loans')
    _write_header(ws, ['Loan', 'Customer', 'Branch', 'Product', 'Class', 'Days past due', 'Source',
                       'Balance (ETB)', 'Collateral offset (ETB)', 'Rate %', 'Provision (ETB)', 'Written off',
                       'Reason'])
    for ln in run.lines.all().order_by('branch_name', 'loan_ref'):
        ws.append([ln.loan_ref, ln.applicant_name, ln.branch_name, ln.category_name, CLASS_LABELS[ln.loan_class],
                   ln.days_past_due, 'CBS' if ln.source == 'cbs' else 'Loan Hub', float(ln.balance),
                   float(ln.collateral_offset), float(ln.rate), float(ln.provision),
                   'Yes' if ln.written_off else '', ln.reason])
    _autosize(ws, max_width=60)

    ws = wb.create_sheet('Movement')
    prev = (run.movement or {}).get('previous_period') or 'none (first run)'
    ws.append([f'Against the last approved month: {prev}'])
    _write_header(ws, ['Movement', 'ETB'])
    for label, v in movement_rows(run):
        ws.append([label, float(v)])
    ws.append(['Net charge for the month', float(Decimal((run.movement or {}).get('charge') or 0))])
    ws.append([])
    ws.append(['Class moves (loans)', 'From', 'To', 'Loans'])
    for f, tos in ((run.movement or {}).get('matrix') or {}).items():
        for t_, n in tos.items():
            ws.append(['', CLASS_LABELS.get(f, f), CLASS_LABELS.get(t_, t_), n])
    _autosize(ws, max_width=50)
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


def summary_pdf(run) -> bytes:
    from xml.sax.saxutils import escape as esc

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def money(v):
        return f'{Decimal(v or 0):,.2f}'

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm, topMargin=1.8 * cm,
                            bottomMargin=1.8 * cm, title=f'Provision {run.period_end}', author='DECSI')
    ss = getSampleStyleSheet()
    body = ParagraphStyle('b', parent=ss['BodyText'], fontSize=9.5, leading=13)
    head = ParagraphStyle('h', parent=ss['Title'], fontSize=14, leading=18)
    h2 = ParagraphStyle('h2', parent=ss['Heading3'], fontSize=11, spaceBefore=8)
    style = TableStyle([('FONTSIZE', (0, 0), (-1, -1), 8.5), ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
                        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e9efe9')),
                        ('ALIGN', (1, 0), (-1, -1), 'RIGHT')])
    t = run.totals or {}
    story = [Paragraph('Dedebit Credit and Saving Institution (DECSI)', body),
             Paragraph(f'Loan classification and provision — {run.period_end:%d %B %Y}', head),
             Paragraph(esc(f'Status: {run.get_status_display()}. CBS figures as of '
                           f'{run.cbs_as_of:%d %b %Y}.' if run.cbs_as_of else
                           f'Status: {run.get_status_display()}. No CBS file applied yet.'), body),
             Spacer(1, 6), Paragraph('By class', h2)]
    rows = [['Class', 'Rate %', 'Loans', 'Balance (ETB)', 'Share %', 'Provision (ETB)']]
    for r in run_class_rows(run):
        rows.append([r['label'], r['rate'], r['count'], money(r['balance']), f"{r['share']}", money(r['provision'])])
    rows.append(['Total', '', t.get('count', 0), money(t.get('balance')), '100', money(t.get('provision'))])
    story.append(Table(rows, style=style, hAlign='LEFT'))
    story.append(Paragraph(f"NPL (Substandard or worse): {t.get('npl_rate', 0)}% of the book. Provision coverage: "
                           f"{t.get('coverage', 0)}%. Written off: {t.get('written_off_count', 0)} loans, ETB "
                           f"{money(t.get('written_off_balance'))} (not in the active book).", body))
    story.append(Paragraph('Movement', h2))
    mrows = [['', 'ETB']] + [[label, money(v)] for label, v in movement_rows(run)]
    mrows.append(['Net charge for the month', money((run.movement or {}).get('charge'))])
    story.append(Table(mrows, style=style, hAlign='LEFT'))
    story.append(Paragraph('By branch', h2))
    brows = [['Branch', 'Loans', 'Balance', 'NPL %', 'Provision']]
    for r in run_group(run, 'branch'):
        brows.append([r['label'], r['count'], money(r['balance']), f"{r['npl_rate']}", money(r['provision'])])
    story.append(Table(brows, style=style, hAlign='LEFT'))
    story.append(Spacer(1, 14))
    prepared = _name(run.created_by) if run.created_by else 'Scheduled run'
    approved = (f'{_name(run.approved_by)}, {timezone.localtime(run.approved_at):%d %b %Y %H:%M}'
                if run.approved_at else 'Not approved yet')
    story.append(Paragraph(esc(f'Prepared by: {prepared}. Approved by: {approved}.'), body))
    story.append(Paragraph('Not posted to the CBS general ledger: Finance books the monthly charge from this report.',
                           body))
    doc.build(story)
    return buf.getvalue()


def current_workbook(loan_qs, scope_label: str) -> BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from loans.models import LoanClassification
    from loans.reporting import _autosize, _write_header

    wb = Workbook()
    ws = wb.active
    ws.title = 'Loans'
    ws.append([f'Loan classification today — {scope_label}'])
    ws['A1'].font = Font(bold=True, size=13)
    _write_header(ws, ['Loan', 'Customer', 'Branch', 'Product', 'Class', 'Days past due', 'Source', 'Balance (ETB)',
                       'Collateral offset (ETB)', 'Rate %', 'Provision (ETB)', 'Written off', 'Reason'])
    rows = (LoanClassification.objects.filter(loan_request__in=book_queryset(loan_qs).values('pk'))
            .select_related('loan_request__branch', 'loan_request__category').order_by('loan_request__loan_request_id'))
    for r in rows:
        ln = r.loan_request
        ws.append([ln.loan_request_id, ln.applicant_name, getattr(ln.branch, 'name', ''),
                   getattr(ln.category, 'name', ''), CLASS_LABELS[r.loan_class], r.days_past_due,
                   'CBS' if r.source == 'cbs' else 'Loan Hub', float(r.balance), float(r.collateral_offset),
                   float(r.rate), float(r.provision), 'Yes' if r.written_off else '', r.reason])
    _autosize(ws, max_width=60)
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


# ---------------------------------------------------------------- digest

def digest_summary(user, *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """Loans that moved into Substandard or worse yesterday, and the provision change."""
    from loans.models import LoanClassEvent, ProvisionDailyTotal
    from loans.reporting import is_org_wide_reporter

    if _role(user) not in DIGEST_ROLES and not getattr(user, 'is_superuser', False):
        return None
    try:
        today = today or timezone.localdate()
        yesterday = today - timedelta(days=1)
        scope = scoped_loans(user)
        moved = (LoanClassEvent.objects.filter(loan_request__in=scope.values('pk'), on_date=yesterday,
                                               to_class__in=LOAN_CLASS_ORDER[NPL_RANK:])
                 .exclude(from_class='').exclude(from_class__in=LOAN_CLASS_ORDER[NPL_RANK:])
                 .select_related('loan_request'))
        moved = [e for e in moved if rank(e.to_class) > rank(e.from_class)]
        last = ProvisionDailyTotal.objects.filter(on_date__lte=yesterday).order_by('-on_date').first()
        before = ProvisionDailyTotal.objects.filter(on_date__lt=last.on_date).order_by('-on_date').first() \
            if last else None
        change = None
        if last and before:
            if is_org_wide_reporter(user):
                change = Decimal(last.total) - Decimal(before.total)
            else:
                ids = {str(b) for b in scope.values_list('branch_id', flat=True).distinct()}
                change = (sum((Decimal(v) for k, v in last.by_branch.items() if k in ids), Decimal('0'))
                          - sum((Decimal(v) for k, v in before.by_branch.items() if k in ids), Decimal('0')))
        if not moved and not change:
            return None
        return {'moved': [{'loan': e.loan_request.loan_request_id, 'name': e.loan_request.applicant_name,
                           'from': CLASS_LABELS.get(e.from_class, ''), 'to': CLASS_LABELS[e.to_class],
                           'days': e.days_past_due} for e in moved[:10]],
                'moved_count': len(moved), 'change': change}
    except Exception:
        logger.warning('provisioning digest failed for %s', getattr(user, 'pk', None), exc_info=True)
        return None
