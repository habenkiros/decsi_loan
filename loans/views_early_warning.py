"""Early warning: list, loan panel, actions, results report and policy."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from loans import early_warning as ew
from loans.book_ops import set_watchlist, user_can_access_book_ops
from loans.models import EW_BAND_HIGH, EarlyWarning, EarlyWarningEvent, LoanCollectionAction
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
        return Decimal(str(v)) if str(v or '').strip() else None
    except (InvalidOperation, ValueError):
        return None


def _scoped_loan(user, loan_id):
    from loans.reporting import reporting_base_queryset

    return get_object_or_404(reporting_base_queryset(user), pk=loan_id)


def _back(request, loan):
    if request.POST.get('next') == 'list':
        return redirect('early_warning_list')
    return redirect('monitoring_loan', loan_request_id=loan.pk)


@login_required
@user_passes_test(user_can_access_book_ops)
def warning_list(request):
    band = request.GET.get('band') or ''
    overdue = request.GET.get('overdue') or ''
    signal = request.GET.get('signal') or ''
    rows = ew.list_queryset(request.user, band=band, overdue=overdue, signal=signal)
    q = request.GET.copy()
    q.pop('page', None)
    return render(request, 'loans/early_warning_list.html', {
        'page_obj': paginate(request, rows), 'band': band, 'overdue': overdue, 'signal': signal,
        'counts': ew.counts(request.user), 'signals': ew.SIGNALS, 'querystring': q.urlencode(),
        'today': timezone.localdate(), 'can_edit_policy': ew.can_edit_policy(request.user),
        'action_kinds': [(k, label) for k, label in LoanCollectionAction.KIND_CHOICES if k in ew.ACTION_KINDS],
        'results': LoanCollectionAction.RESULT_CHOICES,
    })


def panel_context(loan, user) -> dict:
    row = EarlyWarning.objects.filter(loan_request=loan).first()
    if ew.current_loans_queryset().filter(pk=loan.pk).exists():
        row = ew.refresh(loan)
    if row is None:
        return {}
    return {
        'ew_row': row,
        'ew_events': EarlyWarningEvent.objects.filter(loan_request=loan)[:10],
        'ew_action_kinds': [(k, label) for k, label in LoanCollectionAction.KIND_CHOICES if k in ew.ACTION_KINDS],
        'ew_results': LoanCollectionAction.RESULT_CHOICES,
        'ew_is_bm': user.is_superuser or getattr(user, 'role', '') == 'branch_manager',
    }


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def record(request, loan_request_id):
    loan = _scoped_loan(request.user, loan_request_id)
    try:
        ew.record_action(loan, request.user, kind=request.POST.get('kind') or '', result=request.POST.get('result') or '',
                         notes=request.POST.get('notes') or '', lat=_dec(request.POST.get('gps_lat')),
                         lon=_dec(request.POST.get('gps_lon')), accuracy=_dec(request.POST.get('gps_accuracy')))
        messages.success(request, 'Action recorded.')
    except ValueError as exc:
        messages.error(request, str(exc))
    return _back(request, loan)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def watchlist(request, loan_request_id):
    loan = _scoped_loan(request.user, loan_request_id)
    row = EarlyWarning.objects.filter(loan_request=loan).first()
    if row is None or row.band != EW_BAND_HIGH:
        messages.error(request, 'Only a loan in the High band is put on the watchlist from here.')
        return _back(request, loan)
    reason = 'Early warning High: ' + '; '.join(s['label'] for s in row.signals[:4])
    set_watchlist(loan, request.user, flagged=True, reason=reason[:255])
    messages.success(request, 'Put on the watchlist.')
    return _back(request, loan)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def ask_downgrade(request, loan_request_id):
    loan = _scoped_loan(request.user, loan_request_id)
    try:
        n = ew.ask_risk_downgrade(loan, request.user, request.POST.get('note') or '')
        messages.success(request, f'Sent to Risk & Compliance ({n}).')
    except ValueError as exc:
        messages.error(request, str(exc))
    return _back(request, loan)


@login_required
@user_passes_test(user_can_access_book_ops)
def results(request):
    from loans.reporting import report_scope_label

    today = timezone.localdate()
    policy = ew.get_policy()
    date_to = _date(request.GET.get('to')) or today - timedelta(days=policy.outcome_days)
    date_from = _date(request.GET.get('from')) or date_to - timedelta(days=90)
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    r = ew.results(request.user, date_from=date_from, date_to=date_to)
    if request.GET.get('export') == 'xlsx':
        bio = ew.results_workbook(r, report_scope_label(request.user))
        resp = HttpResponse(bio.getvalue(),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="early_warning_results_{date_to:%Y%m%d}.xlsx"'
        return resp
    return render(request, 'loans/early_warning_results.html', {
        'r': r, 'scope_label': report_scope_label(request.user), 'can_edit_policy': ew.can_edit_policy(request.user),
    })


INT_FIELDS = (
    'watch_from', 'concern_from', 'high_from', 'short_payment_percent', 'recent_late_days', 'visit_every_days',
    'collateral_drop_percent', 'promise_months', 'related_days_past_due', 'peer_share_percent', 'peer_days',
    'peer_min_loans', 'action_days_watch', 'action_days_concern', 'action_days_high', 'outcome_days',
    'outcome_days_past_due',
)


@login_required
@user_passes_test(ew.can_edit_policy)
def policy_edit(request):
    policy = ew.get_policy()
    if request.method == 'POST':
        errors = []
        for name in INT_FIELDS:
            v = _int(request.POST.get(name))
            if v is None:
                errors.append(f'{name.replace("_", " ")}: enter a whole number.')
            else:
                setattr(policy, name, v)
        points = {}
        for code, label in ew.SIGNALS:
            v = _int(request.POST.get(f'points_{code}'))
            if v is None:
                errors.append(f'{label}: enter the points (0 turns the signal off).')
            else:
                points[code] = v
        if not (0 < policy.watch_from < policy.concern_from < policy.high_from):
            errors.append('Bands must start at a higher score each: Watch < Concern < High.')
        if errors:
            for e in errors:
                messages.error(request, e)
            return redirect('early_warning_policy')
        policy.points = points
        policy.enabled = request.POST.get('enabled') == '1'
        policy.updated_by = request.user
        policy.save()
        messages.success(request, 'Early warning policy saved. Loans are scored again in the next hourly run.')
        return redirect('early_warning_policy')
    return render(request, 'loans/early_warning_policy.html', {
        'policy': policy, 'signals': [(c, label, policy.points_for(c)) for c, label in ew.SIGNALS],
    })
