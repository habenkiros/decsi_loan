"""Collections follow-up: stages from days past due, required actions with deadlines,
promises to pay checked against the CBS file, reminder SMS and the branch scoreboard.

Stages (thresholds in Settings → Collections policy):

* Reminder (1–30 days): a call or SMS within 3 days.
* Demand (31–60): a demand notice and a visit within 7 days.
* Escalated to Branch Manager (61–90): a Branch Manager visit or review within 7 days.
* Recovery (90+): a decision — workout, legal referral or write-off request — within 14 days.

Guarantors get one SMS per arrears episode once the loan is the policy's number of days
past due (30 by default); the officer and Branch Manager are told who was sent one.

An open promise to pay pauses the deadline. Money stays in CBS: whether a promise was kept
is read from the CBS figures (last payment, days past due).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from django.contrib.auth import get_user_model
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

POLICY_ROLES = {'admin', 'superadmin', 'credit_head'}
MAX_PROMISE_DAYS = 60
SMS_KINDS_FROM_ACTIONS = {'reminder', 'call'}


# ---------------------------------------------------------------- policy and helpers

def get_policy():
    from loans.models import CollectionsPolicy

    return CollectionsPolicy.objects.first() or CollectionsPolicy.objects.create()


def can_edit_policy(user) -> bool:
    return bool(getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in POLICY_ROLES)


def _booked():
    from loans.models import LoanRequest

    return LoanRequest.objects.filter(
        disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL))


ARREARS_TO_DAYS = {'current': 0, 'dpd_30': 1, 'dpd_60': 31, 'dpd_90': 61, 'npl': 91}


def days_past_due(loan) -> int:
    """From the CBS position when there is one, else a lower bound from the arrears status."""
    pos = getattr(loan, 'cbs_position', None) if _has_position(loan) else None
    if pos is not None:
        if pos.cbs_status == pos.STATUS_CLOSED:
            return 0
        if pos.days_past_due is not None:
            return pos.days_past_due
    return ARREARS_TO_DAYS.get(loan.arrears_status or 'current', 0)


def _has_position(loan) -> bool:
    from loans.models import CbsLoanPosition

    try:
        return loan.cbs_position is not None
    except CbsLoanPosition.DoesNotExist:
        return False


def _position(loan):
    return loan.cbs_position if _has_position(loan) else None


def stage_for(dpd: int, policy) -> str:
    from loans.models import LoanCollectionCase as C

    if dpd <= 0:
        return C.STAGE_CURRENT
    if dpd <= policy.reminder_max_days:
        return C.STAGE_REMINDER
    if dpd <= policy.demand_max_days:
        return C.STAGE_DEMAND
    if dpd <= policy.escalated_max_days:
        return C.STAGE_ESCALATED
    return C.STAGE_RECOVERY


def stage_days(stage: str, policy) -> int:
    return {
        'reminder': policy.reminder_action_days, 'demand': policy.demand_action_days,
        'escalated': policy.escalated_action_days, 'recovery': policy.recovery_action_days,
    }.get(stage, 0)


REQUIRED_TEXT = {
    'reminder': 'Call the borrower or send an SMS',
    'demand': 'Issue a demand notice and visit the borrower',
    'escalated': 'Branch Manager visit or review',
    'recovery': 'Decide: workout, legal referral or write-off request',
}


def _finished(loan) -> bool:
    from loans.models import LoanRequest

    if loan.writeoff_status == LoanRequest.WRITEOFF_APPROVED:
        return True  # written off: the recovery case follows it now
    pos = _position(loan)
    if pos is not None and pos.cbs_status == pos.STATUS_WRITTEN_OFF:
        return True
    try:
        care = loan.collateral_aftercare
    except Exception:
        care = None
    return bool(care is not None and (care.is_repaid or care.status in ('released', 'foreclosed')))


# ---------------------------------------------------------------- required actions

def missing_actions(loan, case) -> List[str]:
    """What the current stage still needs (empty = done)."""
    from loans.models import LoanCollectionAction as A, LoanRequest

    if case.stage == 'current' or case.stage_since is None:
        return []
    since = timezone.make_aware(datetime.combine(case.stage_since, datetime.min.time()))
    acts = loan.collection_actions.filter(created_at__gte=since)
    if case.stage == 'reminder':
        if acts.filter(kind__in=(A.KIND_CALL, A.KIND_REMINDER, A.KIND_VISIT)).exists():
            return []
        if loan.collection_sms.filter(created_at__gte=since, kind='overdue').exists():
            return []
        return ['a call or SMS']
    if case.stage == 'demand':
        out = []
        if not acts.filter(kind=A.KIND_DEMAND).exists():
            out.append('a demand notice')
        if not acts.filter(kind=A.KIND_VISIT).exists():
            out.append('a visit')
        return out
    if case.stage == 'escalated':
        if acts.filter(kind=A.KIND_BM_REVIEW).exists():
            return []
        if acts.filter(kind=A.KIND_VISIT, recorded_by__role='branch_manager').exists():
            return []
        return ['a Branch Manager visit or review']
    if case.stage == 'recovery':
        if loan.workout_status in (LoanRequest.WORKOUT_REQUESTED, LoanRequest.WORKOUT_APPROVED):
            return []
        if loan.writeoff_status in (LoanRequest.WRITEOFF_REQUESTED, LoanRequest.WRITEOFF_APPROVED):
            return []
        if acts.filter(kind=A.KIND_LEGAL).exists():
            return []
        return ['a decision (workout, legal referral or write-off request)']
    return []


def open_promise(loan):
    from loans.models import PromiseToPay

    return loan.promises_to_pay.filter(status=PromiseToPay.STATUS_OPEN).order_by('promised_date').first()


# ---------------------------------------------------------------- refresh

def case_for(loan):
    from loans.models import LoanCollectionCase

    case, _ = LoanCollectionCase.objects.get_or_create(loan_request=loan)
    return case


def refresh_case(loan, *, today: Optional[date] = None, policy=None, notify: bool = True):
    """Recompute stage, deadline and lateness for one loan. Returns the case."""
    from loans.models import LoanCollectionCase as C

    today = today or timezone.localdate()
    policy = policy or get_policy()
    case = case_for(loan)
    check_promises(loan, today=today, policy=policy, case=case)
    dpd = 0 if _finished(loan) else days_past_due(loan)
    stage = stage_for(dpd, policy)
    old_stage = case.stage
    if stage != old_stage or case.stage_since is None:
        if C.STAGE_RANK[stage] > C.STAGE_RANK.get(old_stage, 0):
            case.worse_on = today
        case.stage = stage
        case.stage_since = today
        case.late_alerted_on = None
    case.days_past_due = dpd
    if stage == C.STAGE_CURRENT:
        case.overdue_since = None
        case.guarantors_notified_on = None
    elif case.overdue_since is None:
        case.overdue_since = case.stage_since if old_stage != C.STAGE_CURRENT and case.stage_since else today
    if stage == C.STAGE_CURRENT:
        case.action_due_by = None
        case.action_done = True
        case.action_late = False
        case.paused_by_promise = False
    else:
        case.action_due_by = case.stage_since + timedelta(days=stage_days(stage, policy))
        case.action_done = not missing_actions(loan, case)
        promise = open_promise(loan)
        case.paused_by_promise = bool(promise and promise.promised_date >= today)
        case.action_late = (not case.action_done and not case.paused_by_promise and today > case.action_due_by)
    case.flagged = case.broken_promises >= policy.broken_promises_flag and stage != C.STAGE_CURRENT
    case.save()
    if notify and case.action_late and case.late_alerted_on is None:
        _alert(loan, f'Collections action late: {loan.loan_request_id}',
               f'{loan.applicant_name} ({case.get_stage_display()}, {dpd} days past due) still needs '
               f'{", ".join(missing_actions(loan, case))}. It was due by {case.action_due_by:%d %b %Y}.')
        case.late_alerted_on = today
        case.save(update_fields=['late_alerted_on'])
    return case


def loans_to_refresh():
    """Overdue loans, loans with a non-current case, and loans with an open promise."""
    from loans.models import LoanRequest

    return (_booked().filter(
        ~Q(arrears_status=LoanRequest.ARREARS_CURRENT)
        | Q(cbs_position__days_past_due__gt=0)
        | (Q(collection_case__isnull=False) & ~Q(collection_case__stage='current'))
        | Q(promises_to_pay__status='open'))
        .distinct().select_related('cbs_position', 'collateral_aftercare', 'branch', 'assigned_loan_officer'))


def refresh_all(*, today=None) -> Dict[str, int]:
    policy = get_policy()
    counts = {'loans': 0, 'late': 0}
    for loan in loans_to_refresh():
        try:
            case = refresh_case(loan, today=today, policy=policy)
        except Exception:
            logger.warning('collections refresh failed for loan %s', loan.pk, exc_info=True)
            continue
        counts['loans'] += 1
        counts['late'] += int(case.action_late)
    return counts


def refresh_loans(loan_ids: Iterable[int]) -> None:
    """After a CBS file: refresh these loans (and their promises), then send due SMS."""
    from loans.models import LoanRequest

    policy = get_policy()
    for loan in LoanRequest.objects.filter(pk__in=list(loan_ids)).select_related('cbs_position', 'branch'):
        try:
            refresh_case(loan, policy=policy)
        except Exception:
            logger.warning('collections refresh failed for loan %s', loan.pk, exc_info=True)


def _alert(loan, title: str, message: str, *, officer: bool = True) -> None:
    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    people = list(get_user_model().objects.filter(role='branch_manager', branch_id=loan.branch_id, is_active=True)) \
        if loan.branch_id else []
    if officer and loan.assigned_loan_officer_id:
        people.append(loan.assigned_loan_officer)
    try:
        notify_users(people, loan_request=loan, kind=LoanNotification.KIND_COLLECTIONS, title=title,
                     message=message, url=reverse('collections_loan', args=[loan.pk]))
    except Exception:
        logger.warning('collections alert failed for loan %s', loan.pk, exc_info=True)


# ---------------------------------------------------------------- promises

def make_promise(loan, user, *, amount: Decimal, promised_date: date, channel: str, note: str = ''):
    from loans.models import PromiseToPay

    today = timezone.localdate()
    if amount is None or amount <= 0:
        raise ValueError('Enter the amount the borrower promised to pay.')
    if promised_date < today:
        raise ValueError('The promised date cannot be in the past.')
    if promised_date > today + timedelta(days=MAX_PROMISE_DAYS):
        raise ValueError(f'A promise can be at most {MAX_PROMISE_DAYS} days ahead. Consider a workout instead.')
    if channel not in dict(PromiseToPay.CHANNEL_CHOICES):
        raise ValueError('Choose how the borrower was contacted.')
    if open_promise(loan) is not None:
        raise ValueError('This loan already has an open promise. Cancel it first, or wait for it to be checked.')
    p = PromiseToPay.objects.create(loan_request=loan, amount=amount, promised_date=promised_date,
                                    channel=channel, note=(note or '').strip(), made_by=user, made_on=today)
    refresh_case(loan, notify=False)
    try:
        send_sms(loan, 'promise_thanks', f'promise_thanks:{p.pk}', amount=p.amount, on=p.promised_date)
    except Exception:
        logger.warning('promise SMS failed for loan %s', loan.pk, exc_info=True)
    return p


def cancel_promise(promise, user, reason: str = '') -> None:
    from loans.models import PromiseToPay

    if promise.status != PromiseToPay.STATUS_OPEN:
        raise ValueError('Only an open promise can be cancelled.')
    promise.status = PromiseToPay.STATUS_CANCELLED
    promise.checked_at = timezone.now()
    who = (user.get_full_name() or user.username) if user else ''
    promise.check_note = f'Cancelled by {who}: {reason}'.strip()[:255]
    promise.save(update_fields=['status', 'checked_at', 'check_note'])
    refresh_case(promise.loan_request, notify=False)


def _payment_since(loan, since: date) -> Optional[Decimal]:
    """Largest CBS 'last payment' recorded on or after ``since`` (from the snapshots), if any."""
    from loans.models import CbsLoanSnapshot

    best = None
    for amt in (CbsLoanSnapshot.objects.filter(loan_request=loan, last_payment_date__gte=since,
                                               last_payment_amount__isnull=False)
                .values_list('last_payment_amount', flat=True)):
        best = amt if best is None or amt > best else best
    return best


def check_promises(loan, *, today=None, policy=None, case=None) -> None:
    """Kept as soon as CBS shows the payment (or the loan current); broken once a CBS file
    dated after the promised date shows neither."""
    from loans.models import PromiseToPay

    policy = policy or get_policy()
    pos = _position(loan)
    for p in loan.promises_to_pay.filter(status=PromiseToPay.STATUS_OPEN):
        paid = _payment_since(loan, p.made_on)
        need = p.amount * (Decimal(100 - policy.promise_tolerance_percent) / Decimal(100))
        kept_note = ''
        if paid is not None and paid >= need:
            kept_note = f'CBS shows a payment of ETB {paid:,.2f}.'
        elif pos is not None and pos.as_of_date >= p.made_on and pos.cbs_status == pos.STATUS_CLOSED:
            kept_note = 'CBS shows the loan closed.'
        elif (pos is not None and pos.as_of_date > p.made_on and pos.days_past_due == 0
              and pos.cbs_status == pos.STATUS_ACTIVE):
            kept_note = 'CBS shows the loan current again.'
        if kept_note:
            p.status = PromiseToPay.STATUS_KEPT
            p.check_note = kept_note
        elif pos is not None and pos.as_of_date > p.promised_date:
            p.status = PromiseToPay.STATUS_BROKEN
            p.check_note = (f'No payment of at least ETB {need:,.2f} in the CBS file of {pos.as_of_date:%d %b %Y}.'
                            + (f' Largest payment seen: ETB {paid:,.2f}.' if paid else ''))
        else:
            continue
        p.checked_at = timezone.now()
        p.save(update_fields=['status', 'check_note', 'checked_at'])
        if p.status == PromiseToPay.STATUS_BROKEN:
            case = case or case_for(loan)
            case.broken_promises += 1
            case.save(update_fields=['broken_promises'])
            _alert(loan, f'Promise broken: {loan.loan_request_id}',
                   f'{loan.applicant_name} promised ETB {p.amount:,.2f} by {p.promised_date:%d %b %Y}. {p.check_note}')


# ---------------------------------------------------------------- actions and SMS switch

def record_action(loan, user, *, kind: str, result: str = '', notes: str, lat=None, lon=None, accuracy=None):
    from loans.models import LoanCollectionAction as A

    if kind not in dict(A.KIND_CHOICES):
        raise ValueError('Choose an action type.')
    if result and result not in dict(A.RESULT_CHOICES):
        raise ValueError('Choose a result.')
    if len((notes or '').strip()) < 5:
        raise ValueError('Enter a note (at least 5 characters).')
    if kind == A.KIND_BM_REVIEW and not (getattr(user, 'role', '') == 'branch_manager' or user.is_superuser):
        raise ValueError('Only a Branch Manager records a Branch Manager review.')
    case = case_for(loan)
    act = A.objects.create(loan_request=loan, kind=kind, result=result, notes=notes.strip(), stage=case.stage,
                           gps_lat=lat, gps_lon=lon, gps_accuracy_m=accuracy, recorded_by=user)
    refresh_case(loan, notify=False)
    return act


def set_sms_off(loan, user, *, off: bool, reason: str = '') -> None:
    case = case_for(loan)
    if off and len((reason or '').strip()) < 3:
        raise ValueError('Say why SMS reminders are stopped (e.g. customer asked, legal case open).')
    case.sms_off = off
    case.sms_off_reason = (reason or '').strip()[:200] if off else ''
    case.save(update_fields=['sms_off', 'sms_off_reason', 'updated_at'])


# ---------------------------------------------------------------- SMS

class _Safe(dict):
    def __missing__(self, key):
        return ''


def sms_language(loan, policy) -> str:
    try:
        app = loan.online_application
        lang = getattr(app.applicant, 'preferred_language', '') if app else ''
    except Exception:
        lang = ''
    return lang if lang in ('en', 'ti') else policy.sms_default_language


def render_sms(kind: str, lang: str, policy, **ctx) -> str:
    from loans.models import DEFAULT_SMS_TEMPLATES

    tpl = ((policy.sms_templates or {}).get(kind) or {}).get(lang) or DEFAULT_SMS_TEMPLATES[kind].get(lang) \
        or DEFAULT_SMS_TEMPLATES[kind]['en']
    return tpl.format_map(_Safe(ctx)).strip()


def _money(v) -> str:
    return f'{Decimal(v):,.2f}' if v is not None else ''


def sms_window_open(policy, now=None) -> bool:
    now = timezone.localtime(now) if now else timezone.localtime()
    return policy.sms_quiet_start_hour <= now.hour < policy.sms_quiet_end_hour


def send_sms(loan, kind: str, key: str, *, amount=None, on: Optional[date] = None, days=None,
             now=None, policy=None) -> Optional[str]:
    """Send one reminder. Returns why it was not sent, or None when sent / logged."""
    from applicant_portal.notify import deliver_sms
    from loans.models import CollectionSms

    policy = policy or get_policy()
    if not policy.sms_enabled:
        return 'off'
    case = case_for(loan)
    if case.sms_off:
        return 'off for this loan'
    phone = (loan.phone_number or '').strip()
    if not phone:
        return 'no phone'
    if CollectionSms.objects.filter(key=key).exists():
        return 'already sent'
    if not sms_window_open(policy, now):
        return 'quiet hours'
    local_now = timezone.localtime(now) if now else timezone.localtime()
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if CollectionSms.objects.filter(phone=phone, created_at__gte=day_start).exists():
        return 'one per day'
    lang = sms_language(loan, policy)
    body = render_sms(kind, lang, policy, name=(loan.applicant_name or '').split(' ')[0] or loan.applicant_name,
                      amount=_money(amount), date=f'{on:%d/%m/%Y}' if on else '', days=days if days is not None else '',
                      branch=getattr(loan.branch, 'name', '') or 'DECSI', branch_phone=policy.sms_contact_phone,
                      loan=loan.loan_request_id)
    ok = deliver_sms(phone, body, subject=f'DECSI {kind}')
    CollectionSms.objects.create(loan_request=loan, kind=kind, key=key[:120], phone=phone, language=lang,
                                 body=body, sent=ok, created_at=now or timezone.now())
    return None


# ---------------------------------------------------------------- guarantors

def guarantor_sms_key(loan, guarantor, case) -> str:
    return f'guarantor_arrears:{loan.pk}:{guarantor.pk}:{case.overdue_since or ""}'


def send_guarantor_sms(loan, guarantor, case, *, now=None, policy=None) -> Optional[str]:
    """Tell one guarantor the loan is in arrears. Returns why it was not sent, or None when sent / logged."""
    from applicant_portal.notify import deliver_sms
    from loans.models import CollectionSms

    policy = policy or get_policy()
    if not (policy.sms_enabled and policy.guarantor_sms_enabled):
        return 'off'
    if case.sms_off:
        return 'off for this loan'
    phone = (guarantor.phone_number or '').strip()
    if not phone:
        return 'no phone'
    key = guarantor_sms_key(loan, guarantor, case)
    if CollectionSms.objects.filter(key=key).exists():
        return 'already sent'
    if not sms_window_open(policy, now):
        return 'quiet hours'
    local_now = timezone.localtime(now) if now else timezone.localtime()
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if CollectionSms.objects.filter(phone=phone, created_at__gte=day_start).exists():
        return 'one per day'
    pos = _position(loan)
    lang = policy.sms_default_language
    body = render_sms(CollectionSms.KIND_GUARANTOR_ARREARS, lang, policy,
                      name=(guarantor.full_name or '').split(' ')[0] or guarantor.full_name,
                      borrower=loan.applicant_name, days=case.days_past_due or '',
                      amount=_money(getattr(pos, 'overdue_amount', None)),
                      branch=getattr(loan.branch, 'name', '') or 'DECSI', branch_phone=policy.sms_contact_phone,
                      loan=loan.loan_request_id)
    ok = deliver_sms(phone, body, subject='DECSI guarantor notice')
    CollectionSms.objects.create(loan_request=loan, guarantor=guarantor, kind=CollectionSms.KIND_GUARANTOR_ARREARS,
                                 key=key[:120], phone=phone, language=lang, body=body, sent=ok,
                                 created_at=now or timezone.now())
    return None


def guarantor_notice_rows(loan, case=None) -> List[Dict[str, Any]]:
    """Each guarantor on the loan and whether they were told about the current arrears episode."""
    from loans.models import CollectionSms

    case = case or case_for(loan)
    rows = []
    for g in loan.guarantors.order_by('created_at', 'id'):
        last = (CollectionSms.objects.filter(guarantor=g, kind=CollectionSms.KIND_GUARANTOR_ARREARS)
                .order_by('-created_at').first())
        told = bool(last and case.overdue_since and last.key == guarantor_sms_key(loan, g, case))
        rows.append({'guarantor': g, 'last': last, 'told': told})
    return rows


def notify_guarantors(*, now=None, policy=None) -> int:
    """Hourly: tell guarantors once per arrears episode when days past due reach the policy limit."""
    from loans.models import LoanCollectionCase

    policy = policy or get_policy()
    if not (policy.sms_enabled and policy.guarantor_sms_enabled) or not sms_window_open(policy, now):
        return 0
    today = timezone.localdate(now) if now else timezone.localdate()
    sent = 0
    cases = (LoanCollectionCase.objects.exclude(stage='current')
             .filter(days_past_due__gte=max(1, policy.guarantor_sms_after_days), sms_off=False,
                     guarantors_notified_on__isnull=True, loan_request__guarantors__isnull=False)
             .distinct()
             .select_related('loan_request', 'loan_request__branch', 'loan_request__cbs_position',
                             'loan_request__assigned_loan_officer'))
    for case in cases:
        loan = case.loan_request
        if _finished(loan):
            continue
        guarantors = list(loan.guarantors.order_by('created_at', 'id'))
        pending = False
        told = []
        for g in guarantors:
            why = send_guarantor_sms(loan, g, case, now=now, policy=policy)
            if why is None:
                sent += 1
                told.append(g.full_name)
            elif why in ('quiet hours', 'one per day'):
                pending = True  # try again in a later run
        if pending:
            continue
        case.guarantors_notified_on = today
        case.save(update_fields=['guarantors_notified_on'])
        if told:
            _alert(loan, f'Guarantors told: {loan.loan_request_id}',
                   f'{loan.applicant_name} is {case.days_past_due} days past due. SMS sent to guarantor'
                   f'{"s" if len(told) > 1 else ""} {", ".join(told)}.')
    return sent


def _next_due(loan, today: date, horizon: int):
    from loans.models import AppraisalAmortizationEntry

    return (AppraisalAmortizationEntry.objects
            .filter(appraisal__loan_request=loan, payment_date__gte=today,
                    payment_date__lte=today + timedelta(days=horizon))
            .order_by('payment_date').first())


def send_due_sms(*, now=None) -> Dict[str, int]:
    """Hourly: due-soon, newly overdue, promise thanks and promise reminders."""
    from loans.models import LoanCollectionCase, PromiseToPay

    policy = get_policy()
    counts = {'sent': 0}
    if not policy.sms_enabled or not sms_window_open(policy, now):
        return counts
    today = timezone.localdate(now) if now else timezone.localdate()

    def go(loan, kind, key, **kw):
        if send_sms(loan, kind, key, now=now, policy=policy, **kw) is None:
            counts['sent'] += 1

    # Newly overdue or worse in the last 3 days (not every old case after an upgrade).
    for case in (LoanCollectionCase.objects.exclude(stage='current')
                 .filter(worse_on__gte=today - timedelta(days=3), sms_off=False)
                 .select_related('loan_request', 'loan_request__branch', 'loan_request__cbs_position')):
        loan = case.loan_request
        pos = _position(loan)
        go(loan, 'overdue', f'overdue:{loan.pk}:{case.stage}:{case.stage_since}',
           amount=getattr(pos, 'overdue_amount', None), days=case.days_past_due)
    # Guarantors: once per arrears episode, after the policy's days past due.
    counts['sent'] += notify_guarantors(now=now, policy=policy)
    # Promises: thanks (made in the last 2 days) and the day-before reminder.
    for p in (PromiseToPay.objects.filter(status=PromiseToPay.STATUS_OPEN)
              .select_related('loan_request', 'loan_request__branch')):
        if p.made_on >= today - timedelta(days=2):
            go(p.loan_request, 'promise_thanks', f'promise_thanks:{p.pk}', amount=p.amount, on=p.promised_date)
        if p.promised_date == today + timedelta(days=1):
            go(p.loan_request, 'promise_reminder', f'promise_reminder:{p.pk}', amount=p.amount, on=p.promised_date)
    # Payment due soon (from the repayment schedule) for loans not in arrears.
    horizon = policy.sms_days_before_due
    if horizon:
        from loans.models import AppraisalAmortizationEntry

        entries = (AppraisalAmortizationEntry.objects
                   .filter(payment_date__gte=today, payment_date__lte=today + timedelta(days=horizon),
                           appraisal__loan_request__in=_booked())
                   .select_related('appraisal__loan_request', 'appraisal__loan_request__branch'))
        for e in entries:
            loan = e.appraisal.loan_request
            if _finished(loan):
                continue
            go(loan, 'due_soon', f'due:{e.pk}', amount=e.payment_amount, on=e.payment_date)
    return counts


# ---------------------------------------------------------------- lists

@dataclass
class Row:
    loan: Any
    case: Any
    position: Any
    promise: Any
    missing: List[str] = field(default_factory=list)

    @property
    def required(self) -> str:
        return REQUIRED_TEXT.get(self.case.stage, '')

    @property
    def new_today(self) -> bool:
        return self.case.worse_on is not None and self.case.worse_on >= timezone.localdate() - timedelta(days=1)


def list_queryset(user, *, officer_id: Optional[int] = None, view: str = ''):
    """Overdue loans for 'My collections': own loans for officers, branch / scope for others."""
    from loans.book_ops import disbursed_loans_qs

    qs = disbursed_loans_qs(user).filter(collection_case__isnull=False).exclude(collection_case__stage='current')
    if getattr(user, 'role', '') == 'loan_officer':
        qs = qs.filter(assigned_loan_officer=user)
    elif officer_id:
        qs = qs.filter(assigned_loan_officer_id=officer_id)
    today = timezone.localdate()
    if view == 'new':
        qs = qs.filter(collection_case__worse_on__gte=today - timedelta(days=1))
    elif view == 'late':
        qs = qs.filter(collection_case__action_late=True)
    elif view == 'flagged':
        qs = qs.filter(collection_case__flagged=True)
    elif view == 'promises':
        qs = qs.filter(promises_to_pay__status='open').distinct()
    return (qs.select_related('collection_case', 'cbs_position', 'branch', 'assigned_loan_officer')
            .order_by('-collection_case__action_late', '-collection_case__days_past_due', 'id'))


def rows_for(loans) -> List[Row]:
    from loans.models import PromiseToPay

    loans = list(loans)
    promises = {}
    for p in PromiseToPay.objects.filter(loan_request__in=loans, status=PromiseToPay.STATUS_OPEN):
        promises.setdefault(p.loan_request_id, p)
    out = []
    for loan in loans:
        case = loan.collection_case
        out.append(Row(loan=loan, case=case, position=_position(loan), promise=promises.get(loan.pk),
                       missing=[] if case.action_done else missing_actions(loan, case)))
    return out


def list_counts(user, officer_id=None) -> Dict[str, int]:
    base = list_queryset(user, officer_id=officer_id)
    today = timezone.localdate()
    return {
        'all': base.count(),
        'new': base.filter(collection_case__worse_on__gte=today - timedelta(days=1)).count(),
        'late': base.filter(collection_case__action_late=True).count(),
        'flagged': base.filter(collection_case__flagged=True).count(),
        'promises': base.filter(promises_to_pay__status='open').distinct().count(),
    }


# ---------------------------------------------------------------- scoreboard

def _week_bounds(today: date, weeks_back: int = 0):
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks_back)
    return start, start + timedelta(days=7)


def scoreboard(user, *, today: Optional[date] = None, by: str = 'branch') -> Dict[str, Any]:
    """This week vs last week per branch (or officer) in the user's scope."""
    from loans.book_ops import disbursed_loans_qs
    from loans.models import LoanArrearsEvent, LoanCollectionCase, PromiseToPay

    today = today or timezone.localdate()
    scope = disbursed_loans_qs(user)
    if getattr(user, 'role', '') == 'loan_officer':
        scope = scope.filter(assigned_loan_officer=user)
    key = 'branch' if by == 'branch' else 'assigned_loan_officer'
    group = f'{key}_id'
    ids = [i for i in scope.order_by().values_list(group, flat=True).distinct() if i]
    if key == 'branch':
        from loans.models import Branch
        labels: Dict[Any, str] = {b.pk: b.name for b in Branch.objects.filter(pk__in=ids)}
    else:
        labels = {u.pk: (u.get_full_name() or u.username) for u in get_user_model().objects.filter(pk__in=ids)}

    def week(weeks_back):
        start, end = _week_bounds(today, weeks_back)
        s = timezone.make_aware(datetime.combine(start, datetime.min.time()))
        e = timezone.make_aware(datetime.combine(end, datetime.min.time()))
        ev = LoanArrearsEvent.objects.filter(loan_request__in=scope, changed_at__gte=s, changed_at__lt=e)
        stats: Dict[Any, Dict[str, int]] = {}

        def bump(k, name, n=1):
            stats.setdefault(k, {}).setdefault(name, 0)
            stats[k][name] += n

        for r in ev.filter(from_status='current').exclude(to_status='current').values(f'loan_request__{group}'):
            bump(r[f'loan_request__{group}'], 'new_overdue')
        for r in ev.filter(to_status='current').exclude(from_status='current').values(f'loan_request__{group}'):
            bump(r[f'loan_request__{group}'], 'cured')
        pr = PromiseToPay.objects.filter(loan_request__in=scope)
        for r in pr.filter(made_on__gte=start, made_on__lt=end).values(f'loan_request__{group}'):
            bump(r[f'loan_request__{group}'], 'promises')
        for r in pr.filter(status=PromiseToPay.STATUS_KEPT, checked_at__gte=s, checked_at__lt=e).values(
                f'loan_request__{group}'):
            bump(r[f'loan_request__{group}'], 'kept')
        for r in pr.filter(status=PromiseToPay.STATUS_BROKEN, checked_at__gte=s, checked_at__lt=e).values(
                f'loan_request__{group}'):
            bump(r[f'loan_request__{group}'], 'broken')
        return stats, start

    this, this_start = week(0)
    last, last_start = week(1)
    now_late = {}
    for r in (LoanCollectionCase.objects.filter(loan_request__in=scope, action_late=True)
              .values(f'loan_request__{group}')):
        now_late[r[f'loan_request__{group}']] = now_late.get(r[f'loan_request__{group}'], 0) + 1
    overdue_now = {}
    for r in (scope.filter(cbs_position__overdue_amount__gt=0).order_by().values(group)
              .annotate(v=Sum('cbs_position__overdue_amount'))):
        overdue_now[r[group]] = r['v']
    open_cases = {}
    for r in (LoanCollectionCase.objects.filter(loan_request__in=scope).exclude(stage='current')
              .values(f'loan_request__{group}')):
        open_cases[r[f'loan_request__{group}']] = open_cases.get(r[f'loan_request__{group}'], 0) + 1
    names = ('new_overdue', 'cured', 'promises', 'kept', 'broken')
    keys = set(this) | set(last) | set(now_late) | set(overdue_now) | set(open_cases)
    rows = []
    for k in keys:
        t, l_ = this.get(k, {}), last.get(k, {})
        rows.append({
            'label': labels.get(k, 'Not set'),
            'this': {n: t.get(n, 0) for n in names},
            'last': {n: l_.get(n, 0) for n in names},
            'late_now': now_late.get(k, 0),
            'open': open_cases.get(k, 0),
            'overdue_amount': overdue_now.get(k) or Decimal('0'),
        })
    rows.sort(key=lambda r: (-r['late_now'], -r['open'], r['label']))
    total = {
        'this': {n: sum(r['this'][n] for r in rows) for n in names},
        'last': {n: sum(r['last'][n] for r in rows) for n in names},
        'late_now': sum(r['late_now'] for r in rows),
        'open': sum(r['open'] for r in rows),
        'overdue_amount': sum((r['overdue_amount'] for r in rows), Decimal('0')),
    }
    return {'rows': rows, 'total': total, 'this_start': this_start, 'last_start': last_start, 'by': by}


