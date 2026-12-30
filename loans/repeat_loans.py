"""Repeat loans for good payers.

A disbursed loan is checked against the rules in Settings → Repeat loan policy:

* the loan is fully repaid (Finance confirmed), or still running, current and past a share of its
  term (top-up / next cycle);
* its CBS history never went past a number of days past due; no write-off, no workout;
* broken promises to pay within the limit;
* the customer has no other open application, is not on the watchlist and has no open compliance
  or collateral case.

Eligible loans get a tier (Excellent / Good), a suggested amount (last approved amount plus the
tier's growth step, capped by the product maximum and the collateral value at the minimum coverage)
and can start a repeat loan that carries over customer, business, guarantors, collateral and the
appraisal. Within the tier's limit the repeat loan runs only the branch-level committee levels.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

logger = logging.getLogger(__name__)

POLICY_ROLES = {'admin', 'superadmin', 'credit_head'}
START_ROLES = {'loan_officer', 'credit_loan_officer', 'branch_manager', 'credit_head', 'admin', 'superadmin'}
ARREARS_WORST_DAYS = {'current': 0, 'dpd_30': 30, 'dpd_60': 60, 'dpd_90': 90, 'npl': 91}


def get_policy():
    from loans.models import RepeatLoanPolicy

    return RepeatLoanPolicy.objects.first() or RepeatLoanPolicy.objects.create()


def can_edit_policy(user) -> bool:
    return bool(getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in POLICY_ROLES)


def can_start(user) -> bool:
    return bool(getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in START_ROLES)


# ---------------------------------------------------------------- customer matching

def customer_q(loan) -> Q:
    """Loans of the same customer: customer number, else Fayda FIN, else phone + name."""
    cn = (loan.customer_number or '').strip()
    if cn:
        return Q(customer_number__iexact=cn)
    fin = (loan.fayda_fin or '').strip()
    if fin:
        return Q(fayda_fin=fin)
    phone = (loan.phone_number or '').strip()
    name = (loan.applicant_name or '').strip()
    if phone and name:
        return Q(phone_number=phone, applicant_name__iexact=name)
    return Q(pk=loan.pk)


def customer_loans(loan):
    from loans.models import LoanRequest

    return LoanRequest.objects.filter(customer_q(loan))


def _booked_q() -> Q:
    from loans.models import LoanRequest

    return Q(disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL))


def latest_booked(loan):
    return customer_loans(loan).filter(_booked_q()).order_by('-disbursed_at', '-id').first()


# ---------------------------------------------------------------- figures

def base_amount(loan) -> Decimal:
    appraisal = getattr(loan, 'appraisal', None) if _has(loan, 'appraisal') else None
    for v in (loan.committee_final_amount, getattr(appraisal, 'amount_approved', None), loan.amount_requested):
        if v:
            return Decimal(v)
    return Decimal('0')


def _has(obj, attr) -> bool:
    try:
        return getattr(obj, attr) is not None
    except Exception:
        return False


def term_progress(loan, today: date) -> Optional[Decimal]:
    """Share of the term passed (0–1), from the schedule's last date, else the approved term."""
    from loans.models import AppraisalAmortizationEntry

    if not loan.disbursed_at:
        return None
    start = timezone.localtime(loan.disbursed_at).date()
    end = (AppraisalAmortizationEntry.objects.filter(appraisal__loan_request=loan, payment_date__isnull=False)
           .aggregate(m=Max('payment_date'))['m'])
    if end is None:
        appraisal = getattr(loan, 'appraisal', None) if _has(loan, 'appraisal') else None
        months = getattr(appraisal, 'term_approved_months', None)
        if not months:
            return None
        end = start + timedelta(days=int(months) * 365 // 12)
    total = (end - start).days
    if total <= 0:
        return Decimal('1')
    return min(Decimal('1'), Decimal(max(0, (today - start).days)) / Decimal(total))


def worst_days_past_due(loan) -> Tuple[int, str]:
    """Worst days past due over the CBS history, else from the arrears history in Loan Hub."""
    from loans.models import CbsLoanSnapshot, LoanArrearsEvent

    worst = CbsLoanSnapshot.objects.filter(loan_request=loan).aggregate(m=Max('days_past_due'))['m']
    if worst is not None:
        return int(worst), 'cbs'
    statuses = set(LoanArrearsEvent.objects.filter(loan_request=loan).values_list('to_status', flat=True))
    statuses.add(loan.arrears_status or 'current')
    return max(ARREARS_WORST_DAYS.get(s or 'current', 0) for s in statuses), 'arrears'


def collateral_value(loan) -> Optional[Decimal]:
    try:
        from collateral.aftercare import current_assets
        assets = current_assets(loan)
    except Exception:
        logger.warning('collateral value failed for loan %s', loan.pk, exc_info=True)
        return None
    if not assets:
        return None
    return sum((a.current_value for a in assets), Decimal('0'))


def suggested_amount(loan, tier: str, policy=None) -> Tuple[Decimal, Decimal, Dict[str, Any]]:
    """(base, suggested, caps)."""
    from collateral.policy import get_collateral_policy

    policy = policy or get_policy()
    base = base_amount(loan)
    growth = policy.growth_excellent_percent if tier == 'excellent' else policy.growth_good_percent
    grown = base * (Decimal(100 + growth) / Decimal(100))
    caps: Dict[str, Any] = {'growth_percent': growth, 'grown': str(grown.quantize(Decimal('0.01'))),
                            'limited_by': ''}
    amount = grown
    product_max = getattr(loan.category, 'max_loan_amount', None) if loan.category_id else None
    if product_max:
        caps['product_max'] = str(product_max)
        if Decimal(product_max) < amount:
            amount, caps['limited_by'] = Decimal(product_max), 'product'
    value = collateral_value(loan)
    if value is not None:
        ratio = Decimal(get_collateral_policy().min_coverage_ratio or 1) or Decimal('1')
        cover_max = value / ratio
        caps['collateral_value'] = str(value.quantize(Decimal('0.01')))
        caps['collateral_max'] = str(cover_max.quantize(Decimal('0.01')))
        caps['min_coverage_percent'] = str((ratio * 100).quantize(Decimal('1')))
        if cover_max < amount:
            amount, caps['limited_by'] = cover_max, 'collateral'
    step = Decimal(policy.round_to or 1)
    amount = (amount / step).quantize(Decimal('1'), rounding=ROUND_DOWN) * step
    return base, max(amount, Decimal('0')), caps


# ---------------------------------------------------------------- eligibility

def evaluate(loan, *, today: Optional[date] = None, policy=None) -> Dict[str, Any]:
    """Rule-by-rule check of one disbursed loan (does not save)."""
    from loans.models import ComplianceCase, LoanRequest, PromiseToPay

    today = today or timezone.localdate()
    policy = policy or get_policy()
    rules: List[Dict[str, Any]] = []

    def rule(name, ok, detail=''):
        rules.append({'rule': name, 'ok': bool(ok), 'detail': detail})
        return ok

    care = loan.collateral_aftercare if _has(loan, 'collateral_aftercare') else None
    repaid = bool(care is not None and care.is_repaid)
    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    basis = ''
    if repaid:
        basis = 'repaid'
        rule('Loan repaid or far enough into its term', True, f'Fully repaid on {care.repaid_on:%d %b %Y}.')
    elif policy.allow_running_loans:
        progress = term_progress(loan, today)
        need = Decimal(policy.running_min_term_percent) / Decimal(100)
        if progress is None:
            rule('Loan repaid or far enough into its term', False, 'Not repaid, and the term is not known.')
        else:
            pct = int(progress * 100)
            ok = progress >= need
            if ok:
                basis = 'running'
            rule('Loan repaid or far enough into its term', ok,
                 f'Running, {pct}% of the term passed (needs {policy.running_min_term_percent}%).')
        if basis == 'running':
            current = (loan.arrears_status or 'current') == 'current' and not (pos and pos.days_past_due)
            rule('Running loan is current', current, 'Current today.' if current else 'Overdue today.')
    else:
        rule('Loan repaid or far enough into its term', False, 'Not fully repaid yet (Finance has not confirmed).')

    worst, source = worst_days_past_due(loan)
    src = 'CBS history' if source == 'cbs' else 'arrears record in Loan Hub (no CBS history)'
    rule('Never too far behind', worst <= policy.max_days_past_due,
         f'Worst {worst} days past due ({src}); limit {policy.max_days_past_due}.')
    cls_row = loan.classification if _has(loan, 'classification') else None
    if cls_row is not None:
        from loans.models import LOAN_CLASS_ORDER
        bad = LOAN_CLASS_ORDER.index(cls_row.worst_class or 'pass') >= LOAN_CLASS_ORDER.index('substandard')
        rule('Never classified Substandard or worse', not bad,
             f'Worst class: {cls_row.get_worst_class_display()}.')
    rule('No write-off', loan.writeoff_status not in (LoanRequest.WRITEOFF_REQUESTED, LoanRequest.WRITEOFF_APPROVED),
         loan.get_writeoff_status_display() or 'None.')
    rule('No workout / reschedule', loan.workout_status not in (LoanRequest.WORKOUT_REQUESTED, LoanRequest.WORKOUT_APPROVED),
         loan.get_workout_status_display() or 'None.')
    broken = PromiseToPay.objects.filter(loan_request=loan, status=PromiseToPay.STATUS_BROKEN).count()
    rule('Promises to pay kept', broken <= policy.max_broken_promises,
         f'{broken} broken (limit {policy.max_broken_promises}).')
    others = customer_loans(loan).exclude(pk=loan.pk)
    from loans.loan_age import open_loans_queryset
    open_app = open_loans_queryset(others).first()
    rule('No other open application', open_app is None,
         f'Open: {open_app.loan_request_id}.' if open_app else 'None.')
    newer = others.filter(_booked_q(), disbursed_at__gt=loan.disbursed_at).exists() if loan.disbursed_at else False
    rule('Latest loan of the customer', not newer, 'A newer loan was disbursed.' if newer else 'Yes.')
    rule('Not on the watchlist', not loan.watchlist, loan.watchlist_reason or ('On the watchlist.' if loan.watchlist else 'No.'))
    open_compliance = ComplianceCase.objects.filter(
        loan_request__in=customer_loans(loan),
        status__in=(ComplianceCase.STATUS_OPEN, ComplianceCase.STATUS_INVESTIGATING, ComplianceCase.STATUS_ESCALATED),
    ).exists()
    rule('No open compliance case', not open_compliance, 'Open case.' if open_compliance else 'None.')
    collateral_detail = 'None.'
    if care is not None and care.status == 'foreclosed':
        collateral_detail = 'The collateral was taken by the bank.'
    elif care is not None and not repaid and care.coverage_ratio is not None:
        from collateral.policy import get_collateral_policy
        minimum = Decimal(get_collateral_policy().min_coverage_ratio or 1)
        if Decimal(care.coverage_ratio) < minimum:
            collateral_detail = (f'Collateral covers {Decimal(care.coverage_ratio) * 100:.0f}% of the balance '
                                 f'(minimum {minimum * 100:.0f}%).')
    rule('No open collateral case', collateral_detail == 'None.', collateral_detail)

    eligible = policy.enabled and all(r['ok'] for r in rules)
    tier = ''
    base = suggested = None
    caps: Dict[str, Any] = {}
    if eligible:
        tier = 'excellent' if worst <= policy.excellent_max_days_past_due else 'good'
        base, suggested, caps = suggested_amount(loan, tier, policy)
        if suggested <= 0:
            eligible = False
            rules.append({'rule': 'Suggested amount above zero', 'ok': False, 'detail': 'Capped to zero.'})
    return {'eligible': eligible, 'tier': tier, 'basis': basis if eligible else '', 'rules': rules,
            'worst': worst, 'base': base, 'suggested': suggested, 'caps': caps}


def refresh(loan, *, today=None, policy=None):
    """Save the check on the loan's RepeatLoanEligibility row."""
    from loans.models import RepeatLoanEligibility

    today = today or timezone.localdate()
    result = evaluate(loan, today=today, policy=policy)
    row, _ = RepeatLoanEligibility.objects.get_or_create(loan_request=loan)
    was = row.eligible
    row.eligible = result['eligible']
    row.tier = result['tier']
    row.basis = result['basis']
    row.rules = result['rules']
    row.worst_days_past_due = result['worst']
    row.base_amount = result['base']
    row.suggested_amount = result['suggested']
    row.caps = result['caps']
    if row.eligible and not was:
        row.eligible_since = today
    if not row.eligible:
        row.eligible_since = None
    row.checked_at = timezone.now()
    row.save()
    return row


def loans_to_check():
    """Disbursed loans without a repeat loan of their own."""
    from loans.models import LoanRequest

    return (LoanRequest.objects.filter(_booked_q()).filter(repeat_loans__isnull=True)
            .select_related('category', 'branch', 'collateral_aftercare', 'cbs_position'))


def refresh_all(*, today=None) -> Dict[str, int]:
    policy = get_policy()
    counts = {'checked': 0, 'eligible': 0, 'invited': 0}
    if not policy.enabled:
        return counts
    for loan in loans_to_check():
        try:
            row = refresh(loan, today=today, policy=policy)
        except Exception:
            logger.warning('repeat loan check failed for loan %s', loan.pk, exc_info=True)
            continue
        counts['checked'] += 1
        counts['eligible'] += int(row.eligible)
        if row.eligible and policy.invitations_enabled and row.invited_at is None:
            if invite(loan, row) is None:
                counts['invited'] += 1
    return counts


def invite(loan, row, *, now=None) -> Optional[str]:
    """One SMS invitation per eligible loan. Returns why it was not sent, or None."""
    from loans.collections_followup import send_sms

    why = send_sms(loan, 'repeat_invite', f'repeat_invite:{loan.pk}', amount=row.suggested_amount, now=now)
    if why is None or why == 'already sent':
        row.invited_at = row.invited_at or timezone.now()
        row.save(update_fields=['invited_at'])
        return None
    return why


def mark_contacted(row, user, note: str = '') -> None:
    row.contacted_at = timezone.now()
    row.contacted_by = user
    row.contact_note = (note or '').strip()[:255]
    row.save(update_fields=['contacted_at', 'contacted_by', 'contact_note'])


# ---------------------------------------------------------------- starting a repeat loan

LOAN_COPY_FIELDS = (
    'applicant_name', 'applicant_name_en', 'phone_number', 'customer_number', 'email', 'customer_profile_snapshot',
    'fayda_fin',
    'category', 'collateral', 'branch', 'district', 'assigned_loan_officer', 'origin_level',
    'declared_address_text', 'declared_address_lat', 'declared_address_lon', 'declared_address_source',
    'collateral_held_via_poa', 'poa_grantor_name', 'poa_attorney_name',
)
APPRAISAL_SKIP = {
    'id', 'loan_request', 'created_by', 'created_at', 'updated_at', 'es_screened_by', 'es_checked_by',
    'es_approved_by', 'amount_approved', 'term_approved_months', 'rate_approved', 'interest_basis_approved',
    'grace_approved_months', 'interest_only_approved_months',
}
APPRAISAL_CHILDREN = ('AppraisalTradeItem', 'AppraisalRiskMitigation', 'AppraisalCreditHistoryEntry',
                      'AppraisalQualitativeFactor', 'AppraisalESChecklistItem')


def _copy_row(obj, **overrides):
    """Shallow copy of a model row with new FK values (files keep pointing at the same stored file)."""
    data = {}
    for f in obj._meta.concrete_fields:
        if f.primary_key or getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False):
            continue
        data[f.attname] = getattr(obj, f.attname)
    data.update(overrides)
    new = obj.__class__(**data)
    new.save()
    return new


