"""Write-off and recovery: candidates, request, Risk review, approval by amount, booking, recovery cases.

Flow: a loan that meets the write-off policy (Loss class, long past due, collections steps taken, no
recent restructure) is proposed by the officer or Branch Manager with the amount, reason, steps taken
and the collateral position -> Risk & Compliance reviews it (when the policy asks) -> an approver at
the level for the amount approves, rejects or sends it back (never the person who asked, the loan's
own officer, nor the Risk reviewer) -> Finance writes it off in core banking by hand and enters the
reference -> the loan counts as written off (provisioning uses the provision held; early warning and
collections drop it) and a recovery case opens.

Recovery case: an owner (officer, legal officer or a named outside agent), steps with dates and
documents, a next action date, payments (Finance records each with its core-banking reference; the CBS
file only flags them), costs, settlement for less than the full amount (approved by the level for
the amount given up), and closing as recovered, settled or (with Risk's agreement) uncollectable.

The old single write-off fields on the loan (``writeoff_*``) are kept in step with the latest
write-off, so provisioning, the CBS file checks and the reports keep reading them.
"""
from __future__ import annotations

import io
import logging
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

CENT = Decimal('0.01')
ZERO = Decimal('0')
POLICY_ROLES = {'admin', 'superadmin', 'credit_head', 'risk_compliance'}
REQUEST_ROLES = {'loan_officer', 'credit_loan_officer', 'branch_manager', 'district_manager', 'credit_head',
                 'cooperative_manager'}
REVIEW_ROLES = {'risk_compliance'}
BOOK_ROLES = {'finance_manager', 'accountant'}
CASE_ROLES = {'legal_officer', 'branch_manager', 'district_manager', 'credit_head', 'risk_compliance'}
COST_ROLES = BOOK_ROLES | {'legal_officer'}
VIEW_ROLES = (REQUEST_ROLES | BOOK_ROLES | REVIEW_ROLES | CASE_ROLES
              | {'auditor', 'ceo', 'vp', 'vp_operations', 'board_member', 'admin', 'superadmin'})
ALL_LOANS_ROLES = {'legal_officer'}
ROLE_LABELS = {
    'branch_manager': 'Branch Manager', 'district_manager': 'District Manager',
    'credit_head': 'Credit Department Head', 'vp_operations': 'VP Operations', 'vp': 'Vice President',
    'ceo': 'Chief Executive Officer', 'board_member': 'Board Member', 'risk_compliance': 'Risk & Compliance Officer',
}
AGE_BUCKETS = ((0, 6, 'Under 6 months'), (6, 12, '6 to 12 months'), (12, 24, '1 to 2 years'),
               (24, None, 'Over 2 years'))


def _q(v) -> Decimal:
    return Decimal(v or 0).quantize(CENT, rounding=ROUND_HALF_UP)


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


def _months_ago(today: date, months: int) -> date:
    from loans.provisioning import add_months

    return add_months(today, -months)


# ---------------------------------------------------------------- policy and permissions

def get_policy():
    from loans.models import WriteOffPolicy

    return WriteOffPolicy.objects.first() or WriteOffPolicy.objects.create()


def can_edit_policy(user) -> bool:
    return _role(user) in POLICY_ROLES


def can_view(user) -> bool:
    return _role(user) in VIEW_ROLES


def can_request(user, loan=None) -> bool:
    role = _role(user)
    if role not in REQUEST_ROLES and role != 'superadmin':
        return False
    return loan is None or in_scope(user, loan)


def can_review(user) -> bool:
    return _role(user) in REVIEW_ROLES or _role(user) == 'superadmin'


def can_book(user) -> bool:
    return _role(user) in BOOK_ROLES or _role(user) == 'superadmin'


def can_record_cost(user) -> bool:
    return _role(user) in COST_ROLES or _role(user) == 'superadmin'


def scope_queryset(user):
    from loans.models import LoanRequest
    from loans.reporting import reporting_base_queryset

    if _role(user) in ALL_LOANS_ROLES:
        return LoanRequest.objects.select_related('branch', 'assigned_loan_officer')
    return reporting_base_queryset(user)


def in_scope(user, loan) -> bool:
    return scope_queryset(user).filter(pk=loan.pk).exists()


def can_work_case(user, case) -> bool:
    """Log steps, set the next action, propose a settlement or closing."""
    if not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser:
        return True
    if user.pk in (case.owner_id, case.loan_request.assigned_loan_officer_id):
        return True
    return _role(user) in CASE_ROLES and in_scope(user, case.loan_request)


def tiers(policy) -> List[Dict[str, Any]]:
    from loans.models import _writeoff_default_tiers

    rows = [t for t in (policy.tiers or []) if isinstance(t, dict) and t.get('role')]
    return rows or _writeoff_default_tiers()


def level_for(policy, amount: Decimal) -> int:
    levels = tiers(policy)
    for i, t in enumerate(levels):
        up_to = t.get('up_to')
        if up_to in (None, '') or Decimal(amount) <= Decimal(str(up_to)):
            return i
    return len(levels) - 1


def _user_level(user, policy) -> int:
    role = _role(user)
    best = -1
    for i, t in enumerate(tiers(policy)):
        if t.get('role') == role:
            best = i
    return best


def _level_problem(user, loan, level: int, role: str, policy) -> str:
    from loans.restructuring import _scope_ok

    if user.is_superuser:
        return ''
    mine = _user_level(user, policy)
    if mine < level:
        return f'This needs a {ROLE_LABELS.get(role, role)} or higher.'
    if mine == level and not _scope_ok(user, loan, _role(user)):
        return 'This loan is outside your branch or district.'
    return ''


def _not_involved(user, w) -> str:
    if w.requested_by_id and w.requested_by_id == user.pk:
        return 'You asked for this write-off, so someone else must decide it.'
    if w.loan_request.assigned_loan_officer_id == user.pk:
        return 'You are the loan officer on this loan, so someone else must decide it.'
    return ''


def review_problem(user, w) -> str:
    from loans.models import LoanWriteOff

    if w.status != LoanWriteOff.STATUS_REVIEW:
        return 'This request is not waiting for a Risk review.'
    if not can_review(user):
        return 'Only Risk & Compliance reviews write-offs.'
    return _not_involved(user, w)


def decide_problem(user, w, policy=None) -> str:
    from loans.models import LoanWriteOff

    if w.status != LoanWriteOff.STATUS_APPROVAL:
        return 'This request is not waiting for a decision.'
    problem = _not_involved(user, w)
    if problem:
        return problem
    if w.reviewed_by_id and w.reviewed_by_id == user.pk:
        return 'You reviewed this request for Risk, so a second person must approve it.'
    policy = policy or get_policy()
    return _level_problem(user, w.loan_request, w.required_level, w.required_role, policy)


def write_back_problem(user, w, policy=None) -> str:
    from loans.models import LoanWriteOff

    if w.status != LoanWriteOff.STATUS_BOOKED:
        return 'Only a booked write-off can be written back.'
    problem = _not_involved(user, w)
    if problem:
        return problem.replace('decide it', 'write it back')
    policy = policy or get_policy()
    return _level_problem(user, w.loan_request, w.required_level, w.required_role, policy)


