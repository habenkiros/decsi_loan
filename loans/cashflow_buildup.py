"""Sheet 3 build-up, as in the Excel "(3)Cashflow Analysis".

Sales and purchases
    Annual value = units per period x unit price x periods a year (day 360, week 52, month 12).
    Cash share (F4, F5) splits each into cash and credit.
Inventory and COGS (C44)
    COGS = opening inventory + purchases - (purchase stock + WIP/other stock + sales stock).
    Stock is units x unit price; the Excel values sales stock at the selling price, and so does this.
    The cash basis (F44) uses cash purchases instead of all purchases.
VAT / TOT (C40)
    Sales of 500,000 or more a year: VAT = sales / 1.15 x 15% - purchases / 1.15 x 15%.
    Otherwise TOT = sales / 1.1 x 10% (rate set per appraisal; the Excel uses 10%).
    Not below zero: a VAT credit is carried forward, not paid out. (The Excel can go negative.)
Profit tax (C56)
    30% of profit before tax, only when there is a profit. (The Excel taxes losses negatively.)
Growth (rows 99-108)
    Projected year = historical x (1 + growth %) per line; inventory growth scales COGS and input VAT.

The cash-basis year feeds Sheet 3's monthly sales, COGS and taxes (÷ 12): the Excel's debt service
ratio uses the cash-basis profit (F58).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional

PERIODS_PER_YEAR = {'day': Decimal(360), 'week': Decimal(52), 'month': Decimal(12)}
VAT_THRESHOLD = Decimal('500000')
VAT_RATE = Decimal('0.15')
PROFIT_TAX_RATE = Decimal('0.30')
ZERO = Decimal('0')
CENT = Decimal('0.01')

# Excel Sheet 3 expense lines after COGS, with the monthly field each comes from.
EXPENSE_LINES = [
    ('salaries', 'Salaries', 'cf_monthly_salaries'),
    ('rent', 'Rent', 'cf_monthly_rent'),
    ('utilities', 'Utilities (electricity, water, etc.)', 'cf_monthly_utilities'),
    ('transport', 'Transport (including fuel)', 'cf_monthly_transport'),
    ('repairs', 'Repairs and maintenance', 'cf_monthly_repairs'),
    ('interest', 'Interest on loans', 'cf_monthly_interest'),
    ('lease', 'Rent expense (lease)', 'cf_monthly_lease'),
    ('other', 'Other expenses', 'cf_monthly_other_operating'),
]
GROWTH_LINES = [('sales', 'Sales'), ('inventory', 'Raw material / inventory')] + [
    (key, label) for key, label, _field in EXPENSE_LINES
]


def _d(value) -> Optional[Decimal]:
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _q(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _get(values, name, default=None):
    if isinstance(values, dict):
        v = values.get(name, default)
    else:
        v = getattr(values, name, default)
    return default if v is None or v == '' else v


def growth_factors(growth: Optional[dict]) -> Dict[str, Decimal]:
    out = {}
    for key, _label in GROWTH_LINES:
        pct = _d(((growth or {}).get(key) or {}).get('pct'))
        out[key] = Decimal('1') + (pct or ZERO) / Decimal('100')
    return out


def _items(items: Iterable, per_year: Decimal) -> List[Dict[str, Any]]:
    rows = []
    for item in items:
        qty = _d(_get(item, 'quantity'))
        price = _d(_get(item, 'unit_price'))
        stock = _d(_get(item, 'stock_units'))
        if qty is None and price is None and stock is None:
            continue
        annual = _q((qty or ZERO) * (price or ZERO) * per_year)
        stock_value = _q((stock or ZERO) * (price or ZERO))
        rows.append({
            'description': _get(item, 'description', ''), 'quantity': qty, 'unit_price': price,
            'stock_units': stock, 'annual': annual, 'stock_value': stock_value,
        })
    return rows


def _vat_tot(regime: str, sales: Decimal, purchases: Decimal, inventory_growth: Decimal, tot_rate: Decimal):
    """Excel C40 / E40. Returns (amount, label)."""
    if regime == 'none' or sales <= 0:
        return ZERO, 'None'
    use_vat = regime == 'vat' or (regime == 'auto' and sales >= VAT_THRESHOLD)
    if use_vat:
        amount = sales / Decimal('1.15') * VAT_RATE - inventory_growth * (purchases / Decimal('1.15') * VAT_RATE)
        return _q(max(amount, ZERO)), 'VAT 15%'
    return _q(sales / (Decimal('1') + tot_rate) * tot_rate), f'TOT {tot_rate * 100:.0f}%'


def _statement(sales, purchases, opening, closing_stock, expenses, regime, tot_rate, inv_growth=Decimal('1')):
    vat, vat_label = _vat_tot(regime, sales, purchases, inv_growth, tot_rate)
    net_sales = sales - vat
    cogs = _q(opening + purchases - closing_stock)
    total_expenses = cogs + sum(expenses.values(), ZERO)
    pbt = net_sales - total_expenses
    profit_tax = _q(pbt * PROFIT_TAX_RATE) if pbt > 0 else ZERO
    return {
        'sales': _q(sales), 'vat': vat, 'vat_label': vat_label, 'net_sales': _q(net_sales),
        'cogs': cogs, 'expenses': {k: _q(v) for k, v in expenses.items()},
        'total_expenses': _q(total_expenses), 'pbt': _q(pbt), 'profit_tax': profit_tax,
        'net_profit': _q(pbt - profit_tax),
    }


def build_cashflow_buildup(values, sales_items: Iterable, purchase_items: Iterable) -> Dict[str, Any]:
    """`values`: the appraisal or a dict of its Sheet 3 fields. Items: objects or dicts."""
    sales_per_year = PERIODS_PER_YEAR.get(_get(values, 'cf_sales_period', 'day'), Decimal(360))
    purchase_per_year = PERIODS_PER_YEAR.get(_get(values, 'cf_purchase_period', 'week'), Decimal(52))
    sales_cash = (_d(_get(values, 'cf_sales_cash_pct', 100)) or ZERO) / Decimal('100')
    purchase_cash = (_d(_get(values, 'cf_purchase_cash_pct', 100)) or ZERO) / Decimal('100')
    regime = _get(values, 'cf_tax_regime', 'auto')
    tot_rate = (_d(_get(values, 'cf_tot_rate_pct', 10)) or ZERO) / Decimal('100')
    opening = _d(_get(values, 'cf_opening_inventory')) or ZERO
    wip = _d(_get(values, 'cf_wip_stock_value')) or ZERO

    sales_rows = _items(sales_items, sales_per_year)
    purchase_rows = _items(purchase_items, purchase_per_year)
    sales = sum((r['annual'] for r in sales_rows), ZERO)
    purchases = sum((r['annual'] for r in purchase_rows), ZERO)
    cash_sales = _q(sales * sales_cash)
    cash_purchases = _q(purchases * purchase_cash)
    sales_stock = sum((r['stock_value'] for r in sales_rows), ZERO)
    purchase_stock = sum((r['stock_value'] for r in purchase_rows), ZERO)
    closing_stock = sales_stock + purchase_stock + wip

    expenses = {
        key: (_d(_get(values, field)) or ZERO) * Decimal('12') for key, _label, field in EXPENSE_LINES
    }
    g = growth_factors(_get(values, 'cf_growth', {}) or {})
    projected_expenses = {k: v * g[k] for k, v in expenses.items()}

    accrual = _statement(sales, purchases, opening, closing_stock, expenses, regime, tot_rate)
    cash = _statement(cash_sales, cash_purchases, opening, closing_stock, expenses, regime, tot_rate)
    # Excel E44 / G44: projected COGS = historical COGS x inventory growth.
    accrual_p = _statement(sales * g['sales'], purchases, opening, closing_stock, projected_expenses,
                           regime, tot_rate, g['inventory'])
    cash_p = _statement(cash_sales * g['sales'], cash_purchases, opening, closing_stock, projected_expenses,
                        regime, tot_rate, g['inventory'])
    for proj, hist in ((accrual_p, accrual), (cash_p, cash)):
        proj['cogs'] = _q(hist['cogs'] * g['inventory'])
        proj['total_expenses'] = _q(proj['cogs'] + sum(proj['expenses'].values(), ZERO))
        proj['pbt'] = _q(proj['net_sales'] - proj['total_expenses'])
        proj['profit_tax'] = _q(proj['pbt'] * PROFIT_TAX_RATE) if proj['pbt'] > 0 else ZERO
        proj['net_profit'] = _q(proj['pbt'] - proj['profit_tax'])

    statements = (accrual, accrual_p, cash, cash_p)
    statement_rows = [
        ('Sales (gross)', [x['sales'] for x in statements], False),
        (accrual['vat_label'] if accrual['vat_label'] != 'None' else 'VAT / TOT', [x['vat'] for x in statements], False),
        ('Sales (net)', [x['net_sales'] for x in statements], True),
        ('Cost of goods sold', [x['cogs'] for x in statements], False),
    ] + [
        (label, [x['expenses'][key] for x in statements], False) for key, label, _f in EXPENSE_LINES
    ] + [
        ('Profit before tax', [x['pbt'] for x in statements], True),
        ('Profit tax (30%)', [x['profit_tax'] for x in statements], False),
        ('Net profit after tax', [x['net_profit'] for x in statements], True),
    ]

    active = sales > 0
    monthly = None
    if active:
        monthly = {
            'cf_monthly_sales': _q(cash['sales'] / 12),
            'cf_monthly_cogs': _q(cash['cogs'] / 12),
            'cf_monthly_taxes': _q((cash['vat'] + cash['profit_tax']) / 12),
        }
    return {
        'active': active,
        'sales_rows': sales_rows,
        'purchase_rows': purchase_rows,
        'sales': _q(sales), 'cash_sales': cash_sales, 'credit_sales': _q(sales - cash_sales),
        'purchases': _q(purchases), 'cash_purchases': cash_purchases,
        'credit_purchases': _q(purchases - cash_purchases),
        'sales_stock': _q(sales_stock), 'purchase_stock': _q(purchase_stock), 'wip': _q(wip),
        'closing_stock': _q(closing_stock), 'opening_inventory': _q(opening),
        'accrual': accrual, 'cash': cash, 'accrual_projected': accrual_p, 'cash_projected': cash_p,
        'statement_rows': statement_rows,
        'monthly': monthly,
    }


def buildup_for_appraisal(appraisal) -> Dict[str, Any]:
    items = list(appraisal.trade_items.all()) if appraisal.pk else []
    return build_cashflow_buildup(
        appraisal,
        [i for i in items if i.kind == 'sale'],
        [i for i in items if i.kind == 'purchase'],
    )


def annotate_item_forms(formset, values, kind: str) -> None:
    """Set `form.annual_value` on each saved item form (units x price x periods a year)."""
    field = 'cf_sales_period' if kind == 'sale' else 'cf_purchase_period'
    per_year = PERIODS_PER_YEAR.get(_get(values, field, 'day' if kind == 'sale' else 'week'), Decimal(12))
    for form in formset.forms:
        inst = form.instance
        qty, price = _d(inst.quantity), _d(inst.unit_price)
        form.annual_value = _q(qty * price * per_year) if inst.pk and qty is not None and price is not None else None