# ---------------------------------------------------------------- digest

def digest_summary(user) -> Optional[Dict[str, int]]:
    """Collections lines for the daily digest (officers and Branch Managers)."""
    if getattr(user, 'role', '') not in ('loan_officer', 'branch_manager'):
        return None
    try:
        c = list_counts(user)
    except Exception:
        logger.warning('collections digest failed for %s', user.pk, exc_info=True)
        return None
    if not (c['late'] or c['new'] or c['flagged']):
        return None
    return c


# ---------------------------------------------------------------- demand notice

def demand_context(loan, user, policy=None) -> Dict[str, Any]:
    from loans.models import LoanRequest  # noqa: F401

    policy = policy or get_policy()
    pos = _position(loan)
    today = timezone.localdate()
    pay_by = today + timedelta(days=policy.demand_pay_days)
    branch = getattr(loan.branch, 'name', '') or ''
    amount = getattr(pos, 'overdue_amount', None)
    text = policy.demand_letter_text.format_map(_Safe(
        name=loan.applicant_name, days=days_past_due(loan), amount=_money(amount) or '—',
        branch=branch if branch.lower().endswith('branch') else f'{branch} Branch'.strip(),
        pay_by=f'{pay_by:%d %B %Y}', loan=loan.loan_request_id))
    return {
        'reference': f'DECSI/{branch[:12].upper().replace(" ", "")}/{loan.loan_request_id}/DN-'
                     f'{loan.collection_actions.filter(kind="demand").count() + 1}',
        'date': today, 'pay_by': pay_by, 'borrower': loan.applicant_name, 'phone': loan.phone_number,
        'loan_id': loan.loan_request_id, 'account': loan.cbs_loan_account, 'text': text,
        'amount': amount, 'total': getattr(pos, 'total_outstanding', None), 'days': days_past_due(loan),
        'as_of': getattr(pos, 'as_of_date', None),
        'branch_title': branch if branch.lower().endswith('branch') else f'{branch} Branch'.strip(),
        'signer': (user.get_full_name() or user.username) if user else '',
        'signer_role': user.get_role_display() if user and hasattr(user, 'get_role_display') else '',
    }