def _users_for(level: int, loan, policy, check) -> list:
    from django.contrib.auth import get_user_model

    roles = [t['role'] for t in tiers(policy)[level:]]
    return [u for u in get_user_model().objects.filter(is_active=True, role__in=roles) if not check(u)]


def approvers(w, policy=None) -> list:
    policy = policy or get_policy()
    return _users_for(w.required_level, w.loan_request, policy, lambda u: decide_problem(u, w, policy))


def reviewers(w) -> list:
    from django.contrib.auth import get_user_model

    return [u for u in get_user_model().objects.filter(is_active=True, role__in=REVIEW_ROLES)
            if not review_problem(u, w)]


# ---------------------------------------------------------------- the loan today

def book_loans(base=None):
    """Disbursed loans still on the book and not written off."""
    from loans.models import LoanRequest
    from loans.provisioning import book_queryset

    return (book_queryset(base).exclude(writeoff_status=LoanRequest.WRITEOFF_APPROVED)
            .exclude(cbs_position__cbs_status='written_off'))


def position(loan, today: Optional[date] = None, policy=None) -> Dict[str, Any]:
    """Amount to write off, days past due, class, provision held, collateral, last payment and step."""
    from collateral.building_value import _policy as collateral_policy
    from loans.models import LoanClassification, LoanCollectionAction, LoanWriteOff
    from loans.provisioning import days_past_due
    from loans.repeat_loans import collateral_value
    from loans.restructuring import current_position

    today = today or timezone.localdate()
    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    if pos is not None and pos.principal_outstanding is not None:
        principal = _q(pos.principal_outstanding)
        total = _q(pos.total_outstanding) if pos.total_outstanding is not None else principal
        interest = max(ZERO, total - principal)
        source, as_of, last_paid = LoanWriteOff.SOURCE_CBS, pos.as_of_date, pos.last_payment_date
        dpd = pos.days_past_due if pos.days_past_due is not None else days_past_due(loan, today)[0]
    else:
        principal = current_position(loan, today)['principal']
        interest, source, as_of, last_paid = ZERO, LoanWriteOff.SOURCE_HUB, today, None
        dpd = days_past_due(loan, today)[0]
    cls = LoanClassification.objects.filter(loan_request=loan).first()
    value = collateral_value(loan)
    forced = None
    if value:
        forced = _q(Decimal(value) * Decimal(collateral_policy().building_forced_sale_pct) / 100)
    last_step = (LoanCollectionAction.objects.filter(loan_request=loan).order_by('-created_at')
                 .values_list('created_at', flat=True).first())
    return {
        'principal': principal, 'interest': _q(interest), 'total': _q(principal + interest), 'source': source,
        'as_of': as_of, 'days_past_due': dpd or 0, 'loan_class': cls.loan_class if cls else '',
        'loan_class_label': cls.get_loan_class_display() if cls else 'Not classified yet',
        'provision': cls.provision if cls else None, 'collateral_value': _q(value) if value else None,
        'forced_sale': forced, 'last_payment_date': last_paid,
        'last_step': timezone.localdate(last_step) if last_step else None,
    }


def blocks_for(loan, pos: Dict[str, Any], policy=None, *, today: Optional[date] = None, existing=None) -> List[str]:
    """Policy rules this loan does not meet ('' list when it can be proposed)."""
    from loans.models import CLASS_LOSS, LoanRestructure, LoanWriteOff

    policy = policy or get_policy()
    today = today or timezone.localdate()
    out = []
    if not policy.enabled:
        out.append('Write-off requests are turned off in the policy.')
    if not book_loans().filter(pk=loan.pk).exists():
        out.append('The loan is not on the book (not disbursed, repaid, closed or already written off).')
    other = loan.writeoffs.filter(status__in=LoanWriteOff.OPEN_STATUSES)
    if existing is not None:
        other = other.exclude(pk=existing.pk)
    if other.exists():
        out.append('A write-off request is already open on this loan.')
    if policy.require_loss_class and pos['loan_class'] != CLASS_LOSS:
        out.append(f'The loan is {pos["loan_class_label"]}, not Loss.')
    if pos['days_past_due'] < policy.min_days_past_due:
        out.append(f'Only {pos["days_past_due"]} days past due (the policy asks for {policy.min_days_past_due}).')
    if policy.recent_action_months:
        since = _months_ago(today, policy.recent_action_months)
        if not pos['last_step'] or pos['last_step'] < since:
            out.append(f'No collections step logged in the last {policy.recent_action_months} months.')
    if loan.restructures.filter(status__in=LoanRestructure.OPEN_STATUSES).exists():
        out.append('A restructure request is open on this loan.')
    if policy.restructure_gap_months:
        since = _months_ago(today, policy.restructure_gap_months)
        if loan.restructures.filter(status=LoanRestructure.STATUS_BOOKED, booked_at__date__gte=since).exists():
            out.append(f'The loan was restructured in the last {policy.restructure_gap_months} months.')
    if pos['total'] <= 0:
        out.append('There is no balance to write off.')
    return out


def warnings_for(loan, pos: Dict[str, Any], amount: Decimal, policy=None) -> List[str]:
    from loans.models import LoanCollectionAction, LoanGuarantor, LoanRequest, LoanWriteOff
    from loans.repeat_loans import _booked_q, customer_q

    policy = policy or get_policy()
    out = []
    if pos['source'] == LoanWriteOff.SOURCE_HUB:
        out.append('No core-banking figures for this loan: the amount comes from the Hub schedule and unpaid '
                   'interest is not known.')
    if pos['collateral_value'] and amount and pos['collateral_value'] * 100 > amount * policy.collateral_warn_percent:
        out.append(f'Collateral is valued at ETB {pos["collateral_value"]:,.2f} (forced sale about ETB '
                   f'{pos["forced_sale"] or 0:,.2f}): consider selling it before writing off.')
    try:
        booked = LoanRequest.objects.filter(_booked_q())
        own = [o.loan_request_id for o in booked.filter(customer_q(loan)).exclude(pk=loan.pk)[:5]]
        if own:
            out.append(f'The borrower has other active loans: {", ".join(own)}.')
        for g in LoanGuarantor.objects.filter(loan_request=loan):
            q = (Q(customer_number__iexact=g.customer_number.strip()) if (g.customer_number or '').strip()
                 else Q(phone_number=g.phone_number.strip()) if (g.phone_number or '').strip() else None)
            if q is None:
                continue
            theirs = [o.loan_request_id for o in booked.filter(q).exclude(pk=loan.pk)[:3]]
            if theirs:
                out.append(f'Guarantor {g.full_name} has active loans: {", ".join(theirs)}.')
    except Exception:
        logger.warning('write-off related loans check failed for %s', loan.pk, exc_info=True)
    if not LoanCollectionAction.objects.filter(loan_request=loan, kind=LoanCollectionAction.KIND_LEGAL).exists():
        out.append('The loan was never referred to legal.')
    return out


