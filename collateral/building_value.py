"""Current market value of a pledged building.

The bill of quantities (BOQ) gives the cost to build the building new today. From it:

* Depreciated cost = cost new × (1 − depreciation). Depreciation is age ÷ useful life
  for the structure type, plus extra points for poor condition, never more than the
  policy maximum (70% by default, so an old building keeps at least 30% of its cost).
* Calculated market value = depreciated cost × location factor (prime 1.15 … remote 0.85).
* The engineer may enter a market value from evidence instead: recent sales nearby,
  rent (rent per year × years' purchase) or a broker / kebele estimate. A value further
  from the calculation than the valuation tolerance needs a reason.
* Forced-sale value = market value × forced-sale % (70% by default).

Policy (Collateral policy → building value) decides which value counts toward loan
coverage: market value by default. A building without age and condition recorded is
counted at the BOQ total, as before, and coverage shows a warning.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional

FORMULA = 'building-market-v1: cost new × (1 − depreciation) × location, or evidence'

_ZERO = Decimal('0')


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _policy():
    from collateral.models import CollateralPolicyConfig

    return CollateralPolicyConfig.objects.first() or CollateralPolicyConfig()


def _dec(mapping, key, default) -> Decimal:
    try:
        return Decimal(str((mapping or {}).get(key, default)))
    except Exception:
        return Decimal(str(default))


def cost_new(building) -> Decimal:
    """BOQ total: sum of quantity × unit price."""
    from collateral.models import BuildingValuation

    return _q(sum((r.total or _ZERO) for r in BuildingValuation.objects.filter(building=building)))


def is_assessed(building) -> bool:
    return building.age_years is not None and bool(building.condition) and bool(building.structure_class)


def calculate(building, *, policy=None, rcn: Optional[Decimal] = None, **overrides) -> Dict[str, Any]:
    """All values for one building. overrides let a form preview unsaved inputs."""
    from collateral.models import CollateralPolicyConfig as P

    policy = policy or _policy()
    rcn = cost_new(building) if rcn is None else _q(rcn)
    get = lambda name: overrides[name] if name in overrides else getattr(building, name)  # noqa: E731
    structure = get('structure_class') or ''
    age = get('age_years')
    condition = get('condition') or ''
    location = get('location_grade') or ''
    rent = get('annual_rent')
    entered = get('market_value_entered')

    assessed = age is not None and bool(condition) and bool(structure)
    life = _dec(policy.building_useful_life, structure or 'other', 40)
    max_dep = Decimal(policy.building_max_depreciation_pct)
    age_dep = (Decimal(age) * 100 / life) if (age is not None and life > 0) else _ZERO
    extra = _dec(policy.building_condition_extra, condition, 0) if condition else _ZERO
    dep_pct = min(max_dep, age_dep + extra).quantize(Decimal('0.1'))
    depreciated = _q(rcn * (100 - dep_pct) / 100)
    loc_factor = _dec(policy.building_location_factors, location or 'average', '1.00')
    calculated = _q(depreciated * loc_factor) if assessed else rcn

    rent_value = _q(Decimal(rent) * Decimal(policy.building_rent_years)) if rent else None
    if entered:
        market, source = _q(entered), 'entered'
    elif rent_value and get('market_evidence') == 'rent':
        market, source = rent_value, 'rent'
    else:
        market, source = calculated, ('calculated' if assessed else 'cost_new')
    forced = _q(market * Decimal(policy.building_forced_sale_pct) / 100)

    basis = policy.building_value_basis
    if not assessed and not entered:
        counted = rcn  # not assessed yet: as before
    elif basis == P.BASIS_COST_NEW:
        counted = rcn
    elif basis == P.BASIS_FORCED_SALE:
        counted = forced
    else:
        counted = market
    return {
        'cost_new': rcn,
        'assessed': assessed,
        'useful_life': life,
        'age_depreciation_pct': age_dep.quantize(Decimal('0.1')),
        'condition_extra_pct': extra,
        'depreciation_pct': dep_pct,
        'max_depreciation_pct': max_dep,
        'depreciated_cost': depreciated,
        'location_factor': loc_factor,
        'calculated_market': calculated,
        'rent_value': rent_value,
        'rent_years': Decimal(policy.building_rent_years),
        'entered_market': _q(entered) if entered else None,
        'market_value': market,
        'market_source': source,
        'forced_sale_pct': policy.building_forced_sale_pct,
        'forced_sale': forced,
        'basis': basis,
        'basis_label': dict(P.BASIS_CHOICES).get(basis, basis),
        'counted': counted,
    }


def counted_value(building, *, policy=None) -> Decimal:
    """The value this building adds to loan coverage."""
    return calculate(building, policy=policy)['counted']


def loan_buildings(loan, *, policy=None) -> List[Dict[str, Any]]:
    from collateral.models import Building

    policy = policy or _policy()
    return [{'building': b, **calculate(b, policy=policy)}
            for b in Building.objects.filter(loan_request=loan).order_by('id')]


def needs_reason(values: Dict[str, Any], tolerance_pct: Optional[int] = None) -> bool:
    """An entered value far from the calculated one must be explained."""
    from collateral.valuation_method import override_needed

    if values.get('entered_market') is None or not values.get('assessed'):
        return False
    return override_needed(values['calculated_market'], values['entered_market'], tolerance_pct)


def coverage_flags(loan) -> List[Dict[str, str]]:
    """Warnings for the coverage panel: buildings not yet assessed."""
    from loans.collateral_kind import engines_for_loan

    policy = _policy()
    if not policy.building_market_flag_unassessed or not engines_for_loan(loan)['building']:
        return []
    flags = []
    for row in loan_buildings(loan, policy=policy):
        if not row['assessed'] and row['entered_market'] is None and row['cost_new'] > 0:
            flags.append({
                'level': 'warn', 'key': 'building_not_assessed',
                'message': (f'Building “{row["building"].name}”: age, condition and structure type are not '
                            f'recorded, so it counts at the cost to build new ({row["cost_new"]:,.2f}), '
                            f'not its current market value.'),
            })
    return flags


def save_assessment(building, cleaned: Dict[str, Any], *, user=None, reason: str = ''):
    """Save the engineer's inputs and write the methodology record. Returns the values."""
    from django.utils import timezone

    from collateral.models import CollateralValuationRecord as R
    from collateral.valuation_method import record_valuation

    for name in ('structure_class', 'age_years', 'condition', 'location_grade', 'annual_rent',
                 'market_value_entered', 'market_evidence', 'market_evidence_note'):
        if name in cleaned:
            setattr(building, name, cleaned[name])
    building.market_valued_by = user if getattr(user, 'is_authenticated', False) else None
    building.market_valued_at = timezone.now()
    building.save()
    values = calculate(building)
    record_valuation(
        building.loan_request,
        asset_type=R.ASSET_BUILDING_VALUE,
        asset_id=building.pk,
        asset_label=building.name,
        formula_version=FORMULA,
        inputs={
            'cost_new': values['cost_new'], 'structure_class': building.structure_class,
            'age_years': building.age_years, 'condition': building.condition,
            'location_grade': building.location_grade, 'useful_life': values['useful_life'],
            'depreciation_pct': values['depreciation_pct'], 'location_factor': values['location_factor'],
            'annual_rent': building.annual_rent, 'rent_years': values['rent_years'],
            'market_evidence': building.market_evidence, 'evidence_note': building.market_evidence_note,
            'market_source': values['market_source'], 'forced_sale_pct': values['forced_sale_pct'],
            'forced_sale': values['forced_sale'], 'basis': values['basis'], 'counted': values['counted'],
        },
        suggestion={'source': R.SOURCE_COST, 'value': values['calculated_market'],
                    'note': 'Depreciated cost × location factor'},
        final_value=values['market_value'],
        override_reason=reason,
        user=user,
    )
    return values
