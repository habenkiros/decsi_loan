"""Collateral after disbursement: insurance and paper expiry, revaluation, coverage watch,
repaid confirmation, release and foreclosure.

Money stays in the core banking system (CBS). The hub knows the balance only when
someone types it in from CBS; otherwise it reads the repayment schedule (Sheet 7) and
says so. "Repaid" is confirmed by hand with the CBS reference until a CBS link exists.
"""
from __future__ import annotations

import logging

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from collateral.governance import log_collateral_event
from collateral.models import (
    AFTERCARE_ASSET_BUILDING,
    AFTERCARE_ASSET_LAND,
    AFTERCARE_ASSET_LIVESTOCK,
    AFTERCARE_ASSET_MOVABLE,
    CollateralAftercare,
    CollateralAftercareAlert,
    CollateralInsurancePolicy,
    CollateralRevaluation,
    CollateralRevaluationLine,
)
from collateral.policy import get_collateral_policy

logger = logging.getLogger(__name__)

ASSET_LABELS = {
    AFTERCARE_ASSET_BUILDING: 'Building',
    AFTERCARE_ASSET_LAND: 'Land',
    AFTERCARE_ASSET_MOVABLE: 'Vehicle / machinery',
    AFTERCARE_ASSET_LIVESTOCK: 'Livestock',
}

# Who may do what (superusers may do everything).
EDIT_ROLES = {'loan_officer', 'credit_loan_officer', 'branch_manager', 'credit_head', 'admin', 'superadmin'}
REVALUATION_REQUEST_ROLES = {'branch_manager', 'credit_head', 'engineering_head', 'district_manager', 'admin', 'superadmin'}
ENGINEERING_HEAD_ROLES = {'engineering_head', 'admin', 'superadmin'}
BALANCE_ROLES = {'finance_manager', 'accountant', 'branch_manager', 'admin', 'superadmin'}
REPAID_ROLES = {'finance_manager', 'accountant', 'admin', 'superadmin'}
RELEASE_REQUEST_ROLES = {'loan_officer', 'credit_loan_officer', 'branch_manager', 'admin', 'superadmin'}
RELEASE_APPROVE_ROLES = {'branch_manager', 'district_manager', 'admin', 'superadmin'}
FORECLOSE_ROLES = {'credit_head', 'finance_manager', 'ceo', 'admin', 'superadmin'}

# Legal papers whose expiry matters while the loan is out.
EXPIRING_LEGAL_KINDS = ('collateral_restriction', 'power_of_attorney', 'mortgage_registration')


def _role(user) -> str:
    return getattr(user, 'role', '') or ''


def _has(user, roles) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    return bool(getattr(user, 'is_superuser', False) or _role(user) in roles)


# ---------------------------------------------------------------- loans in scope

def is_booked(loan) -> bool:
    from loans.models import LoanRequest

    return loan.disbursement_status in (LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL)


def booked_loans_for(user):
    """Disbursed loans the user may open here (monitoring scope, plus engineering for revaluations)."""
    from loans.book_ops import disbursed_loans_qs, user_can_access_book_ops
    from loans.models import LoanRequest

    if user_can_access_book_ops(user):
        return disbursed_loans_qs(user)
    booked = LoanRequest.objects.filter(
        disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL),
    )
    if _role(user) == 'engineering_head':
        return booked
    if _role(user) == 'engineer':
        return booked.filter(collateral_revaluations__assigned_engineer=user).distinct()
    if _role(user) in ('auditor', 'risk_compliance'):
        return booked
    return booked.none()


def user_can_view(user, loan) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    return booked_loans_for(user).filter(pk=loan.pk).exists()


def can_edit(user) -> bool:
    return _has(user, EDIT_ROLES)


def can_request_revaluation(user) -> bool:
    return _has(user, REVALUATION_REQUEST_ROLES)


def can_enter_balance(user) -> bool:
    return _has(user, BALANCE_ROLES)


def can_confirm_repaid(user) -> bool:
    return _has(user, REPAID_ROLES)


def can_request_release(user) -> bool:
    return _has(user, RELEASE_REQUEST_ROLES)


def can_approve_release(user, care: CollateralAftercare) -> bool:
    if not _has(user, RELEASE_APPROVE_ROLES):
        return False
    if care.release_requested_by_id and care.release_requested_by_id == user.pk:
        return False  # four eyes: whoever asked does not approve
    loan = care.loan_request
    if _role(user) == 'branch_manager' and getattr(user, 'branch_id', None) and user.branch_id != loan.branch_id:
        return False
    return True


def can_foreclose(user) -> bool:
    return _has(user, FORECLOSE_ROLES)


def aftercare_for(loan) -> CollateralAftercare:
    care, _ = CollateralAftercare.objects.get_or_create(loan_request=loan)
    return care


# ---------------------------------------------------------------- assets and values

@dataclass
class Asset:
    asset_type: str
    asset_id: int
    label: str
    original_value: Decimal
    current_value: Decimal
    valued_on: Optional[date]
    revalued: bool = False
    reference: str = ''
    insurance: Optional[CollateralInsurancePolicy] = None
    insurance_required: bool = False
    next_revaluation: Optional[date] = None
    revaluation_overdue: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f'{self.asset_type}:{self.asset_id}'

    @property
    def kind_label(self) -> str:
        return ASSET_LABELS.get(self.asset_type, self.asset_type)


def _first_valued_on(loan) -> Optional[date]:
    when = loan.collateral_submitted_at or loan.disbursed_at
    return timezone.localdate(when) if when else None


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 February
        return d.replace(year=d.year + years, day=28)