def candidates(user, *, today: Optional[date] = None, policy=None) -> List[Dict[str, Any]]:
    """Loans in Loss or past the days limit, with the rules each still misses."""
    from loans.models import CLASS_LOSS

    policy = policy or get_policy()
    today = today or timezone.localdate()
    qs = (book_loans(scope_queryset(user))
          .filter(Q(classification__loan_class=CLASS_LOSS)
                  | Q(classification__days_past_due__gte=policy.min_days_past_due))
          .select_related('branch', 'assigned_loan_officer', 'classification', 'cbs_position')
          .order_by('-classification__days_past_due'))
    rows = []
    for loan in qs[:500]:
        pos = position(loan, today, policy)
        rows.append({'loan': loan, 'pos': pos, 'blocks': blocks_for(loan, pos, policy, today=today),
                     'open': loan.writeoffs.filter(status__in=('review', 'approval', 'returned', 'approved')).first()})
    return rows


# ---------------------------------------------------------------- request and decisions

def _event(w, action: str, user, note: str = '') -> None:
    from loans.models import LoanWriteOffEvent

    LoanWriteOffEvent.objects.create(writeoff=w, action=action, by=user, note=(note or '').strip())


def _clean_amounts(data, pos) -> Tuple[Decimal, Decimal, Decimal]:
    def dec(key, default):
        v = data.get(key)
        if v in (None, ''):
            return _q(default)
        try:
            v = _q(Decimal(str(v).replace(',', '')))
        except Exception:
            raise ValueError(f'Enter a number for {key}.')
        if v < 0:
            raise ValueError(f'{key.capitalize()} cannot be negative.')
        return v

    return dec('principal', pos['principal']), dec('interest', pos['interest']), dec('charges', 0)


def submit(loan, user, data: Dict[str, Any], *, existing=None):
    """New request, or the officer sends a returned one again."""
    from loans.models import LoanWriteOff

    if not can_request(user, loan):
        raise ValueError('You cannot propose a write-off on this loan.')
    policy = get_policy()
    pos = position(loan, policy=policy)
    blocks = blocks_for(loan, pos, policy, existing=existing)
    if blocks:
        raise ValueError(' '.join(blocks))
    principal, interest, charges = _clean_amounts(data, pos)
    total = principal + interest + charges
    if total <= 0:
        raise ValueError('The amount to write off must be more than zero.')
    reason = data.get('reason') or 'other'
    if reason not in dict(LoanWriteOff.REASON_CHOICES):
        raise ValueError('Choose a reason.')
    collateral = data.get('collateral_position') or 'none'
    if collateral not in dict(LoanWriteOff.COLLATERAL_CHOICES):
        raise ValueError('Choose the collateral position.')
    note = (data.get('note') or '').strip()
    steps = (data.get('steps_taken') or '').strip()
    if len(note) < 10:
        raise ValueError('Explain why the loan cannot be collected (at least 10 characters).')
    if len(steps) < 10:
        raise ValueError('List the collection steps already taken (at least 10 characters).')
    level = level_for(policy, total)
    with transaction.atomic():
        w = existing or LoanWriteOff(loan_request=loan, requested_by=user)
        resubmit = existing is not None
        if resubmit and w.status != LoanWriteOff.STATUS_RETURNED:
            raise ValueError('Only a request sent back to the officer can be changed.')
        w.reason, w.note, w.steps_taken, w.collateral_position = reason, note, steps, collateral
        w.principal, w.interest, w.charges = principal, interest, charges
        w.balance_source, w.balance_as_of = pos['source'], pos['as_of']
        w.days_past_due, w.loan_class = pos['days_past_due'], pos['loan_class']
        w.provision_held, w.collateral_value = pos['provision'], pos['collateral_value']
        w.forced_sale_value, w.last_payment_date = pos['forced_sale'], pos['last_payment_date']
        w.warnings = warnings_for(loan, pos, total, policy)
        w.required_level = level
        w.required_role = tiers(policy)[level]['role']
        w.status = LoanWriteOff.STATUS_REVIEW if policy.require_risk_review else LoanWriteOff.STATUS_APPROVAL
        w.reviewed_by = None
        w.reviewed_at = None
        w.requested_at = timezone.now()
        if not resubmit:
            w.requested_by = user
        w.save()
        _event(w, 'resubmitted' if resubmit else 'submitted', user, note if not resubmit else '')
        sync_loan(loan)
    if w.status == LoanWriteOff.STATUS_REVIEW:
        _notify(reviewers(w), w, f'Write-off to review: {loan.loan_request_id}',
                f'{_name(user)} asks to write off ETB {total:,.2f} on {loan.applicant_name}\'s loan.')
    else:
        _notify(approvers(w, policy), w, f'Write-off to decide: {loan.loan_request_id}',
                f'{_name(user)} asks to write off ETB {total:,.2f} on {loan.applicant_name}\'s loan.')
    return w


def _note_needed(action: str, note: str) -> str:
    note = (note or '').strip()
    if action in ('reject', 'return') and len(note) < 5:
        raise ValueError('Say why (at least 5 characters).')
    return note


def review(w, user, action: str, note: str = ''):
    """Risk & Compliance: pass to the approver, send back, or reject."""
    from loans.models import LoanWriteOff

    problem = review_problem(user, w)
    if problem:
        raise ValueError(problem)
    if action not in ('pass', 'reject', 'return'):
        raise ValueError('Unknown decision.')
    note = _note_needed(action, note)
    loan = w.loan_request
    with transaction.atomic():
        w.reviewed_by, w.reviewed_at, w.review_note = user, timezone.now(), note
        w.status = {'pass': LoanWriteOff.STATUS_APPROVAL, 'reject': LoanWriteOff.STATUS_REJECTED,
                    'return': LoanWriteOff.STATUS_RETURNED}[action]
        if action == 'reject':
            w.decided_by, w.decided_at, w.decision_note = user, timezone.now(), note
        w.save()
        _event(w, {'pass': 'reviewed', 'reject': 'rejected', 'return': 'returned'}[action], user, note)
        sync_loan(loan)
    if action == 'pass':
        _notify(approvers(w), w, f'Write-off to decide: {loan.loan_request_id}',
                f'Risk ({_name(user)}) reviewed the write-off of ETB {w.total:,.2f} on {loan.applicant_name}\'s loan.'
                + (f' {note}' if note else ''))
    else:
        verdict = 'rejected' if action == 'reject' else 'sent back'
        _notify([w.requested_by, loan.assigned_loan_officer], w, f'Write-off {verdict}: {loan.loan_request_id}',
                f'Risk ({_name(user)}) {verdict} the write-off request. {note}')
    return w


def decide(w, user, action: str, note: str = ''):
    from loans.models import LoanWriteOff

    problem = decide_problem(user, w)
    if problem:
        raise ValueError(problem)
    if action not in ('approve', 'reject', 'return'):
        raise ValueError('Unknown decision.')
    note = _note_needed(action, note)
    loan = w.loan_request
    with transaction.atomic():
        w.decided_by, w.decided_at, w.decision_note = user, timezone.now(), note
        w.status = {'approve': LoanWriteOff.STATUS_APPROVED, 'reject': LoanWriteOff.STATUS_REJECTED,
                    'return': LoanWriteOff.STATUS_RETURNED}[action]
        w.save()
        _event(w, {'approve': 'approved', 'reject': 'rejected', 'return': 'returned'}[action], user, note)
        sync_loan(loan)
    verdict = {'approve': 'approved', 'reject': 'rejected', 'return': 'sent back'}[action]
    _notify([w.requested_by, loan.assigned_loan_officer], w, f'Write-off {verdict}: {loan.loan_request_id}',
            f'{_name(user)} {verdict} the write-off of {loan.applicant_name}\'s loan.' + (f' {note}' if note else ''))
    if action == 'approve':
        _notify(_finance(), w, f'Write-off to book: {loan.loan_request_id}',
                f'Write off ETB {w.total:,.2f} on {loan.applicant_name}\'s loan in core banking, then record the '
                'reference in Loan Hub.')
    return w