def _copy_children(model_label: str, fk: str, old_parent, new_parent):
    from django.apps import apps

    model = apps.get_model(model_label)
    n = 0
    for row in model.objects.filter(**{fk: old_parent}):
        _copy_row(row, **{f'{fk}_id': new_parent.pk})
        n += 1
    return n


def collateral_pledged(prev) -> bool:
    care = prev.collateral_aftercare if _has(prev, 'collateral_aftercare') else None
    return care is None or care.status not in ('released', 'foreclosed')


def _copy_collateral(prev, new) -> Dict[str, int]:
    from collateral.models import Building, LandValuation, LivestockCollateral, OtherCollateralItem

    out = {'buildings': 0, 'land': 0, 'movable': 0, 'livestock': 0}
    for b in Building.objects.filter(loan_request=prev):
        nb = _copy_row(b, loan_request_id=new.pk)
        _copy_children('collateral.BuildingValuation', 'building', b, nb)
        _copy_children('collateral.BuildingImage', 'building', b, nb)
        out['buildings'] += 1
    land = LandValuation.objects.filter(loan_request=prev).first()
    if land is not None:
        nl = _copy_row(land, loan_request_id=new.pk)
        _copy_children('collateral.LandValuationImage', _fk_name('collateral.LandValuationImage', LandValuation), land, nl)
        out['land'] = 1
    for item in OtherCollateralItem.objects.filter(loan_request=prev):
        ni = _copy_row(item, loan_request_id=new.pk)
        _copy_children('collateral.OtherCollateralItemImage', _fk_name('collateral.OtherCollateralItemImage',
                                                                        OtherCollateralItem), item, ni)
        out['movable'] += 1
    for row in LivestockCollateral.objects.filter(loan_request=prev):
        _copy_row(row, loan_request_id=new.pk)
        out['livestock'] += 1
    return out


