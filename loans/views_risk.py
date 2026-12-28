"""Risk & Compliance desk views."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from loans.ci_workspaces import build_risk_alerts
from loans.models import LoanRequest
from loans.risk_desk import (
    DEFAULT_QUEUE,
    QUEUE_CHOICES,
    risk_desk_counts,
    risk_queue_queryset,
    user_can_access_risk_desk,
)
from django.utils.translation import gettext as _


@login_required
@user_passes_test(user_can_access_risk_desk)
def risk_desk(request):
    queue = (request.GET.get('queue') or DEFAULT_QUEUE).strip()
    if queue not in dict(QUEUE_CHOICES):
        queue = DEFAULT_QUEUE
    search = (request.GET.get('q') or '').strip()[:60]

    alerts = build_risk_alerts(request.user, limit=20)
    counts = risk_desk_counts(request.user)
    page_obj = None
    scope_label = ''
    if queue != 'alerts':
        qs, scope_label = risk_queue_queryset(request.user, queue, search)
        paginator = Paginator(qs, 10)
        page_obj = paginator.get_page(request.GET.get('page'))
    else:
        _x, scope_label = risk_queue_queryset(request.user, 'unreviewed')

    return render(request, 'loans/risk_desk.html', {
        'queue': queue,
        'queue_choices': QUEUE_CHOICES,
        'queue_tabs': [(k, label, counts.get(k, 0)) for k, label in QUEUE_CHOICES],
        'counts': counts,
        'search': search,
        'alerts': alerts,
        'page_obj': page_obj,
        'scope_label': scope_label,
    })


@login_required
@user_passes_test(lambda u: getattr(u, 'role', None) == 'risk_compliance' or getattr(u, 'is_superuser', False))
@require_POST
def save_risk_review(request, loan_request_id):
    loan = get_object_or_404(LoanRequest, pk=loan_request_id)
    note = (request.POST.get('risk_review_note') or '').strip()
    action = (request.POST.get('action') or 'clear').strip()
    if action == 'return':
        if len(note) < 10:
            messages.error(request, _('Explain why the file is returned (at least 10 characters).'))
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url:
                return redirect(next_url)
            return redirect('loan_request_detail', loan_request_id=loan.id)
        loan.risk_review_note = note
        loan.risk_reviewed_at = None
        loan.risk_reviewed_by = None
        loan.save(update_fields=['risk_review_note', 'risk_reviewed_at', 'risk_reviewed_by'])
        if loan.committee_status == loan.COMMITTEE_PENDING:
            from loans.committee import return_loan_to_officer
            return_loan_to_officer(loan, request.user, note)
        messages.success(request, _('Returned to the officer — committee submit stays blocked until Risk signs off again.'))
    else:
        if len(note) < 3:
            messages.error(request, _('Add a short risk review note before clearing the file.'))
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url:
                return redirect(next_url)
            return redirect('loan_request_detail', loan_request_id=loan.id)
        loan.risk_review_note = note
        loan.risk_reviewed_at = timezone.now()
        loan.risk_reviewed_by = request.user
        loan.save(update_fields=['risk_review_note', 'risk_reviewed_at', 'risk_reviewed_by'])
        messages.success(request, _('Risk review cleared — officer may submit to committee.'))
    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('loan_request_detail', loan_request_id=loan.id)