def withdraw(w, user, note: str = ''):
    from loans.models import LoanWriteOff

    if w.status not in LoanWriteOff.OPEN_STATUSES:
        raise ValueError('This request is already closed.')
    loan = w.loan_request
    if not (user.is_superuser or user.pk in (w.requested_by_id, loan.assigned_loan_officer_id)
            or (_role(user) == 'branch_manager' and user.branch_id == loan.branch_id)):
        raise ValueError('Only the person who asked, the loan officer or the Branch Manager can withdraw it.')
    with transaction.atomic():
        w.status = LoanWriteOff.STATUS_WITHDRAWN
        w.save(update_fields=['status', 'updated_at'])
        _event(w, 'withdrawn', user, note)
        sync_loan(loan)
    return w


def book_problem(w) -> str:
    from loans.models import LoanWriteOff

    if w.status != LoanWriteOff.STATUS_APPROVED:
        return 'Only an approved write-off can be booked.'
    return ''


def book(w, user, *, cbs_reference: str, note: str = ''):
    """Finance has written the loan off in core banking: mark it in the Hub and open recovery."""
    from loans.models import LoanWriteOff, RecoveryCase

    if not can_book(user):
        raise ValueError('Only Finance can book a write-off.')
    problem = book_problem(w)
    if problem:
        raise ValueError(problem)
    ref = (cbs_reference or '').strip()[:120]
    if len(ref) < 3:
        raise ValueError('Enter the core-banking reference for the write-off.')
    loan = w.loan_request
    policy = get_policy()
    with transaction.atomic():
        w.status, w.booked_by, w.booked_at, w.cbs_reference = LoanWriteOff.STATUS_BOOKED, user, timezone.now(), ref
        w.save()
        _event(w, 'booked', user, f'CBS reference {ref}. {note}'.strip())
        case = RecoveryCase.objects.filter(loan_request=loan, writeoff__isnull=True,
                                           status__in=(RecoveryCase.STATUS_OPEN, RecoveryCase.STATUS_CLOSING)).first()
        if case is None:
            case = RecoveryCase(loan_request=loan, opened_by=user, owner=loan.assigned_loan_officer)
        case.writeoff = w
        case.amount_due = w.total
        case.written_off_on = timezone.localdate(w.booked_at)
        if not case.next_action_on:
            case.next_action = 'Plan recovery: demand letter, guarantors, collateral'
            case.next_action_on = case.written_off_on + timedelta(days=policy.next_action_days)
        case.save()
        sync_loan(loan)
    _after_change(loan)
    _notify([w.requested_by, loan.assigned_loan_officer, w.decided_by], w, f'Written off: {loan.loan_request_id}',
            f'{_name(user)} wrote off ETB {w.total:,.2f} in core banking ({ref}). A recovery case is open.')
    return w


def write_back(w, user, note: str = ''):
    """Reverse a booked write-off (the loan goes back on the active book)."""
    from loans.models import LoanWriteOff, RecoveryCase

    problem = write_back_problem(user, w)
    if problem:
        raise ValueError(problem)
    note = (note or '').strip()
    if len(note) < 10:
        raise ValueError('Say why the write-off is reversed and the core-banking reference (at least 10 characters).')
    loan = w.loan_request
    with transaction.atomic():
        w.status = LoanWriteOff.STATUS_WRITTEN_BACK
        w.written_back_by, w.written_back_at, w.write_back_note = user, timezone.now(), note
        w.save()
        _event(w, 'written_back', user, note)
        case = getattr(w, 'recovery_case', None) if _has(w, 'recovery_case') else None
        if case is not None and case.status != RecoveryCase.STATUS_CLOSED:
            _close(case, user, 'written_back', note)
        sync_loan(loan)
    _after_change(loan)
    return w


def _after_change(loan) -> None:
    for name, fn in (('provisioning', 'loans.provisioning.refresh_loans'),
                     ('early warning', 'loans.early_warning.refresh_loans'),
                     ('collections', 'loans.collections_followup.refresh_loans')):
        try:
            mod, func = fn.rsplit('.', 1)
            getattr(__import__(mod, fromlist=[func]), func)([loan.pk])
        except Exception:
            logger.warning('write-off: %s refresh failed for %s', name, loan.pk, exc_info=True)


def sync_loan(loan) -> None:
    """Keep the old single write-off fields in step with the write-off records."""
    from loans.models import LoanRequest, LoanWriteOff

    ws = loan.writeoffs.all()
    booked = ws.filter(status=LoanWriteOff.STATUS_BOOKED).order_by('-booked_at', '-id').first()
    open_w = ws.filter(status__in=LoanWriteOff.OPEN_STATUSES).order_by('-requested_at', '-id').first()
    latest = ws.order_by('-requested_at', '-id').first()
    if booked is not None:
        status, src = LoanRequest.WRITEOFF_APPROVED, booked
        loan.writeoff_decided_at, loan.writeoff_decided_by = booked.booked_at, booked.decided_by
    elif open_w is not None:
        status, src = LoanRequest.WRITEOFF_REQUESTED, open_w
    elif latest is not None and latest.status == LoanWriteOff.STATUS_WRITTEN_BACK:
        status, src = LoanRequest.WRITEOFF_WRITTEN_BACK, latest
        loan.writeoff_decided_at, loan.writeoff_decided_by = latest.written_back_at, latest.written_back_by
    else:
        status, src = LoanRequest.WRITEOFF_NONE, None
    loan.writeoff_status = status
    if src is not None:
        loan.writeoff_amount = src.total
        loan.writeoff_note = src.note
    loan.save(update_fields=['writeoff_status', 'writeoff_amount', 'writeoff_note', 'writeoff_decided_at',
                             'writeoff_decided_by'])


# ---------------------------------------------------------------- recovery cases

def case_totals(case) -> Dict[str, Any]:
    recovered = _q(case.payments.aggregate(s=Sum('amount'))['s'])
    costs = _q(case.costs.aggregate(s=Sum('amount'))['s'])
    due = _q(case.amount_due)
    return {'recovered': recovered, 'costs': costs, 'net': recovered - costs,
            'remaining': max(ZERO, due - recovered),
            'pct': round(float(recovered * 100 / due), 1) if due else None}


def open_settlement(case):
    from loans.models import RecoverySettlement

    return case.settlements.filter(status__in=(RecoverySettlement.STATUS_SUBMITTED,
                                               RecoverySettlement.STATUS_APPROVED)).first()


def _case_open(case) -> None:
    from loans.models import RecoveryCase

    if case.status == RecoveryCase.STATUS_CLOSED:
        raise ValueError('This recovery case is closed.')