def _fk_name(child_label: str, parent_model) -> str:
    from django.apps import apps

    for f in apps.get_model(child_label)._meta.concrete_fields:
        if getattr(f, 'related_model', None) is parent_model:
            return f.name
    raise LookupError(child_label)


def start_repeat_loan(prev, user, *, amount: Optional[Decimal] = None, reason: str = ''):
    """Create the repeat application from an eligible loan. Returns the new LoanRequest."""
    from loans.ids import generate_incremental_loan_request_id
    from loans.models import (
        AppraisalCreditHistoryEntry, LoanAppraisal, LoanGuarantor, LoanRequest, LoanRequestBasicInfo,
        RepeatLoanEligibility,
    )

    policy = get_policy()
    row = refresh(prev, policy=policy)
    if not row.eligible:
        failed = [r['rule'] for r in row.rules if not r['ok']]
        raise ValueError('Not eligible for a repeat loan: ' + '; '.join(failed) + '.')
    suggested = row.suggested_amount
    amount = Decimal(amount) if amount else suggested
    if amount <= 0:
        raise ValueError('Enter the amount requested.')
    limit = policy.fast_track_limit_excellent if row.tier == 'excellent' else policy.fast_track_limit_good
    fast = amount <= suggested and amount <= limit
    with transaction.atomic():
        RepeatLoanEligibility.objects.select_for_update().filter(pk=row.pk).first()
        if prev.repeat_loans.exists():
            raise ValueError('A repeat loan was already started from this loan.')
        new = LoanRequest()
        for f in LOAN_COPY_FIELDS:
            attname = LoanRequest._meta.get_field(f).attname
            setattr(new, attname, getattr(prev, attname))
        new.loan_request_id = generate_incremental_loan_request_id()
        new.amount_requested = amount
        new.reason = (reason or '').strip() or f'Repeat loan (cycle {prev.repeat_cycle + 1}) after {prev.loan_request_id}.'
        new.customer_history = 'existing'
        new.source_channel = prev.source_channel
        new.repeat_of = prev
        new.repeat_cycle = (prev.repeat_cycle or 1) + 1
        new.repeat_tier = row.tier
        new.repeat_fast_track = fast
        new.repeat_suggested_amount = suggested
        if user is not None and getattr(user, 'role', '') in ('loan_officer', 'credit_loan_officer'):
            new.assigned_loan_officer = user
        pledged = collateral_pledged(prev)
        new.save()
        carried = {'pledged': pledged}
        bi = LoanRequestBasicInfo.objects.filter(loan_request=prev).first()
        if bi is not None:
            nbi = _copy_row(bi, loan_request_id=new.pk)
            _copy_children('loans.AppraisalPurposeLine', _fk_name('loans.AppraisalPurposeLine', LoanRequestBasicInfo),
                           bi, nbi)
            carried['basic_info'] = True
        carried['guarantors'] = 0
        for g in LoanGuarantor.objects.filter(loan_request=prev):
            _copy_row(g, loan_request_id=new.pk, added_by_id=getattr(user, 'pk', None), created_at=timezone.now())
            carried['guarantors'] += 1
        carried['collateral'] = _copy_collateral(prev, new)
        old_app = LoanAppraisal.objects.filter(loan_request=prev).first()
        if old_app is not None:
            data = {f.attname: getattr(old_app, f.attname) for f in LoanAppraisal._meta.concrete_fields
                    if f.name not in APPRAISAL_SKIP and not f.primary_key}
            app = LoanAppraisal(loan_request=new, created_by=user if getattr(user, 'pk', None) else old_app.created_by,
                                **data)
            app.save()
            for label in APPRAISAL_CHILDREN:
                _copy_children(f'loans.{label}', 'appraisal', old_app, app)
            care = prev.collateral_aftercare if _has(prev, 'collateral_aftercare') else None
            AppraisalCreditHistoryEntry.objects.create(
                appraisal=app, lender=f'DECSI (loan {prev.loan_request_id})', loan_amount=base_amount(prev),
                date_received=timezone.localtime(prev.disbursed_at).date() if prev.disbursed_at else None,
                current_balance=(prev.cbs_position.total_outstanding if _has(prev, 'cbs_position') else None)
                if not (care and care.is_repaid) else Decimal('0'),
                status=(AppraisalCreditHistoryEntry.STATUS_SETTLED_ON_TIME if care and care.is_repaid
                        else AppraisalCreditHistoryEntry.STATUS_REGULAR),
                repayment='On time' if row.tier == 'excellent' else 'Regular',
                display_order=999,
            )
            carried['appraisal'] = True
        if pledged and prev.collateral_engineering_status == LoanRequest.ENG_COLLATERAL_APPROVED \
                and prev.collateral_submitted_at:
            new.collateral_submitted_at = timezone.now()
            new.collateral_submitted_by = user if getattr(user, 'pk', None) else None
            new.collateral_engineering_status = LoanRequest.ENG_COLLATERAL_APPROVED
            new.collateral_engineering_reviewed_at = timezone.now()
            new.collateral_engineering_return_note = f'Carried over from {prev.loan_request_id} (collateral still pledged).'
            new.save(update_fields=['collateral_submitted_at', 'collateral_submitted_by', 'collateral_engineering_status',
                                    'collateral_engineering_reviewed_at', 'collateral_engineering_return_note'])
            carried['collateral_review'] = 'carried'
        new.repeat_checklist = {'carried': carried, 'confirmed': {}, 'confirmed_at': None}
        new.save(update_fields=['repeat_checklist'])
        if not row.contacted_at:
            mark_contacted(row, user, f'Repeat loan {new.loan_request_id} started.')
    try:
        from loans.compliance.case_engine import screen_loan_and_open_case
        from loans.models import ComplianceCase
        screen_loan_and_open_case(new, opened_by=user, source=ComplianceCase.SOURCE_NAME_SCREEN)
    except Exception:
        logger.warning('compliance screen failed for repeat loan %s', new.pk, exc_info=True)
    return new