def original_assets(loan) -> List[Dict[str, Any]]:
    """Pledged assets with the value accepted before disbursement (counted engines only)."""
    from collateral.models import (
        Building, BuildingValuation, LandValuation, LivestockCollateral, OtherCollateralItem,
    )
    from loans.collateral_kind import engines_for_loan

    engines = engines_for_loan(loan)
    rows: List[Dict[str, Any]] = []
    if engines['building']:
        for b in Building.objects.filter(loan_request=loan).order_by('id'):
            total = sum((r.total or Decimal('0')) for r in BuildingValuation.objects.filter(building=b))
            rows.append({'asset_type': AFTERCARE_ASSET_BUILDING, 'asset_id': b.pk, 'label': b.name,
                         'value': Decimal(total), 'reference': b.title_or_parcel_ref or ''})
    if engines['land']:
        land = LandValuation.objects.filter(loan_request=loan).first()
        if land is not None:
            label = 'Land plot' + (f' {land.title_or_parcel_ref}' if land.title_or_parcel_ref else '')
            rows.append({'asset_type': AFTERCARE_ASSET_LAND, 'asset_id': land.pk, 'label': label,
                         'value': land.total_value or Decimal('0'), 'reference': land.title_or_parcel_ref or ''})
    if engines['movable']:
        for item in OtherCollateralItem.objects.filter(loan_request=loan).order_by('id'):
            ref = item.plate_number or item.chassis_vin or item.title_or_parcel_ref or ''
            rows.append({'asset_type': AFTERCARE_ASSET_MOVABLE, 'asset_id': item.pk, 'label': item.name,
                         'value': item.estimated_value or Decimal('0'), 'reference': ref})
    if engines['livestock']:
        for row in LivestockCollateral.objects.filter(loan_request=loan).order_by('id'):
            label = f'{row.get_species_display()} × {row.head_count}'
            rows.append({'asset_type': AFTERCARE_ASSET_LIVESTOCK, 'asset_id': row.pk, 'label': label,
                         'value': row.estimated_value or Decimal('0'), 'reference': row.identification or ''})
    return rows


def latest_approved_lines(loan) -> Dict[str, CollateralRevaluationLine]:
    """Newest approved revaluation value per asset key."""
    latest: Dict[str, CollateralRevaluationLine] = {}
    lines = (
        CollateralRevaluationLine.objects
        .filter(revaluation__loan_request=loan, revaluation__status=CollateralRevaluation.STATUS_APPROVED,
                new_value__isnull=False)
        .select_related('revaluation')
        .order_by('revaluation__reviewed_at', 'id')
    )
    for line in lines:
        latest[f'{line.asset_type}:{line.asset_id}'] = line
    return latest


def current_assets(loan, *, today: Optional[date] = None) -> List[Asset]:
    policy = get_collateral_policy()
    today = today or timezone.localdate()
    first_on = _first_valued_on(loan)
    approved = latest_approved_lines(loan)
    insurance: Dict[str, CollateralInsurancePolicy] = {}
    for pol in CollateralInsurancePolicy.objects.filter(loan_request=loan).order_by('end_date', 'id'):
        insurance[f'{pol.asset_type}:{pol.asset_id}'] = pol  # latest end date wins
    assets: List[Asset] = []
    for row in original_assets(loan):
        key = f'{row["asset_type"]}:{row["asset_id"]}'
        line = approved.get(key)
        valued_on = first_on
        current = row['value']
        if line is not None:
            current = line.new_value
            reviewed = line.revaluation.reviewed_at
            valued_on = timezone.localdate(reviewed) if reviewed else valued_on
        asset = Asset(
            asset_type=row['asset_type'], asset_id=row['asset_id'], label=row['label'],
            original_value=row['value'], current_value=current, valued_on=valued_on,
            revalued=line is not None, reference=row['reference'],
            insurance=insurance.get(key),
            insurance_required=row['asset_type'] in policy.insurance_required_for,
        )
        years = policy.revaluation_years(asset.asset_type)
        if years and valued_on:
            asset.next_revaluation = _add_years(valued_on, years)
            asset.revaluation_overdue = asset.next_revaluation <= today
        assets.append(asset)
    return assets


# ---------------------------------------------------------------- balance and coverage

def loan_amount(loan) -> Decimal:
    return loan.amount_approved_display or loan.amount_requested or Decimal('0')


def outstanding_balance(loan, *, today: Optional[date] = None) -> Dict[str, Any]:
    """Best known balance: CBS figure typed in, else the repayment schedule, else the loan amount."""
    today = today or timezone.localdate()
    care = getattr(loan, 'collateral_aftercare', None)
    if care is not None and care.cbs_balance is not None:
        return {'amount': care.cbs_balance, 'source': 'cbs',
                'label': f'CBS balance as of {care.cbs_balance_as_of:%d %b %Y}' if care.cbs_balance_as_of
                else 'CBS balance'}
    appraisal = getattr(loan, 'appraisal', None)
    if appraisal is not None:
        entries = list(appraisal.amortization_entries.exclude(payment_date__isnull=True)
                       .exclude(balance_after__isnull=True).order_by('payment_date', 'period_number'))
        if entries:
            passed = [e for e in entries if e.payment_date <= today]
            if passed:
                e = passed[-1]
                return {'amount': max(e.balance_after, Decimal('0')), 'source': 'schedule',
                        'label': f'Expected by the repayment schedule after payment {e.period_number} '
                                 f'({e.payment_date:%d %b %Y}); not the CBS figure'}
            return {'amount': loan_amount(loan), 'source': 'schedule',
                    'label': 'No payment due yet on the repayment schedule; the full loan amount'}
    return {'amount': loan_amount(loan), 'source': 'loan_amount',
            'label': 'Loan amount (no CBS balance or repayment schedule on file)'}


