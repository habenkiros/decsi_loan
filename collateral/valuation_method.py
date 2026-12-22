"""Value suggestions from market bands and past valuations, and the record of how a value was accepted.

Suggestions never set a value on their own: the officer applies one in a single
step and can still change it. Every accepted value is written to
CollateralValuationRecord with its inputs, the bands and past valuations that
fed the suggestion, the suggested and final numbers, and any override reason.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from statistics import median
from typing import Any, Dict, List, Optional

from django.utils import timezone

FORMULA_LAND = 'land-v1: land size (m²) × price per m²'
FORMULA_BUILDING_ROW = 'boq-v1: quantity × unit price'
FORMULA_LIVESTOCK = 'livestock-v1: head count × price per head × age factor × condition factor'
FORMULA_MOVABLE = 'movable-v1: officer estimate (market band reference)'

COMPS_LOOKBACK_DAYS = 365
COMPS_LIMIT = 25
COMPS_GOOD_COUNT = 5


def _q(value) -> Optional[Decimal]:
    if value is None:
        return None
    return Decimal(str(value)).quantize(Decimal('0.01'))


def _median(values: List[Decimal]) -> Optional[Decimal]:
    vals = [Decimal(str(v)) for v in values if v is not None and Decimal(str(v)) > 0]
    if not vals:
        return None
    return _q(median(vals))


def _empty(unit: str = '') -> Dict[str, Any]:
    return {
        'value': None, 'source': 'none', 'confidence': 'none', 'unit': unit,
        'band_id': None, 'band_samples': 0, 'band_low': None, 'band_high': None,
        'comparable_ids': [], 'comparable_count': 0, 'comparable_median': None,
        'band_snapshot': None, 'comparables': [],
        'note': 'No market prices or past valuations for this yet. Enter the price from the site.',
    }


def _choose(unit: str, band, comps: List[tuple], place: str = '') -> Dict[str, Any]:
    """Pick band or comparables; explain how much data stands behind the number.

    comps: list of (id, value) from past accepted valuations (see accepted_q).
    """
    from partners.models import MarketPriceBand

    out = _empty(unit)
    comp_values = [v for _i, v in comps]
    out['comparable_ids'] = [i for i, _v in comps]
    out['comparable_count'] = len(comps)
    out['comparable_median'] = _median(comp_values)
    out['comparables'] = [{'id': i, 'value': str(_q(v))} for i, v in comps]
    min_samples = MarketPriceBand.MIN_SAMPLES_SUGGEST
    where = f' in {place}' if place else ''
    if band is not None and band.median_price:
        out.update({
            'band_id': band.pk, 'band_samples': band.sample_count,
            'band_low': band.p25_price, 'band_high': band.p75_price,
            'band_snapshot': band_snapshot(band, place),
        })
    if band is not None and band.median_price and band.sample_count >= min_samples:
        out.update({
            'value': _q(band.median_price), 'source': 'band', 'confidence': 'good',
            'note': f'Median of {band.sample_count} market quotes{where} (last {band.window_days} days).',
        })
    elif out['comparable_median'] is not None and len(comps) >= COMPS_GOOD_COUNT:
        out.update({
            'value': out['comparable_median'], 'source': 'comps', 'confidence': 'good',
            'note': f'Median of {len(comps)} past accepted valuations at this branch (last 12 months).',
        })
    elif band is not None and band.median_price:
        out.update({
            'value': _q(band.median_price), 'source': 'band', 'confidence': 'low',
            'note': (f'Few prices: only {band.sample_count} market quote{"s" if band.sample_count != 1 else ""}'
                     f'{where} (need {min_samples}). Check the price on site.'),
        })
    elif out['comparable_median'] is not None:
        out.update({
            'value': out['comparable_median'], 'source': 'comps', 'confidence': 'low',
            'note': (f'Few prices: only {len(comps)} past valuation{"s" if len(comps) != 1 else ""} '
                     'at this branch. Check the price on site.'),
        })
    return out


def band_snapshot(band, place: str = '') -> Dict[str, Any]:
    """The band's figures as they were when used: bands are rebuilt when market prices refresh."""
    def money(v):
        return str(_q(v)) if v is not None else None

    return {
        'id': band.pk,
        'place': place,
        'asset_class': band.asset_class,
        'item': band.item_key or '',
        'unit': band.unit or '',
        'median': money(band.median_price),
        'p25': money(band.p25_price),
        'p75': money(band.p75_price),
        'samples': band.sample_count,
        'window_days': band.window_days,
        'last_observed': band.last_observed_at.isoformat() if band.last_observed_at else None,
    }


