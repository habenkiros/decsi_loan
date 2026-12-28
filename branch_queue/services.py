"""Branch queue rules: tickets, order, wait estimates, calling, eligibility, reporting."""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from branch_queue.models import BranchQueueCounter, QueueTicket, QueueTicketEvent
from django.utils.translation import gettext as _

from applicant_portal.language import customer_language, default_language, normalise

logger = logging.getLogger(__name__)

QUEUE_STAFF_ROLES = {
    'loan_officer', 'credit_loan_officer', 'branch_manager', 'accountant', 'cooperative_manager',
}
QUEUE_DISTRICT_ROLES = {'district_manager'}
QUEUE_HO_ROLES = {'credit_head', 'admin', 'superadmin', 'vp_customer_service', 'operation_manager'}


def _setting(name: str, default):
    return getattr(settings, name, default)


def open_hour() -> int:
    return int(_setting('QUEUE_OPEN_HOUR', 8))


def close_hour() -> int:
    return int(_setting('QUEUE_CLOSE_HOUR', 17))


def slot_minutes() -> int:
    return int(_setting('QUEUE_SLOT_MINUTES', 30))


def slot_capacity() -> int:
    return int(_setting('QUEUE_SLOT_CAPACITY', 3))


def booking_days_ahead() -> int:
    return int(_setting('QUEUE_BOOKING_DAYS_AHEAD', 14))


def default_service_minutes() -> int:
    return int(_setting('QUEUE_DEFAULT_SERVICE_MINUTES', 15))


# --------------------------------------------------------------------------- access

def user_can_use_queue(user) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    role = getattr(user, 'role', '') or ''
    return bool(
        getattr(user, 'is_superuser', False)
        or role in QUEUE_STAFF_ROLES | QUEUE_DISTRICT_ROLES | QUEUE_HO_ROLES
    )


def branches_for(user):
    from loans.models import Branch

    qs = Branch.objects.select_related('district').order_by('name')
    role = getattr(user, 'role', '') or ''
    if getattr(user, 'is_superuser', False) or role in QUEUE_HO_ROLES:
        return qs
    if role in QUEUE_DISTRICT_ROLES and getattr(user, 'district_id', None):
        return qs.filter(district_id=user.district_id)
    if role in QUEUE_STAFF_ROLES and getattr(user, 'branch_id', None):
        return qs.filter(pk=user.branch_id)
    return qs.none()


def user_can_manage_ticket(user, ticket: QueueTicket) -> bool:
    return branches_for(user).filter(pk=ticket.branch_id).exists()


# --------------------------------------------------------------------------- SMS