def coverage(loan, assets: Optional[List[Asset]] = None) -> Dict[str, Any]:
    policy = get_collateral_policy()
    assets = current_assets(loan) if assets is None else assets
    total = sum((a.current_value for a in assets), Decimal('0'))
    balance = outstanding_balance(loan)
    ratio = None
    if balance['amount'] and balance['amount'] > 0:
        ratio = (total / balance['amount']).quantize(Decimal('0.0001'))
    below = ratio is not None and ratio < policy.min_coverage_ratio
    return {
        'total_value': total,
        'balance': balance,
        'ratio': ratio,
        'ratio_pct': (ratio * 100).quantize(Decimal('0.1')) if ratio is not None else None,
        'min_ratio_pct': (policy.min_coverage_ratio * 100).quantize(Decimal('0.1')),
        'below_min': below,
        'fully_repaid': balance['amount'] is not None and balance['amount'] <= 0,
    }


# ---------------------------------------------------------------- legal papers

def legal_papers(loan, *, today: Optional[date] = None) -> List[Dict[str, Any]]:
    from loans.models import LoanCollateralLegalDocument

    today = today or timezone.localdate()
    days = get_collateral_policy().expiry_alert_days
    rows = []
    docs = (LoanCollateralLegalDocument.objects
            .filter(loan_request=loan, kind__in=EXPIRING_LEGAL_KINDS)
            .exclude(status=LoanCollateralLegalDocument.STATUS_REJECTED)
            .order_by('kind', '-created_at'))
    for doc in docs:
        rows.append({'doc': doc, **_expiry_state(doc.expiry_date, today, days)})
    return rows


def _expiry_state(end: Optional[date], today: date, days: int) -> Dict[str, Any]:
    if end is None:
        return {'state': 'no_date', 'days_left': None}
    left = (end - today).days
    if left < 0:
        return {'state': 'expired', 'days_left': left}
    if left <= days:
        return {'state': 'soon', 'days_left': left}
    return {'state': 'ok', 'days_left': left}


def insurance_rows(loan, assets: List[Asset], *, today: Optional[date] = None) -> List[Dict[str, Any]]:
    today = today or timezone.localdate()
    days = get_collateral_policy().expiry_alert_days
    rows = []
    for a in assets:
        if a.insurance is None:
            rows.append({'asset': a, 'policy': None,
                         'state': 'missing' if a.insurance_required else 'not_required', 'days_left': None})
        else:
            rows.append({'asset': a, 'policy': a.insurance, **_expiry_state(a.insurance.end_date, today, days)})
    return rows


# ---------------------------------------------------------------- overview and attention

def open_revaluation(loan) -> Optional[CollateralRevaluation]:
    return (CollateralRevaluation.objects
            .filter(loan_request=loan, status__in=CollateralRevaluation.OPEN_STATUSES)
            .order_by('-requested_at').first())


def release_blockers(loan, care: Optional[CollateralAftercare] = None) -> List[str]:
    from loans.models import LoanRequest

    care = care or aftercare_for(loan)
    out = []
    if care.status == CollateralAftercare.STATUS_RELEASED:
        out.append('The collateral is already released.')
    if care.status == CollateralAftercare.STATUS_FORECLOSED:
        out.append('The collateral was taken by the bank.')
    if not care.is_repaid:
        out.append('Finance has not confirmed the loan as fully repaid (with the CBS reference).')
    if loan.writeoff_status in (LoanRequest.WRITEOFF_REQUESTED, LoanRequest.WRITEOFF_APPROVED):
        out.append('A write-off is open on this loan.')
    if loan.workout_status == LoanRequest.WORKOUT_REQUESTED:
        out.append('A workout request is waiting for a decision.')
    follow = (loan.repeat_loans.exclude(status__iexact='rejected')
              .exclude(committee_status=LoanRequest.COMMITTEE_DECLINED).first())
    if follow is not None:
        out.append(f'The same collateral secures repeat loan {follow.loan_request_id}.')
    return out


def foreclosure_allowed(loan) -> bool:
    from loans.models import LoanCollectionAction, LoanRequest

    return (
        loan.arrears_status == LoanRequest.ARREARS_NPL
        or loan.writeoff_status == LoanRequest.WRITEOFF_APPROVED
        or loan.collection_actions.filter(kind=LoanCollectionAction.KIND_LEGAL).exists()
    )


def overview(loan) -> Dict[str, Any]:
    today = timezone.localdate()
    care = aftercare_for(loan)
    assets = current_assets(loan, today=today)
    cov = coverage(loan, assets)
    ins = insurance_rows(loan, assets, today=today)
    papers = legal_papers(loan, today=today)
    reasons = attention_reasons(loan, care=care, assets=assets, cov=cov, ins=ins, papers=papers)
    return {
        'care': care,
        'assets': assets,
        'coverage': cov,
        'insurance': ins,
        'papers': papers,
        'reasons': reasons,
        'open_revaluation': open_revaluation(loan),
        'revaluations': list(loan.collateral_revaluations.select_related(
            'requested_by', 'assigned_engineer', 'reviewed_by').all()[:20]),
        'release_blockers': release_blockers(loan, care),
        'foreclosure_allowed': foreclosure_allowed(loan),
        'policy': get_collateral_policy(),
    }