def add_step(case, user, *, kind: str, on: date, note: str, document=None, next_action: str = '',
             next_action_on: Optional[date] = None):
    from loans.models import RecoveryStep

    if not can_work_case(user, case):
        raise ValueError('You cannot work on this recovery case.')
    _case_open(case)
    if kind not in dict(RecoveryStep.KIND_CHOICES):
        raise ValueError('Choose what was done.')
    note = (note or '').strip()
    if len(note) < 5:
        raise ValueError('Describe the step (at least 5 characters).')
    if on > timezone.localdate():
        raise ValueError('The step date cannot be in the future.')
    step = RecoveryStep.objects.create(case=case, kind=kind, on=on, note=note, document=document or '', by=user)
    if next_action_on:
        if next_action_on < timezone.localdate():
            raise ValueError('The next action date cannot be in the past.')
        case.next_action_on = next_action_on
        case.next_action = (next_action or '').strip()[:200]
    elif not case.next_action_on or case.next_action_on <= timezone.localdate():
        case.next_action_on = timezone.localdate() + timedelta(days=get_policy().next_action_days)
        case.next_action = (next_action or 'Follow up').strip()[:200]
    case.save(update_fields=['next_action', 'next_action_on', 'updated_at'])
    return step


def assign(case, user, *, owner=None, agent_name: str = ''):
    if not can_work_case(user, case) or _role(user) in ('loan_officer', 'credit_loan_officer'):
        if not user.is_superuser:
            raise ValueError('Only a manager, Legal or Risk can reassign the case.')
    _case_open(case)
    case.owner = owner
    case.agent_name = (agent_name or '').strip()[:160]
    case.save(update_fields=['owner', 'agent_name', 'updated_at'])
    if owner is not None and owner.pk != user.pk:
        _notify_case([owner], case, f'Recovery case assigned: {case.loan_request.loan_request_id}',
                     f'{_name(user)} gave you the recovery of {case.loan_request.applicant_name}\'s written-off loan.')
    return case


def record_payment(case, user, *, paid_on: date, amount, source: str, cbs_reference: str, note: str = ''):
    from loans.models import RecoveryPayment, RecoverySettlement

    if not can_book(user):
        raise ValueError('Only Finance records recoveries.')
    _case_open(case)
    try:
        amount = _q(Decimal(str(amount).replace(',', '')))
    except Exception:
        raise ValueError('Enter the amount received.')
    if amount <= 0:
        raise ValueError('The amount must be more than zero.')
    if source not in dict(RecoveryPayment.SOURCE_CHOICES):
        raise ValueError('Choose where the money came from.')
    ref = (cbs_reference or '').strip()[:120]
    if len(ref) < 3:
        raise ValueError('Enter the core-banking reference of the payment.')
    if paid_on > timezone.localdate():
        raise ValueError('The payment date cannot be in the future.')
    with transaction.atomic():
        p = RecoveryPayment.objects.create(case=case, paid_on=paid_on, amount=amount, source=source,
                                           cbs_reference=ref, note=(note or '').strip()[:255], recorded_by=user)
        if case.cbs_payment_pending and (case.cbs_payment_date is None or paid_on >= case.cbs_payment_date):
            case.cbs_payment_pending = False
            case.save(update_fields=['cbs_payment_pending', 'updated_at'])
        t = case_totals(case)
        s = case.settlements.filter(status=RecoverySettlement.STATUS_APPROVED).first()
        if t['remaining'] <= 0:
            if s is not None:
                s.status = RecoverySettlement.STATUS_PAID
                s.save(update_fields=['status'])
            _close(case, user, 'recovered', 'Recovered in full.')
        elif s is not None and t['recovered'] - s.recovered_before >= s.amount:
            s.status = RecoverySettlement.STATUS_PAID
            s.save(update_fields=['status'])
            _close(case, user, 'settled', f'Settlement of ETB {s.amount:,.2f} paid; ETB {s.given_up:,.2f} given up.')
    return p


def record_cost(case, user, *, incurred_on: date, amount, kind: str, note: str = ''):
    from loans.models import RecoveryCost

    if not can_record_cost(user):
        raise ValueError('Only Finance or Legal records recovery costs.')
    try:
        amount = _q(Decimal(str(amount).replace(',', '')))
    except Exception:
        raise ValueError('Enter the cost.')
    if amount <= 0:
        raise ValueError('The cost must be more than zero.')
    if kind not in dict(RecoveryCost.KIND_CHOICES):
        raise ValueError('Choose the kind of cost.')
    if incurred_on > timezone.localdate():
        raise ValueError('The date cannot be in the future.')
    return RecoveryCost.objects.create(case=case, incurred_on=incurred_on, amount=amount, kind=kind,
                                       note=(note or '').strip()[:255], recorded_by=user)


def settlement_problem(user, s, policy=None) -> str:
    from loans.models import RecoverySettlement

    if s.status != RecoverySettlement.STATUS_SUBMITTED:
        return 'This settlement is not waiting for a decision.'
    if s.requested_by_id and s.requested_by_id == user.pk:
        return 'You proposed this settlement, so someone else must decide it.'
    loan = s.case.loan_request
    if loan.assigned_loan_officer_id == user.pk:
        return 'You are the loan officer on this loan, so someone else must decide it.'
    policy = policy or get_policy()
    return _level_problem(user, loan, s.required_level, s.required_role, policy)


def propose_settlement(case, user, *, amount, pay_by: date, note: str):
    from loans.models import RecoverySettlement

    if not can_work_case(user, case):
        raise ValueError('You cannot work on this recovery case.')
    _case_open(case)
    if open_settlement(case) is not None:
        raise ValueError('A settlement is already open on this case.')
    try:
        amount = _q(Decimal(str(amount).replace(',', '')))
    except Exception:
        raise ValueError('Enter the amount the borrower will pay.')
    t = case_totals(case)
    if amount <= 0 or amount >= t['remaining']:
        raise ValueError(f'The settlement must be more than zero and less than what is still owed '
                         f'(ETB {t["remaining"]:,.2f}).')
    if pay_by < timezone.localdate():
        raise ValueError('The pay-by date cannot be in the past.')
    note = (note or '').strip()
    if len(note) < 10:
        raise ValueError('Explain why the settlement is fair (at least 10 characters).')
    policy = get_policy()
    given_up = t['remaining'] - amount
    level = level_for(policy, given_up)
    s = RecoverySettlement.objects.create(
        case=case, amount=amount, recovered_before=t['recovered'], given_up=given_up, pay_by=pay_by, note=note,
        required_level=level, required_role=tiers(policy)[level]['role'], requested_by=user)
    loan = case.loan_request
    people = _users_for(level, loan, policy, lambda u: settlement_problem(u, s, policy))
    _notify_case(people, case, f'Settlement to decide: {loan.loan_request_id}',
                 f'{_name(user)} proposes that {loan.applicant_name} pays ETB {amount:,.2f} by {pay_by:%d %b %Y}, '
                 f'giving up ETB {given_up:,.2f}.')
    return s


def decide_settlement(s, user, action: str, note: str = ''):
    from loans.models import RecoverySettlement

    problem = settlement_problem(user, s)
    if problem:
        raise ValueError(problem)
    if action not in ('approve', 'reject'):
        raise ValueError('Unknown decision.')
    note = _note_needed(action, note)
    s.status = RecoverySettlement.STATUS_APPROVED if action == 'approve' else RecoverySettlement.STATUS_REJECTED
    s.decided_by, s.decided_at, s.decision_note = user, timezone.now(), note
    s.save()
    case = s.case
    verdict = 'approved' if action == 'approve' else 'rejected'
    _notify_case([s.requested_by, case.owner], case, f'Settlement {verdict}: {case.loan_request.loan_request_id}',
                 f'{_name(user)} {verdict} the settlement of ETB {s.amount:,.2f}.' + (f' {note}' if note else ''))
    return s


