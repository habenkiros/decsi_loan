"""Write-off and recovery: candidates, register, request, review, decision, booking, recovery cases."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from loans import writeoff as wo
from loans.models import (LoanWriteOff, RecoveryCase, RecoveryCost, RecoveryPayment, RecoverySettlement,
                          RecoveryStep)
from loans.pagination import paginate

MAX_UPLOAD = 10 * 1024 * 1024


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


def _can_view(user):
    return wo.can_view(user)


def _scoped_writeoff(user, pk):
    w = get_object_or_404(LoanWriteOff.objects.select_related(
        'loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer', 'requested_by',
        'reviewed_by', 'decided_by', 'booked_by', 'written_back_by'), pk=pk)
    if not wo.in_scope(user, w.loan_request):
        raise Http404
    return w


def _scoped_case(user, pk):
    case = get_object_or_404(RecoveryCase.objects.select_related(
        'loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer', 'owner', 'writeoff'), pk=pk)
    if not wo.in_scope(user, case.loan_request):
        raise Http404
    return case


def _xlsx(content: bytes, name: str) -> HttpResponse:
    resp = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="{name}_{timezone.localdate():%Y%m%d}.xlsx"'
    return resp


# ---------------------------------------------------------------- write-offs

@login_required
@user_passes_test(_can_view)
def register(request):
    status = request.GET.get('status') or ''
    reason = request.GET.get('reason') or ''
    qs = wo.register_queryset(request.user, status=status, reason=reason)
    if request.GET.get('format') == 'xlsx':
        from loans.reporting import report_scope_label

        return _xlsx(wo.register_workbook(qs, wo.cases_queryset(request.user, view='all'),
                                          report_scope_label(request.user)), 'writeoffs')
    q = request.GET.copy()
    q.pop('page', None)
    return render(request, 'loans/writeoff_register.html', {
        'page_obj': paginate(request, qs), 'status': status, 'reason': reason, 'counts': wo.counts(request.user),
        'case_counts': wo.case_counts(request.user), 'reasons': LoanWriteOff.REASON_CHOICES,
        'querystring': q.urlencode(), 'can_edit_policy': wo.can_edit_policy(request.user),
        'can_request': wo.can_request(request.user),
    })


@login_required
@user_passes_test(_can_view)
def candidates(request):
    rows = wo.candidates(request.user)
    ready = request.GET.get('show') != 'all'
    shown = [r for r in rows if not r['blocks'] and not r['open']] if ready else rows
    return render(request, 'loans/writeoff_candidates.html', {
        'rows': shown, 'n_ready': sum(1 for r in rows if not r['blocks'] and not r['open']), 'n_all': len(rows),
        'ready': ready, 'policy': wo.get_policy(), 'can_request': wo.can_request(request.user),
    })


def _form(request, loan, existing=None):
    if not wo.can_request(request.user, loan):
        messages.warning(request, 'You cannot propose a write-off on this loan.')
        return redirect('collections_loan', loan_request_id=loan.pk)
    policy = wo.get_policy()
    pos = wo.position(loan, policy=policy)
    blocks = wo.blocks_for(loan, pos, policy, existing=existing)
    src = request.POST if request.method == 'POST' else None
    if src is not None:
        data = {k: src.get(k, '') for k in ('principal', 'interest', 'charges', 'reason', 'collateral_position',
                                             'note', 'steps_taken')}
        try:
            w = wo.submit(loan, request.user, data, existing=existing)
        except ValueError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, 'Write-off request sent for Risk review.' if w.status == 'review'
                             else f'Write-off request sent to a {w.required_role_label} or higher.')
            return redirect('writeoff_detail', pk=w.pk)
    elif existing is not None:
        data = {'principal': existing.principal, 'interest': existing.interest, 'charges': existing.charges,
                'reason': existing.reason, 'collateral_position': existing.collateral_position,
                'note': existing.note, 'steps_taken': existing.steps_taken}
    else:
        from loans.models import LoanCollectionAction
        acts = LoanCollectionAction.objects.filter(loan_request=loan).order_by('-created_at')[:8]
        steps = '\n'.join(f'{timezone.localdate(a.created_at):%d %b %Y}: {a.get_kind_display()}'
                          f'{f" ({a.get_result_display()})" if a.result else ""}' for a in acts)
        data = {'principal': pos['principal'], 'interest': pos['interest'], 'charges': '', 'reason': 'other',
                'collateral_position': 'none' if not pos['collateral_value'] else 'realisable', 'note': '',
                'steps_taken': steps}
    total = sum((_dec(data.get(k)) or Decimal('0') for k in ('principal', 'interest', 'charges')), Decimal('0'))
    level = wo.level_for(policy, total)
    return render(request, 'loans/writeoff_form.html', {
        'loan_request': loan, 'pos': pos, 'blocks': blocks, 'data': data, 'existing': existing, 'total': total,
        'warnings': wo.warnings_for(loan, pos, total, policy),
        'level_label': wo.ROLE_LABELS.get(wo.tiers(policy)[level]['role'], wo.tiers(policy)[level]['role']), 'reasons': LoanWriteOff.REASON_CHOICES,
        'collateral_choices': LoanWriteOff.COLLATERAL_CHOICES, 'policy': policy,
    })


@login_required
def new_request(request, loan_request_id):
    loan = get_object_or_404(wo.scope_queryset(request.user), pk=loan_request_id)
    return _form(request, loan)


@login_required
def edit_request(request, pk):
    w = _scoped_writeoff(request.user, pk)
    if w.status != LoanWriteOff.STATUS_RETURNED:
        messages.info(request, 'Only a request sent back to the officer can be changed.')
        return redirect('writeoff_detail', pk=w.pk)
    return _form(request, w.loan_request, existing=w)


@login_required
@user_passes_test(_can_view)
def detail(request, pk):
    w = _scoped_writeoff(request.user, pk)
    user = request.user
    case = w.recovery_case if wo._has(w, 'recovery_case') else None
    return render(request, 'loans/writeoff_detail.html', {
        'w': w, 'loan_request': w.loan_request, 'events': w.events.select_related('by'),
        'review_problem': wo.review_problem(user, w), 'decide_problem': wo.decide_problem(user, w),
        'write_back_problem': wo.write_back_problem(user, w) if w.status == LoanWriteOff.STATUS_BOOKED else 'x',
        'can_book': wo.can_book(user) and w.status == LoanWriteOff.STATUS_APPROVED,
        'can_withdraw': w.is_open and (user.is_superuser or user.pk in (w.requested_by_id,
                                                                       w.loan_request.assigned_loan_officer_id)
                                       or (wo._role(user) == 'branch_manager'
                                           and user.branch_id == w.loan_request.branch_id)),
        'can_edit': w.status == LoanWriteOff.STATUS_RETURNED and wo.can_request(user, w.loan_request),
        'case': case, 'role_labels': wo.ROLE_LABELS, 'policy': wo.get_policy(),
    })


def _post_action(request, w, fn, ok: str):
    try:
        fn()
    except ValueError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, ok)
    return redirect('writeoff_detail', pk=w.pk)


@login_required
@require_POST
def review(request, pk):
    w = _scoped_writeoff(request.user, pk)
    action = request.POST.get('action') or ''
    return _post_action(request, w, lambda: wo.review(w, request.user, action, request.POST.get('note', '')),
                        {'pass': 'Reviewed and passed to the approver.', 'reject': 'Write-off rejected.',
                         'return': 'Sent back to the officer.'}.get(action, 'Done.'))


@login_required
@require_POST
def decide(request, pk):
    w = _scoped_writeoff(request.user, pk)
    action = request.POST.get('action') or ''
    return _post_action(request, w, lambda: wo.decide(w, request.user, action, request.POST.get('note', '')),
                        {'approve': 'Write-off approved. Finance books it in core banking.',
                         'reject': 'Write-off rejected.', 'return': 'Sent back to the officer.'}.get(action, 'Done.'))


@login_required
@require_POST
def withdraw(request, pk):
    w = _scoped_writeoff(request.user, pk)
    return _post_action(request, w, lambda: wo.withdraw(w, request.user, request.POST.get('note', '')),
                        'Write-off request withdrawn.')


@login_required
@require_POST
def book(request, pk):
    w = _scoped_writeoff(request.user, pk)
    try:
        wo.book(w, request.user, cbs_reference=request.POST.get('cbs_reference', ''),
                note=request.POST.get('note', ''))
    except ValueError as e:
        messages.error(request, str(e))
        return redirect('writeoff_detail', pk=w.pk)
    messages.success(request, 'Write-off booked. A recovery case is open.')
    return redirect('recovery_detail', pk=w.recovery_case.pk)


@login_required
@require_POST
def write_back(request, pk):
    w = _scoped_writeoff(request.user, pk)
    return _post_action(request, w, lambda: wo.write_back(w, request.user, request.POST.get('note', '')),
                        'Written back: the loan is on the active book again.')


@login_required
@user_passes_test(_can_view)
def results(request):
    today = timezone.localdate()
    date_to = _date(request.GET.get('to')) or today
    date_from = _date(request.GET.get('from')) or date(today.year - 1, today.month, 1)
    return render(request, 'loans/writeoff_results.html',
                  {'res': wo.results(request.user, date_from=date_from, date_to=date_to)})


ROLE_OPTIONS = [('branch_manager', 'Branch Manager'), ('district_manager', 'District Manager'),
                ('credit_head', 'Credit Department Head'), ('vp_operations', 'VP Operations'),
                ('ceo', 'Chief Executive Officer'), ('board_member', 'Board Member')]


@login_required
def policy_edit(request):
    if not wo.can_edit_policy(request.user):
        messages.warning(request, 'You cannot change the write-off policy.')
        return redirect('writeoff_register')
    policy = wo.get_policy()
    if request.method == 'POST':
        for f in ('min_days_past_due', 'recent_action_months', 'restructure_gap_months', 'next_action_days'):
            setattr(policy, f, _int(request.POST.get(f)))
        policy.next_action_days = max(policy.next_action_days, 1)
        policy.collateral_warn_percent = min(max(_int(request.POST.get('collateral_warn_percent')), 1), 100)
        for f in ('enabled', 'require_loss_class', 'require_risk_review'):
            setattr(policy, f, request.POST.get(f) == '1')
        levels = []
        valid = {k for k, _l in ROLE_OPTIONS}
        for i in range(5):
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
                messages.success(request, 'Write-off policy saved.')
                return redirect('writeoff_policy')
    levels = list(wo.tiers(policy))
    levels = (levels + [{'up_to': None, 'role': ''}] * 5)[:5]
    return render(request, 'loans/writeoff_policy.html', {'policy': policy, 'levels': levels, 'roles': ROLE_OPTIONS})


# ---------------------------------------------------------------- recovery cases

@login_required
@user_passes_test(_can_view)
def cases(request):
    view = request.GET.get('view') or ''
    wo.lapse_settlements()
    qs = wo.cases_queryset(request.user, view=view)
    q = request.GET.copy()
    q.pop('page', None)
    return render(request, 'loans/recovery_cases.html', {
        'page_obj': paginate(request, qs), 'view': view, 'counts': wo.case_counts(request.user),
        'querystring': q.urlencode(), 'today': timezone.localdate(),
    })


@login_required
@user_passes_test(_can_view)
def case_detail(request, pk):
    wo.lapse_settlements()
    case = _scoped_case(request.user, pk)
    user = request.user
    settle = wo.open_settlement(case)
    staff = []
    can_work = wo.can_work_case(user, case)
    if can_work and wo._role(user) not in ('loan_officer', 'credit_loan_officer'):
        staff = (get_user_model().objects.filter(is_active=True, role__in=(
            'loan_officer', 'credit_loan_officer', 'branch_manager', 'legal_officer'))
            .filter(**({} if wo._role(user) in ('legal_officer', 'credit_head', 'risk_compliance', 'superadmin')
                       else {'branch_id': case.loan_request.branch_id}))
            .order_by('role', 'first_name'))
        if not staff.filter(role='legal_officer').exists():
            staff = staff | get_user_model().objects.filter(is_active=True, role='legal_officer')
    return render(request, 'loans/recovery_detail.html', {
        'case': case, 'loan_request': case.loan_request, 't': wo.case_totals(case),
        'steps': case.steps.select_related('by'), 'payments': case.payments.select_related('recorded_by'),
        'costs': case.costs.select_related('recorded_by'), 'settlements': case.settlements.select_related(
            'requested_by', 'decided_by'), 'open_settlement': settle,
        'settlement_problem': wo.settlement_problem(user, settle) if settle else 'x',
        'can_work': can_work and case.status != RecoveryCase.STATUS_CLOSED,
        'can_assign': bool(staff) and case.status != RecoveryCase.STATUS_CLOSED, 'staff': staff,
        'can_pay': wo.can_book(user) and case.status != RecoveryCase.STATUS_CLOSED,
        'can_cost': wo.can_record_cost(user), 'can_confirm': (case.status == RecoveryCase.STATUS_CLOSING
                                                             and wo.can_review(user)
                                                             and case.close_requested_by_id != user.pk),
        'step_kinds': RecoveryStep.KIND_CHOICES, 'sources': RecoveryPayment.SOURCE_CHOICES,
        'cost_kinds': RecoveryCost.KIND_CHOICES, 'today': timezone.localdate(),
        'settle_statuses': RecoverySettlement,
    })


def _case_action(request, case, fn, ok: str):
    try:
        fn()
    except ValueError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, ok)
    return redirect('recovery_detail', pk=case.pk)


@login_required
@require_POST
def case_step(request, pk):
    case = _scoped_case(request.user, pk)
    doc = request.FILES.get('document')
    if doc is not None and doc.size > MAX_UPLOAD:
        messages.error(request, 'The document is larger than 10 MB.')
        return redirect('recovery_detail', pk=case.pk)
    on = _date(request.POST.get('on')) or timezone.localdate()
    return _case_action(request, case, lambda: wo.add_step(
        case, request.user, kind=request.POST.get('kind', ''), on=on, note=request.POST.get('note', ''),
        document=doc, next_action=request.POST.get('next_action', ''),
        next_action_on=_date(request.POST.get('next_action_on'))), 'Step recorded.')


@login_required
@require_POST
def case_assign(request, pk):
    case = _scoped_case(request.user, pk)
    owner_id = _int(request.POST.get('owner'))
    owner = get_user_model().objects.filter(pk=owner_id, is_active=True).first() if owner_id else None
    return _case_action(request, case, lambda: wo.assign(case, request.user, owner=owner,
                                                         agent_name=request.POST.get('agent_name', '')),
                        'Case owner saved.')


@login_required
@require_POST
def case_payment(request, pk):
    case = _scoped_case(request.user, pk)
    paid_on = _date(request.POST.get('paid_on'))
    if paid_on is None:
        messages.error(request, 'Enter the payment date.')
        return redirect('recovery_detail', pk=case.pk)
    return _case_action(request, case, lambda: wo.record_payment(
        case, request.user, paid_on=paid_on, amount=request.POST.get('amount', ''),
        source=request.POST.get('source', ''), cbs_reference=request.POST.get('cbs_reference', ''),
        note=request.POST.get('note', '')), 'Recovery recorded.')


@login_required
@require_POST
def case_cost(request, pk):
    case = _scoped_case(request.user, pk)
    on = _date(request.POST.get('incurred_on'))
    if on is None:
        messages.error(request, 'Enter the date of the cost.')
        return redirect('recovery_detail', pk=case.pk)
    return _case_action(request, case, lambda: wo.record_cost(
        case, request.user, incurred_on=on, amount=request.POST.get('amount', ''),
        kind=request.POST.get('kind', ''), note=request.POST.get('note', '')), 'Cost recorded.')


@login_required
@require_POST
def case_settlement(request, pk):
    case = _scoped_case(request.user, pk)
    action = request.POST.get('action') or 'propose'
    if action == 'propose':
        pay_by = _date(request.POST.get('pay_by'))
        if pay_by is None:
            messages.error(request, 'Enter the date the borrower pays by.')
            return redirect('recovery_detail', pk=case.pk)
        return _case_action(request, case, lambda: wo.propose_settlement(
            case, request.user, amount=request.POST.get('amount', ''), pay_by=pay_by,
            note=request.POST.get('note', '')), 'Settlement sent for approval.')
    s = get_object_or_404(RecoverySettlement, pk=_int(request.POST.get('settlement')), case=case)
    if action == 'withdraw':
        return _case_action(request, case, lambda: wo.withdraw_settlement(s, request.user), 'Settlement withdrawn.')
    return _case_action(request, case, lambda: wo.decide_settlement(s, request.user, action,
                                                                    request.POST.get('note', '')),
                        'Settlement approved.' if action == 'approve' else 'Settlement rejected.')


@login_required
@require_POST
def case_close(request, pk):
    case = _scoped_case(request.user, pk)
    action = request.POST.get('action') or 'request'
    if action == 'request':
        return _case_action(request, case, lambda: wo.request_close(case, request.user, request.POST.get('note', '')),
                            'Sent to Risk & Compliance to agree to close.')
    return _case_action(request, case, lambda: wo.confirm_close(case, request.user, action,
                                                                request.POST.get('note', '')),
                        'Case closed as uncollectable.' if action == 'confirm' else 'Case stays open.')


@login_required
@user_passes_test(_can_view)
def step_document(request, pk):
    from django.http import FileResponse

    step = get_object_or_404(RecoveryStep.objects.select_related('case__loan_request'), pk=pk)
    if not step.document or not wo.in_scope(request.user, step.case.loan_request):
        raise Http404
    return FileResponse(step.document.open('rb'), as_attachment=True,
                        filename=step.document.name.rsplit('/', 1)[-1])