def attention_reasons(loan, *, care=None, assets=None, cov=None, ins=None, papers=None) -> List[str]:
    """Short reasons this loan's collateral needs someone to act. Empty when all is well."""
    care = care or aftercare_for(loan)
    if care.status in (CollateralAftercare.STATUS_RELEASED, CollateralAftercare.STATUS_FORECLOSED):
        return []
    today = timezone.localdate()
    assets = current_assets(loan, today=today) if assets is None else assets
    cov = coverage(loan, assets) if cov is None else cov
    ins = insurance_rows(loan, assets, today=today) if ins is None else ins
    papers = legal_papers(loan, today=today) if papers is None else papers
    out: List[str] = []
    if care.is_repaid:
        if care.status == CollateralAftercare.STATUS_PLEDGED:
            out.append('Repaid: release the collateral')
        elif care.status == CollateralAftercare.STATUS_RELEASE_REQUESTED:
            out.append('Release waiting for approval')
        return out
    if cov['below_min']:
        out.append(f'Coverage {cov["ratio_pct"]}% below {cov["min_ratio_pct"]}%')
    for row in ins:
        if row['state'] == 'expired':
            out.append(f'Insurance expired: {row["asset"].label}')
        elif row['state'] == 'soon':
            out.append(f'Insurance ends in {row["days_left"]} day(s): {row["asset"].label}')
        elif row['state'] == 'missing':
            out.append(f'No insurance recorded: {row["asset"].label}')
    for row in papers:
        if row['state'] == 'expired':
            out.append(f'{row["doc"].get_kind_display()} expired')
        elif row['state'] == 'soon':
            out.append(f'{row["doc"].get_kind_display()} expires in {row["days_left"]} day(s)')
    if any(a.revaluation_overdue for a in assets) and open_revaluation(loan) is None:
        out.append('Revaluation due')
    return out


def refresh_attention(loan) -> CollateralAftercare:
    care = aftercare_for(loan)
    assets = current_assets(loan)
    cov = coverage(loan, assets)
    reasons = attention_reasons(loan, care=care, assets=assets, cov=cov)
    care.attention_reasons = reasons
    care.needs_attention = bool(reasons)
    care.coverage_ratio = cov['ratio']
    care.checked_at = timezone.now()
    care.save(update_fields=['attention_reasons', 'needs_attention', 'coverage_ratio', 'checked_at', 'updated_at'])
    return care


# ---------------------------------------------------------------- notifications

def _branch_managers(loan):
    if not loan.branch_id:
        return []
    return list(get_user_model().objects.filter(role='branch_manager', branch_id=loan.branch_id, is_active=True))


def _engineering_heads():
    return list(get_user_model().objects.filter(role='engineering_head', is_active=True))


def _finance_people():
    return list(get_user_model().objects.filter(role__in=('finance_manager',), is_active=True))


def _url(name, *args) -> str:
    from django.urls import reverse
    return reverse(name, args=args)


def _notify(users, loan, kind, title, message, url):
    from loans.services.notifications import notify_users

    people = [u for u in users if u is not None]
    if not people:
        return 0
    return notify_users(people, loan_request=loan, kind=kind, title=title, message=message, url=url)


def _notify_branch(loan, kind, title, message, url=''):
    people = _branch_managers(loan)
    if loan.assigned_loan_officer_id:
        people.append(loan.assigned_loan_officer)
    return _notify(people, loan, kind, title, message, url or _url('collateral:aftercare_loan', loan.pk))


def _alert_once(loan, key: str, message: str) -> bool:
    """True the first time this key is seen (then the alert is sent)."""
    _, created = CollateralAftercareAlert.objects.get_or_create(
        key=key[:120], defaults={'loan_request': loan, 'message': message[:300]},
    )
    return created


# ---------------------------------------------------------------- actions

def record_insurance(loan, user, *, asset_type, asset_id, insurer, policy_number, end_date,
                     start_date=None, insured_amount=None, notes='', upload=None) -> CollateralInsurancePolicy:
    asset = next((a for a in original_assets(loan)
                  if a['asset_type'] == asset_type and a['asset_id'] == int(asset_id)), None)
    if asset is None:
        raise ValueError('That asset is not pledged on this loan.')
    if start_date and end_date and end_date < start_date:
        raise ValueError('The policy ends before it starts.')
    pol = CollateralInsurancePolicy(
        loan_request=loan, asset_type=asset_type, asset_id=int(asset_id), asset_label=asset['label'][:255],
        insurer=insurer.strip()[:160], policy_number=policy_number.strip()[:80], end_date=end_date,
        start_date=start_date, insured_amount=insured_amount, notes=(notes or '').strip(), recorded_by=user,
    )
    if upload:
        pol.file = upload
    pol.save()
    log_collateral_event(loan, 'insurance_recorded', user=user, subject_type='CollateralInsurancePolicy',
                         subject_id=pol.pk, payload={'asset': asset['label'], 'insurer': pol.insurer,
                                                     'policy_number': pol.policy_number,
                                                     'end_date': end_date.isoformat()})
    refresh_attention(loan)
    return pol


def remove_insurance(pol: CollateralInsurancePolicy, user) -> None:
    loan = pol.loan_request
    log_collateral_event(loan, 'insurance_removed', user=user, subject_type='CollateralInsurancePolicy',
                         subject_id=pol.pk, payload={'insurer': pol.insurer, 'policy_number': pol.policy_number})
    pol.delete()
    refresh_attention(loan)


