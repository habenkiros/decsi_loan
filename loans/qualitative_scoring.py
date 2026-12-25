"""Sheet 2 qualitative scoring, as in the Excel "(2)Bus. and Character Assess." sheet.

MSME (the Excel):

* Credit history: each existing loan scores by status (Regular 3, Settled on time 5,
  Settled late 0, Irregular -5, Defaulted -15, None 0). The sum, capped at 10, counts in the 100.
  A Defaulted loan, or a negative history score, means "Do not proceed".
* Nine factors with the Excel's own points per option (management 15 / 7.5 / 3 and so on).
  Credit history 10 + factors 90 = 100.
* Every factor needs a rating and a written justification; otherwise the assessment is INVALID.
* Pass: total strictly greater than 75 (Excel G49: J48 > 75).

Corporate mode has no Excel sheet: its ten factors keep the equal 10-point tier scoring
and pass at 75 or more.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from .appraisal_vision import QUALITATIVE_PASS_THRESHOLD
from .models import (
    QUALITATIVE_RATING_CHOICES_BY_FACTOR,
    AppraisalCreditHistoryEntry,
    AppraisalQualitativeFactor,
)


DEFAULT_FACTOR_WEIGHT = Decimal('10')  # corporate: 10 factors x 10 = 100

# Excel Sheet 2 lookup tables (rows 56-87, F66:G69): option text -> points.
EXCEL_FACTOR_POINTS: Dict[str, Dict[str, Decimal]] = {
    'years_operation': {
        'Startup (< 6months)': Decimal('3'),
        '6-12 months': Decimal('5'),
        '12-24 months': Decimal('7'),
        '> 24 months': Decimal('10'),
    },
    'management_competence': {
        'Competent/ well performing': Decimal('15'),
        'Average/Adequate business skills': Decimal('7.5'),
        'Below average': Decimal('3'),
    },
    'supplier_quality': {
        'Very reliable supply chain': Decimal('14'),
        'Satisfactory/ Adequate supply chain': Decimal('9'),
        'Often face challenge': Decimal('4'),
    },
    'sales_prospects': {
        'Very good/ High demand projection': Decimal('15'),
        'Adequate demand projection': Decimal('8'),
        'Unrelaible demand projection': Decimal('3'),
    },
    'project_plan': {
        'Well planned': Decimal('10'),
        'Some gaps': Decimal('5'),
        'unclear': Decimal('2'),
    },
    'savings_record': {
        'Regular pattern/ verified saving habit': Decimal('6'),
        'Some savings habit': Decimal('3'),
        'No savings habit': Decimal('0'),
    },
    'character': {  # Excel "Responsiveness"
        'Cooperative/shared all relevant info/doc ': Decimal('5'),
        'Average-Provided some but not all': Decimal('3'),
        'Not willing to share any documents': Decimal('0'),
    },
    'asset_management': {  # Excel "Record keeping and asset management"
        'Financial record all in order': Decimal('10'),
        'Basic record keeping': Decimal('5'),
        'inconsistent record of daily sales/ expenses': Decimal('2'),
    },
    'third_party_opinion': {
        'Positive, Respected': Decimal('5'),
        'Moderate': Decimal('3'),
        'No feedback received': Decimal('0'),
    },
}

# Excel Sheet 2 R9:T14.
CREDIT_HISTORY_STATUS_POINTS: Dict[str, Decimal] = {
    AppraisalCreditHistoryEntry.STATUS_REGULAR: Decimal('3'),
    AppraisalCreditHistoryEntry.STATUS_SETTLED_ON_TIME: Decimal('5'),
    AppraisalCreditHistoryEntry.STATUS_SETTLED_LATE: Decimal('0'),
    AppraisalCreditHistoryEntry.STATUS_IRREGULAR: Decimal('-5'),
    AppraisalCreditHistoryEntry.STATUS_DEFAULTED: Decimal('-15'),
    AppraisalCreditHistoryEntry.STATUS_NONE: Decimal('0'),
}
CREDIT_HISTORY_MAX = Decimal('10')

# Excel dropdown order is chronological (worst -> best) for these factors.
RATING_ORDER_WORST_FIRST = frozenset({'years_operation'})


def _norm_rating(value: Optional[str]) -> str:
    return (value or '').strip()


def _option_index(factor_key: str, rating: str, opts: List[str]) -> Optional[int]:
    """Resolve rating to option index; tolerate trailing-space / case drift from Excel."""
    needle = _norm_rating(rating)
    if not needle:
        return None
    for i, opt in enumerate(opts):
        if _norm_rating(opt) == needle:
            return i
    # Legacy Poor/basic/Professional
    legacy = {'Professional': 0, 'basic': 1, 'Poor': 2}
    if rating in legacy and len(opts) >= 3:
        return min(legacy[rating], len(opts) - 1)
    lower = needle.lower()
    for i, opt in enumerate(opts):
        if _norm_rating(opt).lower() == lower:
            return i
    return None


def uses_excel_points(factor_key: str) -> bool:
    return factor_key in EXCEL_FACTOR_POINTS


def factor_max_points(factor_key: str, weight: Optional[Decimal] = None) -> Decimal:
    """Most points a factor can earn: the Excel's best option, else the equal weight."""
    table = EXCEL_FACTOR_POINTS.get(factor_key)
    if table:
        return max(table.values())
    return weight if weight is not None else DEFAULT_FACTOR_WEIGHT


