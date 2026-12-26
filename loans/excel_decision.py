"""Sheet 6 "Proposed Credit Decision", as in the Excel "(6)Summary and Decision Sheet".

Four decision factors, each scaled by the 95% confidence level (B50):

1. Qualitative (business & character): Sheet 2 total / 100 x 0.95 >= 0.75, and Sheet 2 valid
   (every factor justified, no Defaulted history).
2. Financial (cash flow & ratios): six indicators scored against Excel bands, total / 100 x 0.95
   >= 0.75.
3. E&S: only for loans over 200,000 — the lower of the desired-"Yes" and desired-"No" answer
   shares on Sheet 4, >= 0.6.
4. Collateral: only "with collateral" — collateral value / (loan + total interest) >= 0.8.

ACCEPT when all four pass, otherwise REJECT. Advisory: the officer still makes the recommendation.

The Excel scores each indicator on the average of a before-loan and an after-loan value. The app
keeps one set of Sheet 3 figures, so that value stands for both (the average is the value itself).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

CONFIDENCE_LEVEL = Decimal('0.95')
QUALITATIVE_NORM = Decimal('0.75')
FINANCIAL_NORM = Decimal('0.75')
ES_NORM = Decimal('0.6')
COLLATERAL_NORM = Decimal('0.8')
ES_REQUIRED_ABOVE = Decimal('200000')

COLLATERAL_WITH = 'with'
COLLATERAL_WITHOUT = 'without'

# Sheet 4 questions whose desired answer is Yes (Excel column C) or No (column D).
ES_DESIRED_YES = ('owner_of_premises', 'assistance_checklist', 'waste_minimization', 'sanitation')
ES_DESIRED_NO = (
    'excluded_activities', 'displacement', 'green_area', 'child_labour', 'chemicals_pesticides',
    'surface_water', 'groundwater', 'pollutants', 'vegetation', 'labour_intensive', 'ohs_issues',
)

ES_PASS = 'PASS'
ES_PASS_ACTION = 'PASS WITH ACCEPTABLE ACTION POINTS'
ES_REJECT = 'REJECT'
# Checklist result -> LoanAppraisal.es_eligibility_decision value, and how lenient each is.
ES_ELIGIBILITY_FOR = {ES_PASS: 'pass', ES_PASS_ACTION: 'pass_action', ES_REJECT: 'reject'}
ES_LENIENCY = {'reject': 0, 'pass_action': 1, 'pass': 2}

ACCEPT = 'ACCEPT'
REJECT = 'REJECT'


def _d(value) -> Optional[Decimal]:
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _q(value: Optional[Decimal], places: str = '0.01') -> Optional[Decimal]:
    return value.quantize(Decimal(places)) if value is not None else None


def _ratio(num: Optional[Decimal], den: Optional[Decimal]) -> Optional[Decimal]:
    if num is None or den is None or den == 0:
        return None
    return num / den


# --- Financial indicators (Excel rows 19-24) ---------------------------------------------

def _band_acid(v):  # H19
    return Decimal('10') if v > 1 else Decimal('5') if v >= Decimal('0.75') else Decimal('0')


def _band_debt_equity(v):  # H20; the Excel's 80%-of-2 band can never be reached after <= 2
    return Decimal('10') if v <= 2 else Decimal('0')


def _band_dsr(v):  # H21
    if v >= Decimal('1.5'):
        return Decimal('25')
    if v >= Decimal('1.3'):
        return Decimal('17.5')
    if v > Decimal('1.2'):
        return Decimal('10')
    return Decimal('0')


def _band_operating(v):  # H22
    if v >= Decimal('1.25'):
        return Decimal('35')
    if v >= Decimal('1.15'):
        return Decimal('28')
    return Decimal('0')


def _band_negative_months(v):  # H23 (a count, not scaled by confidence)
    if v <= 2:
        return Decimal('15')
    if v <= 3:
        return Decimal('10.5')
    return Decimal('0')


def _band_margin(v):  # H24
    if v >= Decimal('0.25'):
        return Decimal('5')
    if v >= Decimal('0.20'):
        return Decimal('4')
    if v >= Decimal('0.10'):
        return Decimal('3.5')
    return Decimal('0')


# key, label, weight, band, rating-tick threshold (Excel F19:F24), norm text, scaled by confidence
FINANCIAL_INDICATORS = (
    ('acid_test', 'Acid test (cash / current liabilities)', Decimal('10'),
     _band_acid, Decimal('5'), 'Low > 1 · Medium 1 · High < 1', True),
    ('debt_equity', 'Debt to equity ratio', Decimal('10'),
     _band_debt_equity, Decimal('5'), 'Low < 2 · High > 2', True),
    ('dsr_aggregate', 'Debt service ratio (all cash flow / total debt repayment)', Decimal('25'),
     _band_dsr, Decimal('15'), 'Low > 1.5 · Medium 1.5 · High < 1.5', True),
    ('dsr_operating', 'Net operating cash flow / total debt repayment', Decimal('35'),
     _band_operating, Decimal('20'), 'Low > 1.25 · Medium 1.15 · High < 1.1', True),
    ('negative_months', 'Months with negative cash flow', Decimal('15'),
     _band_negative_months, Decimal('8'), 'Low 0 · Medium 2 · High > 3', False),
    ('net_margin', 'Net profit margin', Decimal('5'),
     _band_margin, Decimal('3'), 'Low > 25% · Medium 20% · High < 10%', True),
)


def _negative_months(appraisal) -> Optional[int]:
    grid = appraisal.monthly_cashflow_grid or []
    nets = [_d(row.get('net')) for row in grid if isinstance(row, dict)]
    nets = [n for n in nets if n is not None]
    if nets:
        return sum(1 for n in nets if n < 0)
    net = _d(appraisal.net_monthly_cashflow)
    if net is None:
        return None
    return 12 if net < 0 else 0


def financial_inputs(appraisal) -> Dict[str, Optional[Decimal]]:
    """The six indicator values from Sheet 3 (None when the sheet lacks the figures)."""
    income = _d(appraisal.monthly_business_income)
    if income is None:
        income = _d(appraisal.cf_monthly_sales)
    expenses = _d(appraisal.monthly_business_expenses)
    business_net = income - expenses if income is not None and expenses is not None else None
    annual_debt = _d(appraisal.cf_annual_debt_service)
    operating = _ratio(business_net * 12 if business_net is not None else None, annual_debt)
    months = _negative_months(appraisal)
    return {
        'acid_test': _d(appraisal.ratio_acid_test),
        'debt_equity': _d(appraisal.ratio_debt_equity),
        'dsr_aggregate': _d(appraisal.dscr_annual),
        'dsr_operating': _q(operating),
        'negative_months': Decimal(months) if months is not None else None,
        'net_margin': _q(_ratio(business_net, income), '0.0001') if income and income > 0 else None,
    }


def financial_assessment(appraisal, basic_info=None) -> Dict[str, Any]:
    """Excel Sheet 6 rows 19-24: each indicator is the average of its before- and after-loan value
    (each x 0.95); months with negative cash flow are after the loan only. When Sheet 3 has no
    build-up there is no after-loan year, and the before-loan value is scored alone."""
    from .cashflow_projection import build_projection

    legacy = financial_inputs(appraisal)
    proj = build_projection(appraisal, basic_info)
    rows: List[Dict[str, Any]] = []
    earned_total = Decimal('0')
    for key, label, weight, band, tick, norm, scaled in FINANCIAL_INDICATORS:
        if key == 'negative_months':
            before = None
            after = proj['after'].get(key)
            if after is None:
                after = legacy.get(key)
        else:
            before = proj['before'].get(key)
            if before is None:
                before = legacy.get(key)
            after = proj['after'].get(key)
        present = [v for v in (before, after) if v is not None]
        if not present:
            rows.append({
                'key': key, 'label': label, 'weight': weight, 'value': None, 'adjusted': None,
                'before': None, 'after': None,
                'earned': Decimal('0'), 'ok': False, 'norm': norm, 'missing': True,
            })
            continue
        raw = sum(present, Decimal('0')) / len(present)
        adjusted = raw * CONFIDENCE_LEVEL if scaled else raw
        earned = band(adjusted)
        earned_total += earned
        rows.append({
            'key': key, 'label': label, 'weight': weight, 'value': _q(raw, '0.0001'),
            'before': before, 'after': after,
            'adjusted': _q(adjusted, '0.0001'), 'earned': earned, 'ok': earned >= tick,
            'norm': norm, 'missing': False,
        })
    return {'rows': rows, 'earned': earned_total, 'max': sum(r['weight'] for r in rows)}


# --- E&S (Sheet 4 rows 35-38) --------------------------------------------------------------

def _es_risk_for(lowest: Optional[Decimal], excluded: bool) -> Optional[str]:
    """Excel Sheet 4 E30:E32: Low >= 80%, Medium < 80%, High < 60%."""
    if excluded:
        return 'high'
    if lowest is None:
        return None
    if lowest >= Decimal('0.8'):
        return 'low'
    if lowest >= Decimal('0.6'):
        return 'medium'
    return 'high'


def es_answer_shares(appraisal) -> Dict[str, Any]:
    """Share of desired answers: Yes-items answered Yes, No-items answered No. N/A is left out."""
    answers = {
        item.item_key: (item.response_yes_no or '').strip().lower()
        for item in appraisal.es_checklist_items.all()
    }

    def share(keys, wanted):
        rated = [k for k in keys if answers.get(k) != 'na']
        if not rated:
            return None, 0, 0
        hits = sum(1 for k in rated if answers.get(k) == wanted)
        return Decimal(hits) / Decimal(len(rated)), hits, len(rated)

    yes_share, yes_hits, yes_n = share(ES_DESIRED_YES, 'yes')
    no_share, no_hits, no_n = share(ES_DESIRED_NO, 'no')
    answered = sum(1 for k in ES_DESIRED_YES + ES_DESIRED_NO if answers.get(k) in ('yes', 'no', 'na'))
    shares = [s for s in (yes_share, no_share) if s is not None]
    lowest = min(shares) if shares else None
    # Question 1.1: "If yes, the investment cannot proceed."
    excluded = answers.get('excluded_activities') == 'yes'
    # Excel D38, using the shares (the Excel compares a count with 80% by mistake).
    if excluded:
        recommendation = ES_REJECT
    elif lowest is None or answered == 0:
        recommendation = None
    elif yes_share is not None and no_share is not None and yes_share >= Decimal('0.8') and no_share >= Decimal('0.8'):
        recommendation = ES_PASS
    elif lowest >= Decimal('0.6'):
        recommendation = ES_PASS_ACTION
    else:
        recommendation = ES_REJECT
    return {
        'yes_share': _q(yes_share, '0.0001'), 'yes_hits': yes_hits, 'yes_rated': yes_n,
        'no_share': _q(no_share, '0.0001'), 'no_hits': no_hits, 'no_rated': no_n,
        'lowest': _q(lowest, '0.0001'), 'answered': answered, 'recommendation': recommendation,
        'excluded': excluded, 'eligibility': ES_ELIGIBILITY_FOR.get(recommendation),
        'risk_category': _es_risk_for(lowest, excluded),
        'total_questions': len(ES_DESIRED_YES) + len(ES_DESIRED_NO),
    }


def es_desired_answers() -> Dict[str, str]:
    """item_key -> the desired answer ('yes' / 'no') for the scored Sheet 4 questions."""
    out = {k: 'yes' for k in ES_DESIRED_YES}
    out.update({k: 'no' for k in ES_DESIRED_NO})
    return out


def es_override_warning(appraisal, shares=None) -> Optional[str]:
    """Message when the officer's E&S eligibility is more lenient than the checklist result."""
    shares = shares or es_answer_shares(appraisal)
    computed = shares.get('eligibility')
    chosen = appraisal.es_eligibility_decision
    if not computed or not chosen:
        return None
    if ES_LENIENCY.get(chosen, 0) <= ES_LENIENCY.get(computed, 0):
        return None
    labels = dict(appraisal.ES_ELIGIBILITY_CHOICES)
    return (
        f'E&S eligibility {labels.get(chosen, chosen)} is more lenient than the checklist result '
        f'({labels.get(computed, computed)}). Record the management decision in the E&S notes.'
    )


