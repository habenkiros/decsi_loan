"""Sheet 5 collateral worksheet, as in the Excel "(5)Collateral Worksheet".

* Each collateral category counts at the loan product's lending % ("max guarantee possible"):
  100% for WEDP, 50% for other products (LoanCategory.collateral_lending_pct).
* Guarantors: monthly salary x 33% ("max monthly deductible") x loan term in months.
  Guarantor capacity is not reduced by the lending %.
* Total collateral value (C39) = categories at the lending % + guarantor capacity.
* Coverage (C41) = total collateral value / (loan + total interest). Norm 0.80 (Sheet 6).

The gross figures (market or forced-sale values) stay in collateral_*_value and
collateral_total_value; collateral_coverage_ratio stays gross / loan amount for the policy checks.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

GUARANTOR_DEDUCTIBLE_SHARE = Decimal('0.33')
DEFAULT_LENDING_PCT = Decimal('50')
COVERAGE_NORM = Decimal('0.8')


def _d(value) -> Optional[Decimal]:
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def lending_pct(loan_request) -> Decimal:
    """The product's lending % (0-100)."""
    category = getattr(loan_request, 'category', None)
    pct = _d(getattr(category, 'collateral_lending_pct', None))
    return pct if pct is not None else DEFAULT_LENDING_PCT


def guarantor_capacity(loan_request, term_months) -> Dict[str, Any]:
    """Excel rows 33-37: salary x 33% per guarantor, total x term months."""
    rows: List[Dict[str, Any]] = []
    monthly_total = Decimal('0')
    for g in loan_request.guarantors.all().order_by('id') if hasattr(loan_request, 'guarantors') else []:
        income = _d(g.monthly_income_etb)
        deductible = (income * GUARANTOR_DEDUCTIBLE_SHARE).quantize(Decimal('0.01')) if income else None
        if deductible:
            monthly_total += deductible
        rows.append({'name': g.full_name, 'income': income, 'deductible': deductible})
    term = int(term_months or 0)
    with_income = any(r['income'] for r in rows)
    capacity = (monthly_total * term).quantize(Decimal('0.01')) if with_income and term else None
    return {
        'rows': rows,
        'monthly_deductible': monthly_total.quantize(Decimal('0.01')),
        'term_months': term,
        'capacity': capacity,
        'from_guarantors': with_income,
    }


def build_collateral_worksheet(appraisal, basic_info=None) -> Dict[str, Any]:
    """Sheet 5 figures from the appraisal's gross values, the product and the guarantors."""
    from .excel_decision import total_due

    loan = appraisal.loan_request
    if basic_info is None:
        basic_info = getattr(loan, 'basic_info', None)
    pct = lending_pct(loan)
    share = pct / Decimal('100')
    term = getattr(basic_info, 'term_months', None) if basic_info else None

    categories = []
    lending_total = Decimal('0')
    for key, label in (
        ('collateral_immovable_value', 'Immovable assets (land / buildings)'),
        ('collateral_moveable_value', 'Moveable assets (vehicles, machinery, livestock)'),
        ('collateral_intangible_value', 'Cash, blocked savings, shares, bonds, contracts'),
    ):
        gross = _d(getattr(appraisal, key, None))
        lending = (gross * share).quantize(Decimal('0.01')) if gross is not None else None
        if lending:
            lending_total += lending
        categories.append({'key': key, 'label': label, 'gross': gross, 'lending': lending})

    guarantors = guarantor_capacity(loan, term)
    guarantor_value = guarantors['capacity'] if guarantors['from_guarantors'] else _d(appraisal.collateral_guarantors_value)
    if guarantor_value:
        lending_total += guarantor_value

    gross_parts = [c['gross'] for c in categories if c['gross']]
    if gross_parts or guarantor_value:
        gross_total = sum(gross_parts, Decimal('0')) + (guarantor_value or Decimal('0'))
    else:
        # Only a total was entered (older appraisals): count it at the lending %.
        gross_total = _d(appraisal.collateral_total_value)
        if gross_total:
            lending_total = (gross_total * share).quantize(Decimal('0.01'))

    due = total_due(loan, appraisal, basic_info)
    due = _d(due)
    coverage = (lending_total / due).quantize(Decimal('0.0001')) if due and due > 0 else None
    return {
        'lending_pct': pct,
        'categories': categories,
        'guarantors': guarantors,
        'guarantor_value': guarantor_value,
        'gross_total': gross_total,
        'lending_total': lending_total.quantize(Decimal('0.01')),
        'total_due': due.quantize(Decimal('0.01')) if due else None,
        'coverage': coverage,
        'norm': COVERAGE_NORM,
        'ok': coverage is not None and coverage >= COVERAGE_NORM,
    }


def apply_collateral_worksheet(appraisal, basic_info=None) -> Dict[str, Any]:
    """Store the Sheet 5 results on the appraisal (called when Sheet 5 is saved)."""
    ws = build_collateral_worksheet(appraisal, basic_info)
    if ws['guarantors']['from_guarantors']:
        appraisal.collateral_guarantors_value = ws['guarantor_value']
    if ws['gross_total'] is not None:
        appraisal.collateral_total_value = ws['gross_total']
    amount = _d(appraisal.loan_request.amount_requested)
    if appraisal.collateral_total_value and amount and amount > 0:
        appraisal.collateral_coverage_ratio = (
            Decimal(str(appraisal.collateral_total_value)) / amount
        ).quantize(Decimal('0.01'))
    appraisal.collateral_lending_value = ws['lending_total']
    appraisal.collateral_excel_coverage = ws['coverage']
    appraisal.save(update_fields=[
        'collateral_guarantors_value', 'collateral_total_value', 'collateral_coverage_ratio',
        'collateral_lending_value', 'collateral_excel_coverage', 'updated_at',
    ])
    return ws
