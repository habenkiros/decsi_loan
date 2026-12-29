"""Repeat loans for good payers: eligible list, start, carry-over checklist, report, policy."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from loans import repeat_loans as rl
from loans.book_ops import disbursed_loans_qs, user_can_access_book_ops
from loans.models import LoanCategory, LoanRequest, RepeatLoanEligibility
from loans.pagination import paginate


def _dec(value):
    try:
        return Decimal(str(value).replace(',', '').strip()) if str(value or '').strip() else None
    except InvalidOperation:
        return None


@login_required
@user_passes_test(user_can_access_book_ops)
def eligible_list(request):
    tier = request.GET.get('tier') or ''
    basis = request.GET.get('basis') or ''
    contacted = request.GET.get('contacted') or ''
    qs = rl.eligible_queryset(request.user, tier=tier, basis=basis, contacted=contacted)
    return render(request, 'loans/repeat_eligible.html', {
        'page_obj': paginate(request, qs), 'tier': tier, 'basis': basis, 'contacted': contacted,
        'total': rl.eligible_queryset(request.user).count(), 'can_start': rl.can_start(request.user),
    })


def panel_context(loan, user) -> dict:
    """For the monitoring loan page: eligibility and the start form."""
    if loan.repeat_loans.exists():
        return {'repeat_child': loan.repeat_loans.order_by('-id').first()}
    row = rl.refresh(loan)
    policy = rl.get_policy()
    limit = policy.fast_track_limit_excellent if row.tier == 'excellent' else policy.fast_track_limit_good
    return {'repeat_row': row, 'repeat_limit': limit, 'repeat_can_start': rl.can_start(user),
            'repeat_enabled': policy.enabled}


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def start(request, loan_request_id):
    prev = get_object_or_404(disbursed_loans_qs(request.user), pk=loan_request_id)
    if not rl.can_start(request.user):
        messages.error(request, 'Only loan officers, Branch Managers, the Credit Head and admins start repeat loans.')
        return redirect('monitoring_loan', loan_request_id=prev.pk)
    try:
        new = rl.start_repeat_loan(prev, request.user, amount=_dec(request.POST.get('amount')),
                                   reason=request.POST.get('reason') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect('monitoring_loan', loan_request_id=prev.pk)
    note = (' It is on the fast track: only branch-level approval.' if new.repeat_fast_track
            else ' It follows the normal approval path.')
    messages.success(request, f'Repeat loan {new.loan_request_id} started from {prev.loan_request_id}.' + note)
    return redirect('repeat_loan_detail', loan_request_id=new.pk)


def _own_loan(user, loan_id):
    from loans.reporting import reporting_base_queryset

    qs = LoanRequest.objects.filter(repeat_of__isnull=False)
    if not (user.is_superuser or user.role in ('admin', 'superadmin')):
        scoped = reporting_base_queryset(user).values('pk')
        qs = qs.filter(pk__in=scoped)
    return get_object_or_404(qs, pk=loan_id)


@login_required
@user_passes_test(user_can_access_book_ops)
def repeat_detail(request, loan_request_id):
    loan = _own_loan(request.user, loan_request_id)
    if request.method == 'POST':
        rl.save_checklist(loan, request.user, request.POST.getlist('changed'), request.POST.get('note') or '')
        messages.success(request, 'Saved. Update the changed items in the loan file; everything else is carried over.')
        return redirect('repeat_loan_detail', loan_request_id=loan.pk)
    data = loan.repeat_checklist or {}
    from loans.committee import get_approval_routing_summary
    return render(request, 'loans/repeat_loan_detail.html', {
        'loan': loan, 'prev': loan.repeat_of, 'carried': data.get('carried', {}),
        'confirmed': data.get('confirmed', {}), 'checklist': rl.CHECKLIST, 'data': data,
        'routing': get_approval_routing_summary(loan),
        'fast_track_now': rl.fast_track_applies(loan, loan.amount_requested),
    })


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def contacted(request, loan_request_id):
    prev = get_object_or_404(disbursed_loans_qs(request.user), pk=loan_request_id)
    row = get_object_or_404(RepeatLoanEligibility, loan_request=prev)
    rl.mark_contacted(row, request.user, request.POST.get('note') or '')
    messages.success(request, 'Marked as contacted.')
    from django.utils.http import url_has_allowed_host_and_scheme

    nxt = request.POST.get('next') or ''
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=False) \
            and nxt.startswith('/'):
        return redirect(nxt)
    return redirect('repeat_eligible')


@login_required
@user_passes_test(user_can_access_book_ops)
def report(request):
    try:
        days = max(7, min(int(request.GET.get('days') or 90), 730))
    except ValueError:
        days = 90
    return render(request, 'loans/repeat_report.html', {'r': rl.report(request.user, days=days)})


INT_FIELDS = ('running_min_term_percent', 'max_days_past_due', 'excellent_max_days_past_due', 'max_broken_promises',
              'growth_excellent_percent', 'growth_good_percent', 'round_to')


@login_required
@user_passes_test(rl.can_edit_policy)
def policy_edit(request):
    policy = rl.get_policy()
    categories = LoanCategory.objects.order_by('name')
    if request.method == 'POST':
        errors = []
        for name in INT_FIELDS:
            try:
                setattr(policy, name, max(0, int(request.POST.get(name) or getattr(policy, name))))
            except ValueError:
                errors.append(f'{name.replace("_", " ")}: enter a whole number.')
        for name in ('fast_track_limit_excellent', 'fast_track_limit_good'):
            v = _dec(request.POST.get(name))
            if v is None or v < 0:
                errors.append(f'{name.replace("_", " ")}: enter an amount.')
            else:
                setattr(policy, name, v)
        if policy.excellent_max_days_past_due > policy.max_days_past_due:
            errors.append('The Excellent tier limit cannot be above the general days-past-due limit.')
        if not 1 <= policy.running_min_term_percent <= 100:
            errors.append('Term share must be between 1 and 100%.')
        if errors:
            for e in errors:
                messages.error(request, e)
            return redirect('repeat_policy')
        policy.round_to = policy.round_to or 1
        policy.enabled = request.POST.get('enabled') == '1'
        policy.allow_running_loans = request.POST.get('allow_running_loans') == '1'
        policy.invitations_enabled = request.POST.get('invitations_enabled') == '1'
        policy.save()
        for cat in categories:
            v = request.POST.get(f'max_{cat.pk}')
            new = _dec(v) if v not in (None, '') else None
            if new != cat.max_loan_amount:
                cat.max_loan_amount = new
                cat.save(update_fields=['max_loan_amount'])
        messages.success(request, 'Repeat loan policy saved. Eligibility is checked again in the next hourly run.')
        return redirect('repeat_policy')
    return render(request, 'loans/repeat_policy.html', {'policy': policy, 'categories': categories})
