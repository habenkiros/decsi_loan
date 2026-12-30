"""Loan restructuring and rescheduling: request, checks, approval levels, addendum, booking, results.

Flow: the officer proposes new terms (term extension, grace, interest-only months, unpaid interest
added to the balance, a new rate or frequency) -> the new schedule is built from today's balance and
checked against the policy -> an approver at the right level approves, rejects or sends it back
(never the person who asked, nor the loan's own officer) -> the borrower signs an addendum (when
agreement signing is on) -> Finance books it in core banking by hand and enters the reference ->
the new schedule replaces the Hub schedule and the loan counts as rescheduled from that day.

Balance: the latest CBS loan file (principal outstanding, unpaid interest, overdue amount). Without
one, the Hub schedule's balance after the last instalment already due, and unpaid interest unknown.

Unpaid interest is added to the balance only when the officer ticks that option; otherwise it stays
due and is collected with the first new instalment.

The old single reschedule fields on the loan (``workout_*``) are kept in step with the latest
restructure, so provisioning, repeat loans and the reports keep reading them.
"""
from __future__ import annotations

import io
import logging
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

CENT = Decimal('0.01')
POLICY_ROLES = {'admin', 'superadmin', 'credit_head', 'risk_compliance'}
REQUEST_ROLES = {'loan_officer', 'credit_loan_officer', 'branch_manager', 'district_manager', 'credit_head',
                 'cooperative_manager'}
BOOK_ROLES = {'finance_manager', 'accountant'}
VIEW_ROLES = REQUEST_ROLES | BOOK_ROLES | {'risk_compliance', 'auditor', 'ceo', 'admin', 'superadmin',
                                          'legal_officer', 'vp', 'vp_operations'}
# Who can approve at a level: the level's role (scoped to the loan's branch / district), or any
# role of a higher level, or a superuser.
BRANCH_SCOPED = {'branch_manager'}
DISTRICT_SCOPED = {'district_manager'}
ROLE_LABELS = {
    'branch_manager': 'Branch Manager', 'district_manager': 'District Manager',
    'credit_head': 'Credit Department Head', 'ceo': 'Chief Executive Officer',
    'finance_manager': 'Finance Manager', 'risk_compliance': 'Risk & Compliance Officer',
}
HORIZONS = (3, 6, 12)


def _q(v) -> Decimal:
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


def _role(user) -> str:
    if user is None or not getattr(user, 'is_authenticated', False):
        return ''
    return 'superadmin' if user.is_superuser else (getattr(user, 'role', '') or '')


def _name(user) -> str:
    if user is None:
        return ''
    return user.get_full_name() or user.username


def _has(obj, attr) -> bool:
    try:
        return getattr(obj, attr) is not None
    except Exception:
        return False


# ---------------------------------------------------------------- policy and permissions

def get_policy():
    from loans.models import RestructurePolicy

    return RestructurePolicy.objects.first() or RestructurePolicy.objects.create()


def can_edit_policy(user) -> bool:
    return _role(user) in POLICY_ROLES


def can_view(user) -> bool:
    return _role(user) in VIEW_ROLES


def can_request(user, loan=None) -> bool:
    role = _role(user)
    if role not in REQUEST_ROLES and role != 'superadmin':
        return False
    if loan is None:
        return True
    return in_scope(user, loan)


def can_book(user) -> bool:
    return _role(user) in BOOK_ROLES or _role(user) == 'superadmin'


def scope_queryset(user):
    from loans.reporting import reporting_base_queryset

    return reporting_base_queryset(user)


def in_scope(user, loan) -> bool:
    return scope_queryset(user).filter(pk=loan.pk).exists()


def tiers(policy) -> List[Dict[str, Any]]:
    from loans.models import _restructure_default_tiers

    rows = [t for t in (policy.tiers or []) if isinstance(t, dict) and t.get('role')]
    return rows or _restructure_default_tiers()


def level_for(policy, balance: Decimal, *, rate_change: bool, capitalised: bool, repeat: bool
              ) -> Tuple[int, List[str]]:
    """(index into the levels, why it is higher than the balance alone)."""
    levels = tiers(policy)
    idx = len(levels) - 1
    for i, t in enumerate(levels):
        up_to = t.get('up_to')
        if up_to in (None, '') or balance <= Decimal(str(up_to)):
            idx = i
            break
    why = []
    if rate_change and policy.escalate_rate_change:
        why.append('the rate changes')
    if capitalised and policy.escalate_capitalise:
        why.append('unpaid interest is added to the balance')
    if repeat and policy.escalate_repeat:
        why.append('the loan was restructured before')
    if why:
        idx = min(idx + 1, len(levels) - 1)
    return idx, why


def _user_level(user, policy) -> int:
    """Highest level index this user's role holds (-1 when none)."""
    role = _role(user)
    best = -1
    for i, t in enumerate(tiers(policy)):
        if t.get('role') == role:
            best = i
    return best


def _scope_ok(user, loan, role: str) -> bool:
    if role in BRANCH_SCOPED:
        return bool(user.branch_id and loan.branch_id == user.branch_id)
    if role in DISTRICT_SCOPED:
        district = getattr(loan, 'district_id', None) or getattr(getattr(loan, 'branch', None), 'district_id', None)
        return bool(getattr(user, 'district_id', None) and district == user.district_id)
    return True


def decide_problem(user, r, policy=None) -> str:
    """Why this user cannot decide this request ('' when they can)."""
    from loans.models import LoanRestructure

    if r.status != LoanRestructure.STATUS_SUBMITTED:
        return 'This request is not waiting for a decision.'
    if r.requested_by_id and r.requested_by_id == user.pk:
        return 'You asked for this restructure, so someone else must decide it.'
    if r.loan_request.assigned_loan_officer_id == user.pk:
        return 'You are the loan officer on this loan, so someone else must decide it.'
    if user.is_superuser:
        return ''
    policy = policy or get_policy()
    mine = _user_level(user, policy)
    if mine < r.required_level:
        return f'This request needs a {ROLE_LABELS.get(r.required_role, r.required_role)} or higher.'
    if mine == r.required_level and not _scope_ok(user, r.loan_request, _role(user)):
        return 'This loan is outside your branch or district.'
    return ''


