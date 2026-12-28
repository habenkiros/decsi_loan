"""Loan ageing list (Reports) and Settings → Loan age alerts."""
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import redirect, render

from loans.loan_age import ageing_rows, all_stage_defs, get_age_policy, stage_rules
from loans.reporting import reporting_base_queryset, user_can_access_reports
from django.utils.translation import gettext as _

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
    valid_roles = {code for code, _x in ACTIVE_USER_ROLE_CHOICES}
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
            messages.success(request, _('Loan age alert limits saved. They apply from the next hourly check.'))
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


# --------------------------------------------------------------------------- turnaround
GROUP_CHOICES = (('branch', 'Branch'), ('district', 'District'), ('officer', 'Loan officer'))


def _parse_date(raw):
    import datetime

    try:
        return datetime.date.fromisoformat((raw or '').strip())
    except ValueError:
        return None


def turnaround_data(user, params):
    """Everything the turnaround page and its Excel file show, in the user's report scope."""
    import datetime

    from django.utils import timezone

    from loans.models import Branch, District, LoanStageEvent
    from loans.reporting import report_scope_label
    from loans.stage_history import end_to_end, events_for, grouped_medians, stage_stats

    today = timezone.localdate()
    date_to = _parse_date(params.get('date_to')) or today
    date_from = _parse_date(params.get('date_from')) or (date_to - datetime.timedelta(days=90))
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    group_by = params.get('group') if params.get('group') in dict(GROUP_CHOICES) else 'branch'
    include_estimated = params.get('estimated', '1') != '0'

    scope = reporting_base_queryset(user)
    branch_ids = scope.order_by().values('branch_id').distinct()
    branches = Branch.objects.filter(pk__in=branch_ids).order_by('name')
    districts = District.objects.filter(pk__in=scope.order_by().values('district_id').distinct()).order_by('name')
    loans = scope
    branch_id, district_id = params.get('branch_id', ''), params.get('district_id', '')
    if branch_id.isdigit():
        loans = loans.filter(branch_id=int(branch_id))
    if district_id.isdigit():
        loans = loans.filter(district_id=int(district_id))

    events = list(
        events_for(loans, date_from=date_from, date_to=date_to, include_estimated=include_estimated)
        .select_related('branch', 'district', 'loan_officer')
    )
    open_events = LoanStageEvent.objects.filter(loan_request__in=loans, ended_at__isnull=True)
    stats = stage_stats(events, open_events)
    judged = sum(s.judged for s in stats)
    within = sum(s.within for s in stats)
    groups = grouped_medians(events, group_by)
    limits = {s.stage: s.limit for s in stats}
    group_rows = [
        {'label': g, 'cells': [
            {'value': vals.get(s.stage), 'late': bool(vals.get(s.stage) is not None and s.limit
                                                       and vals[s.stage] > s.limit)}
            for s in stats
        ]}
        for g, vals in groups.items()
    ]
    e2e = end_to_end(loans, date_from=date_from, date_to=date_to)
    peak = max([t['median'] for t in e2e['trend']] or [0]) or 1
    for t in e2e['trend']:
        t['width'] = round(100 * t['median'] / peak)
    # The stage furthest over its limit (median vs limit); None when every stage keeps to it.
    slowest = max((s for s in stats if s.median is not None and s.limit and s.median > s.limit),
                  key=lambda s: s.median / s.limit, default=None)
    return {
        'scope_label': report_scope_label(user),
        'date_from': date_from, 'date_to': date_to,
        'group_by': group_by, 'group_label': dict(GROUP_CHOICES)[group_by], 'group_choices': GROUP_CHOICES,
        'include_estimated': include_estimated,
        'branches': branches if branches.count() > 1 else [],
        'districts': districts if districts.count() > 1 else [],
        'selected_branch': branch_id, 'selected_district': district_id,
        'stats': stats, 'limits': limits,
        'group_rows': group_rows,
        'within_rate': round(100 * within / judged, 1) if judged else None,
        'stays': len(events),
        'estimated_count': sum(1 for e in events if e.estimated),
        'open_late': sum(1 for e in open_events if e.limit_days and
                         (timezone.now() - e.started_at).days > e.limit_days),
        'e2e': e2e,
        'slowest': slowest,
    }


@login_required
@user_passes_test(user_can_access_reports)
def turnaround_view(request):
    """Reports → Turnaround: how long each stage takes, where files wait, and the trend."""
    data = turnaround_data(request.user, request.GET)
    data['export_query'] = request.GET.urlencode()
    return render(request, 'loans/turnaround.html', data)


@login_required
@user_passes_test(user_can_access_reports)
def turnaround_xlsx(request):
    from io import BytesIO

    from django.http import HttpResponse
    from django.utils import timezone
    from openpyxl import Workbook
    from openpyxl.styles import Font

    d = turnaround_data(request.user, request.GET)
    wb = Workbook()
    ws = wb.active
    ws.title = 'Stages'
    ws.append(['DECSI Loan Hub — turnaround by stage'])
    ws['A1'].font = Font(bold=True, size=14)
    ws.append(['Scope', d['scope_label']])
    ws.append(['Stays that ended', f"{d['date_from']:%d %b %Y} – {d['date_to']:%d %b %Y}"])
    ws.append(['Includes estimated history', 'Yes' if d['include_estimated'] else 'No'])
    ws.append([])
    head = ['Stage', 'Limit (days)', 'Finished', 'Median days', 'Average days', 'Slowest 10% (days)',
            'Within limit %', 'Open now']
    ws.append(head)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for s in d['stats']:
        ws.append([s.label, s.limit, s.count, s.median, s.average, s.p90, s.within_rate, s.open_now])
    ws2 = wb.create_sheet(f"By {d['group_label'].lower()}")
    ws2.append([d['group_label']] + [s.label for s in d['stats']])
    for c in ws2[1]:
        c.font = Font(bold=True)
    for r in d['group_rows']:
        ws2.append([r['label']] + [c['value'] for c in r['cells']])
    ws3 = wb.create_sheet('Application to disbursement')
    ws3.append(['Month', 'Loans disbursed', 'Median days'])
    for c in ws3[1]:
        c.font = Font(bold=True)
    for t in d['e2e']['trend']:
        ws3.append([t['month'], t['count'], t['median']])
    for sheet in (ws, ws2, ws3):
        for col in sheet.columns:
            width = max(len(str(c.value or '')) for c in col)
            sheet.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 48)
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(),
                        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="turnaround_{timezone.localdate():%Y%m%d}.xlsx"'
    return resp