# --- Collateral (Sheet 5 C39:C41) ----------------------------------------------------------

def total_due(loan_request, appraisal, basic_info) -> Optional[Decimal]:
    """Loan plus total interest over the term (Excel Sheet 7 C97)."""
    entries = list(appraisal.amortization_entries.all()) if hasattr(appraisal, 'amortization_entries') else []
    if entries:
        return sum((e.principal or 0) + (e.interest or 0) for e in entries)
    from .repayment_schedule import ScheduleTermError, build_schedule, payments_per_year_for

    amount = _d(loan_request.amount_requested)
    term = getattr(basic_info, 'term_months', None) if basic_info else None
    rate = getattr(basic_info, 'interest_rate', None) if basic_info else None
    if not amount or not term:
        return amount
    import datetime

    try:
        rows = build_schedule(
            amount, term, rate or 0,
            start_date=datetime.date.today(),
            payments_per_year=payments_per_year_for(basic_info),
            interest_basis=getattr(basic_info, 'interest_basis', None),
            grace_months=getattr(basic_info, 'grace_period_months', None) or 0,
            interest_only_months=getattr(basic_info, 'interest_only_months', None) or 0,
        )
    except ScheduleTermError:
        return amount
    return sum((r.principal + r.interest) for r in rows) if rows else amount


