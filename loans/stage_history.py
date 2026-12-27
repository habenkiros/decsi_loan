"""Loan stage history: fill it for older loans, and turn it into turnaround figures.

Live history is written by loans.loan_age.record_stage_change as loans move. Loans that
moved before the history existed are rebuilt from the dates the loan already keeps
(requested, intake reviewed, appraisal done, committee votes, legal, disbursed …) and
marked ``estimated``.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from django.db.models import Max
from django.utils import timezone

from loans.loan_age import ENGINEERING, _open_event, _close_event, stage_rules


# --------------------------------------------------------------------------- backfill
def _committee_spans(loan, start, end) -> List[tuple]:
    """Split the committee time by level, using the last vote cast at each level."""
    spans = []
    if not start:
        return spans
    last_votes = (
        loan.committee_votes.values('approval_level__key', 'approval_level__sequence_order')
        .annotate(last=Max('voted_at')).order_by('approval_level__sequence_order')
    )
    cur = start
    for row in last_votes:
        key, last = row['approval_level__key'], row['last']
        if not key or not last or last < cur:
            continue
        spans.append((f'committee:{key}', cur, last))
        cur = last
    if end and spans and end > spans[-1][2]:
        key, s, _ = spans[-1]
        spans[-1] = (key, s, end)
    return spans


def rebuild_from_dates(loan, *, now=None, rules=None) -> int:
    """Estimated history from the loan's own dates, for the time before its first recorded stay.

    Safe to run again: it only fills time before the earliest row, so live rows win.
    Returns rows written.
    """
    from loans.models import LoanStageEvent

    existing = LoanStageEvent.objects.filter(loan_request=loan)
    if existing.filter(estimated=True).exists():
        return 0  # already filled
    first = existing.exclude(stage=ENGINEERING).order_by('started_at').values_list('started_at', flat=True).first()
    has_engineering = existing.filter(stage=ENGINEERING).exists()
    now = now or timezone.now()
    rules = rules or stage_rules()
    L = loan
    spans: List[tuple] = []

    def add(stage, start, end):
        if start and end and end >= start:
            spans.append((stage, start, end))

    add('intake', L.date_requested, L.date_reviewed)
    appraisal_end = L.appraisal_completed_at or L.submitted_to_committee_at
    add('appraisal', L.date_reviewed or L.date_requested, appraisal_end)
    if L.risk_reviewed_at:
        add('risk', L.appraisal_completed_at, L.risk_reviewed_at)
    spans.extend(_committee_spans(L, L.submitted_to_committee_at, L.committee_decided_at))
    prev = L.committee_decided_at
    if prev and L.committee_status == L.COMMITTEE_APPROVED:
        if L.legal_cleared_at:
            add('legal', prev, L.legal_cleared_at)
            prev = max(prev, L.legal_cleared_at)
        if L.ready_for_disbursement_at:
            add('post_approval', prev, L.ready_for_disbursement_at)
            prev = max(prev, L.ready_for_disbursement_at)
        if L.disbursed_at:
            add('disbursement', prev, L.disbursed_at)

    if first is not None:
        # Live history exists: only fill the time before it.
        spans = [s for s in spans if s[2] <= first]
        open_stage = open_since = None
    else:
        # The stage the loan is in now stays open from its clock start.
        open_stage, open_since = (L.age_stage or ''), L.age_stage_since
        if open_stage and open_since:
            spans = [s for s in spans if s[2] <= open_since and s[0] != open_stage]
    written = 0
    for stage, start, end in sorted(spans, key=lambda s: s[1]):
        ev = _open_event(L, stage, start, rules, estimated=True)
        _close_event(ev, min(end, now))
        written += 1
    if open_stage and open_since:
        _open_event(L, open_stage, open_since, rules, estimated=True)
        written += 1
    if L.sent_to_engineering_at and not has_engineering:
        ev = _open_event(L, ENGINEERING, L.sent_to_engineering_at, rules, estimated=True)
        if L.collateral_engineering_reviewed_at and L.collateral_engineering_reviewed_at >= L.sent_to_engineering_at:
            _close_event(ev, L.collateral_engineering_reviewed_at)
        written += 1
    return written


def backfill_missing(qs=None, *, limit: Optional[int] = None) -> Dict[str, int]:
    """Estimated history for loans' time before the history existed (run once after deploy)."""
    from loans.models import LoanRequest, LoanStageEvent

    qs = qs if qs is not None else LoanRequest.objects.all()
    filled = LoanStageEvent.objects.filter(estimated=True).values('loan_request_id')
    qs = qs.exclude(pk__in=filled)
    rules = stage_rules()
    loans = rows = 0
    for loan in qs.order_by('pk')[: limit or None]:
        n = rebuild_from_dates(loan, rules=rules)
        loans += 1 if n else 0
        rows += n
    return {'loans': loans, 'rows': rows}


def backfill_once() -> Optional[Dict[str, int]]:
    """Run the backfill the first time only (recorded on the loan age policy)."""
    from loans.loan_age import get_age_policy

    policy = get_age_policy()
    if policy.history_backfilled_at:
        return None
    counts = backfill_missing()
    type(policy).objects.filter(pk=policy.pk).update(history_backfilled_at=timezone.now())
    return counts