def withdraw_settlement(s, user):
    from loans.models import RecoverySettlement

    if s.status not in (RecoverySettlement.STATUS_SUBMITTED, RecoverySettlement.STATUS_APPROVED):
        raise ValueError('This settlement is already closed.')
    if not can_work_case(user, s.case):
        raise ValueError('You cannot work on this recovery case.')
    s.status = RecoverySettlement.STATUS_WITHDRAWN
    s.save(update_fields=['status'])
    return s


def lapse_settlements(today: Optional[date] = None) -> int:
    """Approved settlements not paid by their date lapse (the full amount is owed again)."""
    from loans.models import RecoverySettlement

    today = today or timezone.localdate()
    return RecoverySettlement.objects.filter(status=RecoverySettlement.STATUS_APPROVED, pay_by__lt=today).update(
        status=RecoverySettlement.STATUS_LAPSED)


def _close(case, user, outcome: str, note: str) -> None:
    from loans.models import RecoveryCase, RecoverySettlement

    case.status, case.outcome = RecoveryCase.STATUS_CLOSED, outcome
    case.closed_at, case.closed_by = timezone.now(), user
    case.close_note = (note or '').strip()
    case.next_action, case.next_action_on = '', None
    case.save()
    case.settlements.filter(status=RecoverySettlement.STATUS_SUBMITTED).update(
        status=RecoverySettlement.STATUS_WITHDRAWN)


def request_close(case, user, note: str):
    """Owner asks to close as uncollectable; Risk & Compliance must agree."""
    from loans.models import RecoveryCase

    if not can_work_case(user, case):
        raise ValueError('You cannot work on this recovery case.')
    if case.status != RecoveryCase.STATUS_OPEN:
        raise ValueError('Only an open case can be closed.')
    note = (note or '').strip()
    if len(note) < 10:
        raise ValueError('Explain why nothing more can be recovered (at least 10 characters).')
    case.status, case.close_outcome, case.close_note, case.close_requested_by = (
        RecoveryCase.STATUS_CLOSING, 'uncollectable', note, user)
    case.save()
    from django.contrib.auth import get_user_model
    risk = [u for u in get_user_model().objects.filter(is_active=True, role__in=REVIEW_ROLES) if u.pk != user.pk]
    _notify_case(risk, case, f'Recovery case to close: {case.loan_request.loan_request_id}',
                 f'{_name(user)} asks to close the recovery as uncollectable. {note}')
    return case


def confirm_close(case, user, action: str, note: str = ''):
    from loans.models import RecoveryCase

    if case.status != RecoveryCase.STATUS_CLOSING:
        raise ValueError('This case is not waiting to be closed.')
    if not can_review(user):
        raise ValueError('Only Risk & Compliance agrees to close a case as uncollectable.')
    if case.close_requested_by_id == user.pk:
        raise ValueError('You asked to close this case, so someone else must agree.')
    note = (note or '').strip()
    if action == 'confirm':
        _close(case, user, case.close_outcome or 'uncollectable', f'{case.close_note} Agreed: {note}'.strip())
    elif action == 'reopen':
        if len(note) < 5:
            raise ValueError('Say why the case stays open (at least 5 characters).')
        case.status, case.close_outcome = RecoveryCase.STATUS_OPEN, ''
        case.close_note = f'Not closed: {note}'
        case.save()
        _notify_case([case.close_requested_by, case.owner], case,
                     f'Recovery case stays open: {case.loan_request.loan_request_id}', f'{_name(user)}: {note}')
    else:
        raise ValueError('Unknown decision.')
    return case


def cbs_refresh(loan_ids) -> Dict[str, int]:
    """After a CBS file: open cases for loans CBS shows written off, and flag new payments."""
    from django.contrib.auth import get_user_model
    from loans.models import CbsLoanPosition, LoanRequest, RecoveryCase

    out = {'opened': 0, 'flagged': 0}
    policy = get_policy()
    for loan in LoanRequest.objects.filter(pk__in=list(loan_ids)).select_related('cbs_position'):
        try:
            pos = loan.cbs_position if _has(loan, 'cbs_position') else None
            if pos is None:
                continue
            cases = loan.recovery_cases.exclude(status=RecoveryCase.STATUS_CLOSED)
            if pos.cbs_status == CbsLoanPosition.STATUS_WRITTEN_OFF and not loan.recovery_cases.exists():
                RecoveryCase.objects.create(
                    loan_request=loan, owner=loan.assigned_loan_officer, amount_due=_q(pos.total_outstanding),
                    written_off_on=pos.as_of_date, next_action='Written off in core banking: plan recovery',
                    next_action_on=timezone.localdate() + timedelta(days=policy.next_action_days))
                out['opened'] += 1
                continue
            for case in cases:
                paid = pos.last_payment_date
                if not paid or (case.written_off_on and paid <= case.written_off_on):
                    continue
                if case.cbs_payment_date and paid <= case.cbs_payment_date:
                    continue
                case.cbs_payment_date, case.cbs_payment_amount = paid, pos.last_payment_amount
                case.cbs_payment_pending = not case.payments.filter(paid_on__gte=paid).exists()
                case.save(update_fields=['cbs_payment_date', 'cbs_payment_amount', 'cbs_payment_pending',
                                         'updated_at'])
                if case.cbs_payment_pending:
                    out['flagged'] += 1
                    _notify_case(list(get_user_model().objects.filter(is_active=True, role__in=BOOK_ROLES)), case,
                                 f'Recovery to record: {loan.loan_request_id}',
                                 f'Core banking shows a payment of ETB {pos.last_payment_amount or 0:,.2f} on '
                                 f'{paid:%d %b %Y} on a written-off loan. Record it in the recovery case.')
        except Exception:
            logger.warning('recovery CBS refresh failed for loan %s', loan.pk, exc_info=True)
    return out


# ---------------------------------------------------------------- notices

def _send(people, loan, url: str, title: str, message: str) -> None:
    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    people = [u for u in {u.pk: u for u in people if u is not None and u.is_active}.values()]
    if not people:
        return
    try:
        notify_users(people, loan_request=loan, kind=LoanNotification.KIND_COLLECTIONS, title=title,
                     message=message, url=url)
    except Exception:
        logger.warning('write-off notice failed for loan %s', loan.pk, exc_info=True)


def _notify(people, w, title: str, message: str) -> None:
    _send(people, w.loan_request, reverse('writeoff_detail', args=[w.pk]), title, message)


def _notify_case(people, case, title: str, message: str) -> None:
    _send(people, case.loan_request, reverse('recovery_detail', args=[case.pk]), title, message)


def _finance() -> list:
    from django.contrib.auth import get_user_model

    return list(get_user_model().objects.filter(is_active=True, role__in=BOOK_ROLES))


# ---------------------------------------------------------------- lists and reports

