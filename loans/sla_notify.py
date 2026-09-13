"""Create in-app (+ email) notifications for aging appraisal and committee SLA."""
from __future__ import annotations

from datetime import timedelta
from typing import Dict

from django.utils import timezone

from loans.ci_alerts import (
    aging_appraisal_days,
    aging_appraisal_queryset,
    committee_sla_days,
    committee_sla_queryset,
)
from loans.services.notifications import notify_assigned_officer, notify_users


KIND_AGING = 'aging_appraisal'
KIND_COMMITTEE_SLA = 'committee_sla'
DEDUPE_HOURS = 24


def _already_notified(user, loan_request, kind: str) -> bool:
    from loans.models import LoanNotification

    if not user:
        return True
    cutoff = timezone.now() - timedelta(hours=DEDUPE_HOURS)
    return LoanNotification.objects.filter(
        user=user,
        loan_request=loan_request,
        kind=kind,
        created_at__gte=cutoff,
    ).exists()


def _notify_officer_if_new(loan_request, *, kind: str, title: str, message: str, url: str = '') -> int:
    officer = getattr(loan_request, 'assigned_loan_officer', None)
    if not officer or _already_notified(officer, loan_request, kind):
        return 0
    return notify_assigned_officer(
        loan_request, title=title, message=message, kind=kind, url=url,
    )


def tick_sla_alerts(*, limit: int = 50) -> Dict[str, int]:
    """Idempotent hourly tick. Returns counts of notifications created."""
    from django.urls import reverse
    from loans.models import LoanRequest

    created = {'aging_appraisal': 0, 'committee_sla': 0}
    days_a = aging_appraisal_days()
    days_c = committee_sla_days()

    aging = list(
        aging_appraisal_queryset(LoanRequest.objects.all())
        .select_related('assigned_loan_officer', 'branch')[:limit]
    )
    for lr in aging:
        path = reverse('loan_request_detail', args=[lr.pk])
        created['aging_appraisal'] += _notify_officer_if_new(
            lr,
            kind=KIND_AGING,
            title=f'Aging appraisal: {lr.loan_request_id}',
            message=(
                f'{lr.applicant_name} has been open without a completed appraisal '
                f'for more than {days_a} days.'
            ),
            url=path,
        )

    pending = list(
        committee_sla_queryset(LoanRequest.objects.all())
        .select_related('current_approval_level', 'assigned_loan_officer')[:limit]
    )
    for lr in pending:
        level = getattr(lr, 'current_approval_level', None)
        title = f'Committee SLA: {lr.loan_request_id}'
        message = (
            f'{lr.applicant_name} has been waiting on committee longer than '
            f'{days_c} days.'
        )
        if level:
            from loans.committee import get_eligible_voters
            from loans.delegation import SCOPE_COMMITTEE, expand_users_with_delegates

            voters = expand_users_with_delegates(
                get_eligible_voters(lr, level), SCOPE_COMMITTEE,
            )
            fresh = [u for u in voters if not _already_notified(u, lr, KIND_COMMITTEE_SLA)]
            if fresh:
                created['committee_sla'] += notify_users(
                    fresh,
                    loan_request=lr,
                    kind=KIND_COMMITTEE_SLA,
                    title=title,
                    message=message,
                )
        else:
            created['committee_sla'] += _notify_officer_if_new(
                lr, kind=KIND_COMMITTEE_SLA, title=title, message=message,
            )
    return created
