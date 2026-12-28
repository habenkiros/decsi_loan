"""Group lending rules: who can act, creating the loans, the simplified appraisal."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from group_lending.models import (
    CAPACITY_MAX_SHARE,
    COHESION_ITEMS,
    COHESION_PASS_PCT,
    GroupApplicationMember,
    GroupDocument,
    GroupLoanApplication,
    LoanGroup,
)

# Group loan requests are handled by branch managers (their branch) and district managers
# (their district) only. System superusers keep access for administration. The member loans
# themselves still go through the normal pipeline (officer, committee, disbursement).
GROUP_STAFF_ROLES = {'branch_manager'}
GROUP_DISTRICT_ROLES = {'district_manager'}
GROUP_HO_ROLES = set()

GUARANTEE_COLLATERAL_NAME = 'Group guarantee (joint liability)'


def min_members() -> int:
    return int(getattr(settings, 'GROUP_LENDING_MIN_MEMBERS', 3))


def max_members() -> int:
    return int(getattr(settings, 'GROUP_LENDING_MAX_MEMBERS', 30))


# --------------------------------------------------------------------------- access

GROUP_ACCESS_MESSAGE = 'Group loan requests are handled by branch and district managers.'


def user_can_use_group_lending(user) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    role = getattr(user, 'role', '') or ''
    return bool(
        getattr(user, 'is_superuser', False)
        or role in GROUP_STAFF_ROLES | GROUP_DISTRICT_ROLES | GROUP_HO_ROLES
    )


def groups_visible_to(user):
    qs = LoanGroup.objects.select_related('branch')
    role = getattr(user, 'role', '') or ''
    if getattr(user, 'is_superuser', False) or role in GROUP_HO_ROLES:
        return qs
    if role in GROUP_DISTRICT_ROLES and getattr(user, 'district_id', None):
        return qs.filter(branch__district_id=user.district_id)
    if role in GROUP_STAFF_ROLES and getattr(user, 'branch_id', None):
        return qs.filter(branch_id=user.branch_id)
    return qs.none()


def user_can_manage_group(user, group: LoanGroup) -> bool:
    return groups_visible_to(user).filter(pk=group.pk).exists()


# --------------------------------------------------------------------------- loans

def guarantee_collateral_type():
    from loans.models import CollateralType

    obj, _ = CollateralType.objects.get_or_create(name=GUARANTEE_COLLATERAL_NAME)
    return obj


def _new_loan(*, group: LoanGroup, category, applicant_name: str, phone: str, customer_number: str,
              amount: Decimal, reason: str, officer, fayda_fin: str = ''):
    from loans.ids import generate_incremental_loan_request_id
    from loans.models import LoanRequest

    loan = LoanRequest(
        loan_request_id=generate_incremental_loan_request_id(),
        applicant_name=applicant_name[:255],
        phone_number=(phone or '')[:15],
        customer_number=(customer_number or None),
        category=category,
        collateral=guarantee_collateral_type(),
        amount_requested=amount,
        reason=reason,
        branch=group.branch,
        district=getattr(group.branch, 'district', None),
        origin_level=LoanRequest.ORIGIN_BRANCH,
        source_channel=LoanRequest.SOURCE_STAFF,
        assigned_loan_officer=officer,
        customer_history='new',
    )
    if fayda_fin:
        loan.fayda_fin = fayda_fin[:20]
    loan.save()
    return loan


def _group_loan_name(group: LoanGroup, count: int) -> str:
    return f'{group.name} (group of {count})'


@transaction.atomic
def create_application(
    *,
    group: LoanGroup,
    category,
    purpose: str,
    term_months: int,
    annual_rate_pct: Decimal,
    member_amounts: Dict[int, Decimal],
    officer,
    user,
) -> GroupLoanApplication:
    """Open a borrowing cycle and create its loan file(s).

    member_amounts: {GroupMember.id: requested amount}; members with 0 are left out.
    """
    if not category.is_group_lending:
        raise ValueError('Choose a loan type set up for group lending.')
    members = {
        m.id: m for m in group.active_members().filter(id__in=list(member_amounts))
    }
    chosen = [(members[mid], Decimal(amt)) for mid, amt in member_amounts.items()
              if mid in members and Decimal(amt or 0) > 0]
    if len(chosen) < min_members():
        raise ValueError(f'A group loan needs at least {min_members()} members with an amount.')
    if len(chosen) > max_members():
        raise ValueError(f'A group loan can have at most {max_members()} members.')
    if group.applications.exclude(
        status__in=[GroupLoanApplication.STATUS_CANCELLED, GroupLoanApplication.STATUS_SUBMITTED],
    ).exists():
        raise ValueError('This group already has an open loan application. Finish or cancel it first.')

    cycle = (group.applications.exclude(status=GroupLoanApplication.STATUS_CANCELLED).count()) + 1
    app = GroupLoanApplication.objects.create(
        group=group,
        category=category,
        cycle_number=cycle,
        purpose=purpose.strip(),
        term_months=term_months,
        annual_rate_pct=annual_rate_pct,
        assigned_loan_officer=officer,
        created_by=user,
    )
    lines = [
        GroupApplicationMember.objects.create(
            application=app, member=member, requested_amount=amount, savings_balance=member.savings_balance,
        )
        for member, amount in chosen
    ]
    if app.is_solidarity:
        for line in lines:
            m = line.member
            line.loan_request = _new_loan(
                group=group, category=category, applicant_name=m.full_name, phone=m.phone_number,
                customer_number=m.customer_number, fayda_fin=m.fayda_fin, amount=line.requested_amount,
                reason=f'{app.purpose}\n[Solidarity group: {group.name}, cycle {cycle}]', officer=officer,
            )
            line.save(update_fields=['loan_request'])
    else:
        leader = group.leader or lines[0].member
        app.loan_request = _new_loan(
            group=group, category=category, applicant_name=_group_loan_name(group, len(lines)),
            phone=leader.phone_number, customer_number=leader.customer_number, amount=app.total_requested(),
            reason=f'{app.purpose}\n[Group loan: {group.name}, cycle {cycle}]', officer=officer,
        )
        app.save(update_fields=['loan_request'])
    if group.status == LoanGroup.STATUS_FORMING:
        group.status = LoanGroup.STATUS_ACTIVE
        group.save(update_fields=['status', 'updated_at'])
    return app


def confirm_guarantee(line: GroupApplicationMember, user) -> None:
    line.guarantee_confirmed_at = timezone.now()
    line.guarantee_confirmed_by = user
    line.save(update_fields=['guarantee_confirmed_at', 'guarantee_confirmed_by'])


@transaction.atomic
def upload_group_document(app: GroupLoanApplication, *, document_type, uploaded_file, user) -> GroupDocument:
    """Store once for the group, then copy onto every loan file of the cycle."""
    from loans.models import LoanRequestDocument
    from loans.services.document_auth import run_automated_document_checks

    name = getattr(uploaded_file, 'name', 'document')
    doc = GroupDocument(application=app, document_type=document_type, original_filename=name, uploaded_by=user)
    doc.file.save(name, uploaded_file, save=False)
    doc.save()
    doc.file.open('rb')
    try:
        raw = doc.file.read()
    finally:
        doc.file.close()
    doc.file_sha256 = hashlib.sha256(raw).hexdigest()
    doc.save(update_fields=['file_sha256'])
    for loan in app.loan_requests():
        copy = LoanRequestDocument(
            loan_request=loan,
            document_type=document_type,
            original_filename=name,
            file_size=len(raw),
            uploaded_by=user,
        )
        copy.file.save(name, ContentFile(raw), save=False)
        copy.save()
        try:
            run_automated_document_checks(copy)
        except Exception:
            pass
    return doc


@transaction.atomic
def cancel_application(app: GroupLoanApplication) -> Tuple[bool, str]:
    app = _lock_application(app)
    if app.status == GroupLoanApplication.STATUS_SUBMITTED:
        return False, 'Already submitted to committee; it cannot be cancelled here.'
    app.status = GroupLoanApplication.STATUS_CANCELLED
    app.save(update_fields=['status', 'updated_at'])
    for loan in app.loan_requests():
        if loan.status != 'Rejected':
            loan.status = 'Rejected'
            loan.save(update_fields=['status'])
    return True, 'Group application cancelled; its loan files are marked rejected.'


# --------------------------------------------------------------------------- appraisal

def save_appraisal(app: GroupLoanApplication, *, lines: Dict[int, dict], cohesion: Iterable[str],
                   recommendation: str, comment: str) -> None:
    """lines: {GroupApplicationMember.id: {monthly_income, monthly_expenses, other_debt_payments, recommended_amount}}"""
    keys = {k for k, _ in COHESION_ITEMS}
    app.cohesion = {k: (k in set(cohesion)) for k in keys}
    app.recommendation = recommendation if recommendation in dict(GroupLoanApplication.RECOMMEND_CHOICES) else ''
    app.appraisal_comment = (comment or '').strip()
    app.save(update_fields=['cohesion', 'recommendation', 'appraisal_comment', 'updated_at'])
    for line in app.member_lines.all():
        data = lines.get(line.id)
        if not data:
            continue
        for field in ('monthly_income', 'monthly_expenses', 'other_debt_payments', 'recommended_amount'):
            if field in data:
                setattr(line, field, data[field])
        line.save()


def appraisal_blockers(app: GroupLoanApplication) -> List[str]:
    from loans.services.document_auth import loan_documents_collateral_readiness

    errors: List[str] = []
    lines = list(app.participating())
    if len(lines) < min_members():
        errors.append(f'At least {min_members()} active members are needed.')
    for line in lines:
        name = line.member.full_name
        if line.monthly_income is None:
            errors.append(f'{name}: enter monthly income.')
        if line.recommended_amount is None:
            errors.append(f'{name}: enter the recommended amount.')
        elif line.recommended_amount > line.requested_amount:
            errors.append(f'{name}: recommended amount is above the requested amount.')
        if not line.guarantee_confirmed_at:
            errors.append(f'{name}: joint guarantee not confirmed.')
        if line.capacity_ok() is False and app.recommendation == 'approve':
            errors.append(
                f'{name}: installment is more than {int(CAPACITY_MAX_SHARE * 100)}% of monthly surplus — '
                'lower the amount or recommend Escalate.'
            )
    score = app.cohesion_score_pct()
    if score < COHESION_PASS_PCT:
        errors.append(f'Group cohesion is {score}% — at least {COHESION_PASS_PCT}% is required.')
    if not app.recommendation:
        errors.append('Choose a recommendation.')
    for loan in app.loan_requests():
        if not loan.processing_fee_satisfied():
            errors.append(f'{loan.loan_request_id}: processing fee not paid through Ado Pay.')
        readiness = loan_documents_collateral_readiness(loan)
        if not readiness['ready']:
            errors.append(f'{loan.loan_request_id}: required documents missing or not verified.')
    return errors


@transaction.atomic
def finish_appraisal(app: GroupLoanApplication, user) -> List[str]:
    """Write each loan's appraisal result so the normal committee workflow can take it."""
    from loans.models import LoanAppraisal

    app = _lock_application(app)
    if app.status != GroupLoanApplication.STATUS_DRAFT:
        return ['This appraisal is already finished.']

    errors = appraisal_blockers(app)
    if errors:
        return errors
    now = timezone.now()
    summary = (
        f'Group appraisal: {app.group.name}, cycle {app.cycle_number}. '
        f'Cohesion {app.cohesion_score_pct()}%. '
        f'Savings cover {app.guarantee_coverage_pct() or 0}% of the group total. '
        f'{app.appraisal_comment}'
    ).strip()
    # Fix each member's savings for this cycle: later changes to the member do not alter it.
    for line in app.participating():
        line.savings_balance = line.member.savings_balance
        line.save(update_fields=['savings_balance'])
    if app.is_solidarity:
        targets = [(line.loan_request, line.recommended_amount) for line in app.participating()]
    else:
        targets = [(app.loan_request, app.total_recommended())]
    for loan, amount in targets:
        appraisal, _ = LoanAppraisal.objects.get_or_create(
            loan_request=loan,
            defaults={'created_by': user, 'appraisal_mode': app.category.appraisal_mode},
        )
        appraisal.amount_approved = amount
        appraisal.recommendation = app.recommendation
        appraisal.recommendation_comment = summary
        appraisal.term_approved_months = app.term_months
        appraisal.rate_approved = app.annual_rate_pct
        appraisal.save()
        loan.appraisal_completed_at = now
        loan.save(update_fields=['appraisal_completed_at'])
    app.status = GroupLoanApplication.STATUS_APPRAISED
    app.appraised_by = user
    app.appraised_at = now
    app.save(update_fields=['status', 'appraised_by', 'appraised_at', 'updated_at'])
    return []