def request_revaluation(loan, user, *, reason=CollateralRevaluation.REASON_REQUEST, note='') -> CollateralRevaluation:
    if open_revaluation(loan) is not None:
        raise ValueError('A revaluation is already open on this loan.')
    assets = current_assets(loan)
    if not assets:
        raise ValueError('No pledged asset is recorded on this loan.')
    with transaction.atomic():
        reval = CollateralRevaluation.objects.create(
            loan_request=loan, reason=reason, reason_note=(note or '').strip(), requested_by=user,
            value_before=sum((a.current_value for a in assets), Decimal('0')),
        )
        for a in assets:
            CollateralRevaluationLine.objects.create(
                revaluation=reval, asset_type=a.asset_type, asset_id=a.asset_id,
                asset_label=a.label[:255], previous_value=a.current_value,
            )
    log_collateral_event(loan, 'revaluation_requested', user=user, subject_type='CollateralRevaluation',
                         subject_id=reval.pk, payload={'reason': reason, 'note': reval.reason_note[:300]})
    from loans.models import LoanNotification
    _notify(_engineering_heads(), loan, LoanNotification.KIND_COLLATERAL_REVALUATION,
            f'Revaluation needed: {loan.loan_request_id}',
            f'{reval.get_reason_display()}. Assign an engineer to revalue the collateral of '
            f'{loan.applicant_name}.', _url('collateral:revaluation_detail', reval.pk))
    refresh_attention(loan)
    return reval


def assign_revaluation(reval: CollateralRevaluation, user, engineer) -> None:
    if reval.status not in (CollateralRevaluation.STATUS_REQUESTED, CollateralRevaluation.STATUS_ASSIGNED,
                            CollateralRevaluation.STATUS_RETURNED):
        raise ValueError('This revaluation can no longer be assigned.')
    if _role(engineer) not in ('engineer', 'engineering_head'):
        raise ValueError('Choose an engineer.')
    reval.assigned_engineer = engineer
    reval.assigned_by = user
    reval.assigned_at = timezone.now()
    if reval.status == CollateralRevaluation.STATUS_REQUESTED:
        reval.status = CollateralRevaluation.STATUS_ASSIGNED
    reval.save()
    loan = reval.loan_request
    log_collateral_event(loan, 'revaluation_assigned', user=user, subject_type='CollateralRevaluation',
                         subject_id=reval.pk, payload={'engineer': engineer.username})
    from loans.models import LoanNotification
    _notify([engineer], loan, LoanNotification.KIND_COLLATERAL_REVALUATION,
            f'Revalue collateral: {loan.loan_request_id}',
            f'You are assigned to revalue the collateral of {loan.applicant_name}.',
            _url('collateral:revaluation_detail', reval.pk))


def can_work_on(user, reval: CollateralRevaluation) -> bool:
    if reval.status not in (CollateralRevaluation.STATUS_ASSIGNED, CollateralRevaluation.STATUS_RETURNED):
        return False
    if _has(user, ENGINEERING_HEAD_ROLES):
        return True
    return bool(reval.assigned_engineer_id and reval.assigned_engineer_id == user.pk)


def can_review(user, reval: CollateralRevaluation) -> bool:
    return reval.status == CollateralRevaluation.STATUS_SUBMITTED and _has(user, ENGINEERING_HEAD_ROLES)


def save_line(line: CollateralRevaluationLine, *, new_value, method, note) -> None:
    if new_value is None or new_value < 0:
        raise ValueError('Enter the new value (0 or more).')
    if method not in dict(CollateralRevaluationLine.METHOD_CHOICES):
        raise ValueError('Choose how the value was reached.')
    note = (note or '').strip()
    if len(note) < 10:
        raise ValueError('Describe the condition of the asset and why the value changed (10 characters or more).')
    line.new_value = new_value
    line.method = method
    line.note = note
    line.save()


def line_needs_photo(line: CollateralRevaluationLine) -> bool:
    return line.method == CollateralRevaluationLine.METHOD_SITE_VISIT or line.asset_type in (
        AFTERCARE_ASSET_BUILDING, AFTERCARE_ASSET_LAND)


def submit_blockers(reval: CollateralRevaluation) -> List[str]:
    out = []
    for line in reval.lines.all():
        if line.new_value is None:
            out.append(f'{line.asset_label}: no new value yet.')
        elif line_needs_photo(line) and not any(not p.earlier_visit_matches for p in line.photos.all()):
            out.append(f'{line.asset_label}: add at least one new photo from the site '
                       '(a photo from the first visit does not count).')
    return out


def submit_revaluation(reval: CollateralRevaluation, user) -> None:
    if not can_work_on(user, reval):
        raise ValueError('You cannot submit this revaluation.')
    blockers = submit_blockers(reval)
    if blockers:
        raise ValueError(' '.join(blockers))
    reval.status = CollateralRevaluation.STATUS_SUBMITTED
    reval.submitted_by = user
    reval.submitted_at = timezone.now()
    reval.value_after = sum((line.new_value for line in reval.lines.all()), Decimal('0'))
    reval.save()
    loan = reval.loan_request
    log_collateral_event(loan, 'revaluation_submitted', user=user, subject_type='CollateralRevaluation',
                         subject_id=reval.pk, payload={'value_before': str(reval.value_before),
                                                       'value_after': str(reval.value_after)})
    from loans.models import LoanNotification
    _notify(_engineering_heads(), loan, LoanNotification.KIND_COLLATERAL_REVALUATION,
            f'Revaluation to review: {loan.loan_request_id}',
            f'New collateral value ETB {reval.value_after:,.2f} (was {reval.value_before:,.2f}).',
            _url('collateral:revaluation_detail', reval.pk))


