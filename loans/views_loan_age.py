"""Loan ageing list (Reports) and Settings → Loan age alerts."""
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import redirect, render

from loans.loan_age import ageing_rows, all_stage_defs, get_age_policy, stage_rules
from loans.reporting import reporting_base_queryset, user_can_access_reports

STATUS_LABELS = {
    'escalated': 'Escalated',
    'overdue': 'Overdue',
    'due_soon': 'Due soon',
    'ok': 'On time',
}


@login_required
@user_passes_test(user_can_access_reports)
def loan_ageing_view(request):
    """Every open loan's time in its current stage, against the stage limit (user's report scope)."""
    rows = ageing_rows(reporting_base_queryset(request.user))
    stage = request.GET.get('stage', '')
    status = request.GET.get('status', '')
    stage_counts, status_counts = {}, {k: 0 for k in STATUS_LABELS}
    for r in rows:
        c = stage_counts.setdefault(r.stage, {'label': r.label, 'total': 0, 'late': 0})
        c['total'] += 1
        if r.status in ('overdue', 'escalated'):
            c['late'] += 1
        status_counts[r.status] += 1
    if stage:
        rows = [r for r in rows if r.stage == stage]
    if status == 'late':
        rows = [r for r in rows if r.status in ('overdue', 'escalated')]
    elif status in STATUS_LABELS:
        rows = [r for r in rows if r.status == status]
    for r in rows:
        r.status_label = STATUS_LABELS[r.status]
    order = [d.key for d in all_stage_defs()]
    stages = sorted(stage_counts.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
    return render(request, 'loans/loan_ageing.html', {
        'rows': rows[:500],
        'row_count': len(rows),
        'stages': stages,
        'status_items': [(k, v, status_counts[k]) for k, v in STATUS_LABELS.items()],
        'selected_stage': stage,
        'selected_status': status,
        'policy': get_age_policy(),
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_loan_age_policy(request):
    """Settings → Loan age alerts: day limit and escalation roles per stage."""
    from loans.forms import ACTIVE_USER_ROLE_CHOICES
    from loans.models import SecurityAuditLog
    from loans.security import log_security_event

    policy = get_age_policy()
    rules = stage_rules(policy)
    valid_roles = {code for code, _ in ACTIVE_USER_ROLE_CHOICES}
    errors = []
    if request.method == 'POST':
        limits = {}
        for key, rule in rules.items():
            raw = (request.POST.get(f'days__{key}') or '').strip()
            try:
                days = int(raw)
                if days < 1 or days > 365:
                    raise ValueError
            except ValueError:
                errors.append(f'{rule.label}: enter whole days from 1 to 365.')
                continue
            esc = [r for r in request.POST.getlist(f'escalate__{key}') if r in valid_roles]
            limits[key] = {'days': days, 'escalate': esc}
        try:
            multiple = Decimal(request.POST.get('escalate_after_multiple') or '2')
            if multiple < Decimal('1.5') or multiple > 10:
                raise InvalidOperation
        except InvalidOperation:
            errors.append('Escalate after: use a number from 1.5 to 10.')
            multiple = policy.escalate_after_multiple
        if not errors:
            policy.enabled = bool(request.POST.get('enabled'))
            policy.escalate_after_multiple = multiple
            policy.limits = limits
            policy.updated_by = request.user
            policy.save()
            log_security_event(
                SecurityAuditLog.EVT_USER_UPDATED, request=request, user=request.user,
                detail={'setting': 'loan_age_policy', 'enabled': policy.enabled,
                        'escalate_after_multiple': str(multiple), 'limits': limits},
            )
            messages.success(request, 'Loan age alert limits saved. They apply from the next hourly check.')
            return redirect('manage_loan_age_policy')
        for e in errors:
            messages.error(request, e)
    role_names = dict(ACTIVE_USER_ROLE_CHOICES)
    for rule in rules.values():
        rule.escalate_names = ', '.join(role_names.get(r, r) for r in rule.escalate) or 'Nobody'
    return render(request, 'loans/manage_loan_age_policy.html', {
        'policy': policy,
        'rules': list(rules.values()),
        'roles': list(ACTIVE_USER_ROLE_CHOICES),
    })
