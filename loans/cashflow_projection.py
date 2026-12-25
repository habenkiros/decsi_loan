"""Sheet 3 balance sheet, other cash sources, 12-month projection and the before / after-loan
ratios that Sheet 6 scores, as in the Excel "(3)Cashflow Analysis" and "(6)Summary and Decision".

Balance sheet (rows 75-91)
    Line items add up to current assets, fixed assets, current and long-term liabilities; equity is
    total assets less total liabilities. With the build-up, blank receivables, inventory and payables
    take the Excel's links: credit sales (C77), closing stock (C79) and credit purchases (G75).
Other cash sources (rows 62-67)
    Annual inflows (+) and outflows (-) by type; their total fills other income / expenses (÷ 12).
12-month projection (rows 114-148)
    Each month = the average of the historical and projected cash-basis year ÷ 12 x that month's
    seasonality % (VAT / TOT from the projected year only, as the Excel). Other sources are spread
    evenly. Ending cash runs on from cash + bank. Unlike the Excel, the new loan's money is not put in
    month 1, so it does not count as repayment capacity.
Ratios (Sheet 3 J79-L87, Sheet 6 C19-E24)
    Before the loan: (cash + bank) / current liabilities; liabilities / equity; debt service ratio
    (cash-basis profit + other sources) x loan years / loan plus interest; the same on profit alone;
    net profit / net sales.
    After the loan: 12-month operating cash / (current liabilities x inventory growth + a year's
    principal); (liabilities x inventory growth + loan) / (equity + projected profit); (opening cash +
    12-month net cash) x loan years / loan plus interest; 12-month operating cash x loan years / loan
    plus interest; projected margin; months with negative cash flow.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

ZERO = Decimal('0')

OTHER_SOURCES = [
    ('asset', 'Sale (purchase) of fixed assets'),
    ('loans', 'Other loans received (repayments, principal + interest)'),
    ('iqqub', 'Iqqub received (payments)'),
    ('other_business', 'Other business inflow (outflow)'),
    ('household', 'Household income (expenses)'),
    ('other', 'Other inflows (outflows)'),
]

BS_CURRENT_ASSETS = [
    ('bs_cash', 'Cash'), ('bs_bank', 'Cash in MFI / bank'), ('bs_receivables', 'Accounts receivable'),
    ('bs_iqqub_receivable', 'Iqqub receivable'), ('bs_inventory', 'Inventory'),
    ('bs_prepaid', 'Prepaid expenses'), ('bs_other_current', 'Other current assets'),
]
BS_FIXED_ASSETS = [
    ('bs_furniture', 'Furniture'), ('bs_machines', 'Machines, vehicles and equipment'),
    ('bs_buildings_land', 'Buildings / land'),
]
BS_CURRENT_LIABILITIES = [
    ('bs_payables', 'Accounts payable'), ('bs_short_term_loans', 'Short-term loans'),
    ('bs_iqqub_payables', 'Iqqub payables'), ('bs_current_ltd', 'Current portion of long-term debt'),
]
BS_LONG_TERM = [('bs_long_term_debt', 'Long-term debt'), ('bs_other_long_term', 'Other long-term debt')]
BS_LINE_FIELDS = [f for f, _l in BS_CURRENT_ASSETS + BS_FIXED_ASSETS + BS_CURRENT_LIABILITIES + BS_LONG_TERM]
# Lines that only the itemised balance sheet has (inventory is also a plain total field).
BS_ITEM_ONLY = [f for f in BS_LINE_FIELDS if f != 'bs_inventory']

MONTHS = 12


def _d(value) -> Optional[Decimal]:
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _q(value: Optional[Decimal], places: str = '0.01') -> Optional[Decimal]:
    if value is None:
        return None
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _get(values, name, default=None):
    v = values.get(name, default) if isinstance(values, dict) else getattr(values, name, default)
    return default if v is None or v == '' else v


def _ratio(num, den) -> Optional[Decimal]:
    if num is None or den is None or den == 0:
        return None
    return num / den


# --- Other sources ----------------------------------------------------------------------------

def other_sources(values) -> Dict[str, Any]:
    saved = _get(values, 'cf_other_sources', {}) or {}
    rows, total, filled = [], ZERO, False
    for key, label in OTHER_SOURCES:
        amount = _d(saved.get(key))
        if amount is not None:
            filled = True
            total += amount
        rows.append({'key': key, 'label': label, 'amount': amount})
    inflow = sum((r['amount'] for r in rows if r['amount'] and r['amount'] > 0), ZERO)
    outflow = -sum((r['amount'] for r in rows if r['amount'] and r['amount'] < 0), ZERO)
    return {
        'rows': rows, 'filled': filled, 'total': _q(total),
        'monthly_income': _q(inflow / MONTHS), 'monthly_expenses': _q(outflow / MONTHS),
    }


# --- Balance sheet ----------------------------------------------------------------------------

def balance_sheet(values, buildup=None) -> Dict[str, Any]:
    """Line items, totals and equity. `itemised` is False when no line-only item is filled."""
    itemised = any(_d(_get(values, f)) is not None for f in BS_ITEM_ONLY)
    suggested = {}
    if itemised and buildup and buildup.get('active'):
        links = {
            'bs_receivables': buildup['credit_sales'],
            'bs_inventory': buildup['closing_stock'],
            'bs_payables': buildup['credit_purchases'],
        }
        for field, value in links.items():
            if _d(_get(values, field)) is None and value:
                suggested[field] = value

    def line(field):
        v = _d(_get(values, field))
        return v if v is not None else suggested.get(field)

    def group(spec):
        rows = [{'field': f, 'label': l, 'value': line(f), 'linked': f in suggested} for f, l in spec]
        return rows, sum((r['value'] or ZERO for r in rows), ZERO)

    ca_rows, ca = group(BS_CURRENT_ASSETS)
    fa_rows, fa = group(BS_FIXED_ASSETS)
    cl_rows, cl = group(BS_CURRENT_LIABILITIES)
    lt_rows, lt = group(BS_LONG_TERM)
    cash = (line('bs_cash') or ZERO) + (line('bs_bank') or ZERO)
    if itemised:
        totals = {
            'bs_current_assets': _q(ca), 'bs_current_liabilities': _q(cl), 'bs_inventory': line('bs_inventory'),
            'bs_total_assets': _q(ca + fa), 'bs_total_liabilities': _q(cl + lt), 'bs_equity': _q(ca + fa - cl - lt),
        }
    else:
        totals = {f: _d(_get(values, f)) for f in (
            'bs_current_assets', 'bs_current_liabilities', 'bs_inventory',
            'bs_total_assets', 'bs_total_liabilities', 'bs_equity',
        )}
    return {
        'itemised': itemised, 'suggested': suggested, 'cash': _q(cash) if itemised else None,
        'groups': [
            ('Current assets', ca_rows, _q(ca)), ('Fixed assets', fa_rows, _q(fa)),
            ('Current liabilities', cl_rows, _q(cl)), ('Long-term liabilities', lt_rows, _q(lt)),
        ],
        'totals': totals,
    }


# --- 12-month projection ----------------------------------------------------------------------

def seasonality(values) -> List[Decimal]:
    saved = list(_get(values, 'cf_seasonality', []) or [])
    out = []
    for i in range(MONTHS):
        pct = _d(saved[i]) if i < len(saved) else None
        out.append((pct if pct is not None else Decimal('100')) / Decimal('100'))
    return out


def seasonality_set(values) -> bool:
    return any(f != Decimal('1') for f in seasonality(values))


def projection(values, buildup, opening_cash: Optional[Decimal], other_annual: Decimal) -> Optional[Dict[str, Any]]:
    """Excel rows 116-148. None when there is nothing to project from."""
    season = seasonality(values)
    if buildup and buildup.get('active'):
        hist, proj = buildup['cash'], buildup['cash_projected']
        sales_m = (hist['sales'] + proj['sales']) / 2 / MONTHS
        vat_m = proj['vat'] / MONTHS
        cogs_m = (hist['cogs'] + proj['cogs']) / 2 / MONTHS
        exp_m = sum((hist['expenses'][k] + proj['expenses'][k] for k in hist['expenses']), ZERO) / 2 / MONTHS
        tax_m = (hist['profit_tax'] + proj['profit_tax']) / 2 / MONTHS
        out_m = cogs_m + exp_m + tax_m
    else:
        income = _d(_get(values, 'monthly_business_income')) or _d(_get(values, 'cf_monthly_sales'))
        expenses = _d(_get(values, 'monthly_business_expenses'))
        if income is None and expenses is None:
            return None
        sales_m, vat_m, out_m = income or ZERO, ZERO, expenses or ZERO
    other_m = other_annual / MONTHS
    cash = opening_cash or ZERO
    months, ops_total, negative = [], ZERO, 0
    for i, s in enumerate(season):
        sales, vat, outflows = sales_m * s, vat_m * s, out_m * s
        ops = sales - vat - outflows
        net = ops + other_m
        cash += net
        ops_total += ops
        if net < 0:
            negative += 1
        months.append({
            'month': i + 1, 'season_pct': _q(s * 100, '1'), 'sales': _q(sales), 'vat': _q(vat),
            'outflows': _q(outflows), 'operations': _q(ops), 'other': _q(other_m), 'net': _q(net),
            'ending_cash': _q(cash),
        })
    return {
        'months': months, 'opening_cash': _q(opening_cash or ZERO), 'operations_total': _q(ops_total),
        'net_total': _q(ops_total + other_annual), 'ending_cash': _q(cash), 'negative_months': negative,
    }


# --- Before / after-loan ratios -----------------------------------------------------------------

def loan_years(basic_info) -> Optional[Decimal]:
    """Excel F48 / F46: repayment years (term less grace)."""
    term = getattr(basic_info, 'term_months', None) if basic_info else None
    if not term:
        return None
    grace = getattr(basic_info, 'grace_period_months', None) or 0
    years = Decimal(term - grace) / Decimal(12)
    return years if years > 0 else None


def build_projection(appraisal, basic_info=None) -> Dict[str, Any]:
    """Everything Sheet 3 shows below the build-up, plus the ratios Sheet 6 scores."""
    from .cashflow_buildup import buildup_for_appraisal, growth_factors
    from .excel_decision import total_due

    loan = appraisal.loan_request
    if basic_info is None:
        basic_info = getattr(loan, 'basic_info', None)
    buildup = buildup_for_appraisal(appraisal)
    others = other_sources(appraisal)
    bs = balance_sheet(appraisal, buildup)
    totals = bs['totals']
    opening = bs['cash']
    use_projection = buildup['active'] or seasonality_set(appraisal)
    if others['filled']:
        other_annual = others['total']
    else:
        other_annual = (
            (_d(appraisal.other_monthly_income) or ZERO) - (_d(appraisal.other_monthly_expenses) or ZERO)
        ) * MONTHS
    proj = projection(appraisal, buildup, opening, other_annual) if use_projection else None

    years = loan_years(basic_info)
    due = _d(total_due(loan, appraisal, basic_info)) if basic_info else None
    amount = _d(loan.amount_requested)

    def per_due(annual):
        if annual is None or not years or not due:
            return None
        return annual * years / due

    cl, tl, eq = totals['bs_current_liabilities'], totals['bs_total_liabilities'], totals['bs_equity']

    before: Dict[str, Optional[Decimal]] = {}
    after: Dict[str, Optional[Decimal]] = {}
    if bs['itemised']:
        before['acid_test'] = _ratio(opening, cl)
    else:
        before['acid_test'] = _d(appraisal.ratio_acid_test)
    before['debt_equity'] = _ratio(tl, eq) if eq and eq > 0 else _d(appraisal.ratio_debt_equity)

    if buildup['active']:
        cash_profit = buildup['cash']['net_profit']
        before['dsr_aggregate'] = per_due(cash_profit + other_annual)
        before['dsr_operating'] = per_due(cash_profit)
        a = buildup['accrual']
        before['net_margin'] = _ratio(a['net_profit'], a['net_sales'])
    else:
        before['dsr_aggregate'] = per_due(_d(appraisal.cf_annual_net_cashflow))
        before['dsr_operating'] = None
        before['net_margin'] = None

    if buildup['active'] and proj:
        g = growth_factors(appraisal.cf_growth)
        principal_year = (amount / Decimal(basic_info.term_months) * 12) if amount and basic_info and basic_info.term_months else None
        if cl is not None and principal_year:
            after['acid_test'] = _ratio(proj['operations_total'], cl * g['inventory'] + principal_year)
        projected_profit = buildup['accrual_projected']['net_profit']
        if tl is not None and eq is not None and amount is not None:
            den = eq + projected_profit
            after['debt_equity'] = _ratio(tl * g['inventory'] + amount, den) if den > 0 else None
        after['dsr_aggregate'] = per_due(proj['opening_cash'] + proj['net_total'])
        after['dsr_operating'] = per_due(proj['operations_total'])
        p = buildup['accrual_projected']
        after['net_margin'] = _ratio(p['net_profit'], p['net_sales'])
    if proj:
        after['negative_months'] = Decimal(proj['negative_months'])

    return {
        'buildup': buildup, 'other_sources': others, 'balance_sheet': bs, 'projection': proj,
        'years': years, 'total_due': _q(due), 'other_annual': _q(other_annual),
        'before': {k: _q(v, '0.0001') for k, v in before.items()},
        'after': {k: _q(v, '0.0001') for k, v in after.items()},
    }
