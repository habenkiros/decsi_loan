"""
Core: each paired user's open field visits, sent to the front.

A loan is on the list while the user may edit its collateral and it is not yet
submitted (locked). Only what the officer needs on site is sent; a loan drops off
(and its data leaves the front) once its collateral is submitted.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

from django.contrib.auth import get_user_model

from fieldapi.spec import DETAIL_FIELDS, forms_spec
from frontlink.serial import jsonable

MAX_LOANS = 200


def _gps(obj):
    if obj.site_gps_lat is None or obj.site_gps_lon is None:
        return None
    return {'lat': str(obj.site_gps_lat), 'lon': str(obj.site_gps_lon),
            'accuracy_m': str(obj.site_gps_accuracy_m) if obj.site_gps_accuracy_m is not None else ''}


def _values(obj, kind):
    return {name: jsonable(getattr(obj, name)) for name in DETAIL_FIELDS[kind]}


def _item(kind, obj, label, images, min_photos, required_types=()):
    """images: the item's photo queryset. required_types: photo types that must be present."""
    present = sorted({t for t in images.values_list('photo_type', flat=True) if t})
    return {'kind': kind, 'id': obj.pk, 'label': label, 'site_gps': _gps(obj),
            'values': _values(obj, kind), 'photos': images.count(), 'min_photos': min_photos,
            'photo_types_present': present,
            'required_photo_types': [t for t in required_types]}


def _boq(building) -> Dict[str, Any]:
    """The building's woreda and the quantities CreditNexa already has (key → quantity)."""
    from collateral.models import BuildingValuation

    lines = {}
    total = Decimal('0')
    for v in BuildingValuation.objects.filter(building=building):
        key = f'sub_sub_work:{v.sub_sub_work_id}' if v.sub_sub_work_id else (
            f'sub_work:{v.sub_work_id}' if v.sub_work_id else '')
        if key and v.quantity is not None:
            lines[key] = jsonable(v.quantity)
            total += (v.quantity or Decimal('0')) * (v.unit_price or Decimal('0'))
    return {'city_id': building.city_id, 'city_name': getattr(building.city, 'name', '') or '',
            'lines': lines, 'total': jsonable(total)}


def _money(v) -> str:
    return format((v or Decimal('0')).quantize(Decimal('0.01')), 'f')


def _land_value(land, suggestion, tolerance_pct) -> Dict[str, Any]:
    return {
        'size_sqm': jsonable(land.land_size_sqm) if land.land_size_sqm is not None else '',
        'price_per_sqm': jsonable(land.unit_price_per_sqm) if land.unit_price_per_sqm is not None else '',
        'total': _money(land.total_value),
        'suggested': {
            'value': _money(suggestion['value']) if suggestion.get('value') else '',
            'confidence': suggestion.get('confidence') or 'none',
            'count': suggestion.get('comparable_count') or 0,
            'note': suggestion.get('note') or '',
        },
        'tolerance_pct': tolerance_pct,
    }


def _coverage(loan, policy) -> Dict[str, Any]:
    """Collateral counted for this loan (as the Hub's submit check counts it) against the amount asked."""
    from loans.collateral_kind import compute_engine_totals

    t = compute_engine_totals(loan)
    engines = t['engines']
    amount = loan.amount_requested or Decimal('0')
    total = t['grand_total'] or Decimal('0')
    return {
        'amount': _money(amount),
        'total': _money(total),
        'pct': format((total / amount * 100).quantize(Decimal('0.1')), 'f') if amount > 0 else '',
        'min_pct': format((Decimal(str(policy.min_coverage_ratio or 1)) * 100).quantize(Decimal('0.1')), 'f'),
        # Parts the app may recount with values not yet sent; only kinds this loan counts.
        'buildings': _money(t['total_buildings']) if engines['building'] else None,
        'land': _money(t['land_value']) if engines['land'] else None,
        'other': _money(t['total_other']) if engines['movable'] else None,
        'livestock': _money(t['total_livestock']) if engines['livestock'] else None,
    }


def boq_catalogs(city_ids, *, all_cities: bool) -> Dict[str, Any]:
    """Priced work items per woreda, for the woredas of the user's buildings
    (every woreda with prices when a building still has none, so it can be picked on site)."""
    from collateral.field_utils import build_geo_catalog, build_unit_price_catalog

    catalog = build_unit_price_catalog()
    if not all_cities:
        wanted = {str(c) for c in city_ids if c}
        catalog = {k: v for k, v in catalog.items() if k in wanted}
        return {'catalog': catalog, 'geo': None}
    geo = build_geo_catalog()
    priced = {int(k) for k in catalog}
    geo['cities'] = [c for c in geo['cities'] if c['id'] in priced]
    zones = {c['zone_id'] for c in geo['cities']}
    geo['zones'] = [z for z in geo['zones'] if z['id'] in zones]
    regions = {z['region_id'] for z in geo['zones']}
    geo['regions'] = [r for r in geo['regions'] if r['id'] in regions]
    return {'catalog': catalog, 'geo': geo}