def review_revaluation(reval: CollateralRevaluation, user, *, approve: bool, note: str = '') -> None:
    if not can_review(user, reval):
        raise ValueError('You cannot review this revaluation.')
    note = (note or '').strip()
    if not approve and len(note) < 5:
        raise ValueError('Say what the engineer must fix.')
    reval.reviewed_by = user
    reval.reviewed_at = timezone.now()
    reval.review_note = note
    reval.status = CollateralRevaluation.STATUS_APPROVED if approve else CollateralRevaluation.STATUS_RETURNED
    reval.save()
    loan = reval.loan_request
    log_collateral_event(loan, 'revaluation_approved' if approve else 'revaluation_returned', user=user,
                         subject_type='CollateralRevaluation', subject_id=reval.pk,
                         payload={'note': note[:300], 'value_before': str(reval.value_before),
                                  'value_after': str(reval.value_after)})
    from loans.models import LoanNotification
    if approve:
        _notify_branch(loan, LoanNotification.KIND_COLLATERAL_REVALUATION,
                       f'Collateral revalued: {loan.loan_request_id}',
                       f'New collateral value ETB {reval.value_after:,.2f} (was {reval.value_before:,.2f}).')
    elif reval.assigned_engineer_id:
        _notify([reval.assigned_engineer], loan, LoanNotification.KIND_COLLATERAL_REVALUATION,
                f'Revaluation returned: {loan.loan_request_id}', note,
                _url('collateral:revaluation_detail', reval.pk))
    refresh_attention(loan)


def cancel_revaluation(reval: CollateralRevaluation, user, note: str) -> None:
    if not reval.is_open:
        raise ValueError('This revaluation is closed.')
    if len((note or '').strip()) < 5:
        raise ValueError('Give a reason for cancelling.')
    reval.status = CollateralRevaluation.STATUS_CANCELLED
    reval.review_note = note.strip()
    reval.reviewed_by = user
    reval.reviewed_at = timezone.now()
    reval.save()
    log_collateral_event(reval.loan_request, 'revaluation_cancelled', user=user,
                         subject_type='CollateralRevaluation', subject_id=reval.pk, payload={'note': note[:300]})
    refresh_attention(reval.loan_request)


def record_balance(loan, user, *, amount: Decimal, as_of: date) -> None:
    if amount is None or amount < 0:
        raise ValueError('Enter the balance from CBS (0 or more).')
    if as_of > timezone.localdate():
        raise ValueError('The balance date cannot be in the future.')
    care = aftercare_for(loan)
    care.cbs_balance = amount
    care.cbs_balance_as_of = as_of
    care.cbs_balance_by = user
    care.save()
    log_collateral_event(loan, 'cbs_balance_recorded', user=user, subject_type='CollateralAftercare',
                         subject_id=care.pk, payload={'balance': str(amount), 'as_of': as_of.isoformat()})
    refresh_attention(loan)


def confirm_repaid(loan, user, *, repaid_on: date, cbs_reference: str) -> None:
    from loans.models import LoanNotification

    cbs_reference = (cbs_reference or '').strip()
    if len(cbs_reference) < 3:
        raise ValueError('Enter the CBS reference that shows the loan closed.')
    if repaid_on > timezone.localdate():
        raise ValueError('The repaid date cannot be in the future.')
    care = aftercare_for(loan)
    if care.is_repaid:
        raise ValueError('This loan is already confirmed as repaid.')
    if care.status == CollateralAftercare.STATUS_FORECLOSED:
        raise ValueError('The collateral was taken by the bank.')
    care.repaid_on = repaid_on
    care.repaid_cbs_reference = cbs_reference[:80]
    care.repaid_confirmed_at = timezone.now()
    care.repaid_confirmed_by = user
    care.cbs_balance = Decimal('0')
    care.cbs_balance_as_of = repaid_on
    care.cbs_balance_by = user
    care.save()
    from loans.models import CbsLoanPosition
    CbsLoanPosition.objects.filter(loan_request=loan).update(repaid_pending=False)
    log_collateral_event(loan, 'loan_repaid_confirmed', user=user, subject_type='CollateralAftercare',
                         subject_id=care.pk, payload={'repaid_on': repaid_on.isoformat(),
                                                      'cbs_reference': care.repaid_cbs_reference})
    _notify_branch(loan, LoanNotification.KIND_COLLATERAL_RELEASE, f'Loan repaid: {loan.loan_request_id}',
                   f'Finance confirmed {loan.applicant_name}\'s loan as fully repaid (CBS {cbs_reference}). '
                   'Ask for the collateral release.')
    refresh_attention(loan)
    try:
        from loans.repeat_loans import refresh as repeat_refresh
        repeat_refresh(loan)
    except Exception:
        logger.warning('repeat loan check failed for loan %s', loan.pk, exc_info=True)


def request_release(loan, user, *, note: str = '', recipient: str = '') -> None:
    from loans.models import LoanNotification

    care = aftercare_for(loan)
    blockers = release_blockers(loan, care)
    if care.status == CollateralAftercare.STATUS_RELEASE_REQUESTED:
        blockers.append('A release is already waiting for approval.')
    if blockers:
        raise ValueError(' '.join(blockers))
    care.status = CollateralAftercare.STATUS_RELEASE_REQUESTED
    care.release_requested_at = timezone.now()
    care.release_requested_by = user
    care.release_request_note = (note or '').strip()
    care.release_recipient = (recipient or '').strip()[:200]
    care.release_decided_at = None
    care.release_decided_by = None
    care.release_decision_note = ''
    care.save()
    log_collateral_event(loan, 'release_requested', user=user, subject_type='CollateralAftercare',
                         subject_id=care.pk, payload={'note': care.release_request_note[:300]})
    approvers = [u for u in _branch_managers(loan) if u.pk != user.pk]
    _notify(approvers, loan, LoanNotification.KIND_COLLATERAL_RELEASE,
            f'Approve collateral release: {loan.loan_request_id}',
            f'{user.get_full_name() or user.username} asks to release the collateral of {loan.applicant_name}.',
            _url('collateral:aftercare_loan', loan.pk))
    refresh_attention(loan)