def register_queryset(user, *, status: str = '', reason: str = '', branch_id: Optional[int] = None):
    from loans.models import LoanWriteOff

    qs = (LoanWriteOff.objects.filter(loan_request__in=scope_queryset(user).values('pk'))
          .select_related('loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer',
                          'requested_by', 'reviewed_by', 'decided_by', 'booked_by'))
    if status == 'mine':
        qs = qs.filter(pk__in=[w.pk for w in qs.filter(status__in=('review', 'approval')) if _my_turn(user, w)])
    elif status == 'to_book':
        qs = qs.filter(status=LoanWriteOff.STATUS_APPROVED)
    elif status:
        qs = qs.filter(status=status)
    if reason:
        qs = qs.filter(reason=reason)
    if branch_id:
        qs = qs.filter(loan_request__branch_id=branch_id)
    return qs


def _my_turn(user, w) -> bool:
    from loans.models import LoanWriteOff

    if w.status == LoanWriteOff.STATUS_REVIEW:
        return not review_problem(user, w)
    return not decide_problem(user, w)


def counts(user) -> Dict[str, int]:
    from loans.models import LoanWriteOff

    qs = register_queryset(user)
    out = {'all': qs.count()}
    for code, _label in LoanWriteOff.STATUS_CHOICES:
        out[code] = qs.filter(status=code).count()
    out['mine'] = sum(1 for w in qs.filter(status__in=('review', 'approval')) if _my_turn(user, w))
    out['to_book'] = out[LoanWriteOff.STATUS_APPROVED]
    return out


def cases_queryset(user, *, view: str = '', branch_id: Optional[int] = None):
    from loans.models import RecoveryCase, RecoverySettlement

    qs = (RecoveryCase.objects.filter(loan_request__in=scope_queryset(user).values('pk'))
          .select_related('loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer', 'owner',
                          'writeoff')
          .annotate(recovered=Sum('payments__amount', distinct=True), last_step=Max('steps__on')))
    today = timezone.localdate()
    if view == 'mine':
        qs = qs.filter(Q(owner=user) | Q(owner__isnull=True, loan_request__assigned_loan_officer=user)).exclude(
            status=RecoveryCase.STATUS_CLOSED)
    elif view == 'overdue':
        qs = qs.filter(status=RecoveryCase.STATUS_OPEN, next_action_on__lt=today)
    elif view == 'payments':
        qs = qs.filter(cbs_payment_pending=True)
    elif view == 'settlements':
        qs = qs.filter(settlements__status=RecoverySettlement.STATUS_SUBMITTED).distinct()
    elif view == 'closing':
        qs = qs.filter(status=RecoveryCase.STATUS_CLOSING)
    elif view == 'closed':
        qs = qs.filter(status=RecoveryCase.STATUS_CLOSED)
    elif view != 'all':
        qs = qs.exclude(status=RecoveryCase.STATUS_CLOSED)
    if branch_id:
        qs = qs.filter(loan_request__branch_id=branch_id)
    return qs.order_by('next_action_on', '-opened_at')


def case_counts(user) -> Dict[str, int]:
    from loans.models import RecoveryCase, RecoverySettlement

    base = RecoveryCase.objects.filter(loan_request__in=scope_queryset(user).values('pk'))
    today = timezone.localdate()
    return {
        'open': base.exclude(status=RecoveryCase.STATUS_CLOSED).count(),
        'mine': base.filter(Q(owner=user) | Q(owner__isnull=True, loan_request__assigned_loan_officer=user))
        .exclude(status=RecoveryCase.STATUS_CLOSED).count(),
        'overdue': base.filter(status=RecoveryCase.STATUS_OPEN, next_action_on__lt=today).count(),
        'payments': base.filter(cbs_payment_pending=True).count(),
        'settlements': base.filter(settlements__status=RecoverySettlement.STATUS_SUBMITTED).distinct().count(),
        'closing': base.filter(status=RecoveryCase.STATUS_CLOSING).count(),
        'closed': base.filter(status=RecoveryCase.STATUS_CLOSED).count(),
        'all': base.count(),
    }


def _age_label(months: int) -> str:
    for lo, hi, label in AGE_BUCKETS:
        if months >= lo and (hi is None or months < hi):
            return label
    return AGE_BUCKETS[-1][2]


def _months(a: date, b: date) -> int:
    return max(0, (b.year - a.year) * 12 + b.month - a.month - (1 if b.day < a.day else 0))


def results(user, *, date_from: date, date_to: date, today: Optional[date] = None) -> Dict[str, Any]:
    """Written off in the period (by month, branch, reason) and recoveries on all write-offs."""
    from loans.models import LoanWriteOff, RecoveryCase, RecoveryCost, RecoveryPayment, RecoveryStep

    today = today or timezone.localdate()
    scope = scope_queryset(user).values('pk')
    booked = LoanWriteOff.objects.filter(loan_request__in=scope, status=LoanWriteOff.STATUS_BOOKED,
                                         booked_at__date__gte=date_from, booked_at__date__lte=date_to)
    months: Dict[str, Dict[str, Any]] = {}
    branches: Dict[str, Dict[str, Any]] = {}
    reasons: Dict[str, Dict[str, Any]] = {}
    total_n, total_amt = 0, ZERO
    for w in booked.select_related('loan_request__branch'):
        amt = w.total
        total_n += 1
        total_amt += amt
        for bucket, key in ((months, f'{timezone.localdate(w.booked_at):%Y-%m}'),
                            (branches, getattr(w.loan_request.branch, 'name', 'No branch')),
                            (reasons, w.get_reason_display())):
            b = bucket.setdefault(key, {'n': 0, 'amount': ZERO})
            b['n'] += 1
            b['amount'] += amt
    cases = RecoveryCase.objects.filter(loan_request__in=scope)
    pays = RecoveryPayment.objects.filter(case__in=cases, paid_on__gte=date_from, paid_on__lte=date_to)
    costs = RecoveryCost.objects.filter(case__in=cases, incurred_on__gte=date_from, incurred_on__lte=date_to)
    gross = _q(pays.aggregate(s=Sum('amount'))['s'])
    cost = _q(costs.aggregate(s=Sum('amount'))['s'])
    due_all = _q(cases.aggregate(s=Sum('amount_due'))['s'])
    recovered_all = _q(RecoveryPayment.objects.filter(case__in=cases).aggregate(s=Sum('amount'))['s'])
    by_source = [(dict(RecoveryPayment.SOURCE_CHOICES).get(r['source'], r['source']), _q(r['s']))
                 for r in pays.values('source').annotate(s=Sum('amount')).order_by('-s')]
    by_age: Dict[str, Decimal] = {label: ZERO for _lo, _hi, label in AGE_BUCKETS}
    for p in pays.select_related('case'):
        start = p.case.written_off_on or timezone.localdate(p.case.opened_at)
        by_age[_age_label(_months(start, p.paid_on))] += p.amount
    open_cases = cases.exclude(status=RecoveryCase.STATUS_CLOSED)
    open_age: Dict[str, int] = {label: 0 for _lo, _hi, label in AGE_BUCKETS}
    stages: Dict[str, int] = {}
    kinds = dict(RecoveryStep.KIND_CHOICES)
    for c in open_cases:
        start = c.written_off_on or timezone.localdate(c.opened_at)
        open_age[_age_label(_months(start, today))] += 1
        last = c.steps.order_by('-on', '-id').values_list('kind', flat=True).first()
        label = kinds.get(last, 'No step yet') if last else 'No step yet'
        stages[label] = stages.get(label, 0) + 1
    owners = (open_cases.values('owner__first_name', 'owner__last_name', 'owner__username')
              .annotate(n=Count('id'), overdue=Count('id', filter=Q(next_action_on__lt=today))).order_by('-n'))
    closed = (cases.filter(status=RecoveryCase.STATUS_CLOSED, closed_at__date__gte=date_from,
                           closed_at__date__lte=date_to)
              .values('outcome').annotate(n=Count('id')))
    outcome_labels = dict(RecoveryCase.OUTCOME_CHOICES)
    return {
        'date_from': date_from, 'date_to': date_to, 'n': total_n, 'amount': total_amt,
        'by_month': sorted(months.items()), 'by_branch': sorted(branches.items(), key=lambda kv: -kv[1]['amount']),
        'by_reason': sorted(reasons.items(), key=lambda kv: -kv[1]['amount']),
        'gross': gross, 'costs': cost, 'net': gross - cost, 'by_source': by_source,
        'by_age': list(by_age.items()), 'due_all': due_all, 'recovered_all': recovered_all,
        'rate_all': round(float(recovered_all * 100 / due_all), 1) if due_all else None,
        'open_n': open_cases.count(), 'open_age': list(open_age.items()),
        'stages': sorted(stages.items(), key=lambda kv: -kv[1]),
        'owners': [{'name': (f'{o["owner__first_name"]} {o["owner__last_name"]}'.strip() or o['owner__username']
                             or 'No owner'), 'n': o['n'], 'overdue': o['overdue']} for o in owners],
        'closed': [(outcome_labels.get(r['outcome'], r['outcome'] or '—'), r['n']) for r in closed],
    }


