"""Gap plan Phase 6 spike: could a machine-learning model beat the current credit scorecard?

Short study only. The scorecard stays in production. This module:
1. builds a de-identified study dataset from disbursed loans (appraisal features, scorecard
   pillars, group-lending features, repayment outcome);
2. measures how well the current scorecard separates good and bad loans (AUC / Gini,
   bad rate per band, individual vs group);
3. when there is enough history, cross-validates a simple challenger (L2 logistic
   regression) against the scorecard on the same folds;
4. says whether the data is sufficient and what to do next.

Outcome ("bad") = worst arrears status seen is 61-90 days past due or NPL, or a reschedule was
approved. Worst status comes from LoanArrearsEvent history when present, else today's status.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import random
from datetime import timedelta
from statistics import mean
from typing import Any, Dict, List, Optional, Sequence, Tuple

from django.conf import settings
from django.utils import timezone

STUDY_VERSION = 'scoring-study-v1'
MIN_MONTHS_ON_BOOK = 6
MIN_LOANS_FOR_MODEL = 500
MIN_BADS_FOR_MODEL = 50

ARREARS_RANK = {'': 0, 'current': 0, 'dpd_30': 1, 'dpd_60': 2, 'dpd_90': 3, 'npl': 4}
BAD_RANK = 3  # 61-90 days past due or worse

NUMERIC_FEATURES = [
    'score_total', 'amount', 'term_months', 'interest_rate', 'dscr', 'stressed_dscr',
    'collateral_coverage', 'bureau_score', 'bureau_inquiries_6m', 'nsf_count', 'inflow_cv',
    'turnover_vs_installment', 'qualitative_score', 'is_group', 'group_size',
    'group_cohesion_pct', 'group_savings_cover_pct', 'bureau_defaults_ever',
]
PILLAR_PREFIX = 'pillar_'


def _f(v) -> Optional[float]:
    try:
        if v is None or v == '':
            return None
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def pseudonym(loan_pk: int) -> str:
    """Stable, non-reversible id so rows can be matched across runs without names or loan numbers."""
    return hmac.new(settings.SECRET_KEY.encode(), f'study:{loan_pk}'.encode(), hashlib.sha256).hexdigest()[:16]


def worst_arrears(loan, events_by_loan: Dict[int, List[str]]) -> str:
    seen = [loan.arrears_status or 'current'] + events_by_loan.get(loan.pk, [])
    return max(seen, key=lambda s: ARREARS_RANK.get(s or '', 0))


# --------------------------------------------------------------------------- dataset

def build_study_dataset(qs=None, *, now=None, min_months: int = MIN_MONTHS_ON_BOOK) -> Dict[str, Any]:
    """Rows for disbursed loans with an appraisal. Only loans with min_months on book get a label."""
    from loans.models import LoanArrearsEvent, LoanRequest

    now = now or timezone.now()
    qs = qs if qs is not None else LoanRequest.objects.all()
    loans = list(
        qs.filter(disbursed_at__isnull=False)
        .select_related('appraisal', 'category', 'basic_info')
        .order_by('disbursed_at')
    )
    events: Dict[int, List[str]] = {}
    for lid, to_status in LoanArrearsEvent.objects.filter(
        loan_request_id__in=[l.pk for l in loans]
    ).values_list('loan_request_id', 'to_status'):
        events.setdefault(lid, []).append(to_status)

    rows: List[Dict[str, Any]] = []
    excluded = {'no_appraisal': 0, 'too_recent': 0}
    for loan in loans:
        try:
            ap = loan.appraisal
        except Exception:
            ap = None
        if ap is None or ap.credit_score_total is None:
            excluded['no_appraisal'] += 1
            continue
        months = (now - loan.disbursed_at).days / 30.44
        worst = worst_arrears(loan, events)
        bad = ARREARS_RANK.get(worst, 0) >= BAD_RANK or loan.workout_status == LoanRequest.WORKOUT_APPROVED
        mature = months >= min_months
        if not mature:
            excluded['too_recent'] += 1
        try:
            basic = loan.basic_info
        except Exception:
            basic = None
        bb = ap.banking_behavior or {}
        row: Dict[str, Any] = {
            'id': pseudonym(loan.pk),
            'disbursed_month': loan.disbursed_at.strftime('%Y-%m'),
            'months_on_book': round(months, 1),
            'mature': mature,
            'category': getattr(loan.category, 'name', '') or '',
            'branch_ref': pseudonym(-(loan.branch_id or 0))[:8] if loan.branch_id else '',
            'score_total': _f(ap.credit_score_total),
            'score_band': ap.credit_score_band or '',
            'amount': _f(ap.amount_approved or loan.amount_requested),
            'term_months': _f(ap.term_approved_months or getattr(basic, 'term_months', None)),
            'interest_rate': _f(ap.rate_approved or getattr(basic, 'interest_rate', None)),
            'dscr': _f(ap.dscr),
            'stressed_dscr': _f(ap.stressed_dscr),
            'collateral_coverage': _f(ap.collateral_coverage_ratio),
            'bureau_score': _f(ap.bureau_score),
            'bureau_inquiries_6m': _f(ap.bureau_inquiries_6m),
            'bureau_defaults_ever': 1.0 if ap.bureau_defaults_ever else 0.0,
            'nsf_count': _f(bb.get('nsf_count')),
            'inflow_cv': _f(bb.get('inflow_cv')),
            'turnover_vs_installment': _f(bb.get('turnover_vs_installment')),
            'qualitative_score': _f(ap.qualitative_total_score),
            'is_group': 0.0, 'group_size': None, 'group_cohesion_pct': None, 'group_savings_cover_pct': None,
            'worst_arrears': worst or 'current',
            'workout_approved': loan.workout_status == LoanRequest.WORKOUT_APPROVED,
            'bad': bool(bad),
        }
        for pillar in ((ap.scorecard_detail or {}).get('pillars') or []):
            key = pillar.get('key') if isinstance(pillar, dict) else None
            if key:
                row[f'{PILLAR_PREFIX}{key}'] = _f(pillar.get('earned'))
        _add_group_features(loan, row)
        rows.append(row)
    return {
        'version': STUDY_VERSION,
        'built_at': now.isoformat(),
        'rows': rows,
        'disbursed_loans': len(loans),
        'excluded': excluded,
        'has_arrears_history': bool(events),
    }


def _add_group_features(loan, row: Dict[str, Any]) -> None:
    try:
        from group_lending.services import group_application_for_loan
    except Exception:  # pragma: no cover - app always installed here
        return
    app = group_application_for_loan(loan)
    if not app:
        return
    members = list(app.participating())
    row['is_group'] = 1.0
    row['group_size'] = float(len(members))
    row['group_cohesion_pct'] = _f(app.cohesion_score_pct())
    row['group_savings_cover_pct'] = _f(app.guarantee_coverage_pct())


# --------------------------------------------------------------------------- metrics

def auc(scores: Sequence[float], labels: Sequence[bool]) -> Optional[float]:
    """Probability a random bad loan has a higher risk score than a random good one (ties count half)."""
    pairs = sorted(zip(scores, labels), key=lambda p: p[0])
    n_bad = sum(1 for _, y in pairs if y)
    n_good = len(pairs) - n_bad
    if not n_bad or not n_good:
        return None
    rank_sum = 0.0
    i = 0
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        avg_rank = (i + j) / 2 + 1
        rank_sum += avg_rank * sum(1 for k in range(i, j + 1) if pairs[k][1])
        i = j + 1
    return (rank_sum - n_bad * (n_bad + 1) / 2) / (n_bad * n_good)


def evaluate_scorecard(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    labelled = [r for r in rows if r['mature'] and r['score_total'] is not None]
    bads = sum(1 for r in labelled if r['bad'])
    # Higher scorecard total = safer, so risk = -score.
    a = auc([-r['score_total'] for r in labelled], [r['bad'] for r in labelled])
    bands = {}
    for r in labelled:
        b = bands.setdefault(r['score_band'] or 'unbanded', {'loans': 0, 'bad': 0})
        b['loans'] += 1
        b['bad'] += int(r['bad'])
    for b in bands.values():
        b['bad_rate_pct'] = round(b['bad'] * 100 / b['loans'], 1) if b['loans'] else None

    def segment(rs):
        n = len(rs)
        return {'loans': n, 'bad': sum(1 for r in rs if r['bad']),
                'bad_rate_pct': round(sum(1 for r in rs if r['bad']) * 100 / n, 1) if n else None}

    return {
        'labelled_loans': len(labelled),
        'bad_loans': bads,
        'bad_rate_pct': round(bads * 100 / len(labelled), 1) if labelled else None,
        'auc': round(a, 3) if a is not None else None,
        'gini': round(2 * a - 1, 3) if a is not None else None,
        'by_band': bands,
        'individual': segment([r for r in labelled if not r['is_group']]),
        'group': segment([r for r in labelled if r['is_group']]),
    }


# --------------------------------------------------------------------------- challenger

def _feature_names(rows) -> List[str]:
    names = list(NUMERIC_FEATURES)
    names += sorted({k for r in rows for k in r if k.startswith(PILLAR_PREFIX)})
    return names


def _matrix(rows, names, means=None, stds=None):
    cols = []
    for n in names:
        vals = [r.get(n) for r in rows]
        cols.append(vals)
    if means is None:
        means, stds = [], []
        for vals in cols:
            present = [v for v in vals if v is not None]
            m = mean(present) if present else 0.0
            s = math.sqrt(mean([(v - m) ** 2 for v in present])) if len(present) > 1 else 1.0
            means.append(m)
            stds.append(s or 1.0)
    X = []
    for i in range(len(rows)):
        x = [1.0]
        for c, vals in enumerate(cols):
            v = vals[i]
            x.append(0.0 if v is None else (v - means[c]) / stds[c])  # missing → mean
            x.append(1.0 if v is None else 0.0)                         # missing flag
        X.append(x)
    return X, means, stds


def _fit_logistic(X, y, *, l2=1.0, lr=0.1, epochs=400):
    w = [0.0] * len(X[0])
    n = len(X)
    for _ in range(epochs):
        grad = [0.0] * len(w)
        for xi, yi in zip(X, y):
            z = sum(a * b for a, b in zip(w, xi))
            p = 1 / (1 + math.exp(-max(-30, min(30, z))))
            err = p - yi
            for k, v in enumerate(xi):
                grad[k] += err * v
        for k in range(len(w)):
            reg = l2 * w[k] if k else 0.0
            w[k] -= lr * (grad[k] / n + reg / n)
    return w


def _predict(w, X):
    return [sum(a * b for a, b in zip(w, xi)) for xi in X]


def cross_validate_challenger(rows: Sequence[Dict[str, Any]], *, folds: int = 5, seed: int = 7) -> Dict[str, Any]:
    labelled = [r for r in rows if r['mature'] and r['score_total'] is not None]
    bads = sum(1 for r in labelled if r['bad'])
    if len(labelled) < MIN_LOANS_FOR_MODEL or bads < MIN_BADS_FOR_MODEL:
        return {'ran': False, 'reason': (
            f'Needs at least {MIN_LOANS_FOR_MODEL} loans with {MIN_MONTHS_ON_BOOK}+ months on book and '
            f'{MIN_BADS_FOR_MODEL} bad loans; have {len(labelled)} and {bads}.')}
    rng = random.Random(seed)
    order = list(range(len(labelled)))
    rng.shuffle(order)
    names = _feature_names(labelled)
    model_scores: List[Tuple[float, bool]] = []
    card_scores: List[Tuple[float, bool]] = []
    fold_aucs = []
    for f in range(folds):
        test_idx = set(order[f::folds])
        train = [labelled[i] for i in range(len(labelled)) if i not in test_idx]
        test = [labelled[i] for i in sorted(test_idx)]
        Xtr, means, stds = _matrix(train, names)
        w = _fit_logistic(Xtr, [1.0 if r['bad'] else 0.0 for r in train])
        Xte, _, _ = _matrix(test, names, means, stds)
        preds = _predict(w, Xte)
        ys = [r['bad'] for r in test]
        fold_aucs.append((auc(preds, ys), auc([-r['score_total'] for r in test], ys)))
        model_scores += list(zip(preds, ys))
        card_scores += [(-r['score_total'], r['bad']) for r in test]
    m_auc = auc([s for s, _ in model_scores], [y for _, y in model_scores])
    c_auc = auc([s for s, _ in card_scores], [y for _, y in card_scores])
    return {
        'ran': True,
        'folds': folds,
        'features': names,
        'challenger_auc': round(m_auc, 3) if m_auc is not None else None,
        'scorecard_auc': round(c_auc, 3) if c_auc is not None else None,
        'fold_aucs': [(round(a, 3) if a is not None else None, round(b, 3) if b is not None else None)
                      for a, b in fold_aucs],
    }


# --------------------------------------------------------------------------- verdict + report

def run_study(qs=None, *, now=None) -> Dict[str, Any]:
    data = build_study_dataset(qs, now=now)
    card = evaluate_scorecard(data['rows'])
    challenger = cross_validate_challenger(data['rows'])
    enough = card['labelled_loans'] >= MIN_LOANS_FOR_MODEL and card['bad_loans'] >= MIN_BADS_FOR_MODEL
    if not enough:
        verdict = 'keep_scorecard_insufficient_data'
        summary = (
            f'Not enough repayment history to train or trust a model: {card["labelled_loans"]} loans with '
            f'{MIN_MONTHS_ON_BOOK}+ months on book and {card["bad_loans"]} bad loans '
            f'(need {MIN_LOANS_FOR_MODEL} and {MIN_BADS_FOR_MODEL}). Keep the scorecard; keep collecting outcomes.'
        )
    elif challenger.get('ran') and challenger['challenger_auc'] is not None and card['auc'] is not None \
            and challenger['challenger_auc'] - card['auc'] >= 0.03:
        verdict = 'challenger_worth_pilot'
        summary = (
            f'The challenger separates good and bad loans better (AUC {challenger["challenger_auc"]} vs '
            f'{card["auc"]}). Worth a shadow pilot beside the scorecard before any production decision.'
        )
    else:
        verdict = 'keep_scorecard'
        summary = 'The challenger does not clearly beat the scorecard on this data. Keep the scorecard.'
    return {
        'version': STUDY_VERSION,
        'built_at': data['built_at'],
        'disbursed_loans': data['disbursed_loans'],
        'excluded': data['excluded'],
        'has_arrears_history': data['has_arrears_history'],
        'scorecard': card,
        'challenger': challenger,
        'verdict': verdict,
        'summary': summary,
        'rows': data['rows'],
    }


def _pct(v) -> str:
    return f'{v}%' if v is not None else '—'


def render_markdown(result: Dict[str, Any]) -> str:
    card = result['scorecard']
    ch = result['challenger']
    lines = [
        '# Credit scoring study — results',
        '',
        f'Run: {result["built_at"][:16].replace("T", " ")} · {result["version"]}',
        '',
        f'**Verdict:** {result["summary"]}',
        '',
        '## Data',
        f'- Disbursed loans: {result["disbursed_loans"]}',
        f'- Without a scorecard: {result["excluded"]["no_appraisal"]}',
        f'- Under {MIN_MONTHS_ON_BOOK} months on book (no outcome yet): {result["excluded"]["too_recent"]}',
        f'- Loans with an outcome: {card["labelled_loans"]} · bad: {card["bad_loans"]}'
        + (f' ({card["bad_rate_pct"]}%)' if card['bad_rate_pct'] is not None else ''),
        f'- Arrears history recorded: {"yes" if result["has_arrears_history"] else "no — using today’s status only"}',
        '',
        '## Current scorecard',
        f'- AUC: {card["auc"] if card["auc"] is not None else "n/a (needs both good and bad loans)"}'
        + (f' · Gini: {card["gini"]}' if card['gini'] is not None else ''),
        '',
        '| Band | Loans | Bad | Bad rate |',
        '|---|---|---|---|',
    ]
    for band, b in sorted(card['by_band'].items()):
        lines.append(f'| {band} | {b["loans"]} | {b["bad"]} | {_pct(b["bad_rate_pct"])} |')
    lines += [
        '',
        f'- Individual loans: {card["individual"]["loans"]} · bad rate {_pct(card["individual"]["bad_rate_pct"])}',
        f'- Group loans: {card["group"]["loans"]} · bad rate {_pct(card["group"]["bad_rate_pct"])}',
        '',
        '## Challenger (logistic regression, 5-fold cross-validation)',
    ]
    if ch.get('ran'):
        lines += [f'- Challenger AUC: {ch["challenger_auc"]} · scorecard AUC on the same folds: {ch["scorecard_auc"]}',
                  f'- Features: {", ".join(ch["features"])}']
    else:
        lines.append(f'- Not run. {ch["reason"]}')
    lines.append('')
    return '\n'.join(lines)
