"""Assist read tools for every role: my work, loan summary, ageing, portfolio, queues, rules.

All of these only read. Each one is scoped with the hub's own rules (reporting scope,
committee membership, user_can_view_loan) — never wider than the pages the user has.
"""
from __future__ import annotations

from typing import Any, Dict, List

from django.urls import reverse
from django.utils import timezone

MAX_ROWS = 15


def _money(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _loan_brief(loan) -> Dict[str, Any]:
    return {
        'loan_request_id': loan.loan_request_id,
        'applicant_name': loan.applicant_name,
        'amount_requested': _money(loan.amount_requested),
        'branch': loan.branch.name if loan.branch_id else 'Head office',
        'detail_url': reverse('loan_request_detail', args=[loan.pk]),
    }


def _row_payload(row) -> Dict[str, Any]:
    out = _loan_brief(row.loan)
    out.update({
        'stage': row.label,
        'days_in_stage': row.days,
        'limit_days': row.limit,
        'status': row.status,
        'since': row.since.date().isoformat() if row.since else '',
    })
    return out


# --------------------------------------------------------------------------- my_work


def tool_my_work(user, args: Dict[str, Any]) -> Dict[str, Any]:
    """Files waiting on this user right now, most overdue first."""
    from loans.daily_digest import waiting_rows

    rows = waiting_rows(user)
    late = [r for r in rows if r.status in ('overdue', 'escalated')]
    return {
        'ok': True,
        'count': len(rows),
        'late_count': len(late),
        'items': [_row_payload(r) for r in rows[:MAX_ROWS]],
        'ageing_url': reverse('loan_ageing'),
        'guidance': 'List the most overdue first, with days vs limit and the link. Say plainly if nothing is waiting.',
    }


# --------------------------------------------------------------------------- loan_summary
def tool_loan_summary(user, args: Dict[str, Any], conversation=None) -> Dict[str, Any]:
    from loans.agent_permissions import resolve_loan_for_agent
    from loans.committee import get_approval_routing_summary
    from loans.loan_age import age_rows_for, get_age_policy, stage_rules
    from loans.models import SecurityAuditLog
    from loans.security import log_security_event

    loan, err = resolve_loan_for_agent(
        user, loan_code=str(args.get('loan_code') or ''), conversation=conversation,
    )
    if err:
        return {'ok': False, 'error': err}
    log_security_event(
        SecurityAuditLog.EVT_LOAN_VIEWED, user=user, username=user.username,
        detail={'loan_request_id': loan.loan_request_id, 'loan_id': loan.pk, 'via': 'assistant'},
    )
    policy = get_age_policy()
    ages = age_rows_for(loan, stage_rules(policy), policy.escalate_after_multiple)
    try:
        routing = get_approval_routing_summary(loan)
        chain = [lvl.name for lvl in routing['applied_levels']]
        routing_amount = _money(routing['amount'])
    except Exception:
        chain, routing_amount = [], 0.0
    out = _loan_brief(loan)
    out.update({
        'ok': True,
        'category': loan.category.name if loan.category_id else '',
        'loan_officer': (loan.assigned_loan_officer.get_full_name() or loan.assigned_loan_officer.username)
        if loan.assigned_loan_officer_id else 'not assigned',
        'intake_status': loan.status or '',
        'committee_status': loan.committee_status or 'not submitted',
        'current_committee_level': loan.current_approval_level.name if loan.current_approval_level_id else '',
        'approval_chain_for_amount': chain,
        'routing_amount': routing_amount,
        'appraisal_completed': bool(loan.appraisal_completed_at),
        'risk_cleared': bool(loan.risk_reviewed_at),
        'legal_cleared': bool(loan.legal_cleared_at),
        'disbursement_status': loan.disbursement_status or '',
        'stages_now': [{'stage': r.label, 'days': r.days, 'limit': r.limit, 'status': r.status} for r in ages],
        'date_requested': loan.date_requested.date().isoformat() if loan.date_requested else '',
    })
    if conversation is not None and getattr(conversation, 'last_loan_request_id', None) != loan.pk:
        conversation.last_loan_request = loan
        conversation.save(update_fields=['last_loan_request'])
    return out


# --------------------------------------------------------------------------- ageing
def tool_loan_ageing(user, args: Dict[str, Any]) -> Dict[str, Any]:
    from loans.loan_age import ageing_rows
    from loans.reporting import reporting_base_queryset, user_can_access_reports

    if not user_can_access_reports(user):
        return {'ok': False, 'error': 'You do not have report access.'}
    rows = ageing_rows(reporting_base_queryset(user))
    stage = str(args.get('stage') or '').strip().lower()
    if stage:
        rows = [r for r in rows if stage in r.stage or stage in r.label.lower()]
    if args.get('only_late', True):
        rows = [r for r in rows if r.status in ('overdue', 'escalated')]
    by_stage: Dict[str, Dict[str, int]] = {}
    for r in rows:
        s = by_stage.setdefault(r.label, {'count': 0, 'escalated': 0})
        s['count'] += 1
        s['escalated'] += r.status == 'escalated'
    return {
        'ok': True,
        'count': len(rows),
        'by_stage': by_stage,
        'items': [_row_payload(r) for r in rows[:MAX_ROWS]],
        'ageing_url': reverse('loan_ageing'),
    }


# --------------------------------------------------------------------------- peer checks
def tool_peer_checks(user, args: Dict[str, Any], conversation=None) -> Dict[str, Any]:
    """Unusual figures on one file against similar loans, or the unusual files in the user's scope."""
    from loans.agent_permissions import resolve_loan_for_agent
    from loans.peer_checks import peer_context, user_can_see_peer_report

    code = str(args.get('loan_code') or '').strip()
    if code:
        loan, err = resolve_loan_for_agent(user, loan_code=code, conversation=conversation)
        if err:
            return {'ok': False, 'error': err}
        d = peer_context(loan)
        if d is None or d.get('no_figures'):
            return {'ok': True, 'loan_request_id': loan.loan_request_id, 'findings': [],
                    'note': 'No appraisal figures on this file yet, so there is nothing to compare.'}
        return {'ok': True, 'loan_request_id': loan.loan_request_id, 'compared_with': f"{d['peer_count']} {d['peer_group']}",
                'findings': d['findings'], 'enough_peers': d['enough_peers'],
                'detail_url': reverse('loan_request_detail', args=[loan.pk]) + '#peer-checks',
                'guidance': 'Prompts to look closer, not verdicts; an unusual figure can be right.'}
    if not user_can_see_peer_report(user):
        return {'ok': False, 'error': 'Give a loan ID; the unusual-files list is for risk, credit and management.'}
    from loans.views_peer import peer_checks_data
    d = peer_checks_data(user, {'which': 'open'})
    items = []
    for x in d['files'][:MAX_ROWS]:
        r = x['row']
        items.append({'loan_request_id': r.code, 'branch': r.branch, 'amount_requested': r.amount,
                      'stage': '; '.join(f.title for f in x['findings'][:2]),
                      'status': 'check' if x['high'] else 'unusual',
                      'detail_url': reverse('loan_request_detail', args=[r.pk])})
    return {'ok': True, 'scope': d['scope'], 'checked': d['checked'], 'count': d['flagged'],
            'to_check': d['flagged_high'], 'items': items,
            'officer_patterns': [{'officer': o['officer'], 'branch': o['branch'], 'notes': o['notes']} for o in d['officers'][:5]],
            'report_url': reverse('peer_checks_report')}


# --------------------------------------------------------------------------- committee memo
def tool_committee_memo(user, args: Dict[str, Any], conversation=None) -> Dict[str, Any]:
    """The one-page committee memo for a loan: the latest draft, redrafted if the file has changed."""
    from loans.agent_permissions import resolve_loan_for_agent
    from loans.committee_memo import draft_memo, latest_memo, memo_url
    from loans.views_memo import _changes, user_can_use_memo
    from loans.committee_memo import gather_facts

    loan, err = resolve_loan_for_agent(user, loan_code=str(args.get('loan_code') or ''), conversation=conversation)
    if err:
        return {'ok': False, 'error': err}
    if not user_can_use_memo(user, loan):
        return {'ok': False, 'error': 'The committee memo is for members of the committee handling this loan.'}
    memo = latest_memo(loan)
    redrafted = False
    if memo is None or args.get('redraft') or _changes(memo.facts, gather_facts(loan)):
        memo = draft_memo(loan, user)
        redrafted = True
    f = memo.facts
    return {
        'ok': True,
        'loan_request_id': loan.loan_request_id,
        'applicant_name': loan.applicant_name,
        'summary': memo.summary,
        'points_to_check': memo.questions,
        'officer_recommendation': f.get('recommendation') or '',
        'amount_requested': f.get('amount_requested'),
        'amount_recommended': f.get('amount_recommended'),
        'dscr': f.get('dscr'),
        'stressed_dscr': f.get('stressed_dscr'),
        'collateral_cover': f.get('coverage'),
        'credit_score': f.get('score'),
        'score_band': f.get('score_band'),
        'risk_signed_off': f.get('risk_reviewed'),
        'committee_level': f.get('current_level'),
        'drafted': memo.get_source_display(),
        'drafted_at': memo.drafted_at.isoformat(),
        'redrafted_now': redrafted,
        'memo_url': memo_url(loan),
        'guidance': 'A draft for members to check against the file. Do not recommend approve or decline.',
    }


# --------------------------------------------------------------------------- turnaround
def tool_turnaround(user, args: Dict[str, Any]) -> Dict[str, Any]:
    """How long each stage takes (median days, share within limit) in the user's report scope."""
    from loans.reporting import user_can_access_reports
    from loans.views_loan_age import turnaround_data

    if not user_can_access_reports(user):
        return {'ok': False, 'error': 'You do not have report access.'}
    params = {k: str(v) for k, v in (args or {}).items()
              if k in ('date_from', 'date_to', 'branch_id', 'district_id', 'group') and v not in (None, '')}
    d = turnaround_data(user, params)
    stages = [
        {'stage': s.label, 'limit_days': s.limit, 'finished': s.count, 'median_days': s.median,
         'slowest_10pct_days': s.p90, 'within_limit_pct': s.within_rate, 'open_now': s.open_now}
        for s in d['stats']
    ]
    slow_groups = []
    for r in d['group_rows']:
        late = [d['stats'][i].label for i, c in enumerate(r['cells']) if c['late']]
        if late:
            slow_groups.append({'group': r['label'], 'over_limit_stages': late})
    return {
        'ok': True,
        'scope': d['scope_label'],
        'period': f"{d['date_from']:%d %b %Y} – {d['date_to']:%d %b %Y}",
        'application_to_disbursement_median_days': d['e2e']['median'],
        'loans_disbursed': d['e2e']['count'],
        'monthly_trend': d['e2e']['trend'],
        'stages_within_limit_pct': d['within_rate'],
        'slowest_stage': d['slowest'].label if d['slowest'] else None,
        'stages': stages,
        f"slow_{d['group_by']}s": slow_groups[:10],
        'estimated_share': (round(100 * d['estimated_count'] / d['stays']) if d['stays'] else 0),
        'report_url': reverse('turnaround_report'),
        'guidance': 'Name the slowest stage vs its limit and which groups are over the limit; say if much is estimated.',
    }


# --------------------------------------------------------------------------- portfolio
def tool_portfolio_summary(user, args: Dict[str, Any]) -> Dict[str, Any]:
    from loans.management_report import management_queryset, management_report
    from loans.reporting import report_scope_label, user_can_access_reports

    if not user_can_access_reports(user):
        return {'ok': False, 'error': 'You do not have report access.'}
    params = {k: str(v) for k, v in (args or {}).items()
              if k in ('date_from', 'date_to', 'branch_id', 'district_id', 'stage', 'gender', 'sector')
              and v not in (None, '')}
    qs = management_queryset(user, params)
    report = management_report(qs)
    h, q = report['headline'], report['quality']

    def top(rows, n=5):
        return [{k: row.get(k) for k in ('label', 'applications', 'approval_rate', 'disbursed_amount', 'par30_rate')}
                for row in rows[:n]]

    compare = report['compare']
    return {
        'ok': True,
        'scope': report_scope_label(user),
        'filters': params,
        'headline': {k: (float(v) if hasattr(v, 'as_tuple') else v) for k, v in h.items()},
        'portfolio_quality': {
            'par30_rate': q['par30']['rate'], 'par30_count': q['par30']['count'],
            'par90_rate': q['par90']['rate'], 'par90_count': q['par90']['count'],
        },
        'by_district': top(compare.get('district', [])),
        'by_branch': top(compare.get('branch', [])),
        'by_product': top(compare.get('product', [])),
        'report_url': reverse('management_report'),
        'guidance': 'Lead with the 3 figures that matter for a decision; offer the report link for filters and Excel.',
    }


# --------------------------------------------------------------------------- queues
def tool_committee_queue(user, args: Dict[str, Any]) -> Dict[str, Any]:
    from loans.committee import committee_queue_queryset
    from loans.loan_age import ageing_rows

    rows = [r for r in ageing_rows(committee_queue_queryset(user)) if r.stage.startswith('committee:')]
    return {
        'ok': True,
        'count': len(rows),
        'items': [dict(_row_payload(r), level=r.label) for r in rows[:MAX_ROWS]],
        'queue_url': reverse('view_loan_requests_manager'),
        'guidance': 'These wait for this user\'s vote at the current level. Votes are cast on the loan page, not here.',
    }


def tool_risk_queue(user, args: Dict[str, Any]) -> Dict[str, Any]:
    from loans.loan_age import ageing_rows
    from loans.risk_desk import risk_queue_queryset

    if not (user.is_superuser or user.role == 'risk_compliance'):
        return {'ok': False, 'error': 'Only Risk & Compliance has the risk queue.'}
    qs, label = risk_queue_queryset(user, 'awaiting')
    rows = ageing_rows(qs)
    return {'ok': True, 'queue': label, 'count': len(rows), 'items': [_row_payload(r) for r in rows[:MAX_ROWS]]}


def tool_legal_queue(user, args: Dict[str, Any]) -> Dict[str, Any]:
    from loans.legal_desk import legal_queue_queryset, user_can_access_legal_desk
    from loans.loan_age import ageing_rows

    if not user_can_access_legal_desk(user):
        return {'ok': False, 'error': 'Only the legal desk has the legal queue.'}
    qs, label = legal_queue_queryset(user, 'awaiting')
    rows = ageing_rows(qs)
    return {'ok': True, 'queue': label, 'count': len(rows), 'items': [_row_payload(r) for r in rows[:MAX_ROWS]]}


# --------------------------------------------------------------------------- rules
def tool_process_rules(user, args: Dict[str, Any]) -> Dict[str, Any]:
    """How approval escalates and how long each stage may take (no customer data)."""
    from loans.loan_age import get_age_policy, stage_rules
    from loans.models import ApprovalCommitteeLevel

    levels = []
    for lvl in ApprovalCommitteeLevel.objects.filter(is_active=True).order_by('sequence_order', 'id'):
        levels.append({
            'level': lvl.name,
            'joins_from_amount_etb': _money(lvl.min_loan_amount) if lvl.min_loan_amount else 'every loan',
            'skips_above_etb': _money(lvl.max_loan_amount) if lvl.max_loan_amount else None,
            'approvals_needed': lvl.min_approvals_required,
        })
    policy = get_age_policy()
    return {
        'ok': True,
        'approval_chain': levels,
        'approval_note': (
            'Every loan is processed at a branch first. A loan goes up one level each time its amount is above '
            'the current level\'s limit and must be approved at every level on the way; management only approves '
            'after head office. The amount used is the Sheet 6 recommended amount when set, else the requested amount.'
        ),
        'stage_limits_days': {r.label: r.days for r in stage_rules(policy).values()},
        'escalate_after_multiple': float(policy.escalate_after_multiple),
        'alerts_enabled': policy.enabled,
        'generated_at': timezone.now().isoformat(),
    }


ROLE_TOOL_SPECS: List[Dict[str, Any]] = [
    {'type': 'function', 'function': {
        'name': 'my_work',
        'description': 'Files waiting on the current user right now (their stage, days waiting vs limit), most overdue first.',
        'parameters': {'type': 'object', 'properties': {}},
    }},
    {'type': 'function', 'function': {
        'name': 'loan_summary',
        'description': 'Status of one loan the user may open: stage, days in stage, committee level, approval chain, '
                       'risk/legal/disbursement state. Uses the last loan discussed if no code is given.',
        'parameters': {'type': 'object', 'properties': {
            'loan_code': {'type': 'string', 'description': 'Loan request ID, e.g. DCSI-001234'},
        }},
    }},
    {'type': 'function', 'function': {
        'name': 'loan_ageing',
        'description': 'Overdue / escalated files in the user\'s report scope, grouped by stage.',
        'parameters': {'type': 'object', 'properties': {
            'stage': {'type': 'string', 'description': 'Optional stage filter, e.g. appraisal, committee, legal'},
            'only_late': {'type': 'boolean', 'description': 'Only overdue and escalated (default true)'},
        }},
    }},
    {'type': 'function', 'function': {
        'name': 'portfolio_summary',
        'description': 'Decision-level portfolio figures in the user\'s scope: applications, approval rate, '
                       'disbursed, PAR30/PAR90, top districts/branches/products.',
        'parameters': {'type': 'object', 'properties': {
            'date_from': {'type': 'string', 'description': 'YYYY-MM-DD'},
            'date_to': {'type': 'string', 'description': 'YYYY-MM-DD'},
            'district_id': {'type': 'string'}, 'branch_id': {'type': 'string'},
            'gender': {'type': 'string'}, 'sector': {'type': 'string'},
        }},
    }},
    {'type': 'function', 'function': {
        'name': 'turnaround',
        'description': 'How long loans take at each stage in the user\'s scope: median days, slowest 10%, share '
                       'within the limit, application → disbursement days and monthly trend, slow branches.',
        'parameters': {'type': 'object', 'properties': {
            'date_from': {'type': 'string', 'description': 'YYYY-MM-DD (stays that ended from)'},
            'date_to': {'type': 'string', 'description': 'YYYY-MM-DD'},
            'district_id': {'type': 'string'}, 'branch_id': {'type': 'string'},
            'group': {'type': 'string', 'enum': ['branch', 'district', 'officer']},
        }},
    }},
    {'type': 'function', 'function': {
        'name': 'peer_checks',
        'description': 'Unusual figures: with loan_code, how one file compares with similar loans (income, margin, '
                       'DSCR, collateral cover far from the usual; figures copied from another applicant; DSCR and '
                       'cover just above the minimum). Without loan_code, the unusual open files and officer '
                       'patterns in the user\'s scope (risk, credit and management only).',
        'parameters': {'type': 'object', 'properties': {
            'loan_code': {'type': 'string', 'description': 'Loan ID, e.g. HK-000000035 (optional)'},
        }},
    }},
    {'type': 'function', 'function': {
        'name': 'committee_memo',
        'description': 'One-page credit memo for the committee on one loan: summary, points to check before '
                       'voting, DSCR, collateral cover, score, officer recommendation, with a link to the memo page. '
                       'Redrafts it if the file changed. Committee members only.',
        'parameters': {'type': 'object', 'properties': {
            'loan_code': {'type': 'string', 'description': 'Loan ID, e.g. HK-000000035'},
            'redraft': {'type': 'boolean', 'description': 'Draft afresh even if nothing changed'},
        }, 'required': ['loan_code']},
    }},
    {'type': 'function', 'function': {
        'name': 'committee_queue',
        'description': 'Loans waiting for this user\'s committee vote at their current level, with days waiting.',
        'parameters': {'type': 'object', 'properties': {}},
    }},
    {'type': 'function', 'function': {
        'name': 'risk_queue',
        'description': 'Risk & Compliance: files awaiting risk sign-off, with days waiting.',
        'parameters': {'type': 'object', 'properties': {}},
    }},
    {'type': 'function', 'function': {
        'name': 'legal_queue',
        'description': 'Legal desk: files awaiting legal papers / clearance, with days waiting.',
        'parameters': {'type': 'object', 'properties': {}},
    }},
    {'type': 'function', 'function': {
        'name': 'process_rules',
        'description': 'How approval escalates by amount (branch → district → head office → management) and the '
                       'day limit for each stage. No customer data.',
        'parameters': {'type': 'object', 'properties': {}},
    }},
]
