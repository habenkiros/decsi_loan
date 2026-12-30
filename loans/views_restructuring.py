"""Loan restructuring: register, request with preview, decision, addendum, booking, results, policy."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from loans import restructuring as rs
from loans.models import LoanRestructure
from loans.pagination import paginate
from loans.repayment_schedule import FREQUENCY_LABELS


def _int(v):
    v = str(v or '').strip()
    return int(v) if v.isdigit() else 0


def _dec(v):
    try:
        return Decimal(str(v).replace(',', '')) if str(v or '').strip() else None
    except (InvalidOperation, ValueError):
        return None


def _date(v):
    try:
        return date.fromisoformat(str(v or '').strip())
    except ValueError:
        return None


def opts_from_post(post) -> dict:
    return {
        'extend_months': _int(post.get('extend_months')),
        'grace_months': _int(post.get('grace_months')),
        'interest_only_months': _int(post.get('interest_only_months')),
        'capitalise_arrears': post.get('capitalise_arrears') == '1',
        'new_rate': _dec(post.get('new_rate')),
        'new_payments_per_year': _int(post.get('new_payments_per_year')) or None,
        'effective_date': _date(post.get('effective_date')),
        'monthly_income': _dec(post.get('monthly_income')),
        'monthly_expenses': _dec(post.get('monthly_expenses')),
    }


def opts_from_restructure(r) -> dict:
    return {
        'extend_months': r.extend_months, 'grace_months': r.grace_months,
        'interest_only_months': r.interest_only_months, 'capitalise_arrears': r.capitalise_arrears,
        'new_rate': r.new_rate, 'new_payments_per_year': r.new_payments_per_year,
        'effective_date': r.effective_date, 'monthly_income': r.monthly_income,
        'monthly_expenses': r.monthly_expenses,
    }


def _scoped_restructure(user, pk):
    r = get_object_or_404(LoanRestructure.objects.select_related(
        'loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer', 'requested_by',
        'decided_by', 'booked_by', 'agreement'), pk=pk)
    if not rs.in_scope(user, r.loan_request):
        raise Http404
    return r


def _loan(user, loan_id):
    loan = get_object_or_404(rs.scope_queryset(user), pk=loan_id)
    return loan


def _can_view(user):
    return rs.can_view(user)


@login_required
@user_passes_test(_can_view)
def register(request):
    status = request.GET.get('status') or ''
    reason = request.GET.get('reason') or ''
    qs = rs.register_queryset(request.user, status=status, reason=reason)
    if request.GET.get('format') == 'xlsx':
        from loans.reporting import report_scope_label

        resp = HttpResponse(rs.register_workbook(qs, report_scope_label(request.user)),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="restructures_{timezone.localdate():%Y%m%d}.xlsx"'
        return resp
    q = request.GET.copy()
    q.pop('page', None)
    return render(request, 'loans/restructure_register.html', {
        'page_obj': paginate(request, qs), 'status': status, 'reason': reason, 'counts': rs.counts(request.user),
        'reasons': LoanRestructure.REASON_CHOICES, 'querystring': q.urlencode(),
        'can_edit_policy': rs.can_edit_policy(request.user), 'can_book': rs.can_book(request.user),
    })


def _form_context(request, loan, opts, *, existing=None, reason='', note=''):
    prop = rs.build_proposal(loan, opts, exclude_id=existing.pk if existing else None)
    pos = prop['position']
    old_rows = pos['future']
    return {
        'loan_request': loan, 'opts': opts, 'prop': prop, 'pos': pos, 'existing': existing,
        'reason': reason, 'note': note, 'reasons': LoanRestructure.REASON_CHOICES,
        'frequencies': sorted(FREQUENCY_LABELS.items(), key=lambda kv: kv[0]),
        'old_rows': old_rows, 'policy': rs.get_policy(), 'today': timezone.localdate(),
        'freq_label': FREQUENCY_LABELS.get(pos['ppy'], ''),
    }


@login_required
def new_request(request, loan_request_id):
    loan = _loan(request.user, loan_request_id)
    if not rs.can_request(request.user, loan):
        messages.warning(request, 'You cannot ask for a restructure on this loan.')
        return redirect('collections_loan', loan_request_id=loan.pk)
    return _request_form(request, loan)


@login_required
def edit_request(request, pk):
    r = _scoped_restructure(request.user, pk)
    if r.status != LoanRestructure.STATUS_RETURNED or not rs.can_request(request.user, r.loan_request):
        messages.warning(request, 'Only a request that was sent back can be changed.')
        return redirect('restructure_detail', pk=r.pk)
    return _request_form(request, r.loan_request, existing=r)


def _request_form(request, loan, existing=None):
    if request.method == 'POST':
        opts = opts_from_post(request.POST)
        reason = request.POST.get('reason') or 'other'
        note = (request.POST.get('note') or '').strip()
        if request.POST.get('action') == 'submit':
            try:
                r = rs.submit(loan, request.user, opts, reason=reason, note=note, existing=existing)
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f'Restructure request sent to a {rs.ROLE_LABELS.get(r.required_role, r.required_role)} '
                                          'or higher for approval.')
                return redirect('restructure_detail', pk=r.pk)
        ctx = _form_context(request, loan, opts, existing=existing, reason=reason, note=note)
    elif existing is not None:
        ctx = _form_context(request, loan, opts_from_restructure(existing), existing=existing,
                            reason=existing.reason, note=existing.note)
    else:
        ctx = _form_context(request, loan, {'effective_date': timezone.localdate()})
        ctx['fresh'] = True
    return render(request, 'loans/restructure_form.html', ctx)


@login_required
@user_passes_test(_can_view)
def detail(request, pk):
    r = _scoped_restructure(request.user, pk)
    loan = r.loan_request
    new_rows = rs.rows_from_json(r.new_schedule)
    today = timezone.localdate()
    old_rows = [x for x in rs.rows_from_json(r.old_schedule)
                if x.get('payment_date') and x['payment_date'] >= (r.effective_date or today)]
    return render(request, 'loans/restructure_detail.html', {
        'r': r, 'loan_request': loan, 'new_rows': new_rows, 'old_rows': old_rows,
        'events': r.events.select_related('by'),
        'decide_problem': rs.decide_problem(request.user, r),
        'can_withdraw': r.is_open and (request.user.is_superuser or request.user.pk in (
            r.requested_by_id, loan.assigned_loan_officer_id) or (
            getattr(request.user, 'role', '') == 'branch_manager' and request.user.branch_id == loan.branch_id)),
        'can_edit': r.status == LoanRestructure.STATUS_RETURNED and rs.can_request(request.user, loan),
        'can_prepare': rs.can_request(request.user, loan),
        'can_book': rs.can_book(request.user), 'book_problem': rs.book_problem(r),
        'addendum_needed': rs.addendum_needed(r),
        'addendum_signed': rs.addendum_signed(r),
        'can_sign': bool(r.agreement_id and rs.can_sign_addendum(request.user, r.agreement)),
        'approver_label': rs.ROLE_LABELS.get(r.required_role, r.required_role),
        'freq_old': FREQUENCY_LABELS.get(r.old_payments_per_year or 0, ''),
        'freq_new': FREQUENCY_LABELS.get(r.new_payments_per_year or r.old_payments_per_year or 0, ''),
    })


@login_required
@require_POST
def decide(request, pk):
    r = _scoped_restructure(request.user, pk)
    try:
        rs.decide(r, request.user, request.POST.get('action') or '', request.POST.get('note') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, {'approve': 'Restructure approved.', 'reject': 'Restructure rejected.',
                                   'return': 'Sent back to the officer.'}.get(request.POST.get('action'), 'Saved.'))
    return redirect('restructure_detail', pk=r.pk)


@login_required
@require_POST
def withdraw(request, pk):
    r = _scoped_restructure(request.user, pk)
    try:
        rs.withdraw(r, request.user, request.POST.get('note') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'Restructure request withdrawn.')
    return redirect('restructure_detail', pk=r.pk)


@login_required
@require_POST
def prepare_addendum(request, pk):
    """Regenerate the addendum (e.g. after it was voided)."""
    r = _scoped_restructure(request.user, pk)
    if r.status != LoanRestructure.STATUS_APPROVED or not rs.addendum_needed(r):
        messages.warning(request, 'No addendum is needed for this restructure.')
        return redirect('restructure_detail', pk=r.pk)
    if not rs.can_request(request.user, r.loan_request):
        messages.warning(request, 'You cannot prepare the addendum.')
        return redirect('restructure_detail', pk=r.pk)
    agr = rs.generate_addendum(r, request.user)
    return redirect('post_approval_agreement_sign', loan_request_id=r.loan_request_id, agreement_id=agr.pk)


@login_required
@require_POST
def book(request, pk):
    r = _scoped_restructure(request.user, pk)
    try:
        rs.book(r, request.user, cbs_reference=request.POST.get('cbs_reference') or '',
                note=request.POST.get('note') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'Restructure booked. The new schedule is live in Loan Hub.')
    return redirect('restructure_detail', pk=r.pk)


@login_required
@user_passes_test(_can_view)
def schedule_download(request, pk, fmt):
    r = _scoped_restructure(request.user, pk)
    name = f'restructure_{r.loan_request.loan_request_id}_{r.number}'
    if fmt == 'pdf':
        resp = HttpResponse(rs.schedule_pdf(r), content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="{name}.pdf"'
        return resp
    resp = HttpResponse(rs.schedule_workbook(r),
                        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="{name}.xlsx"'
    return resp


@login_required
@user_passes_test(_can_view)
def results(request):
    today = timezone.localdate()
    date_to = _date(request.GET.get('to')) or today
    date_from = _date(request.GET.get('from')) or date(today.year - 2, today.month, 1)
    data = rs.results(request.user, date_from=date_from, date_to=date_to)
    return render(request, 'loans/restructure_results.html', {'res': data, 'horizons': rs.HORIZONS})


@login_required
def policy_edit(request):
    if not rs.can_edit_policy(request.user):
        messages.warning(request, 'You cannot change the restructure policy.')
        return redirect('restructure_register')
    policy = rs.get_policy()
    roles = [('branch_manager', 'Branch Manager'), ('district_manager', 'District Manager'),
             ('credit_head', 'Credit Department Head'), ('ceo', 'Chief Executive Officer')]
    if request.method == 'POST':
        for f in ('max_per_loan', 'min_months_between', 'max_extension_months', 'max_grace_months',
                  'outcome_days_past_due'):
            setattr(policy, f, _int(request.POST.get(f)))
        pct = _int(request.POST.get('max_installment_percent'))
        policy.max_installment_percent = min(max(pct, 1), 100)
        for f in ('enabled', 'escalate_rate_change', 'escalate_capitalise', 'escalate_repeat', 'require_addendum'):
            setattr(policy, f, request.POST.get(f) == '1')
        levels = []
        valid = {k for k, _l in roles}
        for i in range(4):
            role = request.POST.get(f'tier_role_{i}') or ''
            if role not in valid:
                continue
            up_to = _dec(request.POST.get(f'tier_up_to_{i}'))
            levels.append({'up_to': float(up_to) if up_to is not None else None, 'role': role})
        if not levels:
            messages.error(request, 'Keep at least one approval level.')
        else:
            levels[-1]['up_to'] = None
            ups = [lv['up_to'] for lv in levels[:-1]]
            if any(u is None for u in ups) or ups != sorted(ups):
                messages.error(request, 'Give each level except the last an upper limit, lowest first.')
            else:
                policy.tiers = levels
                policy.updated_by = request.user
                policy.save()
                messages.success(request, 'Restructure policy saved.')
                return redirect('restructure_policy')
    levels = list(rs.tiers(policy)) + [{'up_to': None, 'role': ''}] * (4 - len(rs.tiers(policy)))
    return render(request, 'loans/restructure_policy.html', {
        'policy': policy, 'levels': levels[:4], 'roles': roles,
    })


def panel_context(loan, user) -> dict:
    """Restructure history and the 'propose' button on the collections / monitoring loan pages."""
    rows = list(loan.restructures.select_related('requested_by', 'decided_by')[:10])
    eligible = rs.eligible_queryset().filter(pk=loan.pk).exists()
    return {
        'rs_rows': rows,
        'rs_open': next((r for r in rows if r.is_open), None),
        'rs_can_request': eligible and rs.can_request(user, loan),
    }