def approvers(r, policy=None):
    """Active users who can decide this request (for the notice)."""
    from django.contrib.auth import get_user_model

    policy = policy or get_policy()
    roles = [t['role'] for t in tiers(policy)[r.required_level:]]
    users = get_user_model().objects.filter(is_active=True, role__in=roles)
    return [u for u in users if not decide_problem(u, r, policy)]


# ---------------------------------------------------------------- the loan today

def eligible_queryset(base=None):
    from loans.models import LoanRequest
    from loans.provisioning import book_queryset

    return (book_queryset(base).exclude(writeoff_status=LoanRequest.WRITEOFF_APPROVED)
            .exclude(cbs_position__cbs_status='written_off'))


def hub_schedule(loan) -> List[Dict[str, Any]]:
    from loans.models import AppraisalAmortizationEntry

    rows = (AppraisalAmortizationEntry.objects.filter(appraisal__loan_request=loan)
            .order_by('period_number').values('period_number', 'payment_date', 'payment_amount', 'principal',
                                              'interest', 'balance_after'))
    return [dict(r) for r in rows]


def _row_json(r: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in r.items():
        if isinstance(v, date):
            out[k] = v.isoformat()
        elif isinstance(v, Decimal):
            out[k] = str(v)
        else:
            out[k] = v
    return out


def rows_from_json(rows) -> List[Dict[str, Any]]:
    out = []
    for r in rows or []:
        d = dict(r)
        if d.get('payment_date'):
            d['payment_date'] = date.fromisoformat(d['payment_date'])
        for k in ('payment_amount', 'principal', 'interest', 'balance_after', 'carried_interest'):
            if d.get(k) not in (None, ''):
                d[k] = Decimal(str(d[k]))
        out.append(d)
    return out


def current_position(loan, today: Optional[date] = None) -> Dict[str, Any]:
    """Balance, unpaid interest, rate, frequency and remaining schedule as of today."""
    from loans.committee import get_appraisal_for_loan
    from loans.disbursement import final_annual_rate_pct, final_interest_basis
    from loans.models import LoanRequestBasicInfo, LoanRestructure
    from loans.repayment_schedule import payments_per_year_for
    from loans.repeat_loans import base_amount

    today = today or timezone.localdate()
    appraisal = get_appraisal_for_loan(loan)
    basic = LoanRequestBasicInfo.objects.filter(loan_request=loan).first()
    sched = hub_schedule(loan)
    latest = loan.restructures.filter(status=LoanRestructure.STATUS_BOOKED).order_by('-booked_at').first()
    rate = None
    ppy = None
    if latest is not None and latest.new_principal is not None:
        rate = latest.new_rate if latest.new_rate is not None else latest.old_rate
        ppy = latest.new_payments_per_year or latest.old_payments_per_year
    if rate is None:
        rate = Decimal(final_annual_rate_pct(loan, appraisal, basic) or 0)
    if not ppy:
        ppy = payments_per_year_for(basic)
    basis = final_interest_basis(loan, appraisal, basic)

    past = [r for r in sched if r['payment_date'] and r['payment_date'] < today]
    future = [r for r in sched if r['payment_date'] and r['payment_date'] >= today]
    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    if pos is not None and pos.principal_outstanding is not None:
        principal = Decimal(pos.principal_outstanding)
        total = Decimal(pos.total_outstanding) if pos.total_outstanding is not None else None
        unpaid = max(Decimal('0'), total - principal) if total is not None else Decimal('0')
        source, as_of = LoanRestructure.SOURCE_CBS, pos.as_of_date
        overdue = Decimal(pos.overdue_amount) if pos.overdue_amount is not None else None
        dpd = pos.days_past_due
    else:
        principal = Decimal(past[-1]['balance_after']) if past and past[-1]['balance_after'] is not None \
            else base_amount(loan)
        unpaid, source, as_of, overdue, dpd = Decimal('0'), LoanRestructure.SOURCE_HUB, today, None, None
        from loans.provisioning import days_past_due
        dpd = days_past_due(loan, today)[0]
    return {
        'principal': _q(principal), 'unpaid_interest': _q(unpaid), 'overdue': overdue, 'days_past_due': dpd,
        'source': source, 'as_of': as_of, 'rate': Decimal(rate).quantize(CENT), 'ppy': int(ppy), 'basis': basis,
        'schedule': sched, 'future': future,
        'installment': future[0]['payment_amount'] if future else None,
        'maturity': sched[-1]['payment_date'] if sched else None,
        'remaining_interest': _q(sum((Decimal(r['interest'] or 0) for r in future), Decimal('0'))),
    }


def _months_between(a: date, b: date) -> int:
    if b <= a:
        return 0
    m = (b.year - a.year) * 12 + (b.month - a.month)
    return m + (1 if b.day > a.day else 0)


# ---------------------------------------------------------------- the proposal

def build_proposal(loan, opts: Dict[str, Any], *, today: Optional[date] = None, policy=None,
                   exclude_id: Optional[int] = None) -> Dict[str, Any]:
    """New terms, new schedule, checks and approval level for these options (nothing saved).

    ``opts``: extend_months, grace_months, interest_only_months, capitalise_arrears, new_rate,
    new_payments_per_year, effective_date, monthly_income, monthly_expenses.
    """
    from loans.models import LoanRestructure
    from loans.repayment_schedule import (
        SUPPORTED_PAYMENTS_PER_YEAR, ScheduleTermError, build_schedule,
    )

    today = today or timezone.localdate()
    policy = policy or get_policy()
    pos = current_position(loan, today)
    blocks: List[str] = []
    warnings: List[str] = []

    extend = int(opts.get('extend_months') or 0)
    grace = int(opts.get('grace_months') or 0)
    io_months = int(opts.get('interest_only_months') or 0)
    capitalise = bool(opts.get('capitalise_arrears'))
    new_rate = opts.get('new_rate')
    new_ppy = opts.get('new_payments_per_year') or None
    start = opts.get('effective_date') or today
    income = opts.get('monthly_income')
    expenses = opts.get('monthly_expenses') or Decimal('0')

    if not policy.enabled:
        blocks.append('Restructuring is turned off in the policy.')
    if not eligible_queryset().filter(pk=loan.pk).exists():
        blocks.append('Only disbursed loans still on the book, not written off, can be restructured.')
    open_qs = loan.restructures.filter(status__in=LoanRestructure.OPEN_STATUSES)
    if exclude_id:
        open_qs = open_qs.exclude(pk=exclude_id)
    if open_qs.exists():
        blocks.append('Another restructure request is already open on this loan.')
    booked = loan.restructures.filter(status=LoanRestructure.STATUS_BOOKED).order_by('-booked_at')
    if booked.count() >= policy.max_per_loan:
        blocks.append(f'This loan has had {booked.count()} restructure(s); the policy allows {policy.max_per_loan}.')
    last = booked.first()
    if last is not None and last.booked_at:
        from loans.provisioning import add_months
        allowed = add_months(timezone.localdate(last.booked_at), policy.min_months_between)
        if today < allowed:
            blocks.append(f'The last restructure was booked on {timezone.localdate(last.booked_at):%d %b %Y}; '
                          f'another one is allowed from {allowed:%d %b %Y}.')
    if extend > policy.max_extension_months:
        blocks.append(f'The term can be extended by at most {policy.max_extension_months} months.')
    if grace > policy.max_grace_months:
        blocks.append(f'Grace can be at most {policy.max_grace_months} months.')
    if new_ppy and int(new_ppy) not in SUPPORTED_PAYMENTS_PER_YEAR:
        blocks.append('Unknown repayment frequency.')
        new_ppy = None
    if new_rate is not None and (new_rate < 0 or new_rate > 100):
        blocks.append('The rate must be between 0 and 100%.')
        new_rate = None
    if start < today - timedelta(days=31):
        blocks.append('The new schedule cannot start more than a month in the past.')
    rate_change = new_rate is not None and Decimal(new_rate).quantize(CENT) != pos['rate']
    ppy = int(new_ppy or pos['ppy'])
    if not (extend or grace or io_months or capitalise or rate_change or ppy != pos['ppy']):
        blocks.append('Choose at least one change: extend the term, grace, interest only, add unpaid interest, '
                      'a new rate or a new frequency.')
    if income is None:
        blocks.append('Enter the borrower\'s monthly income.')

    principal = pos['principal'] + (pos['unpaid_interest'] if capitalise else Decimal('0'))
    carried = Decimal('0') if capitalise else pos['unpaid_interest']
    remaining = _months_between(start, pos['maturity']) if pos['maturity'] else 0
    if not remaining:
        warnings.append('The old schedule has no instalments left; the new term is the extension only.')
    term = remaining + extend
    step = 12 // ppy if ppy != 26 else 1
    if step > 1 and term > grace and (term - grace) % step:
        term += step - (term - grace) % step
    rows = []
    if principal <= 0:
        blocks.append('The loan has no balance to restructure.')
    elif term <= 0:
        blocks.append('The new term would be zero months: extend the term.')
    else:
        try:
            rows = build_schedule(principal, term, new_rate if new_rate is not None else pos['rate'],
                                  start_date=start, payments_per_year=ppy, interest_basis=pos['basis'],
                                  grace_months=grace, interest_only_months=io_months)
        except ScheduleTermError as exc:
            blocks.append(str(exc))
    new_rows = []
    for r in rows:
        d = dict(r.__dict__)
        d['carried_interest'] = Decimal('0')
        new_rows.append(d)
    if new_rows and carried > 0:
        new_rows[0]['carried_interest'] = carried
        new_rows[0]['payment_amount'] = _q(new_rows[0]['payment_amount'] + carried)
        warnings.append(f'ETB {carried:,.2f} unpaid interest stays due and is added to the first new instalment.')

    regular = [r['payment_amount'] - r['carried_interest'] for r in new_rows if r['principal'] > 0]
    installment = max(regular) if regular else (max((r['payment_amount'] for r in new_rows), default=None))
    monthly = _q(installment * Decimal(ppy) / Decimal(12)) if installment is not None else None
    net = (income - expenses) if income is not None else None
    if net is not None and monthly is not None:
        if net <= 0:
            blocks.append('The borrower\'s income does not cover their expenses: no instalment is affordable.')
        else:
            share = _q(monthly * 100 / net)
            if share > policy.max_installment_percent:
                blocks.append(f'The new instalment (ETB {monthly:,.2f} a month) is {share}% of net income; '
                              f'the policy allows {policy.max_installment_percent}%.')

    if pos['source'] != LoanRestructure.SOURCE_CBS:
        warnings.append('No core-banking figures for this loan: the balance comes from the Hub schedule and '
                        'unpaid interest is not known.')
    warnings.extend(_risk_warnings(loan))

    new_interest = _q(sum((r['interest'] for r in new_rows), Decimal('0'))) if new_rows else None
    level, why = level_for(policy, principal, rate_change=rate_change, capitalised=capitalise and pos['unpaid_interest'] > 0,
                           repeat=booked.exists())
    level_role = tiers(policy)[level]['role']
    return {
        'position': pos, 'blocks': blocks, 'warnings': warnings, 'ok': not blocks,
        'principal': _q(principal), 'term': term, 'ppy': ppy, 'rate': new_rate if new_rate is not None else pos['rate'],
        'rate_change': rate_change, 'rows': new_rows, 'installment': installment, 'monthly_installment': monthly,
        'net_income': net, 'maturity': new_rows[-1]['payment_date'] if new_rows else None,
        'new_interest': new_interest,
        'extra_interest': (new_interest + carried - pos['remaining_interest']) if new_interest is not None else None,
        'level': level, 'level_role': level_role, 'level_label': ROLE_LABELS.get(level_role, level_role),
        'level_reasons': why, 'start': start,
    }


def _risk_warnings(loan) -> List[str]:
    from loans.models import EarlyWarning, LoanCollectionAction

    out = []
    try:
        if LoanCollectionAction.objects.filter(loan_request=loan, kind=LoanCollectionAction.KIND_LEGAL).exists():
            out.append('The loan has been referred to legal.')
        from loans.early_warning import get_policy as ew_policy, related_overdue
        for note in related_overdue(loan, ew_policy()):
            out.append(f'Related loan overdue: {note}.')
        row = EarlyWarning.objects.filter(loan_request=loan).first()
        if row is not None:
            for s in row.signals or []:
                if s.get('code') == 'collateral_down':
                    out.append(s.get('detail') or 'Collateral value is down.')
    except Exception:
        logger.warning('restructure risk warnings failed for %s', loan.pk, exc_info=True)
    return out


# ---------------------------------------------------------------- saving

def _apply_proposal(r, loan, opts, prop) -> None:
    pos = prop['position']
    for k in ('extend_months', 'grace_months', 'interest_only_months'):
        setattr(r, k, int(opts.get(k) or 0))
    r.capitalise_arrears = bool(opts.get('capitalise_arrears'))
    r.new_rate = opts.get('new_rate')
    r.new_payments_per_year = opts.get('new_payments_per_year') or None
    r.effective_date = prop['start']
    r.monthly_income = opts.get('monthly_income')
    r.monthly_expenses = opts.get('monthly_expenses')
    r.balance_source = pos['source']
    r.balance_as_of = pos['as_of']
    r.principal_outstanding = pos['principal']
    r.unpaid_interest = pos['unpaid_interest']
    r.overdue_amount = pos['overdue']
    r.days_past_due = pos['days_past_due']
    r.old_rate = pos['rate']
    r.old_payments_per_year = pos['ppy']
    r.old_installment = pos['installment']
    r.old_maturity = pos['maturity']
    r.old_remaining_interest = pos['remaining_interest']
    r.old_schedule = [_row_json(x) for x in pos['schedule']]
    r.new_principal = prop['principal']
    r.new_term_months = prop['term']
    r.new_installment = prop['installment']
    r.new_maturity = prop['maturity']
    r.new_total_interest = prop['new_interest']
    r.new_schedule = [_row_json(x) for x in prop['rows']]
    r.warnings = prop['warnings']
    r.required_level = prop['level']
    r.required_role = prop['level_role']
    r.level_reasons = prop['level_reasons']


def submit(loan, user, opts: Dict[str, Any], *, reason: str, note: str, existing=None):
    """Create (or change and send again) a request. Raises ValueError with the blocks."""
    from loans.models import LoanRestructure, LoanRestructureEvent

    if not can_request(user, loan):
        raise ValueError('You cannot ask for a restructure on this loan.')
    if len((note or '').strip()) < 10:
        raise ValueError('Explain the borrower\'s situation (at least 10 characters).')
    if reason not in dict(LoanRestructure.REASON_CHOICES):
        reason = 'other'
    prop = build_proposal(loan, opts, exclude_id=existing.pk if existing else None)
    if prop['blocks']:
        raise ValueError(' '.join(prop['blocks']))
    with transaction.atomic():
        if existing is not None:
            if existing.status != LoanRestructure.STATUS_RETURNED:
                raise ValueError('Only a request that was sent back can be changed.')
            r = existing
            action = LoanRestructureEvent.ACTION_RESUBMITTED
        else:
            r = LoanRestructure(loan_request=loan, requested_by=user, requested_at=timezone.now(),
                                number=loan.restructures.filter(status=LoanRestructure.STATUS_BOOKED).count() + 1)
            action = LoanRestructureEvent.ACTION_SUBMITTED
        r.reason = reason
        r.note = note.strip()
        _apply_proposal(r, loan, opts, prop)
        r.status = LoanRestructure.STATUS_SUBMITTED
        r.decided_by = None
        r.decided_at = None
        r.imported = False
        r.save()
        LoanRestructureEvent.objects.create(restructure=r, action=action, by=user, note=note.strip())
        sync_loan(loan)
    _notify(approvers(r), r, f'Restructure to decide: {loan.loan_request_id}',
            f'{_name(user)} asks to restructure {loan.applicant_name}\'s loan ({", ".join(r.changes)}). '
            f'Needs a {ROLE_LABELS.get(r.required_role, r.required_role)} or higher.')
    return r


def decide(r, user, action: str, note: str = ''):
    from loans.models import LoanRestructure, LoanRestructureEvent

    problem = decide_problem(user, r)
    if problem:
        raise ValueError(problem)
    note = (note or '').strip()
    if action in ('reject', 'return') and len(note) < 5:
        raise ValueError('Say why (at least 5 characters).')
    if action not in ('approve', 'reject', 'return'):
        raise ValueError('Unknown decision.')
    loan = r.loan_request
    with transaction.atomic():
        r.decided_by = user
        r.decided_at = timezone.now()
        r.decision_note = note
        r.status = {'approve': LoanRestructure.STATUS_APPROVED, 'reject': LoanRestructure.STATUS_REJECTED,
                    'return': LoanRestructure.STATUS_RETURNED}[action]
        r.save()
        LoanRestructureEvent.objects.create(
            restructure=r, by=user, note=note,
            action={'approve': LoanRestructureEvent.ACTION_APPROVED, 'reject': LoanRestructureEvent.ACTION_REJECTED,
                    'return': LoanRestructureEvent.ACTION_RETURNED}[action])
        if action == 'approve' and addendum_needed(r):
            agr = generate_addendum(r, user)
            LoanRestructureEvent.objects.create(restructure=r, action=LoanRestructureEvent.ACTION_ADDENDUM, by=user,
                                                note=agr.title)
        sync_loan(loan)
    people = [u for u in (r.requested_by, loan.assigned_loan_officer) if u is not None]
    verdict = {'approve': 'approved', 'reject': 'rejected', 'return': 'sent back'}[action]
    _notify(people, r, f'Restructure {verdict}: {loan.loan_request_id}',
            f'{_name(user)} {verdict} the restructure of {loan.applicant_name}\'s loan.'
            + (f' {note}' if note else '')
            + (' The borrower now signs the addendum.' if action == 'approve' and r.agreement_id else ''))
    if action == 'approve' and not r.agreement_id:
        notify_finance(r)
    return r


def withdraw(r, user, note: str = ''):
    from loans.models import LoanAgreement, LoanRestructure, LoanRestructureEvent

    if r.status not in LoanRestructure.OPEN_STATUSES:
        raise ValueError('This request is already closed.')
    if not (user.is_superuser or user.pk in (r.requested_by_id, r.loan_request.assigned_loan_officer_id)
            or (_role(user) == 'branch_manager' and user.branch_id == r.loan_request.branch_id)):
        raise ValueError('Only the person who asked, the loan officer or the Branch Manager can withdraw it.')
    with transaction.atomic():
        r.status = LoanRestructure.STATUS_WITHDRAWN
        r.save(update_fields=['status', 'updated_at'])
        if r.agreement_id and r.agreement.status != LoanAgreement.STATUS_SIGNED:
            LoanAgreement.objects.filter(pk=r.agreement_id).update(
                status=LoanAgreement.STATUS_VOID, voided_at=timezone.now(), void_reason='Restructure withdrawn')
        LoanRestructureEvent.objects.create(restructure=r, action=LoanRestructureEvent.ACTION_WITHDRAWN, by=user,
                                            note=(note or '').strip())
        sync_loan(r.loan_request)
    return r


# ---------------------------------------------------------------- addendum

def addendum_needed(r) -> bool:
    from loans.process_policy import requirement_on

    return bool(get_policy().require_addendum and requirement_on(r.loan_request, 'require_agreement_signatures'))


def addendum_signed(r) -> bool:
    from loans.models import LoanAgreement

    if not r.agreement_id:
        return not addendum_needed(r)
    return r.agreement.status == LoanAgreement.STATUS_SIGNED


def addendum_body(r) -> str:
    loan = r.loan_request
    lines = [
        f'RESTRUCTURE ADDENDUM — {loan.loan_request_id}',
        '',
        f'Borrower: {loan.applicant_name}',
        f'Branch: {getattr(loan.branch, "name", "")}',
        f'Addendum to the loan agreement for loan {loan.loan_request_id}. All other terms of the loan agreement, '
        'the collateral pledge and any guarantee stay in force.',
        '',
        'TERMS BEFORE',
        f'  Outstanding principal: ETB {r.principal_outstanding:,.2f}' if r.principal_outstanding is not None else '',
        f'  Unpaid interest: ETB {r.unpaid_interest:,.2f}' if r.unpaid_interest is not None else '',
        f'  Interest rate: {r.old_rate}% a year' if r.old_rate is not None else '',
        f'  Instalment: ETB {r.old_installment:,.2f}' if r.old_installment is not None else '',
        f'  Maturity: {r.old_maturity:%d %B %Y}' if r.old_maturity else '',
        '',
        'NEW TERMS',
        f'  Balance to repay: ETB {r.new_principal:,.2f}',
        f'  Term: {r.new_term_months} months from {r.effective_date:%d %B %Y}',
        f'  Interest rate: {(r.new_rate if r.new_rate is not None else r.old_rate)}% a year',
        f'  Grace (no payment): {r.grace_months} months' if r.grace_months else '',
        f'  Interest only: {r.interest_only_months} months' if r.interest_only_months else '',
        f'  Regular instalment: ETB {r.new_installment:,.2f}' if r.new_installment is not None else '',
        f'  Maturity: {r.new_maturity:%d %B %Y}' if r.new_maturity else '',
        ('  Unpaid interest is added to the balance.' if r.capitalise_arrears
         else '  Unpaid interest stays due and is paid with the first new instalment.'),
        '',
        'NEW REPAYMENT SCHEDULE',
    ]
    for row in rows_from_json(r.new_schedule):
        lines.append(f'  {row["period_number"]:>3}. {row["payment_date"]:%d %b %Y}  ETB {row["payment_amount"]:,.2f}')
    lines += ['', 'The borrower agrees to repay on the new schedule. Missing payments on the new schedule has the '
              'same effect as missing payments under the loan agreement.']
    return '\n'.join(x for x in lines if x is not None)


def generate_addendum(r, user):
    from loans.agreement_signing import hash_body
    from loans.models import LoanAgreement

    if r.agreement_id:
        LoanAgreement.objects.filter(pk=r.agreement_id).exclude(status=LoanAgreement.STATUS_SIGNED).update(
            status=LoanAgreement.STATUS_VOID, voided_at=timezone.now(), void_reason='Superseded')
    body = addendum_body(r)
    agr = LoanAgreement.objects.create(
        loan_request=r.loan_request, kind=LoanAgreement.KIND_RESTRUCTURE,
        title=f'Restructure addendum #{r.number} — {r.loan_request.loan_request_id}',
        body_text=body, content_hash=hash_body(body), status=LoanAgreement.STATUS_PENDING,
        require_borrower=True, require_guarantor=False, require_officer=True, require_branch_manager=False,
        generated_by=user,
    )
    r.agreement = agr
    r.save(update_fields=['agreement', 'updated_at'])
    return agr


def can_sign_addendum(user, agreement) -> bool:
    """Staff who may capture signatures on a restructure addendum (the loan's officer, its BM, admins)."""
    from loans.models import LoanAgreement, LoanRestructure

    if agreement.kind != LoanAgreement.KIND_RESTRUCTURE:
        return False
    r = LoanRestructure.objects.filter(agreement=agreement).first()
    if r is None or r.status != LoanRestructure.STATUS_APPROVED:
        return False
    loan = agreement.loan_request
    role = _role(user)
    if role in ('superadmin', 'admin', 'credit_head'):
        return True
    if role == 'branch_manager' and user.branch_id and loan.branch_id == user.branch_id:
        return True
    return loan.assigned_loan_officer_id == user.pk


def addendum_signed_hook(agreement) -> None:
    """Called after a signature: tell Finance once the addendum is fully signed."""
    from loans.models import LoanAgreement, LoanRestructure

    if agreement.kind != LoanAgreement.KIND_RESTRUCTURE or agreement.status != LoanAgreement.STATUS_SIGNED:
        return
    r = LoanRestructure.objects.filter(agreement=agreement, status=LoanRestructure.STATUS_APPROVED).first()
    if r is not None:
        notify_finance(r)


# ---------------------------------------------------------------- booking

def book_problem(r) -> str:
    from loans.models import LoanRestructure

    if r.status != LoanRestructure.STATUS_APPROVED:
        return 'Only an approved restructure can be booked.'
    if not addendum_signed(r):
        return 'The borrower has not signed the addendum yet.'
    if not r.new_schedule:
        return 'This request has no new schedule.'
    return ''


def book(r, user, *, cbs_reference: str, note: str = ''):
    """Finance has entered the new schedule in core banking: make it live in the Hub."""
    from loans.committee import get_appraisal_for_loan
    from loans.models import AppraisalAmortizationEntry, LoanArrearsEvent, LoanRequest, LoanRestructure, LoanRestructureEvent

    if not can_book(user):
        raise ValueError('Only Finance can book a restructure.')
    problem = book_problem(r)
    if problem:
        raise ValueError(problem)
    ref = (cbs_reference or '').strip()[:120]
    if len(ref) < 3:
        raise ValueError('Enter the core-banking reference for the new schedule.')
    loan = r.loan_request
    with transaction.atomic():
        r.status = LoanRestructure.STATUS_BOOKED
        r.booked_by = user
        r.booked_at = timezone.now()
        r.cbs_reference = ref
        r.save()
        LoanRestructureEvent.objects.create(restructure=r, action=LoanRestructureEvent.ACTION_BOOKED, by=user,
                                            note=f'CBS reference {ref}. {note}'.strip())
        appraisal = get_appraisal_for_loan(loan)
        if appraisal is not None:
            AppraisalAmortizationEntry.objects.filter(appraisal=appraisal).delete()
            AppraisalAmortizationEntry.objects.bulk_create([
                AppraisalAmortizationEntry(
                    appraisal=appraisal, period_number=row['period_number'], payment_date=row['payment_date'],
                    payment_amount=row['payment_amount'], principal=row['principal'], interest=row['interest'],
                    balance_after=row['balance_after'])
                for row in rows_from_json(r.new_schedule)
            ])
        previous = loan.arrears_status or ''
        if previous not in ('', LoanRequest.ARREARS_CURRENT):
            loan.arrears_status = LoanRequest.ARREARS_CURRENT
            loan.save(update_fields=['arrears_status'])
            LoanArrearsEvent.objects.create(loan_request=loan, from_status=previous,
                                            to_status=LoanRequest.ARREARS_CURRENT, changed_by=user)
        sync_loan(loan)
    _after_booking(loan)
    people = [u for u in (r.requested_by, loan.assigned_loan_officer) if u is not None]
    _notify(people, r, f'Restructure booked: {loan.loan_request_id}',
            f'{_name(user)} booked the new schedule in core banking ({ref}). First instalment '
            f'{rows_from_json(r.new_schedule)[0]["payment_date"]:%d %b %Y}.')
    return r


def _after_booking(loan) -> None:
    for name, fn in (('provisioning', 'loans.provisioning.refresh_loans'),
                     ('early warning', 'loans.early_warning.refresh_loans'),
                     ('collections', 'loans.collections_followup.refresh_loans')):
        try:
            mod, func = fn.rsplit('.', 1)
            getattr(__import__(mod, fromlist=[func]), func)([loan.pk])
        except Exception:
            logger.warning('restructure: %s refresh failed for %s', name, loan.pk, exc_info=True)


def sync_loan(loan) -> None:
    """Keep the old single reschedule fields in step with the restructure records."""
    from loans.models import LoanRequest, LoanRestructure

    rs = loan.restructures.all()
    booked = rs.filter(status=LoanRestructure.STATUS_BOOKED).order_by('-booked_at', '-id').first()
    open_r = rs.filter(status__in=LoanRestructure.OPEN_STATUSES).order_by('-requested_at', '-id').first()
    latest = rs.order_by('-requested_at', '-id').first()
    if booked is not None:
        status, src = LoanRequest.WORKOUT_APPROVED, booked
        loan.workout_decided_at = booked.booked_at
        loan.workout_decided_by = booked.decided_by
    elif open_r is not None:
        status, src = LoanRequest.WORKOUT_REQUESTED, open_r
    elif latest is not None and latest.status == LoanRestructure.STATUS_REJECTED:
        status, src = LoanRequest.WORKOUT_REJECTED, latest
        loan.workout_decided_at = latest.decided_at
        loan.workout_decided_by = latest.decided_by
    else:
        status, src = LoanRequest.WORKOUT_NONE, None
    loan.workout_status = status
    if src is not None:
        loan.workout_note = src.note
        loan.workout_proposed_amount = src.new_principal
        loan.workout_proposed_term_months = src.new_term_months
    loan.save(update_fields=['workout_status', 'workout_note', 'workout_proposed_amount',
                             'workout_proposed_term_months', 'workout_decided_at', 'workout_decided_by'])


# ---------------------------------------------------------------- notices

def _notify(people, r, title: str, message: str) -> None:
    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    people = [u for u in {u.pk: u for u in people if u is not None and u.is_active}.values()]
    if not people:
        return
    try:
        notify_users(people, loan_request=r.loan_request, kind=LoanNotification.KIND_COLLECTIONS, title=title,
                     message=message, url=reverse('restructure_detail', args=[r.pk]))
    except Exception:
        logger.warning('restructure notice failed for %s', r.pk, exc_info=True)


def notify_finance(r) -> None:
    from django.contrib.auth import get_user_model

    people = list(get_user_model().objects.filter(is_active=True, role__in=BOOK_ROLES))
    _notify(people, r, f'Restructure to book: {r.loan_request.loan_request_id}',
            f'Enter the new schedule for {r.loan_request.applicant_name}\'s loan in core banking, then record the '
            'reference in Loan Hub.')


# ---------------------------------------------------------------- lists and reports

def register_queryset(user, *, status: str = '', reason: str = '', branch_id: Optional[int] = None):
    from loans.models import LoanRestructure

    qs = (LoanRestructure.objects.filter(loan_request__in=scope_queryset(user).values('pk'))
          .select_related('loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer',
                          'requested_by', 'decided_by', 'booked_by', 'agreement'))
    if status == 'mine':
        mine = [r.pk for r in qs.filter(status=LoanRestructure.STATUS_SUBMITTED) if not decide_problem(user, r)]
        qs = qs.filter(pk__in=mine)
    elif status == 'to_book':
        qs = qs.filter(status=LoanRestructure.STATUS_APPROVED)
    elif status:
        qs = qs.filter(status=status)
    if reason:
        qs = qs.filter(reason=reason)
    if branch_id:
        qs = qs.filter(loan_request__branch_id=branch_id)
    return qs


def counts(user) -> Dict[str, int]:
    from loans.models import LoanRestructure

    qs = register_queryset(user)
    out = {'all': qs.count()}
    for code, _label in LoanRestructure.STATUS_CHOICES:
        out[code] = qs.filter(status=code).count()
    out['mine'] = sum(1 for r in qs.filter(status=LoanRestructure.STATUS_SUBMITTED) if not decide_problem(user, r))
    out['to_book'] = sum(1 for r in qs.filter(status=LoanRestructure.STATUS_APPROVED) if addendum_signed(r))
    return out


def _behind_after(loan_id: int, start: date, end: date, min_days: int) -> bool:
    from loans.models import CbsLoanSnapshot, LoanArrearsEvent

    if CbsLoanSnapshot.objects.filter(loan_request_id=loan_id, as_of_date__gt=start, as_of_date__lte=end,
                                      days_past_due__gte=min_days).exists():
        return True
    bad = ('dpd_60', 'dpd_90', 'npl') if min_days >= 30 else ('dpd_30', 'dpd_60', 'dpd_90', 'npl')
    return LoanArrearsEvent.objects.filter(loan_request_id=loan_id, to_status__in=bad,
                                           changed_at__date__gt=start, changed_at__date__lte=end).exists()


def results(user, *, date_from: date, date_to: date, today: Optional[date] = None) -> Dict[str, Any]:
    """How booked restructures did afterwards: still current after 3 / 6 / 12 months, fell behind, cured."""
    from loans.models import LoanClassification, LoanRestructure
    from loans.provisioning import add_months

    today = today or timezone.localdate()
    policy = get_policy()
    qs = (register_queryset(user).filter(status=LoanRestructure.STATUS_BOOKED, booked_at__date__gte=date_from,
                                         booked_at__date__lte=date_to)
          .order_by('booked_at'))
    rows = []
    by_reason: Dict[str, Dict[str, int]] = {}
    totals = {h: {'reached': 0, 'behind': 0} for h in HORIZONS}
    cured = 0
    for r in qs:
        start = timezone.localdate(r.booked_at)
        row = {'r': r, 'start': start, 'horizons': {}}
        for h in HORIZONS:
            end = add_months(start, h)
            if end > today:
                row['horizons'][h] = None
                continue
            behind = _behind_after(r.loan_request_id, start, end, policy.outcome_days_past_due)
            row['horizons'][h] = behind
            totals[h]['reached'] += 1
            totals[h]['behind'] += int(behind)
        cls = LoanClassification.objects.filter(loan_request_id=r.loan_request_id).first()
        row['cured'] = bool(cls and cls.watch_cleared_on and cls.watch_cleared_on >= start)
        cured += int(row['cured'])
        row['behind_ever'] = _behind_after(r.loan_request_id, start, today, policy.outcome_days_past_due)
        rows.append(row)
        b = by_reason.setdefault(r.get_reason_display(), {'n': 0, 'behind': 0})
        b['n'] += 1
        b['behind'] += int(row['behind_ever'])
    for h in HORIZONS:
        t = totals[h]
        t['current'] = t['reached'] - t['behind']
        t['current_pct'] = round(t['current'] * 100 / t['reached'], 1) if t['reached'] else None
    return {'rows': rows, 'totals': totals, 'totals_list': [(h, totals[h]) for h in HORIZONS], 'cured': cured, 'n': len(rows),
            'behind': sum(1 for x in rows if x['behind_ever']),
            'by_reason': sorted(by_reason.items(), key=lambda kv: -kv[1]['n']), 'policy': policy,
            'date_from': date_from, 'date_to': date_to}


def register_workbook(qs, scope_label: str):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = 'Restructures'
    ws.append([f'Restructure register — {scope_label}', f'printed {timezone.localdate():%d %b %Y}'])
    ws['A1'].font = Font(bold=True)
    head = ['Loan', 'Customer', 'Branch', 'Officer', 'No.', 'Status', 'Reason', 'Changes', 'Balance before',
            'New balance', 'Old instalment', 'New instalment', 'Old maturity', 'New maturity', 'Extra interest',
            'Requested', 'Requested by', 'Decided by', 'Booked', 'CBS reference']
    ws.append(head)
    for c in ws[2]:
        c.font = Font(bold=True)
    for r in qs:
        loan = r.loan_request
        ws.append([
            loan.loan_request_id, loan.applicant_name, getattr(loan.branch, 'name', ''),
            _name(loan.assigned_loan_officer), r.number, r.get_status_display(), r.get_reason_display(),
            ', '.join(r.changes), r.principal_outstanding, r.new_principal, r.old_installment, r.new_installment,
            r.old_maturity, r.new_maturity, r.extra_interest, timezone.localdate(r.requested_at),
            _name(r.requested_by), _name(r.decided_by), timezone.localdate(r.booked_at) if r.booked_at else None,
            r.cbs_reference,
        ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def schedule_workbook(r) -> bytes:
    """The new schedule (and the old one) for Finance to enter in core banking."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    loan = r.loan_request
    wb = Workbook()
    ws = wb.active
    ws.title = 'New schedule'
    ws.append([f'New repayment schedule — {loan.loan_request_id} {loan.applicant_name}'])
    ws['A1'].font = Font(bold=True)
    ws.append(['Balance', r.new_principal, 'Rate %', r.new_rate if r.new_rate is not None else r.old_rate,
               'Term (months)', r.new_term_months, 'From', r.effective_date])
    ws.append([])
    ws.append(['No.', 'Due date', 'Instalment', 'Principal', 'Interest', 'Unpaid interest carried', 'Balance after'])
    for c in ws[4]:
        c.font = Font(bold=True)
    for row in rows_from_json(r.new_schedule):
        ws.append([row['period_number'], row['payment_date'], row['payment_amount'], row['principal'],
                   row['interest'], row.get('carried_interest') or 0, row['balance_after']])
    old = wb.create_sheet('Old schedule')
    old.append(['No.', 'Due date', 'Instalment', 'Principal', 'Interest', 'Balance after'])
    for c in old[1]:
        c.font = Font(bold=True)
    for row in rows_from_json(r.old_schedule):
        old.append([row['period_number'], row['payment_date'], row['payment_amount'], row['principal'],
                    row['interest'], row['balance_after']])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def schedule_pdf(r) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    loan = r.loan_request
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=f'Restructure {loan.loan_request_id}')
    st = getSampleStyleSheet()
    story = [Paragraph(f'Restructure #{r.number} — {loan.loan_request_id} {loan.applicant_name}', st['Title']),
             Paragraph(f'{r.get_status_display()}. Approved by {_name(r.decided_by) or "—"}'
                       f'{f" on {timezone.localdate(r.decided_at):%d %b %Y}" if r.decided_at else ""}.', st['Normal']),
             Spacer(1, 8)]
    terms = [['', 'Before', 'After'],
             ['Balance', f'{r.principal_outstanding:,.2f}' if r.principal_outstanding is not None else '—',
              f'{r.new_principal:,.2f}' if r.new_principal is not None else '—'],
             ['Rate %', str(r.old_rate or '—'), str(r.new_rate if r.new_rate is not None else (r.old_rate or '—'))],
             ['Instalment', f'{r.old_installment:,.2f}' if r.old_installment is not None else '—',
              f'{r.new_installment:,.2f}' if r.new_installment is not None else '—'],
             ['Maturity', f'{r.old_maturity:%d %b %Y}' if r.old_maturity else '—',
              f'{r.new_maturity:%d %b %Y}' if r.new_maturity else '—']]
    t = Table(terms)
    t.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
                           ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8f2ec'))]))
    story += [t, Spacer(1, 10), Paragraph('New schedule', st['Heading2'])]
    data = [['No.', 'Due date', 'Instalment', 'Principal', 'Interest', 'Balance after']]
    for row in rows_from_json(r.new_schedule):
        data.append([row['period_number'], f'{row["payment_date"]:%d %b %Y}', f'{row["payment_amount"]:,.2f}',
                     f'{row["principal"]:,.2f}', f'{row["interest"]:,.2f}', f'{row["balance_after"]:,.2f}'])
    t2 = Table(data, repeatRows=1)
    t2.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.3, colors.grey), ('FONTSIZE', (0, 0), (-1, -1), 8),
                            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8f2ec')),
                            ('ALIGN', (2, 1), (-1, -1), 'RIGHT')]))
    story.append(t2)
    doc.build(story)
    return buf.getvalue()


def digest_summary(user) -> Optional[Dict[str, int]]:
    """Requests waiting on this user, sent back to them, and (Finance) approved ones to book."""
    from loans.models import LoanRestructure

    try:
        if not can_view(user):
            return None
        qs = register_queryset(user)
        to_decide = sum(1 for r in qs.filter(status=LoanRestructure.STATUS_SUBMITTED) if not decide_problem(user, r))
        returned = qs.filter(status=LoanRestructure.STATUS_RETURNED).filter(
            Q(requested_by=user) | Q(loan_request__assigned_loan_officer=user)).count()
        to_book = (sum(1 for r in qs.filter(status=LoanRestructure.STATUS_APPROVED) if addendum_signed(r))
                   if can_book(user) else 0)
        to_sign = qs.filter(status=LoanRestructure.STATUS_APPROVED, agreement__isnull=False).exclude(
            agreement__status='fully_signed').filter(loan_request__assigned_loan_officer=user).count()
        if not (to_decide or returned or to_book or to_sign):
            return None
        return {'to_decide': to_decide, 'returned': returned, 'to_book': to_book, 'to_sign': to_sign}
    except Exception:
        logger.warning('restructure digest failed for %s', getattr(user, 'pk', None), exc_info=True)
        return None