def loans_for(user):
    from collateral.governance import collateral_is_locked
    from collateral.views import _collateral_eligible_loans, _user_can_edit_loan_collateral

    out = []
    qs = (
        _collateral_eligible_loans(user)
        .select_related('branch', 'collateral')
        .order_by('-id')[:MAX_LOANS * 3]
    )
    for loan in qs:
        if len(out) >= MAX_LOANS:
            break
        if collateral_is_locked(loan) or not _user_can_edit_loan_collateral(user, loan):
            continue
        out.append(loan)
    return out


def build(user) -> Dict[str, Any]:
    from collateral.models import (
        Building, BuildingImage, LandValuation, LandValuationImage, OtherCollateralItem,
        OtherCollateralItemImage,
    )
    from collateral.policy import get_collateral_policy
    from collateral.valuation_method import suggest_land_price

    from collateral.constants import REQUIRED_MOVABLE_PHOTO_TYPES

    policy = get_collateral_policy()
    movable_types = [t for t, _l in REQUIRED_MOVABLE_PHOTO_TYPES] if policy.require_movable_photo_types else []
    visits: List[Dict[str, Any]] = []
    city_ids, building_without_city = set(), False
    for loan in loans_for(user):
        items = []
        for b in Building.objects.filter(loan_request=loan).select_related('city').order_by('id'):
            row = _item('building', b, b.name or f'Building {b.pk}',
                        BuildingImage.objects.filter(building=b), policy.min_images_per_building)
            row['boq'] = _boq(b)
            city_ids.add(b.city_id)
            building_without_city = building_without_city or not b.city_id
            items.append(row)
        land = LandValuation.objects.filter(loan_request=loan).first()
        if land is not None:
            row = _item('land', land, 'Land', LandValuationImage.objects.filter(land_valuation=land),
                        policy.min_images_per_land)
            row['value'] = _land_value(land, suggest_land_price(loan), policy.valuation_override_tolerance_pct)
            items.append(row)
        for o in OtherCollateralItem.objects.filter(loan_request=loan).order_by('id'):
            row = _item('other', o, o.name or f'Item {o.pk}', OtherCollateralItemImage.objects.filter(item=o),
                        policy.min_images_per_other_item, movable_types)
            row['value'] = {'estimated': _money(o.estimated_value) if o.estimated_value else ''}
            items.append(row)
        if not items:
            continue
        visits.append({
            'loan_id': loan.pk,
            'loan_code': loan.loan_request_id,
            'applicant': loan.applicant_name,
            'branch': getattr(loan.branch, 'name', '') or '',
            'collateral_type': getattr(loan.collateral, 'name', '') or '',
            'items': items,
            'coverage': _coverage(loan, policy),
        })
    boq = boq_catalogs(city_ids, all_cities=building_without_city) if city_ids else {'catalog': {}, 'geo': None}
    return jsonable({
        'user_ref': user.pk,
        'visits': visits,
        'forms': forms_spec(),
        'boq_catalog': boq['catalog'],
        'boq_geo': boq['geo'],
        'gps_weak_threshold_m': str(policy.gps_accuracy_weak_threshold_m),
    })


def publish_for(user, *, force: bool = False) -> bool:
    from fieldapi.bridge import MSG_WORKLIST, publish
    from fieldapi.hashing import changed

    payload = build(user)
    if not changed(f'field.worklist:{user.pk}', payload, force=force):
        return False
    publish(MSG_WORKLIST, payload, dedupe_key=f'field.worklist:{user.pk}')
    return True


def publish_all() -> int:
    """Refresh lists for everyone with a live phone."""
    from fieldapi.models import FieldDevice

    user_ids = set(
        FieldDevice.objects.exclude(status=FieldDevice.ST_REVOKED).values_list('user_id', flat=True)
    )
    sent = 0
    for user in get_user_model().objects.filter(pk__in=user_ids, is_active=True):
        if any(d.live for d in user.field_devices.all()):
            try:
                sent += int(publish_for(user))
            except Exception:
                continue
    return sent
