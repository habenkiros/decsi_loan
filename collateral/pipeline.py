"""Collateral pipeline stages for dashboard and reporting."""

from __future__ import annotations

from typing import Any, Dict, List

from collateral.field_utils import get_loan_collateral_readiness
from loans.collateral_config import allows_engineering_team
from loans.models import LoanRequest


STAGE_ASSIGNED = 'assigned'
STAGE_IN_PROGRESS = 'in_progress'
STAGE_READY = 'ready_to_submit'
STAGE_SUBMITTED = 'submitted'
STAGE_ENG_PENDING = 'engineering_pending'
STAGE_ENG_APPROVED = 'engineering_approved'
STAGE_RETURNED = 'returned'

STAGE_LABELS = {
    STAGE_ASSIGNED: 'Assigned',
    STAGE_IN_PROGRESS: 'In progress',
    STAGE_READY: 'Ready to submit',
    STAGE_SUBMITTED: 'Submitted',
    STAGE_ENG_PENDING: 'Pending engineering QA',
    STAGE_ENG_APPROVED: 'Engineering approved',
    STAGE_RETURNED: 'Returned for correction',
}


def _stage_without_readiness(loan_request, engineering_team=None):
    """Stage decided by loan fields alone, or None when readiness must be checked."""
    if loan_request.collateral_engineering_status == LoanRequest.ENG_COLLATERAL_RETURNED:
        return STAGE_RETURNED
    if loan_request.collateral_submitted_at:
        if engineering_team is None:
            engineering_team = allows_engineering_team()
        if (
            engineering_team
            and loan_request.collateral_engineering_status == LoanRequest.ENG_COLLATERAL_PENDING
        ):
            return STAGE_ENG_PENDING
        if loan_request.collateral_engineering_status == LoanRequest.ENG_COLLATERAL_APPROVED:
            return STAGE_ENG_APPROVED
        return STAGE_SUBMITTED
    return None


def _stage_from_readiness(loan_request) -> str:
    readiness = get_loan_collateral_readiness(loan_request)
    if not readiness.get('applies'):
        return STAGE_ASSIGNED
    if readiness.get('all_ready'):
        return STAGE_READY
    if readiness.get('buildings') or readiness.get('land') or readiness.get('other_items'):
        return STAGE_IN_PROGRESS
    return STAGE_ASSIGNED


def collateral_pipeline_stage(loan_request) -> str:
    return _stage_without_readiness(loan_request) or _stage_from_readiness(loan_request)


def _loan_ids_with_collateral_records(loan_ids) -> set:
    from collateral.models import Building, LandValuation, LivestockCollateral, OtherCollateralItem

    ids = set()
    for model in (Building, LandValuation, OtherCollateralItem, LivestockCollateral):
        ids.update(
            model.objects.filter(loan_request_id__in=loan_ids).values_list('loan_request_id', flat=True)
        )
    return ids


def collateral_pipeline_stages(loan_requests) -> Dict[int, str]:
    """Stage for many loans at once, keyed by loan pk.

    A loan with no building, land or other collateral record is always
    'Assigned' (nothing captured yet), so the per-loan readiness check, which
    costs several queries, only runs for loans that have collateral records.
    """
    stages: Dict[int, str] = {}
    pending = []
    engineering_team = allows_engineering_team()
    for lr in loan_requests:
        stage = _stage_without_readiness(lr, engineering_team)
        if stage:
            stages[lr.pk] = stage
        else:
            pending.append(lr)
    if pending:
        with_records = set()
        for start in range(0, len(pending), 5000):
            chunk = [lr.pk for lr in pending[start:start + 5000]]
            with_records |= _loan_ids_with_collateral_records(chunk)
        for lr in pending:
            stages[lr.pk] = _stage_from_readiness(lr) if lr.pk in with_records else STAGE_ASSIGNED
    return stages


def pipeline_stage_label(stage: str) -> str:
    return STAGE_LABELS.get(stage, stage.replace('_', ' ').title())


def annotate_loans_pipeline(loan_requests, stages: Dict[int, str] = None) -> List[Dict[str, Any]]:
    loan_requests = list(loan_requests)
    if stages is None:
        stages = collateral_pipeline_stages(loan_requests)
    rows = []
    for lr in loan_requests:
        stage = stages[lr.pk]
        rows.append({
            'loan_request': lr,
            'pipeline_stage': stage,
            'pipeline_label': pipeline_stage_label(stage),
        })
    return rows


def pipeline_counts(loan_requests, stages: Dict[int, str] = None) -> Dict[str, int]:
    loan_requests = list(loan_requests)
    if stages is None:
        stages = collateral_pipeline_stages(loan_requests)
    counts = {k: 0 for k in STAGE_LABELS}
    for lr in loan_requests:
        stage = stages[lr.pk]
        counts[stage] = counts.get(stage, 0) + 1
    return counts