def rating_tier_score(factor_key: str, rating: Optional[str]) -> Optional[Decimal]:
    """
    Corporate (no Excel points): map the rating to a 0-1 fraction of the factor weight.
    Option order is best -> worst (years_operation is worst -> best).
    """
    if not rating:
        return None
    opts = list(QUALITATIVE_RATING_CHOICES_BY_FACTOR.get(factor_key) or [])
    if not opts:
        return None
    idx = _option_index(factor_key, rating, opts)
    if idx is None:
        return None
    n = len(opts)
    if n == 1:
        return Decimal('1')
    rank = n - 1 - idx if factor_key in RATING_ORDER_WORST_FIRST else idx
    frac = Decimal(n - 1 - rank) / Decimal(n - 1)
    if rank >= n - 1:
        return Decimal('0.25') if n > 2 else frac
    return max(frac, Decimal('0.25'))


def best_rating_for_factor(factor_key: str) -> Optional[str]:
    """Highest-scoring option for demos / tests."""
    table = EXCEL_FACTOR_POINTS.get(factor_key)
    if table:
        return max(table, key=lambda opt: table[opt])
    opts = QUALITATIVE_RATING_CHOICES_BY_FACTOR.get(factor_key) or []
    if not opts:
        return None
    if factor_key in RATING_ORDER_WORST_FIRST:
        return opts[-1]
    return opts[0]


def earned_for_rating(factor_key: str, rating: Optional[str], weight: Optional[Decimal] = None) -> Optional[Decimal]:
    """Points for a rating: Excel lookup for MSME factors, tier x weight otherwise."""
    table = EXCEL_FACTOR_POINTS.get(factor_key)
    if table:
        opts = list(QUALITATIVE_RATING_CHOICES_BY_FACTOR.get(factor_key) or table.keys())
        idx = _option_index(factor_key, rating or '', opts)
        if idx is None:
            return None
        wanted = _norm_rating(opts[idx])
        for opt, pts in table.items():
            if _norm_rating(opt) == wanted:
                return pts.quantize(Decimal('0.01'))
        return None
    w = weight if weight is not None else DEFAULT_FACTOR_WEIGHT
    frac = rating_tier_score(factor_key, rating)
    if frac is None:
        return None
    return (w * frac).quantize(Decimal('0.01'))


def qualitative_score_map_for_js(weight: Optional[Decimal] = None) -> Dict[str, Dict[str, float]]:
    """factor_key -> {rating_label: earned_score} for the live Sheet 2 total."""
    out: Dict[str, Dict[str, float]] = {}
    for key, opts in QUALITATIVE_RATING_CHOICES_BY_FACTOR.items():
        out[key] = {}
        for opt in opts:
            earned = earned_for_rating(key, opt, weight)
            if earned is not None:
                out[key][opt] = float(earned)
                stripped = _norm_rating(opt)
                if stripped != opt:
                    out[key][stripped] = float(earned)
    return out


def credit_status_points_for_js() -> Dict[str, float]:
    return {k: float(v) for k, v in CREDIT_HISTORY_STATUS_POINTS.items()}


def credit_entry_points(status: Optional[str]) -> Optional[Decimal]:
    if not status:
        return None
    return CREDIT_HISTORY_STATUS_POINTS.get(status)


def credit_history_score(entries: Iterable[AppraisalCreditHistoryEntry]) -> Tuple[Decimal, bool]:
    """(score capped at 10, any Defaulted) from the credit history rows; no rows scores 0."""
    total = Decimal('0')
    defaulted = False
    for entry in entries:
        pts = credit_entry_points(entry.status)
        if pts is None:
            continue
        total += pts
        if entry.status == AppraisalCreditHistoryEntry.STATUS_DEFAULTED:
            defaulted = True
    return min(total, CREDIT_HISTORY_MAX).quantize(Decimal('0.01')), defaulted


def _is_corporate(appraisal) -> bool:
    from .appraisal_mode import MODE_CORPORATE

    return getattr(appraisal, 'appraisal_mode', None) == MODE_CORPORATE


def score_factor(factor: AppraisalQualitativeFactor) -> Tuple[Decimal, Optional[Decimal]]:
    """Return (max points, earned points)."""
    if uses_excel_points(factor.factor_key):
        weight = factor_max_points(factor.factor_key)
    else:
        weight = factor.weight if factor.weight is not None else DEFAULT_FACTOR_WEIGHT
    return weight, earned_for_rating(factor.factor_key, factor.rating, weight)