def _lock_application(app: GroupLoanApplication) -> GroupLoanApplication:
    """Lock the application row (two clicks wait for each other) and reload it."""
    GroupLoanApplication.objects.select_for_update().filter(pk=app.pk).first()
    app.refresh_from_db()
    return app


@transaction.atomic
def reopen_appraisal(app: GroupLoanApplication) -> bool:
    app = _lock_application(app)
    if app.status != GroupLoanApplication.STATUS_APPRAISED:
        return False
    app.status = GroupLoanApplication.STATUS_DRAFT
    app.save(update_fields=['status', 'updated_at'])
    for loan in app.loan_requests():
        loan.appraisal_completed_at = None
        loan.save(update_fields=['appraisal_completed_at'])
    return True


@transaction.atomic
def submit_to_committee(app: GroupLoanApplication, user, *, notes: str = '') -> List[str]:
    """Send every loan of the cycle to the approval committee together: all of them or none."""
    from loans.committee import officer_can_submit_to_committee, start_approval_workflow

    app = _lock_application(app)
    if app.status != GroupLoanApplication.STATUS_APPRAISED:
        return ['Finish the group appraisal first.']
    loans = app.loan_requests()
    errors: List[str] = []
    for loan in loans:
        check = officer_can_submit_to_committee(loan)
        errors.extend(f'{loan.loan_request_id}: {e}' for e in check['errors'])
    if errors:
        return errors
    note = (notes or '').strip() or f'Group {app.group.name}, cycle {app.cycle_number}'
    for loan in loans:
        loan.submitted_to_committee_at = timezone.now()
        loan.submitted_to_committee_by = user
        loan.committee_submission_notes = note
        loan.save(update_fields=[
            'submitted_to_committee_at', 'submitted_to_committee_by', 'committee_submission_notes',
        ])
        start_approval_workflow(loan)
    app.status = GroupLoanApplication.STATUS_SUBMITTED
    app.save(update_fields=['status', 'updated_at'])
    return []


def group_application_for_loan(loan) -> Optional[GroupLoanApplication]:
    app = getattr(loan, 'group_application', None)
    if app:
        return app
    line = GroupApplicationMember.objects.filter(loan_request=loan).select_related('application').first()
    return line.application if line else None


def shared_copy_loan_ids(loan_request_id, sha256: str) -> set:
    """Loans of the same group cycle that received this file as a shared group document.

    Those copies are expected, so the duplicate-document fraud rule skips them.
    """
    if not sha256 or not loan_request_id:
        return set()
    from loans.models import LoanRequest

    loan = LoanRequest.objects.filter(pk=loan_request_id).first()
    app = group_application_for_loan(loan) if loan else None
    if not app or not app.documents.filter(file_sha256=sha256).exists():
        return set()
    return {lr.pk for lr in app.loan_requests()}