def decide_release(loan, user, *, approve: bool, note: str = '') -> CollateralAftercare:
    from loans.models import LoanNotification

    care = aftercare_for(loan)
    if care.status != CollateralAftercare.STATUS_RELEASE_REQUESTED:
        raise ValueError('No release is waiting for approval.')
    if not can_approve_release(user, care):
        raise ValueError('You cannot decide this release (the person who asked cannot approve it).')
    note = (note or '').strip()
    care.release_decided_at = timezone.now()
    care.release_decided_by = user
    care.release_decision_note = note
    if approve:
        blockers = release_blockers(loan, care)
        if blockers:
            raise ValueError(' '.join(blockers))
        from collateral.release_letter import attach_release_letter

        care.status = CollateralAftercare.STATUS_RELEASED
        care.released_at = timezone.now()
        attach_release_letter(care, user)
        care.save()
        log_collateral_event(loan, 'release_approved', user=user, subject_type='CollateralAftercare',
                             subject_id=care.pk, payload={'letter': care.release_letter_ref, 'note': note[:300]})
        _notify_branch(loan, LoanNotification.KIND_COLLATERAL_RELEASE, f'Collateral released: {loan.loan_request_id}',
                       f'Release letter {care.release_letter_ref} is ready. Print, sign and stamp it, '
                       'and give it to the borrower or the office.')
    else:
        if len(note) < 5:
            raise ValueError('Say why the release is refused.')
        care.status = CollateralAftercare.STATUS_PLEDGED
        care.save()
        log_collateral_event(loan, 'release_rejected', user=user, subject_type='CollateralAftercare',
                             subject_id=care.pk, payload={'note': note[:300]})
        if care.release_requested_by_id:
            _notify([care.release_requested_by], loan, LoanNotification.KIND_COLLATERAL_RELEASE,
                    f'Collateral release refused: {loan.loan_request_id}', note,
                    _url('collateral:aftercare_loan', loan.pk))
    refresh_attention(loan)
    return care


def foreclose(loan, user, *, on: date, note: str) -> None:
    care = aftercare_for(loan)
    if care.status in (CollateralAftercare.STATUS_RELEASED, CollateralAftercare.STATUS_FORECLOSED):
        raise ValueError('The collateral is already released or taken.')
    if care.is_repaid:
        raise ValueError('The loan is confirmed as repaid.')
    if not foreclosure_allowed(loan):
        raise ValueError('Only for loans that are NPL, written off, or referred to legal.')
    note = (note or '').strip()
    if len(note) < 10:
        raise ValueError('Describe the court order or handover (10 characters or more).')
    if on > timezone.localdate():
        raise ValueError('The date cannot be in the future.')
    care.status = CollateralAftercare.STATUS_FORECLOSED
    care.foreclosed_on = on
    care.foreclosed_by = user
    care.foreclosure_note = note
    care.save()
    log_collateral_event(loan, 'collateral_foreclosed', user=user, subject_type='CollateralAftercare',
                         subject_id=care.pk, payload={'on': on.isoformat(), 'note': note[:300]})
    refresh_attention(loan)


# ---------------------------------------------------------------- hourly check

def _maybe_watchlist(loan, reason: str) -> None:
    if not get_collateral_policy().watchlist_on_collateral_alert or loan.watchlist:
        return
    from loans.book_ops import set_watchlist
    set_watchlist(loan, None, flagged=True, reason=f'Collateral: {reason}'[:255])


def tick(*, today: Optional[date] = None) -> Dict[str, int]:
    """Hourly: refresh attention, send expiry / coverage alerts once, open due revaluations."""
    from loans.models import LoanNotification, LoanRequest

    today = today or timezone.localdate()
    counts = {'loans': 0, 'alerts': 0, 'revaluations': 0}
    loans = (LoanRequest.objects
             .filter(disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL))
             .exclude(collateral_aftercare__status__in=(CollateralAftercare.STATUS_RELEASED,
                                                        CollateralAftercare.STATUS_FORECLOSED))
             .select_related('branch', 'assigned_loan_officer', 'appraisal', 'collateral'))
    for loan in loans.iterator():
        counts['loans'] += 1
        care = aftercare_for(loan)
        assets = current_assets(loan, today=today)
        cov = coverage(loan, assets)
        if not care.is_repaid:
            for row in insurance_rows(loan, assets, today=today):
                pol = row['policy']
                if pol is None or row['state'] not in ('soon', 'expired'):
                    continue
                key = f'ins:{pol.pk}:{row["state"]}:{pol.end_date.isoformat()}'
                text = (f'Insurance {pol.policy_number} on {row["asset"].label} '
                        + ('has expired.' if row['state'] == 'expired' else f'ends in {row["days_left"]} day(s).'))
                if _alert_once(loan, key, text):
                    _notify_branch(loan, LoanNotification.KIND_COLLATERAL_EXPIRY,
                                   f'Insurance {"expired" if row["state"] == "expired" else "ending"}: '
                                   f'{loan.loan_request_id}', text)
                    counts['alerts'] += 1
                    if row['state'] == 'expired':
                        _maybe_watchlist(loan, text)
            for row in legal_papers(loan, today=today):
                doc = row['doc']
                if row['state'] not in ('soon', 'expired'):
                    continue
                key = f'legal:{doc.pk}:{row["state"]}:{doc.expiry_date.isoformat()}'
                text = (f'{doc.get_kind_display()} {doc.reference_number or ""} '.replace('  ', ' ')
                        + ('has expired.' if row['state'] == 'expired' else f'expires in {row["days_left"]} day(s).'))
                if _alert_once(loan, key, text):
                    _notify_branch(loan, LoanNotification.KIND_COLLATERAL_EXPIRY,
                                   f'Collateral paper {"expired" if row["state"] == "expired" else "expiring"}: '
                                   f'{loan.loan_request_id}', text)
                    counts['alerts'] += 1
                    if row['state'] == 'expired':
                        _maybe_watchlist(loan, text)
            if cov['below_min']:
                key = f'cov:{loan.pk}:{today:%Y-%m}'  # at most once a month while it stays low
                text = (f'Collateral covers {cov["ratio_pct"]}% of the balance, below the minimum '
                        f'{cov["min_ratio_pct"]}%. {cov["balance"]["label"]}.')
                if _alert_once(loan, key, text):
                    _notify_branch(loan, LoanNotification.KIND_COLLATERAL_COVERAGE,
                                   f'Collateral coverage low: {loan.loan_request_id}', text)
                    counts['alerts'] += 1
                    _maybe_watchlist(loan, f'coverage {cov["ratio_pct"]}% below minimum')
            if open_revaluation(loan) is None and assets:
                reason = None
                if loan.workout_status == LoanRequest.WORKOUT_APPROVED and loan.workout_decided_at:
                    done_since = loan.collateral_revaluations.filter(
                        requested_at__gte=loan.workout_decided_at).exists()
                    if not done_since:
                        reason = (CollateralRevaluation.REASON_WORKOUT, 'Workout approved: revalue before the new terms.')
                if reason is None and any(a.revaluation_overdue for a in assets):
                    due = [a.label for a in assets if a.revaluation_overdue]
                    reason = (CollateralRevaluation.REASON_SCHEDULED, 'Last valuation is older than the policy allows: '
                              + ', '.join(due)[:400])
                if reason is not None:
                    request_revaluation(loan, None, reason=reason[0], note=reason[1])
                    counts['revaluations'] += 1
        refresh_attention(loan)
    return counts