def _status_url(ticket: QueueTicket) -> str:
    site = (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
    return f"{site}{reverse('branch_queue:ticket_status', args=[ticket.public_token])}"


def _sms(ticket: QueueTicket, body: str) -> None:
    try:
        from applicant_portal.notify import deliver_sms

        deliver_sms(ticket.phone_number, body, subject=f'DECSI queue {ticket.ticket_code}')
    except Exception:
        logger.exception('Queue SMS failed for %s', ticket.pk)


# --------------------------------------------------------------------------- numbering & order

def _next_number(branch, service_date: date) -> int:
    counter, _created = BranchQueueCounter.objects.select_for_update().get_or_create(
        branch=branch, service_date=service_date,
    )
    counter.last_number = F('last_number') + 1
    counter.save(update_fields=['last_number'])
    counter.refresh_from_db(fields=['last_number'])
    return counter.last_number


def waiting_line(branch, service_date: Optional[date] = None):
    """Customers waiting to be called, in calling order."""
    service_date = service_date or timezone.localdate()
    return (
        QueueTicket.objects
        .filter(branch=branch, service_date=service_date, status=QueueTicket.STATUS_WAITING)
        .select_related('category')
        .order_by('-priority', Coalesce('line_at', 'checked_in_at'), 'number')
    )


def _line_key(ticket: QueueTicket):
    return ticket.line_at or ticket.checked_in_at or ticket.joined_at


def log_event(ticket: QueueTicket, action: str, user=None, *, reason: str = '',
              from_position: Optional[int] = None, to_position: Optional[int] = None) -> QueueTicketEvent:
    return QueueTicketEvent.objects.create(
        ticket=ticket, action=action,
        user=user if getattr(user, 'is_authenticated', False) else None,
        reason=(reason or '').strip()[:160],
        from_position=from_position, to_position=to_position,
    )


@transaction.atomic
def move_in_line(ticket: QueueTicket, user, *, up: bool, reason: str = '') -> Tuple[bool, str]:
    """Swap the ticket with the one just ahead (up) or just behind (down).

    Priority customers stay ahead of the normal line: moving across that
    boundary needs Give priority / Remove priority instead.
    """
    if ticket.status != QueueTicket.STATUS_WAITING:
        return False, 'Only customers waiting in the line can be moved.'
    line = list(waiting_line(ticket.branch, ticket.service_date).select_for_update(of=('self',)))
    ids = [t.pk for t in line]
    if ticket.pk not in ids:
        return False, 'This customer is not in the line.'
    idx = ids.index(ticket.pk)
    other_idx = idx - 1 if up else idx + 1
    if other_idx < 0:
        return False, f'{ticket.ticket_code} is already first in line.'
    if other_idx >= len(line):
        return False, f'{ticket.ticket_code} is already last in line.'
    me, other = line[idx], line[other_idx]
    if me.priority != other.priority:
        if up:
            return False, 'Only priority customers are ahead. Give priority to move further up.'
        return False, 'Everyone behind is in the normal line. Remove priority to move further down.'
    mine, theirs = _line_key(me), _line_key(other)
    if mine == theirs:
        step = timedelta(microseconds=1)
        mine = theirs + step if up else theirs - step
    me.line_at, other.line_at = theirs, mine
    me.save(update_fields=['line_at'])
    other.save(update_fields=['line_at'])
    log_event(
        me, QueueTicketEvent.MOVED_UP if up else QueueTicketEvent.MOVED_DOWN, user,
        reason=reason, from_position=idx + 1, to_position=other_idx + 1,
    )
    return True, f'{me.ticket_code} moved {"up" if up else "down"} to place {other_idx + 1}.'


def position(ticket: QueueTicket) -> int:
    """1 = next to be called. 0 when not waiting."""
    if ticket.status != QueueTicket.STATUS_WAITING:
        return 0
    ids = list(waiting_line(ticket.branch, ticket.service_date).values_list('pk', flat=True))
    return ids.index(ticket.pk) + 1 if ticket.pk in ids else 0


def average_service_minutes(branch) -> int:
    """Average time with an officer over the last 14 days (fallback: setting)."""
    since = timezone.now() - timedelta(days=14)
    rows = QueueTicket.objects.filter(
        branch=branch, status=QueueTicket.STATUS_DONE,
        served_at__isnull=False, completed_at__isnull=False, completed_at__gte=since,
    ).values_list('served_at', 'completed_at')[:500]
    durations = [(done - start).total_seconds() / 60 for start, done in rows if done > start]
    if len(durations) < 5:
        return default_service_minutes()
    return int(min(90, max(3, round(sum(durations) / len(durations)))))


def active_desks(branch, service_date: Optional[date] = None) -> int:
    service_date = service_date or timezone.localdate()
    since = timezone.now() - timedelta(hours=2)
    staff = (
        QueueTicket.objects
        .filter(branch=branch, service_date=service_date, served_by__isnull=False, called_at__gte=since)
        .values('served_by').distinct().count()
    )
    return max(1, staff)


def estimated_wait_minutes(ticket: QueueTicket) -> Optional[int]:
    pos = position(ticket)
    if not pos:
        return None
    per = average_service_minutes(ticket.branch)
    return int(math.ceil((pos - 1) * per / active_desks(ticket.branch, ticket.service_date)))


# --------------------------------------------------------------------------- appointments

def slot_times(day: date) -> List[time]:
    out = []
    midnight = datetime.combine(day, time(0, 0))
    cur = midnight + timedelta(hours=open_hour())
    end = midnight + timedelta(hours=close_hour())
    while cur < end:
        out.append(cur.time())
        cur += timedelta(minutes=slot_minutes())
    return out


def slot_taken(branch, when: datetime) -> int:
    return QueueTicket.objects.filter(
        branch=branch, appointment_at=when, status__in=QueueTicket.OPEN_STATUSES,
    ).count()


def available_slots(branch, day: date) -> List[time]:
    now = timezone.localtime()
    out = []
    for t in slot_times(day):
        when = timezone.make_aware(datetime.combine(day, t))
        if when <= now:
            continue
        if slot_taken(branch, when) < slot_capacity():
            out.append(t)
    return out


def _validate_appointment(branch, when: datetime) -> Optional[str]:
    local = timezone.localtime(when)
    today = timezone.localdate()
    if local <= timezone.localtime():
        return _('Choose a time later than now.')
    if local.date() > today + timedelta(days=booking_days_ahead()):
        return _('Appointments can be booked up to %(n)s days ahead.') % {'n': booking_days_ahead()}
    if local.weekday() == 6:
        return _('Branches are closed on Sunday.')
    if local.time() not in slot_times(local.date()):
        return _('Choose one of the listed appointment times.')
    if slot_taken(branch, when) >= slot_capacity():
        return _('That time is fully booked. Choose another time.')
    return None


# --------------------------------------------------------------------------- joining

def join_queue(
    *,
    branch,
    customer_name: str,
    phone_number: str,
    customer_number: str = '',
    category=None,
    note: str = '',
    channel: str = QueueTicket.CHANNEL_WALK_IN,
    appointment_at: Optional[datetime] = None,
    user=None,
    language: str = '',
) -> Tuple[Optional[QueueTicket], str]:
    """Create a ticket. Returns (ticket, error). Re-uses an open ticket for the same phone."""
    from loans.services.adopay import normalize_phone

    name = (customer_name or '').strip()
    phone = (phone_number or '').strip()
    if not name:
        return None, _('Enter the customer name.')
    if not normalize_phone(phone):
        return None, _('Enter an Ethiopian mobile number (09… or 07…).')
    if appointment_at:
        err = _validate_appointment(branch, appointment_at)
        if err:
            return None, err
        service_date = timezone.localtime(appointment_at).date()
    else:
        now = timezone.localtime()
        if channel == QueueTicket.CHANNEL_ONLINE and not (open_hour() <= now.hour < close_hour()):
            return None, _(
                'The branch queue is open %(open)s:00–%(close)s:00. Book an appointment instead.'
            ) % {'open': f'{open_hour():02d}', 'close': f'{close_hour():02d}'}
        service_date = timezone.localdate()

    existing = QueueTicket.objects.filter(
        branch=branch, service_date=service_date, phone_number=phone,
        status__in=QueueTicket.OPEN_STATUSES,
    ).first()
    if existing:
        return existing, ''

    with transaction.atomic():
        number = _next_number(branch, service_date)
        ticket = QueueTicket.objects.create(
            branch=branch,
            service_date=service_date,
            number=number,
            channel=channel,
            status=QueueTicket.STATUS_BOOKED if appointment_at else QueueTicket.STATUS_WAITING,
            customer_name=name[:255],
            phone_number=phone[:15],
            customer_number=(customer_number or '').strip()[:40],
            category=category,
            note=(note or '').strip()[:255],
            language=normalise(language) if language else default_language(),
            appointment_at=appointment_at,
            checked_in_at=None if appointment_at else timezone.now(),
            created_by=user if getattr(user, 'is_authenticated', False) else None,
        )
    if ticket.customer_number:
        try:
            check_eligibility(ticket)
        except Exception:
            logger.exception('Eligibility check failed for ticket %s', ticket.pk)

    with customer_language(ticket.language):
        if appointment_at:
            when = timezone.localtime(appointment_at).strftime('%d/%m %H:%M')
            _sms(ticket, _(
                'DECSI %(branch)s: appointment %(code)s booked for %(when)s. '
                'Please arrive 10 minutes early. Track or cancel: %(url)s'
            ) % {'branch': branch.name, 'code': ticket.ticket_code, 'when': when, 'url': _status_url(ticket)})
        else:
            wait = estimated_wait_minutes(ticket)
            ahead = max(0, position(ticket) - 1)
            _sms(ticket, _(
                'DECSI %(branch)s: your ticket is %(code)s. %(ahead)s ahead of you, '
                'about %(wait)s min. Track: %(url)s'
            ) % {'branch': branch.name, 'code': ticket.ticket_code, 'ahead': ahead, 'wait': wait or 0,
                 'url': _status_url(ticket)})
    return ticket, ''


def check_in(ticket: QueueTicket) -> Tuple[bool, str]:
    if ticket.status != QueueTicket.STATUS_BOOKED:
        return False, 'Only booked appointments can be checked in.'
    if ticket.service_date != timezone.localdate():
        return False, 'This appointment is for another day.'
    ticket.status = QueueTicket.STATUS_WAITING
    # The real arrival time: waiting time counts from here, never from before they came.
    ticket.checked_in_at = timezone.now()
    # Customers who arrive late for their appointment keep their booked place in line.
    if ticket.appointment_at and ticket.checked_in_at > ticket.appointment_at and not ticket.line_at:
        ticket.line_at = ticket.appointment_at
    ticket.save(update_fields=['status', 'checked_in_at', 'line_at'])
    return True, f'{ticket.ticket_code} checked in.'


# --------------------------------------------------------------------------- desk actions

def _notify_near_turn(branch, service_date: date) -> None:
    for idx, t in enumerate(waiting_line(branch, service_date)[:2], start=1):
        if t.near_turn_notified:
            continue
        with customer_language(t.language):
            _sms(t, _('DECSI %(branch)s: ticket %(code)s, you are number %(n)s in line. Please be ready.') % {
                'branch': branch.name, 'code': t.ticket_code, 'n': idx,
            })
        t.near_turn_notified = True
        t.save(update_fields=['near_turn_notified'])


def call_ticket(ticket: QueueTicket, user, *, desk: str = '') -> Tuple[bool, str]:
    if ticket.status not in (QueueTicket.STATUS_WAITING, QueueTicket.STATUS_CALLED):
        return False, 'This customer is not waiting.'
    ticket.status = QueueTicket.STATUS_CALLED
    ticket.called_at = timezone.now()
    ticket.served_by = user
    ticket.desk = (desk or ticket.desk or '').strip()[:40]
    ticket.save(update_fields=['status', 'called_at', 'served_by', 'desk'])
    with customer_language(ticket.language):
        fields = {'branch': ticket.branch.name, 'code': ticket.ticket_code, 'desk': ticket.desk}
        if ticket.desk:
            msg = _('DECSI %(branch)s: ticket %(code)s, please come to the loan desk at %(desk)s now.') % fields
        else:
            msg = _('DECSI %(branch)s: ticket %(code)s, please come to the loan desk now.') % fields
        _sms(ticket, msg)
    _notify_near_turn(ticket.branch, ticket.service_date)
    return True, f'Called {ticket.ticket_code} ({ticket.customer_name}).'


def call_next(branch, user, *, desk: str = '') -> Tuple[Optional[QueueTicket], str]:
    ticket = waiting_line(branch).first()
    if not ticket:
        return None, 'Nobody is waiting.'
    ok, msg = call_ticket(ticket, user, desk=desk)
    return (ticket if ok else None), msg


def start_serving(ticket: QueueTicket, user) -> Tuple[bool, str]:
    if ticket.status not in (QueueTicket.STATUS_CALLED, QueueTicket.STATUS_WAITING):
        return False, 'Call the customer first.'
    now = timezone.now()
    if not ticket.called_at:
        ticket.called_at = now
    ticket.status = QueueTicket.STATUS_SERVING
    ticket.served_at = now
    ticket.served_by = user
    ticket.save(update_fields=['status', 'called_at', 'served_at', 'served_by'])
    return True, f'Serving {ticket.ticket_code}.'


def complete_ticket(ticket: QueueTicket, *, outcome: str, loan_request=None) -> Tuple[bool, str]:
    if outcome not in dict(QueueTicket.OUTCOME_CHOICES):
        return False, 'Choose an outcome.'
    if ticket.status not in (QueueTicket.STATUS_CALLED, QueueTicket.STATUS_SERVING):
        return False, 'Only a customer at the desk can be marked done.'
    now = timezone.now()
    ticket.served_at = ticket.served_at or ticket.called_at or now
    ticket.status = QueueTicket.STATUS_DONE
    ticket.outcome = outcome
    ticket.completed_at = now
    if loan_request is not None:
        ticket.loan_request = loan_request
    ticket.save(update_fields=['status', 'outcome', 'completed_at', 'served_at', 'loan_request'])
    return True, f'{ticket.ticket_code} done.'


NO_SHOW_REASONS = [
    'Did not come when called',
    'Left before being called',
    'Missed the appointment',
    'Phone unreachable',
]


def mark_no_show(ticket: QueueTicket, *, reason: str = '', user=None) -> Tuple[bool, str]:
    if ticket.status not in (QueueTicket.STATUS_BOOKED, QueueTicket.STATUS_WAITING, QueueTicket.STATUS_CALLED):
        return False, 'Only waiting or called customers can be marked as no-show.'
    reason = (reason or '').strip()
    if not reason:
        return False, 'Give a reason for the no-show (e.g. did not come when called).'
    pos = position(ticket) or None
    ticket.status = QueueTicket.STATUS_NO_SHOW
    ticket.completed_at = timezone.now()
    ticket.no_show_reason = reason[:160]
    ticket.save(update_fields=['status', 'completed_at', 'no_show_reason'])
    log_event(ticket, QueueTicketEvent.NO_SHOW, user, reason=reason, from_position=pos)
    return True, f'{ticket.ticket_code} marked as no-show.'


def cancel_ticket(ticket: QueueTicket, *, by_customer: bool = False, user=None) -> Tuple[bool, str]:
    if not ticket.is_open or ticket.status == QueueTicket.STATUS_SERVING:
        return False, _('This ticket can no longer be cancelled.')
    log_event(
        ticket, QueueTicketEvent.CANCELLED, None if by_customer else user,
        reason='Cancelled by the customer' if by_customer else '', from_position=position(ticket) or None,
    )
    ticket.status = QueueTicket.STATUS_CANCELLED
    ticket.completed_at = timezone.now()
    ticket.save(update_fields=['status', 'completed_at'])
    if by_customer:
        return True, _('Your ticket is cancelled.')
    return True, f'{ticket.ticket_code} cancelled.'


def set_priority(ticket: QueueTicket, *, on: bool, reason: str = '', user=None) -> Tuple[bool, str]:
    if on and not (reason or '').strip():
        return False, 'Give a reason to prioritize (e.g. elderly, disability, repeat good customer).'
    before = position(ticket) or None
    ticket.priority = on
    ticket.priority_reason = (reason or '').strip()[:160] if on else ''
    ticket.save(update_fields=['priority', 'priority_reason'])
    log_event(
        ticket, QueueTicketEvent.PRIORITY_ON if on else QueueTicketEvent.PRIORITY_OFF, user,
        reason=reason if on else '', from_position=before, to_position=position(ticket) or None,
    )
    return True, f'{ticket.ticket_code} {"moved to the front" if on else "back in normal order"}.'


def return_to_line(ticket: QueueTicket, user=None) -> Tuple[bool, str]:
    """Called customer stepped away: put them back where they were."""
    if ticket.status != QueueTicket.STATUS_CALLED:
        return False, 'Only a called customer can go back to the line.'
    ticket.status = QueueTicket.STATUS_WAITING
    ticket.save(update_fields=['status'])
    log_event(ticket, QueueTicketEvent.RETURNED, user, to_position=position(ticket) or None)
    return True, f'{ticket.ticket_code} is back in the line.'


# --------------------------------------------------------------------------- eligibility

def check_eligibility(ticket: QueueTicket) -> str:
    """Pre-check from core banking (customer profile) and the hub's own loan history.

    fast_track — existing customer with a disbursed loan and no problems
    advisory   — arrears, watchlist, recent decline or a file already in progress
    existing   — found in core banking / hub, no disbursed loan yet
    new        — not found
    """
    from loans.models import LoanRequest
    from loans.services.adopay import normalize_phone

    reasons: List[str] = []
    detail: Dict[str, Any] = {}
    cn = (ticket.customer_number or '').strip()
    profile = None
    if cn:
        try:
            from loans.services.customer import fetch_customer_by_number

            profile = fetch_customer_by_number(cn)
        except Exception:
            logger.exception('CBS lookup failed for queue ticket %s', ticket.pk)
            detail['cbs_error'] = True
    detail['cbs_found'] = bool(profile)
    if profile:
        detail['cbs_rating'] = str(profile.get('customer_status') or '')[:60]
        detail['cbs_name'] = str(profile.get('name') or '')[:120]
        if (profile.get('provider') or '').startswith('mock'):
            detail['cbs_demo'] = True
        reasons.append('Found in core banking' + (f" (rating {detail['cbs_rating']})" if detail['cbs_rating'] else ''))

    msisdn = normalize_phone(ticket.phone_number)
    local = '0' + msisdn[3:] if msisdn else ticket.phone_number
    match = Q(phone_number__in={ticket.phone_number, local, msisdn} - {''})
    if cn:
        match |= Q(customer_number=cn)
    history = LoanRequest.objects.filter(match)
    disbursed = history.filter(disbursement_status__in=[
        LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL,
    ])
    in_arrears = disbursed.exclude(arrears_status__in=['', LoanRequest.ARREARS_CURRENT])
    watch = history.filter(watchlist=True)
    recent_decline = history.filter(
        committee_status=LoanRequest.COMMITTEE_DECLINED,
        committee_decided_at__gte=timezone.now() - timedelta(days=180),
    )
    in_progress = history.exclude(status='Rejected').exclude(
        committee_status=LoanRequest.COMMITTEE_DECLINED,
    ).exclude(disbursement_status__in=[LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL])

    detail.update({
        'prior_loans': history.count(),
        'disbursed_loans': disbursed.count(),
        'in_arrears': in_arrears.count(),
        'watchlist': watch.count(),
        'recent_declines': recent_decline.count(),
        'in_progress': in_progress.count(),
    })
    if detail['in_arrears']:
        reasons.append(f"{detail['in_arrears']} loan(s) in arrears")
    if detail['watchlist']:
        reasons.append('On the watchlist')
    if detail['recent_declines']:
        reasons.append('Declined by committee in the last 6 months')
    if detail['in_progress']:
        reasons.append(f"{detail['in_progress']} loan file(s) already in progress")
    if detail['disbursed_loans'] and not detail['in_arrears']:
        reasons.append(f"{detail['disbursed_loans']} earlier loan(s) repaid / current")

    if detail['in_arrears'] or detail['watchlist'] or detail['recent_declines'] or detail['in_progress']:
        flag = QueueTicket.ELIG_ADVISORY
    elif detail['disbursed_loans']:
        flag = QueueTicket.ELIG_FAST_TRACK
    elif detail['cbs_found'] or detail['prior_loans']:
        flag = QueueTicket.ELIG_EXISTING
    else:
        flag = QueueTicket.ELIG_NEW
        reasons.append('Not found in core banking or earlier loans')
    detail['reasons'] = reasons
    ticket.eligibility = flag
    ticket.eligibility_detail = detail
    ticket.eligibility_checked_at = timezone.now()
    ticket.save(update_fields=['eligibility', 'eligibility_detail', 'eligibility_checked_at'])
    return flag


# --------------------------------------------------------------------------- reporting

def _avg_minutes(qs, start_field: str, end_field: str) -> Optional[int]:
    vals = [
        (end - start).total_seconds() / 60
        for start, end in qs.filter(**{f'{start_field}__isnull': False, f'{end_field}__isnull': False})
        .values_list(start_field, end_field)
        if end >= start
    ]
    return int(round(sum(vals) / len(vals))) if vals else None


def summary(branches, date_from: date, date_to: date) -> Dict[str, Any]:
    qs = QueueTicket.objects.filter(branch__in=branches, service_date__gte=date_from, service_date__lte=date_to)
    by_status = dict(qs.values_list('status').annotate(n=Count('id')))
    by_outcome = dict(qs.exclude(outcome='').values_list('outcome').annotate(n=Count('id')))
    by_type = list(
        qs.values('category__name').annotate(n=Count('id')).order_by('-n')
    )
    by_channel = dict(qs.values_list('channel').annotate(n=Count('id')))
    by_branch = list(qs.values('branch__name').annotate(n=Count('id')).order_by('-n'))
    no_show_reasons = list(
        qs.filter(status=QueueTicket.STATUS_NO_SHOW)
        .values('no_show_reason').annotate(n=Count('id')).order_by('-n')
    )
    total = qs.count()
    return {
        'total': total,
        'served': by_status.get(QueueTicket.STATUS_DONE, 0),
        'no_show': by_status.get(QueueTicket.STATUS_NO_SHOW, 0),
        'cancelled': by_status.get(QueueTicket.STATUS_CANCELLED, 0),
        'waiting': by_status.get(QueueTicket.STATUS_WAITING, 0),
        'loans_started': by_outcome.get(QueueTicket.OUTCOME_LOAN_STARTED, 0),
        'avg_wait': _avg_minutes(qs, 'checked_in_at', 'called_at'),
        'avg_service': _avg_minutes(qs, 'served_at', 'completed_at'),
        'by_outcome': by_outcome,
        'by_type': by_type,
        'by_channel': by_channel,
        'by_branch': by_branch,
        'no_show_reasons': no_show_reasons,
    }


def events_for_report(branches, date_from: date, date_to: date, limit: int = 200):
    return (
        QueueTicketEvent.objects
        .filter(ticket__branch__in=branches, ticket__service_date__gte=date_from,
                ticket__service_date__lte=date_to)
        .select_related('ticket', 'ticket__branch', 'user')[:limit]
    )


def tickets_for_export(branches, date_from: date, date_to: date):
    return (
        QueueTicket.objects
        .filter(branch__in=branches, service_date__gte=date_from, service_date__lte=date_to)
        .select_related('branch', 'category', 'served_by', 'loan_request')
        .prefetch_related('events__user')
        .order_by('service_date', 'branch__name', 'number')
    )
