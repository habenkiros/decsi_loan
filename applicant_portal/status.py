"""Applicant-facing loan pipeline status (friendly labels from core LoanRequest)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from django.utils.translation import gettext as _

from applicant_portal.language import customer_date


@dataclass
class Stage:
    key: str
    label: str
    state: str  # done | current | upcoming | blocked
    detail: str = ''


@dataclass
class ApplicantStatus:
    headline: str
    summary: str
    tone: str  # progress | ok | warn | done
    queue_id: str = ''
    pipeline_label: str = ''
    stages: List[Stage] = field(default_factory=list)
    facts: List[Dict[str, str]] = field(default_factory=list)
    # Critical decision milestones (requested vs credit-approved)
    amount_requested: str = ''
    amount_approved: str = ''
    is_loan_requested: bool = False
    is_loan_approved: bool = False
    is_credit_declined: bool = False
    approval_date: str = ''
    has_repayment_schedule: bool = False
    schedule_ready: bool = False
    can_continue_draft: bool = False
    continue_url_name: str = ''
    is_submitted: bool = False


def _fmt_amount(value) -> str:
    if value is None:
        return '—'
    try:
        shown = f'{value:,.2f}'
    except Exception:
        shown = f'{value}'
    return _('%(amount)s ETB') % {'amount': shown}


def _approved_amount(loan):
    from loans.disbursement import final_loan_amount

    if not loan:
        return None
    from loans.models import LoanRequest
    if loan.committee_status != LoanRequest.COMMITTEE_APPROVED and not loan.disbursed_at:
        return None
    try:
        amt = final_loan_amount(loan)
        return amt if amt and amt > 0 else None
    except Exception:
        return loan.committee_final_amount


def _approval_date_str(loan) -> str:
    dt = getattr(loan, 'committee_decided_at', None) or getattr(loan, 'date_reviewed', None)
    if not dt:
        return ''
    try:
        return customer_date(dt)
    except Exception:
        return str(dt)


def _schedule_flags(loan) -> tuple:
    """(has_link_eligible, entries_ready)."""
    from applicant_portal.schedule import can_show_schedule
    from loans.committee import get_appraisal_for_loan

    if not can_show_schedule(loan):
        return False, False
    appraisal = get_appraisal_for_loan(loan)
    if not appraisal:
        return True, False
    return True, appraisal.amortization_entries.exists()


def build_applicant_status(application) -> ApplicantStatus:
    """Map OnlineApplication (+ linked LoanRequest) to a public status panel."""
    from frontlink.roles import is_front
    from loans.models import LoanRequest

    if is_front() and application.in_bank:
        from frontlink.snapshot import front_status

        return front_status(application)
    if not application.loan_request_id:
        return _draft_status(application)

    loan = application.loan_request
    if loan is None:
        return _draft_status(application)

    requested = _fmt_amount(loan.amount_requested)
    approved_amt = _approved_amount(loan)
    approved_str = _fmt_amount(approved_amt) if approved_amt is not None else ''
    has_sched, sched_ready = _schedule_flags(loan)
    base_kw = dict(
        queue_id=loan.loan_request_id or '',
        amount_requested=requested,
        amount_approved=approved_str,
        is_loan_requested=True,
        is_loan_approved=bool(
            loan.committee_status == LoanRequest.COMMITTEE_APPROVED or loan.disbursed_at
        ),
        is_credit_declined=loan.committee_status == LoanRequest.COMMITTEE_DECLINED,
        approval_date=_approval_date_str(loan) if loan.committee_status == LoanRequest.COMMITTEE_APPROVED else '',
        has_repayment_schedule=has_sched,
        schedule_ready=sched_ready,
        is_submitted=True,
        facts=_common_facts(application, loan, approved_str=approved_str),
    )

    # Rejected early
    if (loan.status or '').lower() == 'rejected':
        return ApplicantStatus(
            headline=_('Application not approved'),
            summary=_('This loan request was closed without approval. Visit your branch for details.'),
            tone='warn',
            pipeline_label=_('Closed'),
            stages=[
                Stage('submit', _('Loan requested'), 'done'),
                Stage('closed', _('Not approved'), 'blocked', _('Contact your branch for more information.')),
            ],
            **base_kw,
        )

    # Committee declined
    if loan.committee_status == LoanRequest.COMMITTEE_DECLINED:
        return ApplicantStatus(
            headline=_('Credit decision: not approved'),
            summary=_(
                'You requested %(requested)s. Credit review did not approve this loan. '
                'Your branch can explain the outcome.'
            ) % {'requested': requested},
            tone='warn',
            pipeline_label=_('Declined'),
            stages=_pipeline_stages(loan, terminal='declined'),
            **base_kw,
        )

    # Credit approved — critical milestone
    if loan.committee_status == LoanRequest.COMMITTEE_APPROVED or loan.disbursed_at:
        if loan.disbursement_status == LoanRequest.DISBURSE_DISBURSED or loan.disbursed_at:
            headline = _('Loan disbursed')
            summary = _(
                'LOAN APPROVED for %(amount)s. '
                'Funds have been released according to DECSI records. Use your repayment schedule for installments.'
            ) % {'amount': approved_str or requested}
            tone = 'done'
            label = _('Disbursed')
            terminal = 'disbursed'
        else:
            headline = _('Loan approved')
            summary = (
                _('LOAN APPROVED — credit decision confirmed for %(amount)s.') % {'amount': approved_str or requested}
                + ' '
                + (
                    _('Your repayment schedule is ready to view.')
                    if sched_ready
                    else _('Your branch is preparing the repayment schedule and disbursement steps.')
                )
            )
            tone = 'ok'
            label = _('Loan approved')
            terminal = None
        return ApplicantStatus(
            headline=headline,
            summary=summary,
            tone=tone,
            pipeline_label=label,
            stages=_pipeline_stages(loan, terminal=terminal),
            **base_kw,
        )

    # Progress through pipeline (still loan requested, not yet credit approved)
    stages = _pipeline_stages(loan)
    current = next((s for s in stages if s.state == 'current'), stages[-1] if stages else None)
    headline = current.label if current else _('In progress')
    if current and current.key == 'submitted':
        headline = _('Loan requested')
    summary = current.detail if current and current.detail else (
        _('Your loan request of %(requested)s is with DECSI. Keep your queue ID for branch enquiries.')
        % {'requested': requested}
    )
    if loan.committee_status != LoanRequest.COMMITTEE_APPROVED:
        summary = (
            _('LOAN REQUESTED: %(requested)s.') % {'requested': requested} + ' '
            + (summary or _('In branch processing until credit approval.'))
        )
    return ApplicantStatus(
        headline=headline,
        summary=summary,
        tone='progress' if current and current.key != 'disbursed' else 'ok',
        pipeline_label=current.label if current else _('In progress'),
        stages=stages,
        **base_kw,
    )


def _draft_status(application) -> ApplicantStatus:
    stage_map = {
        application.STATUS_DRAFT: (_('Complete loan details'), 'details'),
        application.STATUS_DOCUMENTS: (_('Upload documents'), 'documents'),
        application.STATUS_PAYMENT: (_('Pay processing fee'), 'payment'),
        application.STATUS_CANCELLED: (_('Application cancelled'), ''),
    }
    label, url = stage_map.get(
        application.status,
        (_('Continue your application'), 'details'),
    )
    status_names = {
        application.STATUS_DRAFT: _('Application details'),
        application.STATUS_DOCUMENTS: _('Documents'),
        application.STATUS_PAYMENT: _('Processing fee'),
        application.STATUS_SUBMITTED: _('Submitted'),
        application.STATUS_CANCELLED: _('Cancelled'),
    }
    return ApplicantStatus(
        headline=label if application.status != application.STATUS_CANCELLED else _('Cancelled'),
        summary=(
            _('This application is not yet a formal loan request. Finish the steps to submit and get a queue ID.')
            if application.status != application.STATUS_CANCELLED
            else _('This draft was cancelled.')
        ),
        tone='progress' if application.status != application.STATUS_CANCELLED else 'warn',
        queue_id='',
        pipeline_label=status_names.get(application.status) or application.get_status_display(),
        amount_requested=_fmt_amount(application.amount_requested),
        stages=[
            Stage('draft', _('Details'), _draft_state(application, application.STATUS_DRAFT)),
            Stage('docs', _('Documents'), _draft_state(application, application.STATUS_DOCUMENTS)),
            Stage('fee', _('Fee'), _draft_state(application, application.STATUS_PAYMENT)),
            Stage('submit', _('Loan request'), 'upcoming'),
        ],
        facts=[
            {'key': 'product', 'label': _('Product'), 'value': getattr(application.category, 'name', None) or _('Not chosen yet')},
            {'key': 'requested', 'label': _('Amount requested'), 'value': _fmt_amount(application.amount_requested)},
            {'key': 'branch', 'label': _('Branch'), 'value': getattr(application.branch, 'name', None) or _('Not chosen yet')},
        ],
        can_continue_draft=application.status != application.STATUS_CANCELLED,
        continue_url_name=url,
        is_submitted=False,
        is_loan_requested=False,
        is_loan_approved=False,
    )


def _draft_state(application, target: str) -> str:
    order = [
        application.STATUS_DRAFT,
        application.STATUS_DOCUMENTS,
        application.STATUS_PAYMENT,
        application.STATUS_SUBMITTED,
    ]
    try:
        cur = order.index(application.status)
        tgt = order.index(target)
    except ValueError:
        return 'upcoming'
    if cur > tgt:
        return 'done'
    if cur == tgt:
        return 'current'
    return 'upcoming'


def _pipeline_stages(loan, terminal: Optional[str] = None) -> List[Stage]:
    from loans.models import LoanRequest

    defs = [
        ('submitted', _('Loan requested'), _('Online request received and waiting in the branch queue.')),
        ('intake', _('Branch intake'), _('Branch cooperative reviews your application.')),
        ('processing', _('Loan processing'), _('Officer reviews documents, collateral, and analysis.')),
        ('decision', _('Credit decision'), _('Credit approval process is underway.')),
        ('disbursement', _('Disbursement prep'), _('Approved loan is prepared for payment.')),
        ('disbursed', _('Disbursed'), _('Loan amount has been disbursed.')),
    ]

    if terminal == 'declined':
        current_idx = 3
        force_state = {3: 'blocked'}
    elif terminal == 'disbursed' or loan.disbursement_status == LoanRequest.DISBURSE_DISBURSED:
        current_idx = 5
        force_state = {}
    elif loan.disbursement_status in (
        LoanRequest.DISBURSE_READY,
        LoanRequest.DISBURSE_SCHEDULE_CONFIRMED,
        LoanRequest.DISBURSE_AWAITING_CONDITIONS,
    ) or loan.committee_status == LoanRequest.COMMITTEE_APPROVED:
        current_idx = 4
        force_state = {}
        if loan.committee_status != LoanRequest.COMMITTEE_APPROVED and not loan.disbursement_status:
            current_idx = 3
    elif loan.committee_status == LoanRequest.COMMITTEE_PENDING:
        current_idx = 3
        force_state = {}
    elif loan.queue_approved or (loan.status or '') == 'Approved':
        if loan.appraisal_completed_at or loan.collateral_submitted_at:
            current_idx = 2
        else:
            current_idx = 2
        force_state = {}
    else:
        current_idx = 1
        force_state = {}
        if not loan.queue_approved:
            current_idx = 1

    decision_detail = {
        LoanRequest.COMMITTEE_PENDING: _('Pending credit committee decision.'),
        LoanRequest.COMMITTEE_APPROVED: _('LOAN APPROVED by credit committee.'),
        LoanRequest.COMMITTEE_RETURNED: _('Returned to officer for corrections — still in progress.'),
        LoanRequest.COMMITTEE_DECLINED: _('Not approved by credit committee.'),
        '': _('Waiting until appraisal is ready for credit review.'),
    }.get(loan.committee_status or '', _('Credit review.'))
    disbursement_names = {
        LoanRequest.DISBURSE_AWAITING_CONDITIONS: _('Awaiting conditions'),
        LoanRequest.DISBURSE_SCHEDULE_CONFIRMED: _('Schedule confirmed'),
        LoanRequest.DISBURSE_READY: _('Ready for disbursement'),
        LoanRequest.DISBURSE_PARTIAL: _('Partially disbursed'),
        LoanRequest.DISBURSE_DISBURSED: _('Disbursed'),
    }

    detail_overrides = {
        'submitted': (
            _('LOAN REQUESTED on %(date)s.') % {'date': customer_date(loan.date_requested)}
            if loan.date_requested
            else _('LOAN REQUESTED — online application submitted.')
        ),
        'intake': (
            _('Branch has accepted your request into the loan queue.')
            if loan.queue_approved
            else _('Waiting for branch cooperative intake approval.')
        ),
        'processing': (
            _('Appraisal completed; advancing to credit decision.')
            if loan.appraisal_completed_at
            else (
                _('Collateral / field work recorded.')
                if loan.collateral_submitted_at
                else _('Branch team is reviewing documents and preparing appraisal.')
            )
        ),
        'decision': decision_detail,
        'disbursement': (
            disbursement_names.get(loan.disbursement_status) or loan.get_disbursement_status_display()
            if loan.disbursement_status else _('Not started yet.')
        ),
        'disbursed': (
            _('Disbursed on %(date)s') % {'date': customer_date(loan.disbursed_at)}
            if loan.disbursed_at else _('Disbursed.')
        ),
    }

    if terminal == 'declined':
        detail_overrides['decision'] = _('Application not approved by credit review.')

    # After credit approval, mark decision stage done with LOAN APPROVED label
    decision_label_override = None
    if loan.committee_status == LoanRequest.COMMITTEE_APPROVED:
        decision_label_override = _('Loan approved')

    stages: List[Stage] = []
    for i, (key, label, default_detail) in enumerate(defs):
        if terminal == 'declined' and i > 3:
            break
        if i < current_idx:
            state = 'done'
        elif i == current_idx:
            state = force_state.get(i, 'current')
        else:
            state = 'upcoming'
        if terminal == 'disbursed' and i <= 5:
            state = 'done' if i < 5 else 'current'
            if i == 5:
                state = 'done'
        if loan.committee_status == LoanRequest.COMMITTEE_APPROVED and key == 'decision':
            state = 'done'
            label = decision_label_override or label
        detail = detail_overrides.get(key, default_detail)
        stages.append(Stage(key=key, label=label, state=state, detail=detail or default_detail))
    return stages


def _common_facts(application, loan, *, approved_str: str = '') -> List[Dict[str, str]]:
    from loans.models import LoanRequest

    officer = ''
    if getattr(loan, 'assigned_loan_officer', None):
        u = loan.assigned_loan_officer
        officer = (u.get_full_name() or u.username) if u else ''

    facts = [
        {'key': 'queue', 'label': _('Queue ID'), 'value': loan.loan_request_id},
        {'key': 'product', 'label': _('Product'), 'value': getattr(loan.category, 'name', None) or '—'},
        {'key': 'branch', 'label': _('Branch'), 'value': getattr(loan.branch, 'name', None) or '—'},
        {'key': 'requested', 'label': _('Loan requested'), 'value': _fmt_amount(loan.amount_requested)},
    ]
    if loan.committee_status == LoanRequest.COMMITTEE_APPROVED or approved_str:
        facts.append({
            'key': 'approved',
            'label': _('Loan approved'),
            'value': approved_str or _fmt_amount(loan.committee_final_amount),
        })
        if loan.committee_decided_at:
            facts.append({
                'key': 'approved_on',
                'label': _('Approved on'),
                'value': customer_date(loan.committee_decided_at),
            })
    facts.extend([
        {
            'key': 'submitted',
            'label': _('Submitted'),
            'value': (
                customer_date(application.submitted_at, with_time=True)
                if application.submitted_at
                else (customer_date(loan.date_requested) if loan.date_requested else '—')
            ),
        },
        {'key': 'officer', 'label': _('Loan officer'), 'value': officer or _('Not assigned yet')},
    ])
    return facts


def enrich_applications(applications) -> List[Dict[str, Any]]:
    """Attach compact status chips for list views."""
    rows = []
    for app in applications:
        status = build_applicant_status(app)
        rows.append({
            'application': app,
            'status': status,
        })
    return rows