# ---------------------------------------------------------------- revaluation photos

def asset_object(asset_type: str, asset_id: int):
    from collateral.models import Building, LandValuation, LivestockCollateral, OtherCollateralItem

    model = {
        AFTERCARE_ASSET_BUILDING: Building, AFTERCARE_ASSET_LAND: LandValuation,
        AFTERCARE_ASSET_MOVABLE: OtherCollateralItem, AFTERCARE_ASSET_LIVESTOCK: LivestockCollateral,
    }.get(asset_type)
    return model.objects.filter(pk=asset_id).first() if model else None


def asset_site(asset_type: str, asset_id: int):
    obj = asset_object(asset_type, asset_id)
    lat = getattr(obj, 'site_gps_lat', None)
    lon = getattr(obj, 'site_gps_lon', None)
    return (lat, lon) if lat is not None and lon is not None else (None, None)


def earlier_visit_matches(photo) -> List[Dict[str, Any]]:
    """Photos from this loan's first visit that are the same picture (sent again instead of a new one)."""
    from collateral.photo_integrity import DHASH_MAX_DISTANCE, IMAGE_KINDS, _model, hamming

    loan_id = photo.line.revaluation.loan_request_id
    out = []
    for kind, label, loan_path in IMAGE_KINDS:
        if kind == 'revaluation':
            continue
        qs = _model(label).objects.filter(**{f'{loan_path}_id': loan_id})
        for pk, sha, dh in qs.values_list('pk', 'image_sha256', 'image_dhash'):
            if photo.image_sha256 and sha == photo.image_sha256:
                out.append({'kind': kind, 'image_id': pk, 'distance': 0, 'match': 'same file'})
            elif photo.image_dhash and dh and hamming(photo.image_dhash, dh) <= DHASH_MAX_DISTANCE:
                out.append({'kind': kind, 'image_id': pk, 'distance': hamming(photo.image_dhash, dh),
                            'match': 'looks the same'})
    return out[:10]


def photo_rows(line) -> List[Dict[str, Any]]:
    from collateral.map_utils import haversine_m
    from collateral.photo_integrity import photo_age_days

    policy = get_collateral_policy()
    lat, lon = asset_site(line.asset_type, line.asset_id)
    rows = []
    for img in line.photos.all():
        dist = haversine_m(lat, lon, img.gps_lat, img.gps_lon) if lat is not None else None
        age = photo_age_days(img)
        rows.append({
            'image': img,
            'distance_m': round(dist) if dist is not None else None,
            'far_from_site': dist is not None and dist > policy.photo_max_distance_from_site_m,
            'too_old_days': age if age is not None and age > policy.photo_max_age_days else None,
        })
    return rows


def save_revaluation_photo(line, post, files, user):
    """Same checks as a first-visit photo (GPS rule, EXIF, reuse, camera date), plus a check
    against this loan's own earlier photos."""
    from collateral.field_utils import _save_field_image
    from collateral.models import CollateralRevaluationPhoto

    loan = line.revaluation.loan_request
    ok, msg = _save_field_image(
        line, CollateralRevaluationPhoto, 'line', post, files, user,
        CollateralRevaluationPhoto.PHOTO_TYPE_CHOICES,
        loan_request=loan, subject_type='CollateralRevaluationPhoto',
        gps_optional=line.asset_type in (AFTERCARE_ASSET_MOVABLE, AFTERCARE_ASSET_LIVESTOCK),
    )
    if not ok:
        return ok, msg
    photo = line.photos.order_by('-id').first()
    matches = earlier_visit_matches(photo)
    if matches:
        photo.earlier_visit_matches = matches
        photo.save(update_fields=['earlier_visit_matches'])
        log_collateral_event(loan, 'photo_reuse_detected', user=user, subject_type='CollateralRevaluationPhoto',
                             subject_id=photo.pk, payload={'earlier_visit': matches[:5]})
        msg += ' Warning: this is the same picture as a photo from the first visit — take a new one at the site.'
    return ok, msg