def qualitative_assessment(appraisal, factors=None, credit_entries=None) -> dict:
    """
    Sheet 2 result without saving: points, credit history, missing ratings / justifications
    and whether the applicant passes, with the reasons when they do not.
    """
    if factors is None:
        factors = list(appraisal.qualitative_factors.all().order_by('display_order', 'id'))
    corporate = _is_corporate(appraisal)

    factor_total = Decimal('0')
    unrated: List[str] = []
    unjustified: List[str] = []
    for factor in factors:
        name = factor.factor_name or factor.factor_key
        _weight, earned = score_factor(factor)
        if earned is None:
            unrated.append(name)
            continue
        factor_total += earned
        if not (factor.notes or '').strip():
            unjustified.append(name)

    if corporate:
        credit_score, defaulted = None, False
    else:
        if credit_entries is None:
            credit_entries = list(appraisal.credit_history_entries.all())
        credit_score, defaulted = credit_history_score(credit_entries)

    total = (factor_total + (credit_score or Decimal('0'))).quantize(Decimal('0.01'))
    threshold = Decimal(str(QUALITATIVE_PASS_THRESHOLD))

    reasons: List[str] = []
    if corporate:
        if total < threshold:
            reasons.append(f'Score {total} is below {threshold}.')
    else:
        if defaulted:
            reasons.append('A previous loan is Defaulted: do not proceed.')
        elif credit_score is not None and credit_score < 0:
            reasons.append(f'Credit history score is negative ({credit_score}): do not proceed.')
        if unrated:
            reasons.append('Not rated: ' + ', '.join(unrated) + '.')
        if unjustified:
            reasons.append('Justification missing: ' + ', '.join(unjustified) + '.')
        if total <= threshold:
            reasons.append(f'Score {total} must be above {threshold}.')

    return {
        'corporate': corporate,
        'factor_total': factor_total.quantize(Decimal('0.01')),
        'credit_history_score': credit_score,
        'credit_history_max': None if corporate else CREDIT_HISTORY_MAX,
        'defaulted': defaulted,
        'total': total,
        'threshold': threshold,
        'unrated': unrated,
        'unjustified': unjustified,
        'invalid': bool(unjustified) and not corporate,
        'passed': not reasons,
        'reasons': reasons,
    }


def apply_qualitative_scores(factors: Iterable[AppraisalQualitativeFactor]) -> Decimal:
    """Persist weight/earned on each factor; return the factor points total."""
    total = Decimal('0')
    for factor in factors:
        weight, earned = score_factor(factor)
        factor.weight = weight
        factor.earned_score = earned
        factor.save(update_fields=['weight', 'earned_score'])
        if earned is not None:
            total += earned
    return total.quantize(Decimal('0.01'))


def apply_credit_history_scores(entries: Iterable[AppraisalCreditHistoryEntry]) -> None:
    """Store each credit history row's status points (the Excel J column)."""
    for entry in entries:
        pts = credit_entry_points(entry.status)
        if entry.score != pts:
            entry.score = pts
            entry.save(update_fields=['score'])


def update_appraisal_qualitative_totals(appraisal) -> Tuple[Decimal, bool]:
    """Recompute factor and credit history points, the total and the pass flag."""
    factors = list(appraisal.qualitative_factors.all().order_by('display_order', 'id'))
    entries = list(appraisal.credit_history_entries.all())
    apply_qualitative_scores(factors)
    apply_credit_history_scores(entries)
    result = qualitative_assessment(appraisal, factors=factors, credit_entries=entries)
    appraisal.qualitative_total_score = result['total']
    appraisal.qualitative_passed = result['passed']
    appraisal.credit_history_score = result['credit_history_score']
    appraisal.save(update_fields=[
        'qualitative_total_score', 'qualitative_passed', 'credit_history_score', 'updated_at',
    ])
    return result['total'], result['passed']


def qualitative_contributions(appraisal) -> List[dict]:
    rows = []
    if getattr(appraisal, 'credit_history_score', None) is not None:
        rows.append({
            'feature_key': 'qual.credit_history',
            'value': '',
            'points': float(appraisal.credit_history_score),
            'max_points': float(CREDIT_HISTORY_MAX),
            'reason': 'Credit and repayment history',
        })
    for f in appraisal.qualitative_factors.all().order_by('display_order', 'id'):
        rows.append({
            'feature_key': f'qual.{f.factor_key}',
            'value': f.rating or '',
            'points': float(f.earned_score) if f.earned_score is not None else None,
            'max_points': float(f.weight or factor_max_points(f.factor_key)),
            'reason': f.factor_name or f.factor_key,
        })
    return rows
