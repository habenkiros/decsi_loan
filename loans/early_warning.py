"""Early warning for loans that are still current.

Every disbursed loan that is current or less than 30 days past due is checked hourly (and after each
CBS file and each monitoring visit) against signals that a loan may fall behind. Each signal adds
points (Settings → Early warning policy); the score gives a band — Watch, Concern, High — with a
suggested action and a deadline. Band changes are kept so the results report can show which
warnings came true.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Max, Q
from django.utils import timezone

from loans.models import (
    EW_BAND_CHOICES, EW_BAND_CONCERN, EW_BAND_HIGH, EW_BAND_NONE, EW_BAND_ORDER, EW_BAND_WATCH,
)

logger = logging.getLogger(__name__)

BAND_LABELS = dict(EW_BAND_CHOICES)
SIGNALS = (
    ('short_payment', 'Payment smaller than the instalment'),
    ('later_payments', 'Payments coming later each month'),
    ('no_payment_since_due', 'No payment since the last due date'),
    ('recent_late', 'Was late recently'),
    ('visit_overdue', 'Monitoring visit overdue'),
    ('visit_problems', 'Last visit found problems'),
    ('covenant_overdue', 'Covenant past its due date'),
    ('collateral_down', 'Collateral value down or insurance lapsed'),
    ('broken_promise', 'Broken promise to pay'),
    ('related_overdue', "Customer's or guarantor's other loans overdue"),
    ('peer_deterioration', 'Loans in the same branch and sector going bad'),
)
SIGNAL_LABELS = dict(SIGNALS)
POLICY_ROLES = {'admin', 'superadmin', 'credit_head', 'risk_compliance'}
AREA_DIGEST_ROLES = {'risk_compliance', 'credit_head', 'district_manager'}
ACTION_KINDS = ('call', 'visit', 'bm_review')
OVERDUE_ARREARS = ('dpd_60', 'dpd_90', 'npl')  # 31+ days


def get_policy():
    from loans.models import EarlyWarningPolicy

    return EarlyWarningPolicy.objects.first() or EarlyWarningPolicy.objects.create()


def can_edit_policy(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'role', '') in POLICY_ROLES))


def band_rank(band: str) -> int:
    try:
        return EW_BAND_ORDER.index(band or '')
    except ValueError:
        return 0


def _has(obj, attr) -> bool:
    try:
        return getattr(obj, attr) is not None
    except Exception:
        return False


# ---------------------------------------------------------------- which loans

def current_loans_queryset(base=None):
    """Loans on the book that are current or under 30 days past due (not written off)."""
    from loans.models import LoanRequest
    from loans.provisioning import book_queryset

    qs = book_queryset(base).exclude(writeoff_status=LoanRequest.WRITEOFF_APPROVED)
    with_cbs = Q(cbs_position__days_past_due__isnull=False) & Q(cbs_position__days_past_due__lt=30)
    without = Q(cbs_position__days_past_due__isnull=True) & (
        Q(arrears_status__in=('', 'current', 'dpd_30')) | Q(arrears_status__isnull=True))
    return qs.filter(with_cbs | without).exclude(cbs_position__cbs_status='written_off')


# ---------------------------------------------------------------- data helpers

def schedule(loan) -> List[Tuple[date, Optional[Decimal]]]:
    from loans.models import AppraisalAmortizationEntry

    rows = (AppraisalAmortizationEntry.objects.filter(appraisal__loan_request=loan, payment_date__isnull=False)
            .order_by('payment_date').values_list('payment_date', 'payment_amount'))
    return [(d, a) for d, a in rows]


def last_due(sched, today: date):
    """Latest instalment whose due date has passed (an instalment due today is not late yet)."""
    due = [(d, a) for d, a in sched if d < today]
    return due[-1] if due else None


def payment_dates(loan) -> List[date]:
    """Distinct last-payment dates seen across the CBS files, oldest first."""
    from loans.models import CbsLoanSnapshot

    seen = (CbsLoanSnapshot.objects.filter(loan_request=loan, last_payment_date__isnull=False)
            .order_by().values_list('last_payment_date', flat=True).distinct())
    return sorted(set(seen))


def _days_past_due(loan) -> Optional[int]:
    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    return pos.days_past_due if pos is not None else None


def _loan_overdue(other, min_days: int) -> bool:
    pos = other.cbs_position if _has(other, 'cbs_position') else None
    if pos is not None and pos.days_past_due is not None:
        return pos.days_past_due >= min_days
    return (other.arrears_status or '') in OVERDUE_ARREARS


# ---------------------------------------------------------------- signals

def evaluate(loan, *, today: Optional[date] = None, policy=None, peer_cache=None) -> Dict[str, Any]:
    """Signals, score and band for one loan (does not save)."""
    from loans.models import (
        AppraisalCondition, CbsLoanSnapshot, LoanArrearsEvent, LoanMonitoringVisit, PromiseToPay,
    )

    today = today or timezone.localdate()
    policy = policy or get_policy()
    signals: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []

    def hit(code, detail):
        pts = policy.points_for(code)
        if pts > 0:
            signals.append({'code': code, 'label': SIGNAL_LABELS[code], 'points': pts, 'detail': detail})

    def skip(code, why):
        skipped.append({'code': code, 'label': SIGNAL_LABELS[code], 'why': why})

    pos = loan.cbs_position if _has(loan, 'cbs_position') else None
    sched = schedule(loan)
    due = last_due(sched, today)

    # 1–3: payments against the schedule
    if not sched:
        for code in ('short_payment', 'later_payments', 'no_payment_since_due'):
            skip(code, 'No repayment schedule on the appraisal.')
    elif pos is None:
        for code in ('short_payment', 'later_payments', 'no_payment_since_due'):
            skip(code, 'No CBS figures yet.')
    else:
        instalment = due[1] if due else (sched[0][1] if sched else None)
        if pos.last_payment_amount is None or not instalment:
            skip('short_payment', 'No last payment amount in the CBS file.' if pos.last_payment_amount is None
                 else 'No instalment amount on the schedule.')
        else:
            need = Decimal(instalment) * Decimal(policy.short_payment_percent) / 100
            if Decimal(pos.last_payment_amount) < need:
                hit('short_payment', f'Last payment ETB {pos.last_payment_amount:,.0f} against an instalment of '
                                     f'ETB {Decimal(instalment):,.0f}.')
        paid = payment_dates(loan)
        if len(paid) < 3:
            skip('later_payments', 'Fewer than three payments seen in the CBS files.')
        else:
            def lateness(p):
                before = [d for d, _ in sched if d <= p]
                return (p - before[-1]).days if before else 0
            l1, l2, l3 = (lateness(p) for p in paid[-3:])
            if l1 < l2 < l3 and l3 > 0:
                hit('later_payments', f'Last three payments {l1}, {l2} and {l3} days after the due date.')
        if due is None:
            skip('no_payment_since_due', 'No instalment due yet.')
        elif pos.last_payment_date is None or pos.last_payment_date < due[0]:
            last = f'last payment {pos.last_payment_date:%d %b %Y}' if pos.last_payment_date else 'no payment yet'
            hit('no_payment_since_due', f'Instalment due {due[0]:%d %b %Y}; {last}.')

    # 4: late recently
    since = today - timedelta(days=policy.recent_late_days)
    if pos is not None:
        late = CbsLoanSnapshot.objects.filter(loan_request=loan, as_of_date__gte=since, days_past_due__gte=1)
        worst = late.aggregate(m=Max('days_past_due'))['m']
        if worst or (pos.days_past_due or 0) >= 1:
            worst = max(worst or 0, pos.days_past_due or 0)
            hit('recent_late', f'Up to {worst} days past due in the last {policy.recent_late_days} days.')
    else:
        late = LoanArrearsEvent.objects.filter(loan_request=loan, changed_at__date__gte=since,
                                               to_status='dpd_30').exists()
        if late or loan.arrears_status == 'dpd_30':
            hit('recent_late', f'1–30 days past due in the last {policy.recent_late_days} days (Loan Hub record).')

    # 5–6: monitoring visits
    visit = LoanMonitoringVisit.objects.filter(loan_request=loan).order_by('-visited_at', '-id').first()
    start = visit.visited_at if visit else (timezone.localdate(loan.disbursed_at) if loan.disbursed_at else None)
    if start and (today - start).days > policy.visit_every_days:
        hit('visit_overdue', (f'Last visit {start:%d %b %Y}' if visit else f'No visit since disbursement on '
                              f'{start:%d %b %Y}') + f' (every {policy.visit_every_days} days).')
    if visit and visit.problems_found:
        hit('visit_problems', f'Visit on {visit.visited_at:%d %b %Y}: {visit.problem_note or visit.notes[:120]}')

    # 7: covenants
    late_cov = AppraisalCondition.objects.filter(
        appraisal__loan_request=loan, condition_type=AppraisalCondition.TYPE_COVENANT,
        due_date__lt=today).exclude(fulfilled=True).order_by('due_date')
    if late_cov.exists():
        c = late_cov.first()
        n = late_cov.count()
        hit('covenant_overdue', f'{n} covenant{"s" if n > 1 else ""} not met, the oldest due {c.due_date:%d %b %Y}.')

    # 8: collateral
    try:
        from collateral.aftercare import current_assets
        assets = current_assets(loan, today=today)
    except Exception:
        assets = []
        skip('collateral_down', 'Collateral values could not be read.')
    if assets:
        orig = sum((Decimal(a.original_value or 0) for a in assets), Decimal('0'))
        cur = sum((Decimal(a.current_value or 0) for a in assets), Decimal('0'))
        notes = []
        if orig > 0 and cur < orig * (1 - Decimal(policy.collateral_drop_percent) / 100):
            notes.append(f'value down {((orig - cur) / orig * 100):.0f}% (ETB {orig:,.0f} → {cur:,.0f})')
        lapsed = [a.label for a in assets if a.insurance is not None and a.insurance.end_date < today]
        if lapsed:
            notes.append('insurance lapsed on ' + ', '.join(lapsed[:3]))
        if notes:
            hit('collateral_down', 'Collateral ' + '; '.join(notes) + '.')

    # 9: broken promises
    months_ago = today - timedelta(days=int(policy.promise_months) * 30)
    broken = PromiseToPay.objects.filter(loan_request=loan, status=PromiseToPay.STATUS_BROKEN,
                                         promised_date__gte=months_ago).count()
    if broken:
        hit('broken_promise', f'{broken} broken in the last {policy.promise_months} months.')

    # 10: related loans
    related = related_overdue(loan, policy)
    if related:
        hit('related_overdue', '; '.join(related[:3]) + '.')

    # 11: peers
    peer = peer_signal(loan, today, policy, peer_cache)
    if peer:
        hit('peer_deterioration', peer)

    score = sum(s['points'] for s in signals)
    return {'score': score, 'band': policy.band_for(score) if policy.enabled else EW_BAND_NONE,
            'signals': signals, 'skipped': skipped}


def related_overdue(loan, policy) -> List[str]:
    from loans.models import LoanGuarantor, LoanRequest
    from loans.repeat_loans import _booked_q, customer_q

    out = []
    booked = LoanRequest.objects.filter(_booked_q()).select_related('cbs_position')
    for other in booked.filter(customer_q(loan)).exclude(pk=loan.pk)[:20]:
        if _loan_overdue(other, policy.related_days_past_due):
            out.append(f'own loan {other.loan_request_id} overdue')
    for g in LoanGuarantor.objects.filter(loan_request=loan):
        q = Q()
        if (g.customer_number or '').strip():
            q = Q(customer_number__iexact=g.customer_number.strip())
        elif (g.phone_number or '').strip():
            q = Q(phone_number=g.phone_number.strip())
        else:
            continue
        for other in booked.filter(q).exclude(pk=loan.pk)[:10]:
            if _loan_overdue(other, policy.related_days_past_due):
                out.append(f'guarantor {g.full_name}: loan {other.loan_request_id} overdue')
    return out


def _sector(loan) -> str:
    info = loan.basic_info if _has(loan, 'basic_info') else None
    return (getattr(info, 'economic_sector', '') or '') if info else ''


def peer_signal(loan, today: date, policy, cache=None) -> str:
    """Share of the branch + sector book newly Substandard or worse in the last days."""
    from loans.models import LOAN_CLASS_ORDER, LoanClassEvent
    from loans.provisioning import book_queryset

    sector = _sector(loan)
    if not loan.branch_id or not sector:
        return ''
    key = (loan.branch_id, sector)
    if cache is not None and key in cache:
        return cache[key]
    peers = book_queryset().filter(branch_id=loan.branch_id, basic_info__economic_sector=sector)
    n = peers.count()
    text = ''
    if n >= policy.peer_min_loans:
        bad = LOAN_CLASS_ORDER[LOAN_CLASS_ORDER.index('substandard'):]
        went_bad = (LoanClassEvent.objects.filter(loan_request__in=peers.values('pk'), to_class__in=bad,
                                                  on_date__gte=today - timedelta(days=policy.peer_days))
                    .exclude(from_class__in=bad).values('loan_request').distinct().count())
        share = went_bad * 100 / n
        if share >= policy.peer_share_percent:
            text = (f'{went_bad} of {n} {sector} loans at {loan.branch.name} became Substandard or worse in the last '
                    f'{policy.peer_days} days ({share:.0f}%).')
    if cache is not None:
        cache[key] = text
    return text


# ---------------------------------------------------------------- save

def _last_action(loan):
    from loans.models import LoanCollectionAction

    return (LoanCollectionAction.objects.filter(loan_request=loan).order_by('-created_at')
            .values_list('created_at', flat=True).first())


def refresh(loan, *, today: Optional[date] = None, policy=None, peer_cache=None):
    from loans.models import EarlyWarning, EarlyWarningEvent

    today = today or timezone.localdate()
    policy = policy or get_policy()
    result = evaluate(loan, today=today, policy=policy, peer_cache=peer_cache)
    row = EarlyWarning.objects.filter(loan_request=loan).first() or EarlyWarning(loan_request=loan)
    before = row.band or ''
    row.score = result['score']
    row.band = result['band']
    row.signals = result['signals']
    row.skipped = result['skipped']
    row.last_action_at = _last_action(loan)
    _apply_band_change(row, before, today, policy)
    row.checked_at = timezone.now()
    row.save()
    if before != row.band:
        EarlyWarningEvent.objects.create(loan_request=loan, on_date=today, from_band=before, to_band=row.band,
                                         score=row.score, signals=[s['code'] for s in row.signals])
    return row


def _apply_band_change(row, before: str, today: date, policy) -> None:
    if not row.band:
        row.flagged_since = row.band_since = row.action_due = None
        return
    if not before:
        row.flagged_since = today
    if band_rank(row.band) > band_rank(before):
        row.band_since = today
        row.action_due = today + timedelta(days=policy.action_days(row.band))
    elif row.band != before:
        row.band_since = today
    # An action recorded since the band began answers the warning.
    if row.last_action_at and row.band_since and timezone.localdate(row.last_action_at) >= row.band_since:
        row.action_due = None


def leave(row, today: date, why: str = '') -> None:
    """The loan is no longer a current loan (overdue 30+, repaid, written off)."""
    from loans.models import EarlyWarningEvent

    if row.band:
        EarlyWarningEvent.objects.create(loan_request_id=row.loan_request_id, on_date=today, from_band=row.band,
                                         to_band=EW_BAND_NONE, score=0, signals=[why] if why else [])
    row.delete()


def refresh_all(*, today: Optional[date] = None) -> Dict[str, int]:
    from loans.models import EarlyWarning

    today = today or timezone.localdate()
    policy = get_policy()
    counts = {'loans': 0, 'flagged': 0, 'high': 0, 'failed': 0}
    qs = current_loans_queryset().select_related('cbs_position', 'branch', 'basic_info', 'collateral_aftercare')
    keep = set()
    cache: Dict = {}
    for loan in qs.iterator(chunk_size=200):
        keep.add(loan.pk)
        try:
            row = refresh(loan, today=today, policy=policy, peer_cache=cache)
        except Exception:
            counts['failed'] += 1
            logger.warning('early warning failed for loan %s', loan.pk, exc_info=True)
            continue
        counts['loans'] += 1
        counts['flagged'] += 1 if row.band else 0
        counts['high'] += 1 if row.band == EW_BAND_HIGH else 0
    for row in EarlyWarning.objects.exclude(loan_request_id__in=keep):
        leave(row, today, 'left: no longer a current loan')
    return counts


def refresh_loans(loan_ids) -> None:
    from loans.models import EarlyWarning, LoanRequest

    ids = list(loan_ids)
    current = current_loans_queryset(LoanRequest.objects.filter(pk__in=ids))
    keep = set()
    policy = get_policy()
    for loan in current:
        keep.add(loan.pk)
        try:
            refresh(loan, policy=policy)
        except Exception:
            logger.warning('early warning failed for loan %s', loan.pk, exc_info=True)
    for row in EarlyWarning.objects.filter(loan_request_id__in=ids).exclude(loan_request_id__in=keep):
        leave(row, timezone.localdate(), 'left: no longer a current loan')


def refresh_one(loan) -> None:
    try:
        refresh_loans([loan.pk])
    except Exception:
        logger.warning('early warning failed for loan %s', loan.pk, exc_info=True)


# ---------------------------------------------------------------- actions

def record_action(loan, user, *, kind: str, result: str = '', notes: str, lat=None, lon=None, accuracy=None):
    from loans.collections_followup import record_action as collections_record

    if kind not in ACTION_KINDS:
        raise ValueError('Choose a call, a visit or a Branch Manager review.')
    act = collections_record(loan, user, kind=kind, result=result, notes=notes, lat=lat, lon=lon, accuracy=accuracy)
    refresh_one(loan)
    return act


def ask_risk_downgrade(loan, user, note: str) -> int:
    from django.contrib.auth import get_user_model
    from django.urls import reverse

    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    if len((note or '').strip()) < 5:
        raise ValueError('Say why the loan should be downgraded (at least 5 characters).')
    people = list(get_user_model().objects.filter(role='risk_compliance', is_active=True))
    if not people:
        raise ValueError('No active Risk & Compliance user to ask.')
    notify_users(people, loan_request=loan, kind=LoanNotification.KIND_COLLECTIONS,
                 title=f'Downgrade asked: {loan.loan_request_id}',
                 message=f'{user.get_full_name() or user.username} asks for a downgrade of '
                         f'{loan.applicant_name}\'s loan (early warning). {note.strip()}',
                 url=reverse('monitoring_loan', args=[loan.pk]) + '#classification')
    return len(people)


# ---------------------------------------------------------------- lists

def list_queryset(user, *, band: str = '', overdue: str = '', signal: str = ''):
    from loans.models import EarlyWarning
    from loans.reporting import reporting_base_queryset

    scope = reporting_base_queryset(user).values('pk')
    qs = EarlyWarning.objects.filter(loan_request__in=scope).exclude(band='')
    if band in (EW_BAND_WATCH, EW_BAND_CONCERN, EW_BAND_HIGH):
        qs = qs.filter(band=band)
    if overdue == '1':
        qs = qs.filter(action_due__lt=timezone.localdate())
    rows = qs.select_related('loan_request', 'loan_request__branch', 'loan_request__assigned_loan_officer')
    rows = sorted(rows, key=lambda r: (-r.rank, -r.score, r.flagged_since or date.max))
    if signal in SIGNAL_LABELS:
        rows = [r for r in rows if any(s.get('code') == signal for s in r.signals)]
    return rows


def counts(user) -> Dict[str, int]:
    rows = list_queryset(user)
    today = timezone.localdate()
    return {
        'all': len(rows), 'high': sum(1 for r in rows if r.band == EW_BAND_HIGH),
        'concern': sum(1 for r in rows if r.band == EW_BAND_CONCERN),
        'watch': sum(1 for r in rows if r.band == EW_BAND_WATCH),
        'overdue': sum(1 for r in rows if r.action_due and r.action_due < today),
    }


# ---------------------------------------------------------------- results report

def _fell_behind(loan_id: int, start: date, end: date, min_days: int) -> bool:
    from loans.models import CbsLoanSnapshot, LoanArrearsEvent, LoanClassEvent

    if CbsLoanSnapshot.objects.filter(loan_request_id=loan_id, as_of_date__gte=start, as_of_date__lte=end,
                                      days_past_due__gte=min_days).exists():
        return True
    if LoanArrearsEvent.objects.filter(loan_request_id=loan_id, changed_at__date__gte=start,
                                       changed_at__date__lte=end, to_status__in=OVERDUE_ARREARS).exists():
        return True
    return LoanClassEvent.objects.filter(loan_request_id=loan_id, on_date__gte=start, on_date__lte=end,
                                         days_past_due__gte=min_days).exists()


def results(user, *, date_from: date, date_to: date) -> Dict[str, Any]:
    """Of loans flagged in the period, how many fell behind within the outcome window, vs the rest."""
    from loans.models import EarlyWarningEvent, LoanCollectionAction
    from loans.provisioning import book_queryset
    from loans.reporting import reporting_base_queryset

    policy = get_policy()
    window = policy.outcome_days
    min_days = policy.outcome_days_past_due
    scope = reporting_base_queryset(user)
    events = (EarlyWarningEvent.objects.filter(loan_request__in=scope.values('pk'), on_date__gte=date_from,
                                               on_date__lte=date_to)
              .exclude(to_band='').order_by('on_date', 'id'))
    first: Dict[int, Any] = {}
    worst: Dict[int, str] = {}
    codes: Dict[int, set] = defaultdict(set)
    for e in events:
        if band_rank(e.to_band) <= band_rank(e.from_band):
            continue
        first.setdefault(e.loan_request_id, e)
        if band_rank(e.to_band) > band_rank(worst.get(e.loan_request_id, '')):
            worst[e.loan_request_id] = e.to_band
        codes[e.loan_request_id].update(c for c in (e.signals or []) if c in SIGNAL_LABELS)

    by_band = {b: {'loans': 0, 'bad': 0} for b in (EW_BAND_WATCH, EW_BAND_CONCERN, EW_BAND_HIGH)}
    by_signal = {c: {'loans': 0, 'bad': 0} for c, _ in SIGNALS}
    responded = 0
    for lid, e in first.items():
        bad = _fell_behind(lid, e.on_date, e.on_date + timedelta(days=window), min_days)
        slot = by_band[worst[lid]]
        slot['loans'] += 1
        slot['bad'] += 1 if bad else 0
        for c in codes[lid]:
            by_signal[c]['loans'] += 1
            by_signal[c]['bad'] += 1 if bad else 0
        deadline = e.on_date + timedelta(days=policy.action_days(e.to_band))
        if LoanCollectionAction.objects.filter(loan_request_id=lid, created_at__date__gte=e.on_date,
                                               created_at__date__lte=deadline).exists():
            responded += 1

    # Loans on the book at the start of the period that were never flagged in it.
    start_dt = timezone.make_aware(datetime.combine(date_from, time.min))
    others = (book_queryset(scope).filter(disbursed_at__lt=start_dt).exclude(pk__in=list(first))
              .values_list('pk', flat=True))
    others = list(others[:2000])
    other_bad = sum(1 for lid in others if _fell_behind(lid, date_from, date_from + timedelta(days=window), min_days))

    def rate(slot):
        return round(slot['bad'] * 100 / slot['loans'], 1) if slot['loans'] else None

    flagged = len(first)
    flagged_bad = sum(v['bad'] for v in by_band.values())
    return {
        'date_from': date_from, 'date_to': date_to, 'window': window, 'min_days': min_days,
        'flagged': flagged, 'flagged_bad': flagged_bad,
        'flagged_rate': round(flagged_bad * 100 / flagged, 1) if flagged else None,
        'unflagged': len(others), 'unflagged_bad': other_bad,
        'unflagged_rate': round(other_bad * 100 / len(others), 1) if others else None,
        'bands': [{'band': b, 'label': BAND_LABELS[b], **v, 'rate': rate(v)} for b, v in by_band.items()],
        'signals': [{'code': c, 'label': SIGNAL_LABELS[c], **by_signal[c], 'rate': rate(by_signal[c]),
                     'points': policy.points_for(c)} for c, _ in SIGNALS],
        'responded': responded, 'response_rate': round(responded * 100 / flagged, 1) if flagged else None,
        'complete': date_to + timedelta(days=window) <= timezone.localdate(),
    }


def results_workbook(r: Dict[str, Any], scope_label: str):
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font

    from loans.reporting import _autosize, _write_header

    wb = Workbook()
    ws = wb.active
    ws.title = 'Summary'
    ws.append([f'Early warning results — {scope_label}'])
    ws['A1'].font = Font(bold=True, size=13)
    ws.append(['Flagged between', f"{r['date_from']:%d %b %Y}", f"{r['date_to']:%d %b %Y}"])
    ws.append(['Fell behind', f"{r['min_days']}+ days past due within {r['window']} days"])
    ws.append([])
    _write_header(ws, ['', 'Loans', 'Fell behind', 'Rate %'])
    ws.append(['Flagged', r['flagged'], r['flagged_bad'], r['flagged_rate']])
    ws.append(['Not flagged', r['unflagged'], r['unflagged_bad'], r['unflagged_rate']])
    for b in r['bands']:
        ws.append([f"Band: {b['label']}", b['loans'], b['bad'], b['rate']])
    ws.append([])
    ws.append(['Action recorded in time', r['responded'], '', r['response_rate']])
    _autosize(ws, max_width=50)
    ws = wb.create_sheet('By signal')
    _write_header(ws, ['Signal', 'Points', 'Loans flagged', 'Fell behind', 'Rate %'])
    for s in r['signals']:
        ws.append([s['label'], s['points'], s['loans'], s['bad'], s['rate']])
    _autosize(ws, max_width=60)
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


# ---------------------------------------------------------------- digest

def digest_summary(user, *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    from loans.models import EarlyWarning, EarlyWarningEvent
    from loans.reporting import reporting_base_queryset

    role = 'superadmin' if user.is_superuser else getattr(user, 'role', '')
    if role not in ('loan_officer', 'branch_manager') and role not in AREA_DIGEST_ROLES:
        return None
    try:
        today = today or timezone.localdate()
        scope = reporting_base_queryset(user).values('pk')
        if role in AREA_DIGEST_ROLES:
            high = EarlyWarning.objects.filter(loan_request__in=scope, band=EW_BAND_HIGH).count()
            return {'area_high': high} if high else None
        new_high = (EarlyWarningEvent.objects.filter(loan_request__in=scope, on_date=today - timedelta(days=1),
                                                     to_band=EW_BAND_HIGH).exclude(from_band=EW_BAND_HIGH)
                    .select_related('loan_request'))
        new_high = [{'loan': e.loan_request.loan_request_id, 'name': e.loan_request.applicant_name, 'score': e.score}
                    for e in new_high[:10]]
        overdue = EarlyWarning.objects.filter(loan_request__in=scope, action_due__lt=today).exclude(band='').count()
        if not new_high and not overdue:
            return None
        return {'new_high': new_high, 'overdue': overdue}
    except Exception:
        logger.warning('early warning digest failed for %s', getattr(user, 'pk', None), exc_info=True)
        return None