def accepted_q(prefix: str = 'loan_request__'):
    """Past valuations that count as accepted: collateral approved by Engineering, or (without
    engineering review) on a loan the committee approved; never on a rejected or declined loan."""
    from django.db.models import Q
    from loans.models import LoanRequest

    p = prefix
    reviewed = Q(**{f'{p}collateral_engineering_status': LoanRequest.ENG_COLLATERAL_APPROVED})
    unreviewed = Q(**{f'{p}collateral_engineering_status': LoanRequest.ENG_COLLATERAL_NA,
                      f'{p}committee_status': LoanRequest.COMMITTEE_APPROVED})
    declined = Q(**{f'{p}status__iexact': 'rejected'}) | Q(**{f'{p}committee_status': LoanRequest.COMMITTEE_DECLINED})
    return (reviewed | unreviewed) & ~declined


def _recent(qs, date_field='updated_at'):
    since = timezone.now() - timedelta(days=COMPS_LOOKBACK_DAYS)
    return qs.filter(**{f'{date_field}__gte': since}).order_by(f'-{date_field}')[:COMPS_LIMIT]


# --------------------------------------------------------------------------- suggestions

def suggest_land_price(loan) -> Dict[str, Any]:
    """Price per m² for land on this loan: land band for the loan's woreda, else past land valuations."""
    from collateral.models import LandValuation
    from loans.models import City
    from partners.market_bands import default_market_city_id
    from partners.models import MarketObservation, MarketPriceBand

    city_id = default_market_city_id(loan)
    band = None
    if city_id:
        band = (
            MarketPriceBand.objects.filter(city_id=city_id, asset_class=MarketObservation.ASSET_LAND)
            .order_by('-sample_count').first()
        )
    comps = list(
        _recent(
            LandValuation.objects.filter(
                accepted_q(), loan_request__branch_id=loan.branch_id, unit_price_per_sqm__gt=0,
            ).exclude(loan_request=loan)
        ).values_list('id', 'unit_price_per_sqm')
    )
    place = City.objects.filter(pk=city_id).values_list('name', flat=True).first() if city_id else ''
    return _choose('ETB per m²', band, comps, place or '')


def suggest_livestock_price(loan, species: str) -> Dict[str, Any]:
    """Price per head: livestock band for the species and woreda, else past livestock valuations."""
    from collateral.models import LIVESTOCK_SPECIES, LivestockCollateral
    from loans.models import City
    from partners.market_bands import default_market_city_id, normalize_item_key
    from partners.models import MarketObservation, MarketPriceBand

    if species not in LIVESTOCK_SPECIES:
        return _empty('ETB per head')
    keys = {normalize_item_key(species), normalize_item_key(LIVESTOCK_SPECIES[species][0])}
    city_id = default_market_city_id(loan)
    bands = MarketPriceBand.objects.filter(asset_class=MarketObservation.ASSET_LIVESTOCK, item_key__in=keys)
    band = None
    if city_id:
        band = bands.filter(city_id=city_id).order_by('-sample_count').first()
    comps = list(
        _recent(
            LivestockCollateral.objects.filter(
                accepted_q(), loan_request__branch_id=loan.branch_id, species=species, unit_price_etb__gt=0,
            ).exclude(loan_request=loan)
        ).values_list('id', 'unit_price_etb')
    )
    place = City.objects.filter(pk=city_id).values_list('name', flat=True).first() if city_id else ''
    return _choose('ETB per head', band, comps, place or '')