# --------------------------------------------------------------------------- figures
@dataclass
class StageStat:
    stage: str
    label: str
    limit: Optional[int]
    days: List[float] = field(default_factory=list)
    within: int = 0
    judged: int = 0
    open_now: int = 0

    @property
    def count(self) -> int:
        return len(self.days)

    @property
    def median(self) -> Optional[float]:
        return round(statistics.median(self.days), 1) if self.days else None

    @property
    def average(self) -> Optional[float]:
        return round(sum(self.days) / len(self.days), 1) if self.days else None

    @property
    def p90(self) -> Optional[float]:
        if len(self.days) < 2:
            return self.median
        return round(statistics.quantiles(self.days, n=10, method='inclusive')[-1], 1)

    @property
    def within_rate(self) -> Optional[float]:
        return round(100 * self.within / self.judged, 1) if self.judged else None


STAGE_ORDER = ['intake', 'assign', 'appraisal', ENGINEERING, 'risk', 'returned', 'committee:', 'legal',
               'post_approval', 'disbursement']


def _order_key(stage: str):
    for i, prefix in enumerate(STAGE_ORDER):
        if stage == prefix or (prefix.endswith(':') and stage.startswith(prefix)):
            return (i, stage)
    return (len(STAGE_ORDER), stage)


def events_for(loan_qs, *, date_from=None, date_to=None, include_estimated=True):
    """Finished stays of loans in ``loan_qs`` that ended inside the dates."""
    from loans.models import LoanStageEvent

    qs = LoanStageEvent.objects.filter(loan_request__in=loan_qs, ended_at__isnull=False)
    if date_from:
        qs = qs.filter(ended_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(ended_at__date__lte=date_to)
    if not include_estimated:
        qs = qs.filter(estimated=False)
    return qs


def stage_stats(events: Iterable, open_events: Iterable = ()) -> List[StageStat]:
    rules = stage_rules()
    stats: Dict[str, StageStat] = {}

    def get(stage, label, limit):
        if stage not in stats:
            r = rules.get(stage)
            stats[stage] = StageStat(stage, r.label if r else (label or stage), r.days if r else limit)
        return stats[stage]

    for ev in events:
        s = get(ev.stage, ev.stage_label, ev.limit_days)
        s.days.append(float(ev.days or 0))
        if ev.within_limit is not None:
            s.judged += 1
            s.within += bool(ev.within_limit)
    for ev in open_events:
        get(ev.stage, ev.stage_label, ev.limit_days).open_now += 1
    return sorted(stats.values(), key=lambda s: _order_key(s.stage))


def grouped_medians(events: Iterable, by: str) -> Dict[str, Dict[str, Optional[float]]]:
    """{group label: {stage: median days}} for a branch / district / officer table."""
    buckets: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    for ev in events:
        if by == 'branch':
            g = ev.branch.name if ev.branch_id else 'Head office'
        elif by == 'district':
            g = ev.district.name if ev.district_id else 'Head office'
        else:
            u = ev.loan_officer
            g = (u.get_full_name() or u.username) if u else 'Not assigned'
        buckets[g][ev.stage].append(float(ev.days or 0))
    return {
        g: {st: round(statistics.median(v), 1) for st, v in stages.items()}
        for g, stages in sorted(buckets.items())
    }


def end_to_end(loan_qs, *, date_from=None, date_to=None) -> Dict[str, object]:
    """Application → disbursement days for loans disbursed in the dates, plus a monthly trend."""
    qs = loan_qs.filter(disbursed_at__isnull=False, date_requested__isnull=False)
    if date_from:
        qs = qs.filter(disbursed_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(disbursed_at__date__lte=date_to)
    months: Dict[str, List[float]] = defaultdict(list)
    all_days: List[float] = []
    for req, disb in qs.values_list('date_requested', 'disbursed_at'):
        d = max(0.0, (disb - req).total_seconds() / 86400)
        all_days.append(d)
        months[timezone.localtime(disb).strftime('%Y-%m')].append(d)
    trend = [
        {'month': m, 'count': len(v), 'median': round(statistics.median(v), 1)}
        for m, v in sorted(months.items())
    ][-12:]
    return {
        'count': len(all_days),
        'median': round(statistics.median(all_days), 1) if all_days else None,
        'average': round(sum(all_days) / len(all_days), 1) if all_days else None,
        'trend': trend,
    }


def loan_timeline(loan) -> List:
    """The loan's stays in order, for the loan page."""
    rules = stage_rules()
    now = timezone.now()
    rows = []
    for ev in loan.stage_events.select_related('ended_by').order_by('started_at', 'id'):
        if ev.ended_at:
            days = float(ev.days or 0)
        else:
            days = round((now - ev.started_at).total_seconds() / 86400, 1)
        limit = ev.limit_days or (rules[ev.stage].days if ev.stage in rules else None)
        ev.shown_days = days
        ev.shown_limit = limit
        ev.late = bool(limit and days > limit)
        rows.append(ev)
    return rows

