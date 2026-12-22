"""Gap plan Phase 5 dashboard metrics: approval turnaround by level and document fulfillment rate.

Both take an already scoped and filtered LoanRequest queryset (the reports dashboard
filters: user scope, branch, district, date range, ...), so managers only see their scope.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from statistics import median
from typing import Any, Dict, List, Optional

from django.db.models import Max, Min, QuerySet
from django.utils import timezone

# Loans are read in batches of this size, so every loan in the filter is counted.
CHUNK = 2000


def _fmt_hours(hours: Optional[float]) -> str:
    """Short duration label: minutes, hours under two days, else days."""
    if hours is None:
        return '—'
    if hours < 1:
        return f'{max(1, round(hours * 60))} min'
    if hours < 48:
        return f'{hours:.1f} h'.replace('.0 h', ' h')
    return f'{hours / 24:.1f} d'.replace('.0 d', ' d')


def _hours(start, end) -> Optional[float]:
    if not start or not end or end < start:
        return None
    return (end - start).total_seconds() / 3600


# --------------------------------------------------------------------------- approval turnaround

def approval_tat_by_level(qs: QuerySet) -> Dict[str, Any]:
    """Average / median time each approval level took to decide, for loans in qs.

    Start: the level's progress started_at; if missing, the previous level's finish,
    else the loan's submission to committee. Finish: the level's completed_at; if
    missing, the last committee vote cast at that level. Skipped levels are ignored.
    Open levels count as pending with their current age.
    """
    from loans.models import ApprovalCommitteeLevel, LoanApprovalLevelProgress, LoanCommitteeVote

    # Every loan in the filter: the ids stay in the database as a subquery.
    loan_ids = qs.order_by().values('id')
    loan_count = qs.count()
    levels = {lvl.id: lvl for lvl in ApprovalCommitteeLevel.objects.all()}
    if not loan_count:
        return {'rows': [], 'has_data': False, 'loans': 0}

    submitted = dict(
        qs.model.objects.filter(id__in=loan_ids).values_list('id', 'submitted_to_committee_at')
        .iterator(chunk_size=CHUNK)
    )
    vote_bounds = {
        (r['loan_request_id'], r['approval_level_id']): (r['first'], r['last'])
        for r in LoanCommitteeVote.objects.filter(loan_request_id__in=loan_ids)
        .values('loan_request_id', 'approval_level_id')
        .annotate(first=Min('voted_at'), last=Max('voted_at'))
    }
    progress = defaultdict(list)
    for p in (
        LoanApprovalLevelProgress.objects.filter(loan_request_id__in=loan_ids)
        .exclude(status=LoanApprovalLevelProgress.STATUS_SKIPPED)
        .values('loan_request_id', 'level_id', 'status', 'started_at', 'completed_at')
        .iterator(chunk_size=CHUNK)
    ):
        progress[p['loan_request_id']].append(p)

    now = timezone.now()
    decided: Dict[int, List[float]] = defaultdict(list)
    approved: Dict[int, int] = defaultdict(int)
    declined: Dict[int, int] = defaultdict(int)
    pending_ages: Dict[int, List[float]] = defaultdict(list)
    for loan_id, rows in progress.items():
        rows.sort(key=lambda r: getattr(levels.get(r['level_id']), 'sequence_order', 0))
        prev_end = None
        for r in rows:
            first_vote, last_vote = vote_bounds.get((loan_id, r['level_id']), (None, None))
            start = r['started_at'] or prev_end or submitted.get(loan_id) or first_vote
            if r['status'] == LoanApprovalLevelProgress.STATUS_PENDING:
                if start:
                    age = _hours(start, now)
                    if age is not None:
                        pending_ages[r['level_id']].append(age)
                prev_end = None
                continue
            end = r['completed_at'] or last_vote
            took = _hours(start, end)
            if took is not None:
                decided[r['level_id']].append(took)
            if r['status'] == LoanApprovalLevelProgress.STATUS_APPROVED:
                approved[r['level_id']] += 1
            elif r['status'] == LoanApprovalLevelProgress.STATUS_DECLINED:
                declined[r['level_id']] += 1
            prev_end = end

    rows_out = []
    level_ids = set(decided) | set(pending_ages) | {
        lid for lid, lvl in levels.items() if lvl.is_active
    }
    for lid in sorted(level_ids, key=lambda i: (levels[i].sequence_order, levels[i].name)):
        lvl = levels[lid]
        times = decided.get(lid, [])
        ages = pending_ages.get(lid, [])
        avg = sum(times) / len(times) if times else None
        med = median(times) if times else None
        rows_out.append({
            'key': lvl.key,
            'name': lvl.name,
            'active': lvl.is_active,
            'decided': len(times),
            'approved': approved.get(lid, 0),
            'declined': declined.get(lid, 0),
            'avg_hours': round(avg, 2) if avg is not None else None,
            'median_hours': round(med, 2) if med is not None else None,
            'avg_label': _fmt_hours(avg),
            'median_label': _fmt_hours(med),
            'slowest_label': _fmt_hours(max(times) if times else None),
            'pending': len(ages),
            'oldest_pending_label': _fmt_hours(max(ages) if ages else None),
            'pending_over_week': sum(1 for a in ages if a > 24 * 7),
        })
    # Hide inactive levels that never saw a loan in this filter.
    rows_out = [r for r in rows_out if r['active'] or r['decided'] or r['pending']]
    return {
        'rows': rows_out,
        'has_data': any(r['decided'] or r['pending'] for r in rows_out),
        'loans': loan_count,
    }


# --------------------------------------------------------------------------- document fulfillment

def document_fulfillment_stats(qs: QuerySet) -> Dict[str, Any]:
    """Share of applications whose required documents are all in.

    Complete: every required document type has at least one upload that is not rejected.
    Verified: every required type has an upload accepted by document checks
    (verified, or auto-passed when officer verification is not required).
    Uses each loan's checklist (loan type pack, else the global catalogue).
    """
    from django.db.models import Prefetch

    from loans.document_checklist import checklist_for_category, required_items
    from loans.models import LoanRequestDocument

    loans = (
        qs.order_by().select_related('category', 'branch', 'appraisal')
        .prefetch_related(Prefetch(
            'application_documents',
            queryset=LoanRequestDocument.objects.only('id', 'loan_request_id', 'document_type_id', 'auth_status'),
        )).iterator(chunk_size=CHUNK)
    )
    cache: Dict[tuple, list] = {}
    complete = verified = with_requirements = 0
    missing_counts: Dict[str, int] = defaultdict(int)
    by_branch: Dict[str, Dict[str, int]] = defaultdict(lambda: {'total': 0, 'complete': 0})

    for loan in loans:
        category = loan.category
        mode = (getattr(category, 'appraisal_mode', '') or '') if category else ''
        try:
            appraisal = loan.appraisal
        except Exception:
            appraisal = None
        if appraisal is not None and getattr(appraisal, 'appraisal_mode', None):
            mode = appraisal.appraisal_mode
        key = (getattr(category, 'pk', None), mode)
        if key not in cache:
            cache[key] = required_items(checklist_for_category(category, appraisal_mode=mode))
        required = cache[key]
        if not required:
            continue
        with_requirements += 1
        docs_by_type: Dict[int, list] = defaultdict(list)
        for d in loan.application_documents.all():
            docs_by_type[d.document_type_id].append(d.auth_status)

        is_complete = True
        is_verified = True
        for item in required:
            statuses = [s for s in docs_by_type.get(item.id, []) if s != LoanRequestDocument.AUTH_REJECTED]
            if not statuses:
                is_complete = is_verified = False
                missing_counts[item.name] += 1
                continue
            ok = {LoanRequestDocument.AUTH_VERIFIED}
            if not getattr(item.document_type, 'require_officer_verification', False):
                ok.add(LoanRequestDocument.AUTH_AUTO_PASSED)
            if not any(s in ok for s in statuses):
                is_verified = False
        complete += is_complete
        verified += is_verified
        branch = loan.branch.name if loan.branch_id else 'No branch'
        by_branch[branch]['total'] += 1
        by_branch[branch]['complete'] += is_complete

    def pct(n, d):
        return round(n * 100 / d, 1) if d else None

    branches = sorted(
        ({'name': name, 'total': v['total'], 'complete': v['complete'], 'pct': pct(v['complete'], v['total'])}
         for name, v in by_branch.items()),
        key=lambda r: (r['pct'] if r['pct'] is not None else 101, r['name']),
    )
    top_missing = sorted(missing_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return {
        'applications': with_requirements,
        'complete': complete,
        'verified': verified,
        'complete_pct': pct(complete, with_requirements),
        'verified_pct': pct(verified, with_requirements),
        'by_branch': branches,
        'top_missing': [{'name': n, 'count': c} for n, c in top_missing],
        'truncated': False,
    }