def suggest_building_unit_price(building, *, sub_work=None, sub_sub_work=None) -> Dict[str, Any]:
    """Unit price for one BOQ item: market band for the woreda, else past BOQ rows for the same item."""
    from collateral.models import BuildingValuation
    from partners.market_bands import find_band_for_unit_price

    if not building.city_id:
        return _empty('ETB per unit')
    sw_id = sub_work.pk if sub_work else (sub_sub_work.sub_work_id if sub_sub_work else None)
    band = find_band_for_unit_price(
        city_id=building.city_id, sub_work_id=sw_id, sub_sub_work_id=sub_sub_work.pk if sub_sub_work else None,
    )
    rows = BuildingValuation.objects.filter(
        accepted_q('building__loan_request__'), building__city_id=building.city_id, unit_price__gt=0,
    ).exclude(
        building=building,
    )
    rows = rows.filter(sub_sub_work=sub_sub_work) if sub_sub_work else rows.filter(sub_work=sub_work)
    comps = list(_recent(rows).values_list('id', 'unit_price'))
    return _choose('ETB per unit', band, comps, building.city.name if building.city_id else '')


# --------------------------------------------------------------------------- override check + record

def override_needed(suggested, final, tolerance_pct: Optional[int] = None) -> bool:
    """True when the accepted value is further from the suggestion than policy allows."""
    if not suggested or final is None:
        return False
    if tolerance_pct is None:
        from collateral.policy import get_collateral_policy

        tolerance_pct = get_collateral_policy().valuation_override_tolerance_pct
    suggested = Decimal(str(suggested))
    diff = abs(Decimal(str(final)) - suggested) * 100 / suggested
    return diff > Decimal(tolerance_pct)


def record_valuation(
    loan,
    *,
    asset_type: str,
    asset_id: Optional[int],
    asset_label: str,
    formula_version: str,
    inputs: Dict[str, Any],
    final_value,
    suggestion: Optional[Dict[str, Any]] = None,
    suggested_value=None,
    override_reason: str = '',
    user=None,
):
    """Save one methodology record. suggested_value defaults to the suggestion's value."""
    from collateral.models import CollateralValuationRecord

    s = suggestion or {}
    if suggested_value is None:
        suggested_value = s.get('value')
    clean_inputs = {k: (str(v) if isinstance(v, Decimal) else v) for k, v in (inputs or {}).items()}
    return CollateralValuationRecord.objects.create(
        loan_request=loan,
        asset_type=asset_type,
        asset_id=asset_id,
        asset_label=(asset_label or '')[:255],
        formula_version=formula_version,
        inputs=clean_inputs,
        suggestion_source=s.get('source') or CollateralValuationRecord.SOURCE_NONE,
        market_band_ids=[s['band_id']] if s.get('band_id') else [],
        comparable_ids=list(s.get('comparable_ids') or []),
        price_references={
            'band': s.get('band_snapshot'),
            'comparables': list(s.get('comparables') or []),
        },
        suggestion_note=(s.get('note') or '')[:300],
        suggested_value=_q(suggested_value),
        final_value=_q(final_value) or Decimal('0'),
        override_reason=(override_reason or '').strip()[:300],
        recorded_by=user if getattr(user, 'is_authenticated', False) else None,
    )


def record_if_changed(loan, *, asset_type: str, asset_id, final_value, inputs: Dict[str, Any], **kwargs):
    """Like record_valuation, but skip when the last record for this asset has the same value and inputs."""
    from collateral.models import CollateralValuationRecord

    clean_inputs = {k: (str(v) if isinstance(v, Decimal) else v) for k, v in (inputs or {}).items()}
    last = (
        CollateralValuationRecord.objects.filter(loan_request=loan, asset_type=asset_type, asset_id=asset_id)
        .order_by('-created_at', '-id').first()
    )
    if last and last.final_value == _q(final_value) and last.inputs == clean_inputs:
        return last
    return record_valuation(
        loan, asset_type=asset_type, asset_id=asset_id, final_value=final_value, inputs=clean_inputs, **kwargs,
    )