def demand_pdf(ctx: Dict[str, Any]) -> bytes:
    from io import BytesIO
    from xml.sax.saxutils import escape as esc

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.2 * cm, rightMargin=2.2 * cm, topMargin=2 * cm,
                            bottomMargin=2 * cm, title=f'Demand notice {ctx["reference"]}', author='DECSI')
    ss = getSampleStyleSheet()
    body = ParagraphStyle('body', parent=ss['BodyText'], fontSize=10.5, leading=15)
    small = ParagraphStyle('small', parent=body, fontSize=9, leading=12)
    head = ParagraphStyle('head', parent=ss['Title'], fontSize=14, leading=18, spaceAfter=2)
    figures = [
        ['Loan file', ctx['loan_id']], ['CBS loan account', ctx['account'] or '—'],
        ['Days past due', str(ctx['days'])],
        ['Overdue amount', f'ETB {_money(ctx["amount"])}' if ctx['amount'] is not None else '—'],
        ['Total outstanding', f'ETB {_money(ctx["total"])}' if ctx['total'] is not None else '—'],
        ['Figures as of', f'{ctx["as_of"]:%d %B %Y}' if ctx['as_of'] else '—'],
        ['Pay by', f'{ctx["pay_by"]:%d %B %Y}'],
    ]
    story = [
        Paragraph('Dedebit Credit and Saving Institution (DECSI)', head),
        Paragraph(esc(ctx['branch_title']), ParagraphStyle('c', parent=small, alignment=1)),
        Spacer(1, 0.5 * cm),
        Table([[Paragraph(f'<b>Ref:</b> {esc(ctx["reference"])}', small),
                Paragraph(f'<b>Date:</b> {ctx["date"]:%d %B %Y}', ParagraphStyle('r', parent=small, alignment=2))]],
              colWidths=[9 * cm, 7.6 * cm]),
        Spacer(1, 0.4 * cm),
        Paragraph(f'To: <b>{esc(ctx["borrower"])}</b>' + (f' · {esc(ctx["phone"])}' if ctx['phone'] else ''), body),
        Spacer(1, 0.4 * cm),
        Paragraph('<b>Subject: Demand for payment of overdue loan instalments</b>', body),
        Spacer(1, 0.3 * cm),
        Paragraph(esc(ctx['text']).replace('\n', '<br/>'), body),
        Spacer(1, 0.4 * cm),
        Table([[Paragraph(f'<b>{esc(a)}</b>', small), Paragraph(esc(b), small)] for a, b in figures],
              colWidths=[5 * cm, 8 * cm]),
        Spacer(1, 1.4 * cm),
        Paragraph('______________________________', body),
        Paragraph(esc(ctx['signer'] or 'Name: ______________________'), body),
        Paragraph(esc(f'{ctx["signer_role"]}, DECSI {ctx["branch_title"]}'), small),
        Paragraph('Signature and official stamp', small),
        Spacer(1, 0.8 * cm),
        Paragraph('Received by the borrower: ______________________  Date: ____________', small),
    ]
    doc.build(story)
    return buf.getvalue()
