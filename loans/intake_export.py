"""Daily loan intake queue CSV (loans that have a Queue ID).

One file for a day's new loan requests — Digital Apply and branch entry —
limited to what the user may see:
  head office roles (superuser, admin, superadmin, credit head): every branch
  anyone with a branch: that branch only
  anyone with only a district: that district
  cooperative / operation managers with neither: every branch (as their intake list)
"""
from __future__ import annotations

import csv
from datetime import date, datetime

from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.utils import timezone

from loans.csv_safe import safe_row
from loans.models import LoanRequest

HEAD_OFFICE_ROLES = ('superadmin', 'admin', 'credit_head')
INTAKE_LIST_ROLES = (
    'superadmin', 'admin', 'branch_manager', 'credit_head', 'credit_loan_officer', 'loan_officer',
)

HEADER = [
    'Queue ID', 'Applicant', 'Customer no.', 'Product', 'Branch', 'Source', 'Intake approval',
    'Loan status', 'Requested at', 'Fayda verified', 'Consultation eligibility',
]


def user_can_export_intake(user) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser or getattr(user, 'role', None) in INTAKE_LIST_ROLES:
        return True
    from loans.delegation import user_has_cooperative_authority

    return user_has_cooperative_authority(user)


def scope_intake(user, qs):
    if user.is_superuser or getattr(user, 'role', None) in HEAD_OFFICE_ROLES:
        return qs
    if getattr(user, 'branch_id', None):
        return qs.filter(branch_id=user.branch_id)
    if getattr(user, 'district_id', None):
        return qs.filter(Q(branch__district_id=user.district_id) | Q(district_id=user.district_id))
    from loans.delegation import user_has_cooperative_authority

    if user_has_cooperative_authority(user):
        return qs
    return qs.none()


def _parse_day(raw) -> date:
    try:
        return datetime.strptime((raw or '').strip(), '%Y-%m-%d').date()
    except ValueError:
        return timezone.localdate()


def intake_rows(user, day: date, source: str = ''):
    qs = (
        LoanRequest.objects.filter(date_requested__date=day)
        .select_related('branch', 'category')
        .prefetch_related(Prefetch('queue_tickets'))
        .order_by('date_requested', 'id')
    )
    if source in (LoanRequest.SOURCE_ONLINE, LoanRequest.SOURCE_STAFF):
        qs = qs.filter(source_channel=source)
    return scope_intake(user, qs)


def _intake_approval(loan) -> str:
    if loan.origin_level == LoanRequest.ORIGIN_HEAD_OFFICE:
        return 'Not needed (head office)'
    return 'Approved' if loan.operation_manager_approval else 'Pending'


def _eligibility(loan) -> str:
    tickets = [t for t in loan.queue_tickets.all() if t.eligibility]
    if not tickets:
        return ''
    latest = max(tickets, key=lambda t: t.eligibility_checked_at or t.joined_at)
    return latest.get_eligibility_display()


def row_for(loan):
    return safe_row([
        loan.loan_request_id,
        loan.applicant_name,
        loan.customer_number,
        loan.category.name if loan.category else '',
        loan.branch.name if loan.branch else '',
        loan.get_source_channel_display(),
        _intake_approval(loan),
        loan.status,
        timezone.localtime(loan.date_requested).strftime('%Y-%m-%d %H:%M') if loan.date_requested else '',
        'Yes' if loan.fayda_verified_at else 'No',
        _eligibility(loan),
    ])


@login_required
@user_passes_test(user_can_export_intake)
def intake_queue_csv(request):
    day = _parse_day(request.GET.get('date'))
    source = (request.GET.get('source') or '').strip()
    resp = HttpResponse(content_type='text/csv; charset=utf-8')
    suffix = f'_{source}' if source in (LoanRequest.SOURCE_ONLINE, LoanRequest.SOURCE_STAFF) else ''
    resp['Content-Disposition'] = f'attachment; filename="loan_intake_{day.isoformat()}{suffix}.csv"'
    resp.write('﻿')  # Excel opens UTF-8 (Amharic / Tigrinya names) correctly with a BOM
    writer = csv.writer(resp)
    writer.writerow(HEADER)
    for loan in intake_rows(request.user, day, source):
        writer.writerow(row_for(loan))
    return resp