# --- Repayment capacity (Sheet 6 rows 38-46) ----------------------------------------------

CAPACITY_SHARE = Decimal('0.70')


def repayment_capacity(appraisal, basic_info=None) -> Dict[str, Any]:
    """Excel Sheet 6 rows 40-46: max loan capacity = 70% x the lower of operating and all-sources
    annual cash flow (each x 0.95) x term / 12, compared with loan plus interest (3 = covered, 1 = not).

    Operating cash flow is the 12-month projection's net from operations when there is one, else the
    build-up's cash-basis net profit, else Sheet 3's annual net cash flow (other sources then 0)."""
    from .cashflow_projection import build_projection

    loan = appraisal.loan_request
    if basic_info is None:
        basic_info = getattr(loan, 'basic_info', None)
    p = build_projection(appraisal, basic_info)
    if p['projection']:
        operating, other, source = p['projection']['operations_total'], p['other_annual'], 'the 12-month projection'
    elif p['buildup']['active']:
        operating, other, source = p['buildup']['cash']['net_profit'], p['other_annual'], 'the cash-basis income statement'
    else:
        operating, other, source = _d(appraisal.cf_annual_net_cashflow), Decimal('0'), 'Sheet 3 annual net cash flow'
    term = getattr(basic_info, 'term_months', None) if basic_info else None
    due = p['total_due']
    amount = _d(loan.amount_requested)
    result = {
        'operating': None, 'other': None, 'all_sources': None, 'capacity': None, 'term_months': term,
        'principal': _q(amount), 'interest': None, 'total_due': due, 'ok': None, 'flag': None,
        'source': source,
    }
    if operating is None or not term:
        return result
    ops = operating * CONFIDENCE_LEVEL
    oth = (other or Decimal('0')) * CONFIDENCE_LEVEL
    every = ops + oth
    capacity = min(ops, every) * Decimal(term) / Decimal(12) * CAPACITY_SHARE
    result.update({
        'operating': _q(ops), 'other': _q(oth), 'all_sources': _q(every), 'capacity': _q(capacity),
        'interest': _q(due - amount) if due is not None and amount is not None else None,
    })
    if due is not None:
        result['ok'] = capacity >= due
        result['flag'] = 3 if result['ok'] else 1
    return result


