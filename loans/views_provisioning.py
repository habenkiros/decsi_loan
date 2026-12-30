"""Loan classification and provisioning: current book, month-end runs, loan downgrade, policy."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from loans import provisioning as pv
from loans.models import (
    LOAN_CLASS_CHOICES, LOAN_CLASS_ORDER, Branch, LoanCategory, LoanClassEvent, LoanClassification, LoanRequest,
    ProvisionRun,
)
from loans.pagination import paginate


def _int(v):
    v = str(v or '').strip()
    return int(v) if v.isdigit() else None


def _date(v):
    try:
        return date.fromisoformat(str(v or '').strip())
    except ValueError:
        return None


def _dec(v):
    try:
        return Decimal(str(v).replace(',', '').strip())
    except (InvalidOperation, ValueError):
        return None


def _qs(request) -> str:
    q = request.GET.copy()
    q.pop('page', None)
    q.pop('export', None)
    return q.urlencode()


def _filtered(request):
    qs = pv.scoped_loans(request.user)
    branch = _int(request.GET.get('branch'))
    category = _int(request.GET.get('category'))
    if branch:
        qs = qs.filter(branch_id=branch)
    if category:
        qs = qs.filter(category_id=category)
    return qs, {'branch': branch, 'category': category}


@login_required
@user_passes_test(pv.can_view)
def book(request):
    from loans.reporting import report_scope_label

    qs, f = _filtered(request)
    cls = request.GET.get('cls') or ''
    rows = (LoanClassification.objects.filter(loan_request__in=pv.book_queryset(qs).values('pk'))
            .select_related('loan_request', 'loan_request__branch', 'loan_request__category'))
    if cls in LOAN_CLASS_ORDER:
        rows = rows.filter(loan_class=cls, written_off=False)
    elif cls == 'written_off':
        rows = rows.filter(written_off=True)
    elif cls == 'manual':
        rows = rows.exclude(manual_class='')
    elif cls == 'npl':
        rows = rows.filter(loan_class__in=LOAN_CLASS_ORDER[pv.NPL_RANK:], written_off=False)
    rows = rows.order_by('-provision', 'loan_request__loan_request_id')
    if request.GET.get('export') == 'xlsx':
        bio = pv.current_workbook(qs, report_scope_label(request.user))
        resp = HttpResponse(bio.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="loan_classification_{timezone.localdate():%Y%m%d}.xlsx"'
        return resp
    scope = pv.scoped_loans(request.user)
    branch_ids = scope.values_list('branch_id', flat=True).distinct()
    return render(request, 'loans/provisioning_book.html', {
        'table': pv.class_table(qs), 'by_branch': pv.group_table(qs, 'branch'),
        'by_category': pv.group_table(qs, 'category'), 'page_obj': paginate(request, rows), 'cls': cls,
        'filters': f, 'branches': Branch.objects.filter(pk__in=branch_ids).order_by('name'),
        'categories': LoanCategory.objects.order_by('name'), 'class_choices': LOAN_CLASS_CHOICES,
        'policy': pv.get_policy(), 'bands': pv.band_rows(pv.get_policy()),
        'scope_label': report_scope_label(request.user), 'sees_runs': pv.sees_runs(request.user),
        'can_edit_policy': pv.can_edit_policy(request.user),
        'latest_run': ProvisionRun.objects.order_by('-period_end').first(), 'querystring': _qs(request),
    })


def _runs_user(user) -> bool:
    return pv.sees_runs(user)


@login_required
@user_passes_test(_runs_user)
def runs(request):
    today = timezone.localdate()
    return render(request, 'loans/provisioning_runs.html', {
        'runs': ProvisionRun.objects.select_related('created_by', 'approved_by').order_by('-period_end'),
        'can_run': pv.can_run(request.user), 'this_month_end': pv.month_end(today),
        'last_month_end': date(today.year, today.month, 1) - timedelta(days=1),
    })


@login_required
@user_passes_test(_runs_user)
@require_POST
def run_compute(request):
    if not pv.can_run(request.user):
        messages.error(request, 'Only Finance, Risk and admins prepare a provisioning run.')
        return redirect('provisioning_runs')
    period_end = _date(request.POST.get('period_end'))
    if period_end is None or period_end != pv.month_end(period_end):
        messages.error(request, 'Choose the last day of a month.')
        return redirect('provisioning_runs')
    if period_end > pv.month_end(timezone.localdate()):
        messages.error(request, 'That month has not started yet.')
        return redirect('provisioning_runs')
    try:
        run = pv.compute_run(period_end, request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect('provisioning_runs')
    messages.success(request, f'Run for {period_end:%d %b %Y} prepared from today\'s figures. '
                              'A second person approves it to lock it.')
    return redirect('provisioning_run', run_id=run.pk)


@login_required
@user_passes_test(_runs_user)
def run_detail(request, run_id):
    run = get_object_or_404(ProvisionRun.objects.select_related('created_by', 'approved_by', 'previous'), pk=run_id)
    fmt = request.GET.get('export')
    if fmt == 'xlsx':
        resp = HttpResponse(pv.workbook(run).getvalue(),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="provision_{run.period_end:%Y%m%d}.xlsx"'
        return resp
    if fmt == 'pdf':
        resp = HttpResponse(pv.summary_pdf(run), content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="provision_{run.period_end:%Y%m%d}.pdf"'
        return resp
    lines = run.lines.all().order_by('-provision', 'loan_ref')
    cls = request.GET.get('cls') or ''
    if cls in LOAN_CLASS_ORDER:
        lines = lines.filter(loan_class=cls, written_off=False)
    elif cls == 'written_off':
        lines = lines.filter(written_off=True)
    matrix = []
    for f, tos in ((run.movement or {}).get('matrix') or {}).items():
        for t, n in tos.items():
            matrix.append({'from': pv.CLASS_LABELS.get(f, f), 'to': pv.CLASS_LABELS.get(t, t), 'count': n,
                           'worse': pv.rank(t) > pv.rank(f)})
    can_approve = (pv.can_run(request.user) and not run.is_locked
                   and not (run.created_by_id and run.created_by_id == request.user.pk))
    return render(request, 'loans/provisioning_run.html', {
        'run': run, 'class_rows': pv.run_class_rows(run), 'by_branch': pv.run_group(run, 'branch'),
        'by_category': pv.run_group(run, 'category'), 'movement': pv.movement_rows(run),
        'charge': Decimal((run.movement or {}).get('charge') or 0), 'counts': (run.movement or {}).get('counts', {}),
        'matrix': matrix, 'page_obj': paginate(request, lines), 'cls': cls, 'can_run': pv.can_run(request.user),
        'can_approve': can_approve, 'class_choices': LOAN_CLASS_CHOICES, 'querystring': _qs(request),
    })


@login_required
@user_passes_test(_runs_user)
@require_POST
def run_action(request, run_id):
    run = get_object_or_404(ProvisionRun, pk=run_id)
    action = request.POST.get('action')
    try:
        if action == 'approve':
            pv.approve_run(run, request.user, request.POST.get('note') or '')
            messages.success(request, f'Run for {run.period_end:%d %b %Y} approved and locked.')
        elif action == 'recompute':
            if not pv.can_run(request.user):
                raise ValueError('Only Finance, Risk and admins prepare a provisioning run.')
            pv.compute_run(run.period_end, request.user)
            messages.success(request, 'Recomputed from today\'s figures.')
        elif action == 'delete':
            if not pv.can_run(request.user):
                raise ValueError('Only Finance, Risk and admins delete a draft run.')
            pv.delete_run(run)
            messages.success(request, 'Draft run deleted.')
            return redirect('provisioning_runs')
        else:
            raise Http404
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect('provisioning_run', run_id=run.pk)


# ---------------------------------------------------------------- loan panel

def panel_context(loan, user) -> dict:
    if not pv.can_view(user) and getattr(user, 'role', '') not in ('loan_officer', 'credit_loan_officer'):
        return {}
    row = None
    if pv.book_queryset(LoanRequest.objects.filter(pk=loan.pk)).exists():
        try:
            row = pv.refresh(loan)
        except Exception:
            row = LoanClassification.objects.filter(loan_request=loan).first()
    else:
        row = LoanClassification.objects.filter(loan_request=loan).first()
    if row is None:
        return {}
    worse = [(c, label) for c, label in LOAN_CLASS_CHOICES if pv.rank(c) > pv.rank(row.loan_class)]
    return {'class_row': row, 'class_events': LoanClassEvent.objects.filter(loan_request=loan)
            .select_related('by')[:12], 'class_can_downgrade': pv.can_downgrade(user), 'class_worse': worse}


@login_required
@require_POST
def loan_downgrade(request, loan_request_id):
    if not pv.can_downgrade(request.user):
        messages.error(request, 'Only Risk, the Credit Head and admins change a loan\'s class.')
        return redirect('monitoring_loan', loan_request_id=loan_request_id)
    loan = get_object_or_404(pv.scoped_loans(request.user), pk=loan_request_id)
    try:
        if request.POST.get('action') == 'clear':
            pv.clear_manual(loan, request.user)
            messages.success(request, 'Manual class removed. The class follows the days past due again.')
        else:
            row = pv.set_manual(loan, request.user, request.POST.get('loan_class') or '',
                                request.POST.get('reason') or '', _date(request.POST.get('review_on')))
            messages.success(request, f'Loan moved to {row.get_loan_class_display()}.')
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect('monitoring_loan', loan_request_id=loan.pk)


# ---------------------------------------------------------------- policy

DAY_FIELDS = ('special_from_days', 'substandard_from_days', 'doubtful_from_days', 'loss_from_days')
RATE_FIELDS = ('pass_rate', 'special_rate', 'substandard_rate', 'doubtful_rate', 'loss_rate')


@login_required
@user_passes_test(pv.can_edit_policy)
def policy_edit(request):
    policy = pv.get_policy()
    if request.method == 'POST':
        errors = []
        for name in DAY_FIELDS + ('restructured_watch_months', 'collateral_offset_percent'):
            v = _int(request.POST.get(name))
            if v is None:
                errors.append(f'{name.replace("_", " ")}: enter a whole number.')
            else:
                setattr(policy, name, v)
        for name in RATE_FIELDS:
            v = _dec(request.POST.get(name))
            if v is None or not Decimal('0') <= v <= Decimal('100'):
                errors.append(f'{name.replace("_", " ")}: enter a percentage from 0 to 100.')
            else:
                setattr(policy, name, v)
        days = [getattr(policy, n) for n in DAY_FIELDS]
        if not (0 < days[0] < days[1] < days[2] < days[3]):
            errors.append('Each class must start at more days past due than the one before.')
        rates = [getattr(policy, n) for n in RATE_FIELDS]
        if any(b < a for a, b in zip(rates, rates[1:])):
            errors.append('A worse class cannot have a lower rate.')
        if policy.collateral_offset_percent > 100:
            errors.append('Collateral offset: at most 100%.')
        floor = request.POST.get('restructured_floor')
        if floor in LOAN_CLASS_ORDER:
            policy.restructured_floor = floor
        basis = request.POST.get('balance_basis')
        if basis in (policy.BALANCE_TOTAL, policy.BALANCE_PRINCIPAL):
            policy.balance_basis = basis
        if errors:
            for e in errors:
                messages.error(request, e)
            return redirect('provisioning_policy')
        policy.collateral_offset_enabled = request.POST.get('collateral_offset_enabled') == '1'
        policy.auto_month_end_run = request.POST.get('auto_month_end_run') == '1'
        policy.updated_by = request.user
        policy.save()
        messages.success(request, 'Provisioning policy saved. Loans are classified again in the next hourly run; '
                                  'approved month-end runs keep the rates they used.')
        return redirect('provisioning_policy')
    return render(request, 'loans/provisioning_policy.html', {
        'policy': policy, 'class_choices': LOAN_CLASS_CHOICES, 'bands': pv.band_rows(policy),
    })
