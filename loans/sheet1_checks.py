"""Sheet 1 checks, as in the Excel "(1)Basic Info and loan request".

* Women owners % (G26) and women share of staff.
* Cash contribution as % of the loan (D46).
* Purpose split: working capital and investment, each % of loan + contribution; they must add up (F51).
* Project cost table: working-capital and investment items; sub-totals reconciled with the split
  (F67: WC items + cash = WC purpose; F78: investment items = investment purpose).
* Residual cash = loan + contribution - items (E79): "EXCESS CASH" above 20% of the total (G79),
  "NEGATIVE CASH" below 0 (G80).
* FT equivalent of part-time and seasonal hours. The Excel divides monthly hours by 56 x 52 (a yearly
  figure); here the monthly hours are divided by a month's share of that, 56 x 52 / 12.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

EXCESS_CASH_SHARE = Decimal('0.20')
FT_HOURS_PER_YEAR = Decimal(56 * 52)
FT_HOURS_PER_MONTH = FT_HOURS_PER_YEAR / Decimal(12)


def _d(value) -> Optional[Decimal]:
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _share(part, whole) -> Optional[Decimal]:
    part, whole = _d(part), _d(whole)
    if part is None or not whole:
        return None
    return (part / whole).quantize(Decimal('0.0001'))


def ft_equivalent(hours_per_month) -> Optional[Decimal]:
    hours = _d(hours_per_month)
    if hours is None:
        return None
    return (hours / FT_HOURS_PER_MONTH).quantize(Decimal('0.01'))


def _line_value(line) -> Decimal:
    value = line.compute_value() if hasattr(line, 'compute_value') else line.value
    return _d(value) or Decimal('0')


def build_sheet1_checks(basic_info, loan_request=None, lines=None) -> Dict[str, Any]:
    """Excel Sheet 1 derived figures and warnings. `lines` defaults to the saved purpose lines."""
    from .models import AppraisalPurposeLine

    loan_request = loan_request or basic_info.loan_request
    loan = _d(loan_request.amount_requested) or Decimal('0')
    contribution = _d(basic_info.cash_contribution) or Decimal('0')
    total = loan + contribution

    if lines is None:
        lines = list(basic_info.purpose_lines.all()) if basic_info.pk else []
    wc_items = sum((_line_value(l) for l in lines if l.line_type != AppraisalPurposeLine.TYPE_INVESTMENT), Decimal('0'))
    inv_items = sum((_line_value(l) for l in lines if l.line_type == AppraisalPurposeLine.TYPE_INVESTMENT), Decimal('0'))
    has_items = any(_line_value(l) for l in lines)

    wc_purpose = _d(basic_info.purpose_working_capital)
    inv_purpose = _d(basic_info.purpose_investment)
    has_split = wc_purpose is not None or inv_purpose is not None

    cash = total - wc_items - inv_items
    cash_share = _share(cash, total) if total else None

    warnings: List[str] = []
    split_ok = None
    if has_split and total:
        split_ok = (wc_purpose or Decimal('0')) + (inv_purpose or Decimal('0')) == total
        if not split_ok:
            warnings.append(
                f'Loan purpose split {(wc_purpose or 0) + (inv_purpose or 0):,.2f} does not equal '
                f'loan plus cash contribution {total:,.2f}.'
            )
    wc_ok = inv_ok = None
    if has_split and has_items:
        wc_ok = wc_items + cash == (wc_purpose or Decimal('0'))
        inv_ok = inv_items == (inv_purpose or Decimal('0'))
        if not inv_ok:
            warnings.append(
                f'Investment items {inv_items:,.2f} do not match the investment purpose {(inv_purpose or 0):,.2f}.'
            )
        if not wc_ok:
            warnings.append(
                f'Working-capital items plus cash {wc_items + cash:,.2f} do not match the '
                f'working-capital purpose {(wc_purpose or 0):,.2f}.'
            )
    excess = negative = False
    if has_items and total:
        if cash < 0:
            negative = True
            warnings.append(f'Negative cash: the items cost {-cash:,.2f} more than the loan plus contribution.')
        elif cash_share is not None and cash_share > EXCESS_CASH_SHARE:
            excess = True
            warnings.append(
                f'Excess cash: {cash:,.2f} ({cash_share * 100:.0f}% of loan plus contribution) is not tied '
                f'to any item. Check the request amount.'
            )

    owners = basic_info.number_business_owners
    women_owners = basic_info.women_owners
    if owners is not None and women_owners is not None and women_owners > owners:
        warnings.append('More women owners than owners.')

    staff = []
    for key, label in (
        ('employees_full_time', 'Full-time'),
        ('employees_part_time', 'Part-time'),
        ('employees_seasonal', 'Seasonal'),
        ('family_members', 'Family members'),
    ):
        current = getattr(basic_info, 'family_members_employed' if key == 'family_members' else key)
        women = getattr(basic_info, f'{key}_women')
        planned = getattr(basic_info, f'{key}_planned')
        if current is not None and women is not None and women > current:
            warnings.append(f'{label} staff: more women ({women}) than current staff ({current}).')
        staff.append({'key': key, 'label': label, 'current': current, 'women': women, 'planned': planned})

    return {
        'loan': loan,
        'contribution': contribution,
        'total': total,
        'contribution_pct': _share(contribution, loan),
        'women_owners_pct': _share(women_owners, owners),
        'wc_purpose': wc_purpose,
        'inv_purpose': inv_purpose,
        'wc_purpose_pct': _share(wc_purpose, total),
        'inv_purpose_pct': _share(inv_purpose, total),
        'split_ok': split_ok,
        'wc_items': wc_items,
        'inv_items': inv_items,
        'wc_ok': wc_ok,
        'inv_ok': inv_ok,
        'has_items': has_items,
        'cash': cash,
        'cash_share': cash_share,
        'excess_cash': excess,
        'negative_cash': negative,
        'ft_equivalent': ft_equivalent(basic_info.part_time_hours_per_month),
        'staff': staff,
        'warnings': warnings,
    }


def sheet1_gate_warnings(basic_info) -> List[str]:
    """Purpose and cash warnings for the analysis gates (advisory)."""
    if basic_info is None or not basic_info.pk:
        return []
    checks = build_sheet1_checks(basic_info)
    return [f'Sheet 1: {w}' for w in checks['warnings']]