# --- The decision -------------------------------------------------------------------------

def build_excel_decision(appraisal, basic_info=None) -> Dict[str, Any]:
    from .qualitative_scoring import qualitative_assessment

    loan = appraisal.loan_request
    if basic_info is None:
        basic_info = getattr(loan, 'basic_info', None)
    amount = _d(loan.amount_requested) or Decimal('0')
    factors: List[Dict[str, Any]] = []

    # 1. Qualitative
    qual_total = _d(appraisal.qualitative_total_score)
    qual_actual = _q(qual_total / 100 * CONFIDENCE_LEVEL, '0.0001') if qual_total is not None else None
    sheet2 = qualitative_assessment(appraisal)
    qual_ok = bool(qual_actual is not None and qual_actual >= QUALITATIVE_NORM and appraisal.qualitative_passed)
    if qual_actual is None:
        qual_remark = 'Sheet 2 not scored yet.'
    elif not appraisal.qualitative_passed:
        qual_remark = ' '.join(sheet2['reasons']) or 'Sheet 2 not passed.'
    elif qual_actual < QUALITATIVE_NORM:
        qual_remark = f'{qual_total}/100 x 0.95 is below 0.75 (needs about 79).'
    else:
        qual_remark = ''
    factors.append({
        'key': 'qualitative', 'label': '1. Qualitative assessment — business & character',
        'actual': qual_actual, 'norm': QUALITATIVE_NORM, 'required': True, 'ok': qual_ok,
        'remark': qual_remark,
    })

    # 2. Financial
    fin = financial_assessment(appraisal, basic_info)
    fin_actual = _q(fin['earned'] / 100 * CONFIDENCE_LEVEL, '0.0001')
    missing = [r['label'] for r in fin['rows'] if r['missing']]
    fin_ok = fin_actual >= FINANCIAL_NORM
    fin_remark = f'Indicators scored {fin["earned"]}/100.'
    if missing:
        fin_remark += ' Missing on Sheet 3: ' + '; '.join(missing) + '.'
    factors.append({
        'key': 'financial', 'label': '2. Financial assessment — cash flow & ratios',
        'actual': fin_actual, 'norm': FINANCIAL_NORM, 'required': True, 'ok': fin_ok,
        'remark': fin_remark,
    })

    # 3. E&S
    es = es_answer_shares(appraisal)
    es_required = amount > ES_REQUIRED_ABOVE
    officer_reject = appraisal.es_eligibility_decision == appraisal.ES_ELIGIBILITY_REJECT
    if not es_required:
        es_ok, es_actual = True, None
        es_remark = 'Not required: loan is 200,000 or less.'
    else:
        es_actual = es['lowest'] if es['answered'] else Decimal('0')
        es_ok = (
            es_actual is not None and es_actual >= ES_NORM
            and not officer_reject and not es['excluded']
        )
        if es['excluded']:
            es_remark = 'Excluded activity: the investment cannot proceed.'
        elif not es['answered']:
            es_remark = 'Sheet 4 checklist not answered.'
        elif officer_reject:
            es_remark = 'E&S eligibility set to REJECT on Sheet 4.'
        elif es['recommendation'] == ES_PASS_ACTION:
            es_remark = 'Pass with acceptable action points.'
        elif es['recommendation'] == ES_REJECT:
            es_remark = 'Reject (fewer than 60% of answers as desired).'
        else:
            es_remark = ''
    factors.append({
        'key': 'es', 'label': '3. Environmental & social assessment',
        'actual': es_actual, 'norm': ES_NORM, 'required': es_required, 'ok': es_ok,
        'remark': es_remark, 'detail': es,
    })

    # 4. Collateral
    with_collateral = (appraisal.excel_collateral_consideration or COLLATERAL_WITH) == COLLATERAL_WITH
    due = None
    collateral_value = None
    if with_collateral:
        from .collateral_worksheet import build_collateral_worksheet

        # Sheet 5 C39: values at the product lending % plus guarantor capacity.
        worksheet = build_collateral_worksheet(appraisal, basic_info)
        due = worksheet['total_due']
        collateral_value = worksheet['lending_total']
    if not with_collateral:
        col_ok, col_actual = True, None
        col_remark = 'Not required: decided without collateral.'
    else:
        col_actual = _q(_ratio(collateral_value or Decimal('0'), _d(due)), '0.0001') or Decimal('0')
        col_ok = col_actual >= COLLATERAL_NORM
        col_remark = (
            f'Collateral lending value {collateral_value or 0:,.2f} '
            f'({worksheet["lending_pct"]:.0f}% of value, plus guarantors) / loan plus interest {_d(due):,.2f}.'
            if due else 'Loan amount or terms missing.'
        )
    factors.append({
        'key': 'collateral', 'label': '4. Collateral assessment — coverage',
        'actual': col_actual, 'norm': COLLATERAL_NORM if with_collateral else Decimal('0'),
        'required': with_collateral, 'ok': col_ok, 'remark': col_remark,
        'total_due': _q(_d(due)), 'collateral_value': _q(collateral_value),
    })

    decision = ACCEPT if all(f['ok'] for f in factors) else REJECT
    return {
        'schema': 'excel_decision_v1',
        'decision': decision,
        'confidence_level': CONFIDENCE_LEVEL,
        'factors': factors,
        'financial': fin,
        'capacity': repayment_capacity(appraisal, basic_info),
        'failed': [f['label'] for f in factors if not f['ok']],
    }


def _jsonable(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def persist_excel_decision(appraisal, basic_info=None) -> Dict[str, Any]:
    result = build_excel_decision(appraisal, basic_info)
    appraisal.excel_decision = _jsonable(result)
    appraisal.save(update_fields=['excel_decision', 'updated_at'])
    return result