def record_land(land, *, user=None, suggestion=None, override_reason: str = ''):
    """Record the land value after a save (only when size and price are both set)."""
    from collateral.models import CollateralValuationRecord

    if land.total_value is None:
        return None
    s = suggestion or {}
    suggested_total = (land.land_size_sqm * s['value']) if s.get('value') and land.land_size_sqm else None
    return record_if_changed(
        land.loan_request,
        asset_type=CollateralValuationRecord.ASSET_LAND,
        asset_id=land.pk,
        asset_label=land.title_or_parcel_ref or 'Land plot',
        formula_version=FORMULA_LAND,
        inputs={
            'land_size_sqm': land.land_size_sqm, 'price_per_sqm': land.unit_price_per_sqm,
            'suggested_price_per_sqm': s.get('value'),
        },
        suggestion=suggestion,
        suggested_value=suggested_total,
        final_value=land.total_value,
        override_reason=override_reason,
        user=user,
    )


def record_movable(item, *, user=None):
    """Record a vehicle / machinery estimate with the closest market band as reference."""
    from collateral.models import CollateralValuationRecord
    from partners.market_bands import default_market_city_id, match_movable_bands, movable_asset_classes_for_loan

    if not item.estimated_value:
        return None
    loan = item.loan_request
    query = ' '.join(x for x in (item.name, item.make_model) if x)
    suggestion = None
    try:
        matches = match_movable_bands(
            query, city_id=default_market_city_id(loan), asset_classes=movable_asset_classes_for_loan(loan), limit=1,
        )
    except Exception:
        matches = []
    if matches:
        m = matches[0]
        suggestion = {
            'value': Decimal(m['median']) if m.get('median') else None, 'source': 'band',
            'band_id': m['id'], 'comparable_ids': [],
            'note': f'Closest market band: {m["label"]} ({m["sample_count"]} quotes).',
        }
    return record_if_changed(
        loan,
        asset_type=CollateralValuationRecord.ASSET_MOVABLE,
        asset_id=item.pk,
        asset_label=item.name,
        formula_version=FORMULA_MOVABLE,
        inputs={
            'name': item.name, 'make_model': item.make_model, 'year_made': item.year_made,
            'condition': item.condition_grade, 'odometer_or_hours': item.odometer_or_hours,
        },
        suggestion=suggestion,
        final_value=item.estimated_value,
        user=user,
    )


def record_building_row(row, *, user=None, catalog_price=None, suggestion=None, override_reason: str = ''):
    """Record one BOQ row: suggested = quantity × (market/comparable price, else catalog price)."""
    from collateral.models import CollateralValuationRecord

    s = suggestion or {}
    reference = s.get('value') or catalog_price
    qty = row.quantity or Decimal('0')
    item = row.sub_sub_work if row.sub_sub_work_id else row.sub_work
    if not s.get('value') and catalog_price:
        s = {**s, 'source': CollateralValuationRecord.SOURCE_CATALOG,
             'note': 'Engineering unit-price catalog for this woreda.'}
    return record_if_changed(
        row.building.loan_request,
        asset_type=CollateralValuationRecord.ASSET_BUILDING,
        asset_id=row.pk,
        asset_label=f'{row.building.name}: {item}'[:255],
        formula_version=FORMULA_BUILDING_ROW,
        inputs={
            'building': row.building.name, 'work_item': str(item), 'quantity': qty,
            'unit_price': row.unit_price, 'catalog_unit_price': catalog_price,
            'market_or_comparable_unit_price': s.get('value'),
            'woreda': row.building.city.name if row.building.city_id else '',
        },
        suggestion=s,
        suggested_value=(qty * Decimal(str(reference))) if reference else None,
        final_value=row.total,
        override_reason=override_reason,
        user=user,
    )


def records_for(loan, asset_type: str, asset_id: Optional[int] = None, limit: int = 10):
    from collateral.models import CollateralValuationRecord

    qs = CollateralValuationRecord.objects.filter(loan_request=loan, asset_type=asset_type)
    if asset_id is not None:
        qs = qs.filter(asset_id=asset_id)
    return list(qs.select_related('recorded_by')[:limit])