CHECKLIST = (
    ('address', 'Home or business address'),
    ('phone', 'Phone number'),
    ('business', 'Business (activity, sales, costs)'),
    ('guarantors', 'Guarantors still willing'),
    ('collateral', 'Collateral (condition, ownership)'),
    ('family', 'Family / marital situation'),
)


def save_checklist(loan, user, changed: List[str], note: str = '') -> None:
    data = dict(loan.repeat_checklist or {})
    data['confirmed'] = {key: key in changed for key, _l in CHECKLIST}
    data['note'] = (note or '').strip()[:1000]
    data['confirmed_at'] = timezone.now().isoformat()
    data['confirmed_by'] = (user.get_full_name() or user.username) if user else ''
    loan.repeat_checklist = data
    loan.save(update_fields=['repeat_checklist'])


# ---------------------------------------------------------------- fast track

def fast_track_applies(loan, amount: Decimal) -> bool:
    """Repeat loan started on the fast track and still within the tier limit and the suggestion."""
    if not getattr(loan, 'repeat_fast_track', False) or not loan.repeat_of_id:
        return False
    policy = get_policy()
    if not policy.enabled:
        return False
    limit = policy.fast_track_limit_excellent if loan.repeat_tier == 'excellent' else policy.fast_track_limit_good
    cap = min(Decimal(limit), Decimal(loan.repeat_suggested_amount or limit))
    return Decimal(amount or 0) <= cap