def recoveries_between(start: Optional[date], end: date) -> Decimal:
    """Recoveries on written-off loans paid after ``start`` up to ``end`` (provisioning movement)."""
    from loans.models import RecoveryPayment

    qs = RecoveryPayment.objects.filter(paid_on__lte=end)
    if start is not None:
        qs = qs.filter(paid_on__gt=start)
    return _q(qs.aggregate(s=Sum('amount'))['s'])


def register_workbook(writeoffs, cases, scope_label: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = 'Write-offs'
    ws.append([f'Write-off register — {scope_label}', f'printed {timezone.localdate():%d %b %Y}'])
    ws['A1'].font = Font(bold=True)
    ws.append(['Loan', 'Customer', 'Branch', 'Officer', 'Status', 'Reason', 'Principal', 'Interest', 'Charges',
               'Total', 'Days past due', 'Provision held', 'Collateral value', 'Collateral', 'Requested',
               'Requested by', 'Reviewed by', 'Decided by', 'Booked', 'CBS reference'])
    for c in ws[2]:
        c.font = Font(bold=True)
    for w in writeoffs:
        loan = w.loan_request
        ws.append([loan.loan_request_id, loan.applicant_name, getattr(loan.branch, 'name', ''),
                   _name(loan.assigned_loan_officer), w.get_status_display(), w.get_reason_display(), w.principal,
                   w.interest, w.charges, w.total, w.days_past_due, w.provision_held, w.collateral_value,
                   w.get_collateral_position_display(), timezone.localdate(w.requested_at), _name(w.requested_by),
                   _name(w.reviewed_by), _name(w.decided_by),
                   timezone.localdate(w.booked_at) if w.booked_at else None, w.cbs_reference])
    cs = wb.create_sheet('Recovery cases')
    cs.append(['Loan', 'Customer', 'Branch', 'Status', 'Outcome', 'Written off on', 'Amount written off',
               'Recovered', 'Costs', 'Net', 'Still owed', 'Owner', 'Agent', 'Next action', 'Next action on'])
    for c in cs[1]:
        c.font = Font(bold=True)
    for case in cases:
        t = case_totals(case)
        loan = case.loan_request
        cs.append([loan.loan_request_id, loan.applicant_name, getattr(loan.branch, 'name', ''),
                   case.get_status_display(), case.get_outcome_display() if case.outcome else '', case.written_off_on,
                   case.amount_due, t['recovered'], t['costs'], t['net'], t['remaining'], _name(case.owner),
                   case.agent_name, case.next_action, case.next_action_on])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def panel_context(loan, user) -> Dict[str, Any]:
    """For the collections and monitoring loan pages."""
    from loans.models import LoanWriteOff, RecoveryCase

    if not can_view(user):
        return {}
    rows = list(loan.writeoffs.all()[:5])
    case = loan.recovery_cases.exclude(status=RecoveryCase.STATUS_CLOSED).first() or loan.recovery_cases.first()
    open_w = next((w for w in rows if w.status in LoanWriteOff.OPEN_STATUSES), None)
    ctx = {'wo_rows': rows, 'wo_open': open_w, 'wo_case': case,
           'wo_case_totals': case_totals(case) if case else None, 'wo_can_request': False, 'wo_blocks': []}
    if open_w is None and can_request(user, loan) and book_loans().filter(pk=loan.pk).exists():
        pos = position(loan)
        ctx['wo_blocks'] = blocks_for(loan, pos)
        ctx['wo_can_request'] = True
        ctx['wo_pos'] = pos
    return ctx


def digest_summary(user) -> Optional[Dict[str, int]]:
    from loans.models import LoanWriteOff, RecoveryCase, RecoverySettlement

    try:
        if not can_view(user):
            return None
        qs = register_queryset(user)
        to_review = sum(1 for w in qs.filter(status=LoanWriteOff.STATUS_REVIEW) if not review_problem(user, w))
        to_decide = sum(1 for w in qs.filter(status=LoanWriteOff.STATUS_APPROVAL) if not decide_problem(user, w))
        to_book = qs.filter(status=LoanWriteOff.STATUS_APPROVED).count() if can_book(user) else 0
        returned = qs.filter(status=LoanWriteOff.STATUS_RETURNED).filter(
            Q(requested_by=user) | Q(loan_request__assigned_loan_officer=user)).count()
        cases = RecoveryCase.objects.filter(loan_request__in=scope_queryset(user).values('pk'))
        today = timezone.localdate()
        overdue = cases.filter(status=RecoveryCase.STATUS_OPEN, next_action_on__lt=today).filter(
            Q(owner=user) | Q(owner__isnull=True, loan_request__assigned_loan_officer=user)).count()
        payments = cases.filter(cbs_payment_pending=True).count() if can_book(user) else 0
        settle = sum(1 for s in RecoverySettlement.objects.filter(case__in=cases, status='submitted')
                     .select_related('case__loan_request') if not settlement_problem(user, s))
        closing = (cases.filter(status=RecoveryCase.STATUS_CLOSING).exclude(close_requested_by=user).count()
                   if can_review(user) else 0)
        out = {'to_review': to_review, 'to_decide': to_decide + settle, 'to_book': to_book, 'returned': returned,
               'overdue': overdue, 'payments': payments, 'closing': closing}
        return out if any(out.values()) else None
    except Exception:
        logger.warning('write-off digest failed for %s', getattr(user, 'pk', None), exc_info=True)
        return None
