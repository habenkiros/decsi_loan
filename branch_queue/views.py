import csv
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from branch_queue import services
from branch_queue.forms import JoinQueueForm, WalkInForm
from branch_queue.models import QueueTicket, QueueTicketEvent
from loans.csv_safe import safe_row
from django.utils.translation import gettext as _


FINISHED_FILTERS = [
    ('', 'All'),
    (QueueTicket.STATUS_DONE, 'Done'),
    (QueueTicket.STATUS_NO_SHOW, 'No-shows'),
    (QueueTicket.STATUS_CANCELLED, 'Removed / cancelled'),
]


# --------------------------------------------------------------------------- public

@require_http_methods(['GET', 'POST'])
def join(request):
    form = JoinQueueForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        ticket, error = services.join_queue(
            branch=data['branch'],
            customer_name=data['customer_name'],
            phone_number=data['phone_number'],
            customer_number=data.get('customer_number') or '',
            category=data.get('category'),
            note=data.get('note') or '',
            channel=QueueTicket.CHANNEL_ONLINE,
            appointment_at=data.get('appointment_at'),
            language=getattr(request, 'LANGUAGE_CODE', ''),
        )
        if error:
            form.add_error(None, error)
        else:
            return redirect('branch_queue:ticket_status', token=ticket.public_token)
    return render(request, 'branch_queue/join.html', {
        'form': form,
        'open_hour': services.open_hour(),
        'close_hour': services.close_hour(),
        'days_ahead': services.booking_days_ahead(),
    })


@require_GET
def slots(request):
    from loans.models import Branch

    try:
        branch = Branch.objects.get(pk=int(request.GET.get('branch') or 0))
        day = date.fromisoformat(request.GET.get('date') or '')
    except (Branch.DoesNotExist, ValueError):
        return JsonResponse({'slots': []})
    today = timezone.localdate()
    if day < today or day > today + timedelta(days=services.booking_days_ahead()) or day.weekday() == 6:
        return JsonResponse({'slots': []})
    return JsonResponse({'slots': [t.strftime('%H:%M') for t in services.available_slots(branch, day)]})


def _status_label(ticket):
    labels = {
        QueueTicket.STATUS_BOOKED: _('Appointment booked'),
        QueueTicket.STATUS_WAITING: _('Waiting'),
        QueueTicket.STATUS_CALLED: _('Called to desk'),
        QueueTicket.STATUS_SERVING: _('Being served'),
        QueueTicket.STATUS_DONE: _('Done'),
        QueueTicket.STATUS_NO_SHOW: _('No-show'),
        QueueTicket.STATUS_CANCELLED: _('Cancelled'),
    }
    return labels.get(ticket.status) or ticket.get_status_display()


def _ticket_payload(ticket):
    pos = services.position(ticket)
    return {
        'code': ticket.ticket_code,
        'status': ticket.status,
        'status_label': _status_label(ticket),
        'position': pos,
        'ahead': max(0, pos - 1) if pos else 0,
        'wait_minutes': services.estimated_wait_minutes(ticket),
        'desk': ticket.desk,
    }


@require_http_methods(['GET', 'POST'])
def ticket_status(request, token):
    ticket = get_object_or_404(QueueTicket.objects.select_related('branch', 'category'), public_token=token)
    if request.method == 'POST' and request.POST.get('action') == 'cancel':
        ok, msg = services.cancel_ticket(ticket, by_customer=True)
        (messages.success if ok else messages.error)(request, msg)
        return redirect('branch_queue:ticket_status', token=ticket.public_token)
    if request.GET.get('format') == 'json':
        return JsonResponse(_ticket_payload(ticket))
    return render(request, 'branch_queue/ticket_status.html', {
        'ticket': ticket,
        **_ticket_payload(ticket),
    })


# --------------------------------------------------------------------------- staff

def _can_start_loan(user) -> bool:
    from loans.views import _user_can_create_loan

    return _user_can_create_loan(user)


def _pick_branch(request):
    branches = services.branches_for(request.user)
    raw = request.GET.get('branch') or request.POST.get('branch')
    branch = None
    if raw:
        branch = branches.filter(pk=raw).first()
    if branch is None and getattr(request.user, 'branch_id', None):
        branch = branches.filter(pk=request.user.branch_id).first()
    if branch is None:
        branch = branches.first()
    return branch, branches


