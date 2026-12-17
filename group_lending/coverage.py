"""Group collateral cover: sum pledged collateral (and savings, if policy says so) across members."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List

ZERO = Decimal('0')


def _q(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(Decimal('0.01'))


def group_collateral_cover(app) -> Dict[str, Any]:
    """Cover for a group application against the group's total amount, with a per-member breakdown.

    Solidarity: each member has their own loan file, so collateral is summed per member.
    Group loan: one loan file for the group; its collateral is one line, members add savings.
    """
    from collateral.policy import get_collateral_policy
    from loans.collateral_kind import compute_engine_totals

    policy = get_collateral_policy()
    count_savings = bool(policy.group_count_savings)
    min_ratio = Decimal(str(policy.group_min_coverage_ratio or 0))

    rows: List[Dict[str, Any]] = []
    total_collateral = ZERO
    total_savings = ZERO
    for line in app.participating():
        amount = line.recommended_amount if line.recommended_amount is not None else line.requested_amount
        collateral = ZERO
        if line.loan_request_id:
            collateral = _q(compute_engine_totals(line.loan_request)['grand_total'])
        savings = _q(line.member.savings_balance)
        cover = collateral + (savings if count_savings else ZERO)
        rows.append({
            'name': line.member.full_name,
            'loan': line.loan_request,
            'amount': _q(amount),
            'collateral': collateral,
            'savings': savings,
            'cover': cover,
            'ratio_pct': _q(cover * 100 / _q(amount)) if amount else None,
        })
        total_collateral += collateral
        total_savings += savings

    group_file_collateral = ZERO
    if not app.is_solidarity and app.loan_request_id:
        group_file_collateral = _q(compute_engine_totals(app.loan_request)['grand_total'])
        total_collateral += group_file_collateral

    total_amount = _q(app.total_recommended() or app.total_requested())
    total_cover = total_collateral + (total_savings if count_savings else ZERO)
    ratio = (total_cover / total_amount).quantize(Decimal('0.0001')) if total_amount > 0 else None
    ratio_pct = _q(total_cover * 100 / total_amount) if total_amount > 0 else None
    min_pct = _q(min_ratio * 100)

    def pct(x: Decimal) -> str:
        return f"{x.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}".rstrip('0').rstrip('.') + '%'
    if ratio is None:
        status, message = 'none', 'No amounts entered yet.'
    elif ratio < min_ratio:
        status = 'low'
        message = (
            f'Group cover {pct(ratio_pct)} is below the {pct(min_pct)} minimum for group loans. '
            'Add collateral, raise savings or reduce amounts before committee.'
        )
    else:
        status, message = 'ok', f'Group cover {pct(ratio_pct)} meets the {pct(min_pct)} minimum.'
    return {
        'rows': rows,
        'group_file_collateral': group_file_collateral,
        'total_collateral': total_collateral,
        'total_savings': total_savings,
        'count_savings': count_savings,
        'total_cover': total_cover,
        'total_amount': total_amount,
        'ratio': ratio,
        'ratio_pct': ratio_pct,
        'min_ratio_pct': min_pct,
        'status': status,
        'message': message,
        'members_below': sum(
            1 for r in rows if r['ratio_pct'] is not None and r['ratio_pct'] < min_ratio * 100
        ) if app.is_solidarity else 0,
    }