# ---------------------------------------------------------------- lists and report

def eligible_queryset(user, *, tier: str = '', basis: str = '', contacted: str = ''):
    from loans.book_ops import disbursed_loans_qs

    qs = disbursed_loans_qs(user).filter(repeat_eligibility__eligible=True, repeat_loans__isnull=True)
    if getattr(user, 'role', '') in ('loan_officer', 'credit_loan_officer'):
        qs = qs.filter(assigned_loan_officer=user)
    if tier in ('excellent', 'good'):
        qs = qs.filter(repeat_eligibility__tier=tier)
    if basis in ('repaid', 'running'):
        qs = qs.filter(repeat_eligibility__basis=basis)
    if contacted == 'no':
        qs = qs.filter(repeat_eligibility__contacted_at__isnull=True)
    return (qs.select_related('repeat_eligibility', 'branch', 'assigned_loan_officer')
            .order_by('repeat_eligibility__eligible_since', 'id'))


def report(user, *, days: int = 90) -> Dict[str, Any]:
    from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F

    from loans.book_ops import disbursed_loans_qs
    from loans.management_report import PAR30, _money, _outstanding, _rate

    scope = disbursed_loans_qs(user)
    since = timezone.now() - timedelta(days=days)
    recent = scope.filter(disbursed_at__gte=since)
    total = recent.count()
    repeat = recent.filter(repeat_of__isnull=False).count()
    dur = ExpressionWrapper(F('disbursed_at') - F('date_requested'), output_field=DurationField())

    def avg_days(qs):
        v = qs.filter(date_requested__isnull=False).annotate(d=dur).aggregate(a=Avg('d'))['a']
        return round(v.total_seconds() / 86400, 1) if v else None

    cycles = []
    for label, q in (('First loan', Q(repeat_cycle__lte=1)), ('Cycle 2', Q(repeat_cycle=2)),
                     ('Cycle 3+', Q(repeat_cycle__gte=3))):
        book = scope.filter(q)
        agg = book.aggregate(n=Count('id'), amt=_outstanding())
        par = book.filter(arrears_status__in=PAR30).aggregate(amt=_outstanding())['amt']
        cycles.append({'label': label, 'loans': agg['n'], 'amount': _money(agg['amt']),
                       'par30': _rate(_money(par), _money(agg['amt']))})
    eligible = eligible_queryset(user)
    return {
        'days': days, 'disbursed': total, 'repeat': repeat, 'share': _rate(repeat, total),
        'days_first': avg_days(recent.filter(repeat_of__isnull=True)),
        'days_repeat': avg_days(recent.filter(repeat_of__isnull=False)),
        'cycles': cycles,
        'eligible': eligible.count(),
        'not_contacted': eligible.filter(repeat_eligibility__contacted_at__isnull=True).count(),
        'fast_track': recent.filter(repeat_fast_track=True).count(),
    }