@login_required
@user_passes_test(services.user_can_use_queue)
@require_http_methods(['GET', 'POST'])
def board(request):
    branch, branches = _pick_branch(request)
    if branch is None:
        raise Http404('No branch available')
    today = timezone.localdate()
    walk_in = WalkInForm(request.POST or None, prefix='w')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_walk_in' and walk_in.is_valid():
            d = walk_in.cleaned_data
            ticket, error = services.join_queue(
                branch=branch, customer_name=d['customer_name'], phone_number=d['phone_number'],
                customer_number=d.get('customer_number') or '', category=d.get('category'),
                note=d.get('note') or '', channel=QueueTicket.CHANNEL_WALK_IN, user=request.user,
            )
            if error:
                messages.error(request, error)
            else:
                if d.get('priority'):
                    services.set_priority(ticket, on=True, reason=d.get('priority_reason') or 'Priority customer',
                                          user=request.user)
                messages.success(request, _('Ticket %(ticket_code)s for %(customer_name)s.') % {'ticket_code': ticket.ticket_code, 'customer_name': ticket.customer_name})
                return redirect(f"{reverse('branch_queue:board')}?branch={branch.pk}")
        elif action == 'call_next':
            ticket, msg = services.call_next(branch, request.user, desk=request.POST.get('desk') or '')
            (messages.success if ticket else messages.info)(request, msg)
            return redirect(f"{reverse('branch_queue:board')}?branch={branch.pk}")

    line = list(services.waiting_line(branch))
    category_filter = request.GET.get('category') or ''
    elig_filter = request.GET.get('eligibility') or ''
    sort = request.GET.get('sort') or 'order'
    per = services.average_service_minutes(branch)
    desks = services.active_desks(branch)
    rows = []
    for idx, t in enumerate(line, start=1):
        rows.append({'t': t, 'position': idx, 'wait': int(-(-(idx - 1) * per // desks))})
    if category_filter:
        rows = [r for r in rows if str(r['t'].category_id or '') == category_filter]
    if elig_filter:
        rows = [r for r in rows if r['t'].eligibility == elig_filter]
    if sort == 'arrival':
        rows.sort(key=lambda r: (r['t'].checked_in_at or timezone.now()))
    elif sort == 'type':
        rows.sort(key=lambda r: (r['t'].category.name if r['t'].category else 'zzz', r['position']))

    today_qs = QueueTicket.objects.filter(branch=branch, service_date=today).select_related(
        'category', 'served_by', 'loan_request',
    )
    finished_filter = request.GET.get('finished') or ''
    finished_statuses = dict(FINISHED_FILTERS)
    finished_qs = today_qs.filter(
        status__in=[QueueTicket.STATUS_DONE, QueueTicket.STATUS_NO_SHOW, QueueTicket.STATUS_CANCELLED],
    )
    if finished_filter in finished_statuses and finished_filter:
        finished_qs = finished_qs.filter(status=finished_filter)
    from loans.models import LoanCategory

    return render(request, 'branch_queue/board.html', {
        'branch': branch,
        'branches': branches,
        'rows': rows,
        'waiting_count': len(line),
        'at_desk': today_qs.filter(status__in=[QueueTicket.STATUS_CALLED, QueueTicket.STATUS_SERVING]).order_by('called_at'),
        'booked': today_qs.filter(status=QueueTicket.STATUS_BOOKED).order_by('appointment_at'),
        'finished': finished_qs.order_by('-completed_at')[:30],
        'finished_filter': finished_filter,
        'finished_filters': FINISHED_FILTERS,
        'no_show_reasons': services.NO_SHOW_REASONS,
        'recent_changes': QueueTicketEvent.objects.filter(
            ticket__branch=branch, ticket__service_date=today,
        ).select_related('ticket', 'user')[:15],
        'stats': services.summary([branch], today, today),
        'avg_service': per,
        'desks': desks,
        'walk_in': walk_in,
        'categories': LoanCategory.objects.order_by('name'),
        'category_filter': category_filter,
        'elig_filter': elig_filter,
        'sort': sort,
        'eligibility_choices': [c for c in QueueTicket.ELIGIBILITY_CHOICES if c[0]],
        'outcomes': QueueTicket.OUTCOME_CHOICES,
        'can_start_loan': _can_start_loan(request.user),
    })


@login_required
@user_passes_test(services.user_can_use_queue)
@require_POST
def ticket_action(request, pk):
    ticket = get_object_or_404(QueueTicket.objects.select_related('branch'), pk=pk)
    if not services.user_can_manage_ticket(request.user, ticket):
        raise Http404('No ticket found')
    action = request.POST.get('action')
    desk = request.POST.get('desk') or ''
    if action == 'call':
        ok, msg = services.call_ticket(ticket, request.user, desk=desk)
    elif action == 'serve':
        ok, msg = services.start_serving(ticket, request.user)
    elif action == 'done':
        ok, msg = services.complete_ticket(ticket, outcome=request.POST.get('outcome') or '')
    elif action == 'no_show':
        ok, msg = services.mark_no_show(ticket, reason=request.POST.get('reason') or '', user=request.user)
    elif action == 'cancel':
        ok, msg = services.cancel_ticket(ticket, user=request.user)
    elif action in ('move_up', 'move_down'):
        ok, msg = services.move_in_line(ticket, request.user, up=action == 'move_up')
    elif action == 'check_in':
        ok, msg = services.check_in(ticket)
    elif action == 'return':
        ok, msg = services.return_to_line(ticket, user=request.user)
    elif action == 'priority_on':
        ok, msg = services.set_priority(ticket, on=True, reason=request.POST.get('reason') or '', user=request.user)
    elif action == 'priority_off':
        ok, msg = services.set_priority(ticket, on=False, user=request.user)
    elif action == 'eligibility':
        flag = services.check_eligibility(ticket)
        ok, msg = True, f'{ticket.ticket_code}: {dict(QueueTicket.ELIGIBILITY_CHOICES).get(flag, flag)}.'
    elif action == 'start_loan':
        if not _can_start_loan(request.user):
            messages.error(request, _('Only the branch manager or credit staff can open a loan request.'))
            return redirect(f"{reverse('branch_queue:board')}?branch={ticket.branch_id}")
        if ticket.status == QueueTicket.STATUS_CALLED:
            services.start_serving(ticket, request.user)
        return redirect(f"{reverse('create_loan_request')}?queue_ticket={ticket.pk}")
    else:
        ok, msg = False, 'Unknown action.'
    (messages.success if ok else messages.error)(request, msg)
    return redirect(f"{reverse('branch_queue:board')}?branch={ticket.branch_id}")


def _date_param(raw, default):
    try:
        return date.fromisoformat(raw) if raw else default
    except ValueError:
        return default


@login_required
@user_passes_test(services.user_can_use_queue)
@require_GET
def report(request):
    branches = services.branches_for(request.user)
    today = timezone.localdate()
    date_from = _date_param(request.GET.get('from'), today)
    date_to = _date_param(request.GET.get('to'), today)
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    chosen = request.GET.get('branch') or ''
    scope = branches.filter(pk=chosen) if chosen else branches

    if request.GET.get('export') == 'csv':
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = f'attachment; filename="branch_queue_{date_from}_{date_to}.csv"'
        w = csv.writer(resp)
        w.writerow([
            'Date', 'Branch', 'Ticket', 'Channel', 'Customer', 'Phone', 'Customer no.', 'Loan type',
            'Priority', 'Eligibility', 'Status', 'Outcome', 'Joined', 'Checked in', 'Called', 'Done',
            'Wait (min)', 'Served by', 'Loan request', 'No-show reason', 'Order changes',
        ])
        for t in services.tickets_for_export(scope, date_from, date_to):
            w.writerow(safe_row([
                t.service_date, t.branch.name, t.ticket_code, t.get_channel_display(), t.customer_name,
                t.phone_number, t.customer_number, t.category.name if t.category else '',
                t.priority_reason if t.priority else '', t.get_eligibility_display(), t.get_status_display(),
                t.get_outcome_display(), timezone.localtime(t.joined_at).strftime('%H:%M'),
                timezone.localtime(t.checked_in_at).strftime('%H:%M') if t.checked_in_at else '',
                timezone.localtime(t.called_at).strftime('%H:%M') if t.called_at else '',
                timezone.localtime(t.completed_at).strftime('%H:%M') if t.completed_at else '',
                t.wait_minutes() if t.called_at else '',
                (t.served_by.get_full_name() or t.served_by.username) if t.served_by else '',
                t.loan_request.loan_request_id if t.loan_request else '',
                t.no_show_reason,
                '; '.join(
                    f"{timezone.localtime(e.created_at).strftime('%H:%M')} {e.get_action_display()}"
                    f"{' by ' + (e.user.get_full_name() or e.user.username) if e.user else ''}"
                    for e in sorted(t.events.all(), key=lambda e: e.created_at)
                ),
            ]))
        return resp

    return render(request, 'branch_queue/report.html', {
        'branches': branches,
        'chosen': chosen,
        'date_from': date_from,
        'date_to': date_to,
        'stats': services.summary(scope, date_from, date_to),
        'events': services.events_for_report(scope, date_from, date_to),
        'outcome_labels': dict(QueueTicket.OUTCOME_CHOICES),
        'channel_labels': dict(QueueTicket.CHANNEL_CHOICES),
    })
