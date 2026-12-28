"""Helpers for on-site collateral field visits."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from django.utils import timezone

from collateral.policy import get_collateral_policy


from loans.collateral_kind import KIND_MIXED, engines_for_loan, resolve_loan_kind


def _collateral_type_lower(loan_request) -> str:
    return (getattr(loan_request.collateral, 'name', '') or '').lower()


from collateral.governance import (
    client_capture_time,
    apply_photo_gps_attestation,
    apply_site_gps_with_attestation,
    collateral_is_locked,
    log_collateral_event,
)


def apply_site_gps_to_instance(instance, post, *, user=None) -> Tuple[bool, Optional[str]]:
    """Save site GPS with officer attestation when accuracy is weak."""
    saved, err = apply_site_gps_with_attestation(instance, post)
    if err:
        return False, err
    if not saved:
        return False, None
    loan_request = getattr(instance, 'loan_request', None)
    subject_type = type(instance).__name__
    if loan_request:
        log_collateral_event(
            loan_request,
            'site_gps_marked',
            user=user,
            subject_type=subject_type,
            subject_id=instance.pk,
            payload={
                'lat': str(instance.site_gps_lat),
                'lon': str(instance.site_gps_lon),
                'accuracy_m': str(instance.site_gps_accuracy_m) if instance.site_gps_accuracy_m is not None else None,
                'source': getattr(instance, 'site_gps_source', '') or '',
                'weak_acknowledged': instance.site_gps_weak_acknowledged,
                'pin_moved_m': (
                    str(instance.site_gps_pin_moved_m)
                    if getattr(instance, 'site_gps_pin_moved_m', None) is not None else None
                ),
                'device_lat': (
                    str(instance.site_gps_device_lat)
                    if getattr(instance, 'site_gps_device_lat', None) is not None else None
                ),
                'device_lon': (
                    str(instance.site_gps_device_lon)
                    if getattr(instance, 'site_gps_device_lon', None) is not None else None
                ),
            },
        )
        if instance.site_gps_weak_acknowledged:
            log_collateral_event(
                loan_request,
                'weak_gps_attested',
                user=user,
                subject_type=subject_type,
                subject_id=instance.pk,
                payload={'context': 'site', 'note': (instance.site_gps_attestation_note or '')[:500]},
            )
    return True, None


def apply_site_gps_from_post(building, post, *, user=None) -> Tuple[bool, Optional[str]]:
    return apply_site_gps_to_instance(building, post, user=user)


def _save_field_image(
    instance,
    image_model,
    fk_field,
    post,
    files,
    user,
    photo_choices,
    *,
    loan_request,
    subject_type: str,
    gps_optional: bool = False,
) -> Tuple[bool, str]:
    upload = files.get('image')
    if not upload:
        return False, 'No image received.'
    photo_type = (post.get('photo_type') or 'other').strip()
    valid_types = {c[0] for c in photo_choices}
    if photo_type not in valid_types:
        photo_type = 'other'
    kwargs = {fk_field: instance, 'image': upload, 'photo_type': photo_type}
    img = image_model(
        **kwargs,
        caption=(post.get('caption') or '').strip()[:255],
        captured_at=client_capture_time(post) or timezone.now(),
        uploaded_by=user if user.is_authenticated else None,
    )
    err = apply_photo_gps_attestation(img, post, gps_optional=gps_optional)
    if err:
        return False, err
    from collateral.exif_gps import apply_exif_gps_to_image
    exif_warn = apply_exif_gps_to_image(img, upload, post)
    from collateral.photo_integrity import apply_photo_checks
    check_warnings = apply_photo_checks(img, upload, post, loan_request.pk)
    img.save()
    if img.reuse_matches:
        from collateral.photo_integrity import link_matches_back
        link_matches_back(img)
    log_collateral_event(
        loan_request,
        'photo_uploaded',
        user=user,
        subject_type=subject_type,
        subject_id=img.pk,
        payload={
            'photo_type': photo_type,
            'captured_at': img.captured_at.isoformat() if img.captured_at else None,
            'captured_offline': (post.get('offline_capture') or '') == '1',
            'gps_lat': str(img.gps_lat) if img.gps_lat is not None else None,
            'gps_weak_acknowledged': img.gps_weak_acknowledged,
            'exif_gps_lat': str(img.exif_gps_lat) if img.exif_gps_lat is not None else None,
            'exif_gps_from': getattr(img, '_exif_gps_from', None),
            'browser_vs_exif_distance_m': (
                str(img.browser_vs_exif_distance_m)
                if img.browser_vs_exif_distance_m is not None else None
            ),
            'taken_at': img.taken_at.isoformat() if img.taken_at else None,
            'taken_at_source': img.taken_at_source,
            'image_sha256': img.image_sha256,
            'reuse_matches': [
                {'loan': m['loan_code'], 'kind': m['kind'], 'image_id': m['image_id'], 'match': m['match']}
                for m in img.reuse_matches
            ],
        },
    )
    if img.reuse_matches:
        log_collateral_event(
            loan_request,
            'photo_reuse_detected',
            user=user,
            subject_type=subject_type,
            subject_id=img.pk,
            payload={'matches': img.reuse_matches[:5]},
        )
    if img.gps_weak_acknowledged:
        log_collateral_event(
            loan_request,
            'weak_gps_attested',
            user=user,
            subject_type=subject_type,
            subject_id=img.pk,
            payload={'context': 'photo', 'note': img.gps_attestation_note[:500]},
        )
    msg = 'Photo saved.'
    notes = ([exif_warn] if exif_warn else []) + check_warnings
    if notes:
        msg = 'Photo saved. Warning: ' + '; '.join(notes) + '.'
    return True, msg


def get_land_readiness(land) -> Dict[str, Any]:
    from collateral.models import LandValuationImage

    policy = get_collateral_policy()
    min_img = policy.min_images_per_land
    loan_request = land.loan_request
    image_count = LandValuationImage.objects.filter(land_valuation=land).count()
    total = land.total_value
    checks = [
        {
            'key': 'size',
            'label': 'Land size (sqm) set',
            'ok': land.land_size_sqm is not None and land.land_size_sqm > 0,
            'detail': str(land.land_size_sqm) if land.land_size_sqm else 'Enter on step 1',
        },
        {
            'key': 'price',
            'label': 'Unit price per sqm set',
            'ok': land.unit_price_per_sqm is not None and land.unit_price_per_sqm > 0,
            'detail': str(land.unit_price_per_sqm) if land.unit_price_per_sqm else 'Enter on step 1',
        },
        {
            'key': 'site_gps',
            'label': 'Plot site GPS marked',
            'ok': land.site_gps_lat is not None and land.site_gps_lon is not None,
            'detail': 'Mark location on step 1' if land.site_gps_lat is None else f'{land.site_gps_lat}, {land.site_gps_lon}',
        },
        {
            'key': 'photos',
            'label': f'At least {min_img} photos',
            'ok': image_count >= min_img,
            'detail': f'{image_count} / {min_img}',
        },
    ]
    required_ok = all(c['ok'] for c in checks)
    return {
        'locked': collateral_is_locked(loan_request),
        'image_count': image_count,
        'min_images': min_img,
        'total_value': total,
        'checks': checks,
        'ready': required_ok,
    }


def get_other_item_readiness(item) -> Dict[str, Any]:
    from collateral.models import OtherCollateralItemImage
    from collateral import constants

    policy = get_collateral_policy()
    min_img = policy.min_images_per_other_item
    loan_request = item.loan_request
    images = list(OtherCollateralItemImage.objects.filter(item=item))
    image_count = len(images)
    photos_with_gps = sum(1 for i in images if i.gps_lat is not None and i.gps_lon is not None)
    has_site = item.site_gps_lat is not None and item.site_gps_lon is not None
    types_present = {i.photo_type for i in images}
    required_types = [t[0] for t in constants.REQUIRED_MOVABLE_PHOTO_TYPES]
    missing_types = [t for t in required_types if t not in types_present]
    type_labels = dict(constants.REQUIRED_MOVABLE_PHOTO_TYPES)
    missing_labels = [type_labels.get(t, t) for t in missing_types]
    types_ok = (not policy.require_movable_photo_types) or (len(missing_types) == 0)

    checks = [
        {
            'key': 'name',
            'label': 'Asset name set',
            'ok': bool((item.name or '').strip()),
            'detail': item.name or 'Enter on step 1',
        },
        {
            'key': 'value',
            'label': 'Estimated value > 0',
            'ok': (item.estimated_value or 0) > 0,
            'detail': str(item.estimated_value),
        },
        {
            'key': 'photos',
            'label': f'At least {min_img} photos',
            'ok': image_count >= min_img,
            'detail': f'{image_count} / {min_img}',
        },
        {
            'key': 'required_photo_types',
            'label': 'Required photo types (plate, full asset, chassis)',
            'ok': types_ok,
            'detail': (
                'Complete' if types_ok
                else f'Missing: {", ".join(missing_labels)}'
            ),
        },
        {
            'key': 'photo_gps',
            'label': 'Inspection GPS (optional)',
            'ok': True,
            'optional': True,
            'detail': (
                f'{photos_with_gps} of {image_count} photo(s) have inspection GPS'
                if image_count else 'Optional — identity photos matter more than a map pin'
            ),
        },
    ]
    if has_site:
        checks.insert(2, {
            'key': 'site_gps',
            'label': 'Storage / yard location (optional)',
            'ok': True,
            'detail': f'{item.site_gps_lat}, {item.site_gps_lon}',
        })
    required_ok = all(
        c['ok'] for c in checks
        if c['key'] != 'photo_gps'
    )
    return {
        'locked': collateral_is_locked(loan_request),
        'image_count': image_count,
        'min_images': min_img,
        'total_value': item.estimated_value,
        'checks': checks,
        'ready': required_ok,
        'missing_photo_types': missing_types if policy.require_movable_photo_types else [],
    }


def save_land_field_photo(land, post, files, user) -> Tuple[bool, str]:
    from collateral.models import LandValuationImage
    return _save_field_image(
        land, LandValuationImage, 'land_valuation', post, files, user,
        LandValuationImage.PHOTO_TYPE_CHOICES,
        loan_request=land.loan_request, subject_type='land_image',
    )


def save_other_field_photo(item, post, files, user) -> Tuple[bool, str]:
    from collateral.models import OtherCollateralItemImage
    return _save_field_image(
        item, OtherCollateralItemImage, 'item', post, files, user,
        OtherCollateralItemImage.PHOTO_TYPE_CHOICES,
        loan_request=item.loan_request, subject_type='other_image',
        gps_optional=True,
    )


def _parse_decimal(value: str) -> Optional[Decimal]:
    if value is None:
        return None
    raw = str(value).strip().replace(',', '.')
    if not raw:
        return None
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError):
        return None


def _parse_gps_coord(value: str) -> Optional[Decimal]:
    d = _parse_decimal(value)
    if d is None:
        return None
    return d


def get_building_readiness(building) -> Dict[str, Any]:
    """Checklist for one building before collateral submit."""
    from collateral.models import BuildingImage, BuildingValuation

    policy = get_collateral_policy()
    min_img = policy.min_images_per_building
    loan_request = building.loan_request
    locked = collateral_is_locked(loan_request)
    image_count = BuildingImage.objects.filter(building=building).count()
    images_with_gps = BuildingImage.objects.filter(
        building=building, gps_lat__isnull=False, gps_lon__isnull=False,
    ).count()
    valuation_count = BuildingValuation.objects.filter(building=building).count()
    rows = BuildingValuation.objects.filter(building=building)
    building_total = sum((r.total or Decimal('0')) for r in rows)

    checks = [
        {
            'key': 'city',
            'label': 'Woreda (city) set',
            'ok': bool(building.city_id),
            'detail': building.city.name if building.city_id else 'Select Region → Zone → Woreda',
        },
        {
            'key': 'site_gps',
            'label': 'Building site GPS marked',
            'ok': building.site_gps_lat is not None and building.site_gps_lon is not None,
            'detail': (
                f'{building.site_gps_lat}, {building.site_gps_lon}'
                if building.site_gps_lat is not None else 'Type latitude/longitude or mark site GPS on step 1'
            ),
        },
        {
            'key': 'boq',
            'label': 'At least one BOQ line with quantity',
            'ok': valuation_count > 0 and building_total > 0,
            'detail': f'{valuation_count} line(s), total {building_total:.2f}' if valuation_count else 'Enter quantities on step 2',
        },
        {
            'key': 'photos',
            'label': f'At least {min_img} photos',
            'ok': image_count >= min_img,
            'detail': f'{image_count} / {min_img}',
        },
        {
            'key': 'photo_gps',
            'label': 'Photos include GPS',
            'ok': images_with_gps >= min(image_count, min_img) if image_count else False,
            'detail': f'{images_with_gps} photo(s) with GPS',
            'optional': image_count < min_img,
        },
    ]

    required_ok = all(c['ok'] for c in checks if not c.get('optional'))
    return {
        'locked': locked,
        'image_count': image_count,
        'min_images': min_img,
        'valuation_count': valuation_count,
        'building_total': building_total,
        'checks': checks,
        'ready': required_ok,
    }


def get_loan_collateral_readiness(loan_request) -> Dict[str, Any]:
    """Readiness for buildings, land, and/or other collateral on this loan."""
    from collateral.models import Building, LandValuation, OtherCollateralItem

    ct = _collateral_type_lower(loan_request)
    locked = collateral_is_locked(loan_request)
    engines = engines_for_loan(loan_request)
    kind = resolve_loan_kind(loan_request)
    result: Dict[str, Any] = {
        'collateral_type': ct,
        'engines': engines,
        'kind': kind,
        'locked': locked,
        'buildings': [],
        'land': None,
        'other_items': [],
        'livestock_items': [],
        'all_ready': True,
        'applies': False,
    }

    if engines['building']:
        result['applies'] = True
        buildings = list(Building.objects.filter(loan_request=loan_request).select_related('city'))
        for b in buildings:
            r = get_building_readiness(b)
            result['buildings'].append({'building': b, 'readiness': r})
        if not buildings or not all(i['readiness']['ready'] for i in result['buildings']):
            result['all_ready'] = False

    if engines['land']:
        result['applies'] = True
        land = LandValuation.objects.filter(loan_request=loan_request).first()
        if land:
            lr = get_land_readiness(land)
            result['land'] = {'land': land, 'readiness': lr}
            if not lr['ready']:
                result['all_ready'] = False
        else:
            result['all_ready'] = False

    if engines['movable']:
        items = list(OtherCollateralItem.objects.filter(loan_request=loan_request))
        for item in items:
            r = get_other_item_readiness(item)
            result['other_items'].append({'item': item, 'readiness': r})
        # Mixed: movable is optional unless items exist. Pure movable: required.
        if kind == KIND_MIXED:
            if items:
                result['applies'] = True
                if not all(i['readiness']['ready'] for i in result['other_items']):
                    result['all_ready'] = False
        else:
            result['applies'] = True
            if not items or not all(i['readiness']['ready'] for i in result['other_items']):
                result['all_ready'] = False

    if engines.get('livestock'):
        from collateral.models import LivestockCollateral

        herd = list(LivestockCollateral.objects.filter(loan_request=loan_request))
        for row in herd:
            result['livestock_items'].append({
                'item': row,
                'readiness': {'ready': bool(row.head_count and row.estimated_value and row.estimated_value > 0)},
            })
        # Mixed: livestock is optional unless recorded. Pure livestock: at least one line.
        if herd or kind != KIND_MIXED:
            result['applies'] = True
            if not herd or not all(i['readiness']['ready'] for i in result['livestock_items']):
                result['all_ready'] = False

    if not result['applies']:
        result['all_ready'] = True

    return result


def collateral_submit_blockers(loan_request) -> List[str]:
    """Human-readable reasons collateral cannot be submitted yet."""
    readiness = get_loan_collateral_readiness(loan_request)
    blockers: List[str] = []
    if not readiness['applies']:
        return blockers
    for row in readiness.get('buildings', []):
        b = row['building']
        r = row['readiness']
        if not r['ready']:
            blockers.append(f'Building "{b.name}": {r["image_count"]}/{r["min_images"]} photos')
    if readiness.get('land'):
        land = readiness['land']['land']
        r = readiness['land']['readiness']
        if not r['ready']:
            blockers.append(f'Land: {r["image_count"]}/{r["min_images"]} photos — complete field visit')
    for row in readiness.get('other_items', []):
        item = row['item']
        r = row['readiness']
        if not r['ready']:
            missing = r.get('missing_photo_types') or []
            if missing:
                from collateral import constants
                labels = dict(constants.REQUIRED_MOVABLE_PHOTO_TYPES)
                miss_txt = ', '.join(labels.get(t, t) for t in missing)
                blockers.append(f'"{item.name}": missing required photos — {miss_txt}')
            else:
                blockers.append(
                    f'"{item.name}": {r["image_count"]}/{r["min_images"]} photos — complete field visit'
                )
    for row in readiness.get('livestock_items', []):
        if not row['readiness']['ready']:
            blockers.append(f'Livestock "{row["item"].get_species_display()}": enter head count and value')
    if (readiness['applies'] and not readiness.get('buildings') and not readiness.get('land')
            and not readiness.get('other_items') and not readiness.get('livestock_items')):
        blockers.append('Add collateral data before submitting.')

    from collateral.coverage import compute_coverage_adequacy
    coverage = compute_coverage_adequacy(loan_request)
    blockers.extend(coverage.get('blockers', []))
    return blockers


def save_field_visit_photo(building, post, files, user) -> Tuple[bool, str]:
    """Create BuildingImage from field visit upload with GPS metadata."""
    from collateral.models import BuildingImage

    return _save_field_image(
        building,
        BuildingImage,
        'building',
        post,
        files,
        user,
        BuildingImage.PHOTO_TYPE_CHOICES,
        loan_request=building.loan_request,
        subject_type='building_image',
    )


def save_field_visit_boq(
    building,
    post,
    user,
    *,
    work_items: List[Tuple[str, str]],
    get_unit_price,
    can_edit_unit_price: bool,
) -> Tuple[int, List[str]]:
    """
    Upsert BOQ quantities from field visit step 2.
    work_items: list of (key, label) e.g. sub_work:5
    get_unit_price(building, sub_work, sub_sub_work) -> Decimal|None
    Returns (rows_saved, errors).
    """
    from collateral.models import BuildingValuation, SubWork, SubSubWork

    errors: List[str] = []
    saved = 0
    existing_by_key: Dict[str, BuildingValuation] = {}
    for row in BuildingValuation.objects.filter(building=building):
        if row.sub_sub_work_id:
            existing_by_key[f'sub_sub_work:{row.sub_sub_work_id}'] = row
        elif row.sub_work_id:
            existing_by_key[f'sub_work:{row.sub_work_id}'] = row

    for i, (key, _label) in enumerate(work_items):
        qty_val = post.get(f'quantity_{i}')
        if qty_val is None or str(qty_val).strip() == '':
            continue
        qty = _parse_decimal(qty_val)
        if qty is None:
            errors.append(f'Row {i + 1}: invalid quantity.')
            continue
        if qty <= 0:
            if key in existing_by_key:
                existing_by_key[key].delete()
                saved += 1
            continue

        kind, _, pk = key.partition(':')
        try:
            pk_int = int(pk)
        except ValueError:
            continue
        sub_work = SubWork.objects.filter(pk=pk_int).first() if kind == 'sub_work' else None
        sub_sub_work = SubSubWork.objects.filter(pk=pk_int).first() if kind == 'sub_sub_work' else None

        unit_price = None
        if can_edit_unit_price:
            unit_price = _parse_decimal(post.get(f'unit_price_{i}', ''))
        if unit_price is None:
            unit_price = get_unit_price(building, sub_work=sub_work, sub_sub_work=sub_sub_work)
        if unit_price is None:
            errors.append(f'Row {i + 1}: no unit price in catalog for this woreda.')
            continue

        if key in existing_by_key:
            obj = existing_by_key[key]
            obj.quantity = qty
            obj.unit_price = unit_price
            if user.is_authenticated:
                obj.quantity_entered_by = user
            obj.save()
        else:
            obj = BuildingValuation(
                building=building,
                sub_work=sub_work,
                sub_sub_work=sub_sub_work,
                quantity=qty,
                unit_price=unit_price,
            )
            if user.is_authenticated:
                obj.quantity_entered_by = user
            obj.save()
        saved += 1

    if saved and not errors:
        log_collateral_event(
            building.loan_request,
            'boq_saved',
            user=user,
            subject_type='Building',
            subject_id=building.pk,
            payload={'rows_saved': saved},
        )

    return saved, errors


def get_unit_price_for_building(building, sub_work=None, sub_sub_work=None):
    """Unit price from catalog for building's woreda."""
    from collateral.models import SubWorkUnitPrice

    if not building.city_id:
        return None
    if sub_sub_work:
        try:
            return SubWorkUnitPrice.objects.get(sub_sub_work=sub_sub_work, city=building.city).unit_price
        except SubWorkUnitPrice.DoesNotExist:
            return None
    if sub_work:
        try:
            return SubWorkUnitPrice.objects.get(sub_work=sub_work, city=building.city).unit_price
        except SubWorkUnitPrice.DoesNotExist:
            return None
    return None


def build_field_boq_rows(building, work_items_flat, existing_valuations) -> List[Dict[str, Any]]:
    """Flat BOQ rows with index matching POST quantity_{index}."""
    from collateral.models import SubWork, SubSubWork

    by_key = {}
    for row in existing_valuations:
        if row.sub_sub_work_id:
            by_key[f'sub_sub_work:{row.sub_sub_work_id}'] = row
        elif row.sub_work_id:
            by_key[f'sub_work:{row.sub_work_id}'] = row

    rows: List[Dict[str, Any]] = []
    for i, (key, label) in enumerate(work_items_flat):
        existing = by_key.get(key)
        qty = existing.quantity if existing else ''
        unit_price = existing.unit_price if existing else None
        unit_measure = ''
        kind, _, pk = key.partition(':')
        try:
            pk_int = int(pk)
        except ValueError:
            pk_int = None
        if kind == 'sub_sub_work' and pk_int:
            ssw = SubSubWork.objects.filter(pk=pk_int).only('id', 'unit_measure').first()
            unit_measure = (getattr(ssw, 'unit_measure', None) or '') if ssw else ''
            if unit_price is None:
                unit_price = get_unit_price_for_building(building, sub_sub_work=ssw) if ssw else None
        elif unit_price is None and kind == 'sub_work' and pk_int:
            sw = SubWork.objects.filter(pk=pk_int).first()
            unit_price = get_unit_price_for_building(building, sub_work=sw) if sw else None
        rows.append({
            'key': key,
            'label': label,
            'index': i,
            'quantity': qty,
            'unit_price': unit_price,
            'unit_measure': unit_measure,
            'has_row': key in by_key,
        })
    return rows


def _json_dec(val) -> Optional[str]:
    if val is None or val == '':
        return None
    if isinstance(val, Decimal):
        return format(val, 'f')
    return str(val)


def build_offline_geo_catalog() -> Dict[str, Any]:
    """Region → zone → woreda tree so field officers can pick location with no network."""
    from loans.models import City, Region, Zone

    return {
        'regions': [{'id': r.id, 'name': r.name} for r in Region.objects.order_by('name')],
        'zones': [
            {'id': z.id, 'name': z.name, 'region_id': z.region_id}
            for z in Zone.objects.order_by('name')
        ],
        'cities': [
            {'id': c.id, 'name': c.name, 'zone_id': c.zone_id}
            for c in City.objects.order_by('name')
        ],
    }


def apply_building_city(building, city_id) -> bool:
    """Set building.city from a posted/queued woreda id. Returns True if changed."""
    from loans.models import City

    if city_id in (None, ''):
        return False
    try:
        pk = int(city_id)
    except (TypeError, ValueError):
        return False
    if not City.objects.filter(pk=pk).exists():
        return False
    if building.city_id == pk:
        return False
    building.city_id = pk
    building.save(update_fields=['city_id', 'updated_at'])
    building.refresh_from_db()
    return True


def build_offline_unit_price_catalog() -> Dict[str, Any]:
    """All woreda unit-price catalogs so BOQ can swap prices without a network."""
    from collateral.models import SubSubWork, SubWorkUnitPrice
    from collateral.views import _build_work_items_flat, _get_work_item_ids_with_unit_price
    from loans.models import City

    city_ids = list(
        SubWorkUnitPrice.objects.values_list('city_id', flat=True).distinct()
    )
    if not city_ids:
        return {}
    prices = list(
        SubWorkUnitPrice.objects.select_related(
            'sub_work', 'sub_sub_work',
        ).filter(city_id__in=city_ids)
    )
    price_map: Dict[Tuple[int, str], Decimal] = {}
    for p in prices:
        if p.sub_sub_work_id:
            price_map[(p.city_id, f'sub_sub_work:{p.sub_sub_work_id}')] = p.unit_price
        elif p.sub_work_id:
            price_map[(p.city_id, f'sub_work:{p.sub_work_id}')] = p.unit_price

    measure_cache: Dict[int, str] = {}
    out: Dict[str, Any] = {}
    for city in City.objects.filter(pk__in=city_ids).order_by('name'):
        allowed_sub, allowed_subsub = _get_work_item_ids_with_unit_price(city)
        work_items = _build_work_items_flat(
            set(), set(),
            allowed_sub_work_ids=allowed_sub,
            allowed_sub_sub_work_ids=allowed_subsub,
        )
        rows = []
        for key, label in work_items:
            unit = price_map.get((city.id, key))
            if unit is None:
                continue
            unit_measure = ''
            kind, _, pk = key.partition(':')
            if kind == 'sub_sub_work':
                try:
                    ssw_id = int(pk)
                except ValueError:
                    ssw_id = None
                if ssw_id:
                    if ssw_id not in measure_cache:
                        ssw = SubSubWork.objects.filter(pk=ssw_id).only('unit_measure').first()
                        measure_cache[ssw_id] = (ssw.unit_measure if ssw else '') or ''
                    unit_measure = measure_cache[ssw_id]
            rows.append({
                'key': key,
                'label': label,
                'unit_price': _json_dec(unit),
                'unit_measure': unit_measure,
            })
        if rows:
            out[str(city.id)] = rows
    return out


def serialize_building_boq(building) -> Dict[str, Any]:
    """Catalog + quantities + line totals for one building (offline calculator)."""
    from collateral.models import BuildingValuation
    from collateral.views import _build_work_items_flat, _get_work_item_ids_with_unit_price

    allowed_sub, allowed_subsub = (
        _get_work_item_ids_with_unit_price(building.city) if building.city_id else (set(), set())
    )
    work_items = _build_work_items_flat(
        set(), set(), allowed_sub_work_ids=allowed_sub, allowed_sub_sub_work_ids=allowed_subsub,
    )
    valuations = list(BuildingValuation.objects.filter(building=building))
    rows = build_field_boq_rows(building, work_items, valuations)
    out = []
    total = Decimal('0')
    entered = 0
    for row in rows:
        qty = row.get('quantity')
        qty_dec = None
        if qty not in ('', None):
            try:
                qty_dec = qty if isinstance(qty, Decimal) else Decimal(str(qty))
            except (InvalidOperation, TypeError, ValueError):
                qty_dec = None
        unit = row.get('unit_price')
        line = None
        if qty_dec is not None and unit is not None:
            line = qty_dec * unit
            if qty_dec > 0:
                total += line
                entered += 1
        out.append({
            'index': row['index'],
            'key': row['key'],
            'label': row['label'],
            'quantity': _json_dec(qty_dec) if qty_dec is not None else '',
            'unit_price': _json_dec(unit),
            'unit_measure': row.get('unit_measure') or '',
            'line_total': _json_dec(line) if line is not None else None,
        })
    return {
        'rows': out,
        'building_total': _json_dec(total) or '0',
        'entered_lines': entered,
        'catalog_count': len(out),
    }


def build_offline_estimation_pack(loan) -> Dict[str, Any]:
    """Snapshot used by the tablet PWA to estimate collateral with no network."""
    from collateral.models import Building, LandValuation, OtherCollateralItem
    from collateral.policy import get_collateral_policy
    from loans.services.appraisal_prefill import compute_collateral_totals

    totals = compute_collateral_totals(loan)
    amount = loan.amount_requested or Decimal('0')
    grand = totals.get('grand_total') or Decimal('0')
    policy = get_collateral_policy()
    coverage_pct = None
    if amount > 0 and grand > 0:
        coverage_pct = format((grand / amount * 100).quantize(Decimal('0.01')), 'f')

    buildings = []
    for b in Building.objects.filter(loan_request=loan).select_related('city').order_by('id'):
        boq = serialize_building_boq(b)
        buildings.append({
            'id': b.pk,
            'name': b.name,
            'city_id': b.city_id,
            'city_name': b.city.name if b.city_id else '',
            'building_total': boq['building_total'],
            'entered_lines': boq['entered_lines'],
            'catalog_count': boq['catalog_count'],
            'boq_rows': boq['rows'],
            'field_visit_path': f'/collateral/building/{b.pk}/field-visit/',
            'estimation_summary_path': f'/collateral/building/{b.pk}/estimation-summary/',
        })

    land_payload = None
    land = LandValuation.objects.filter(loan_request=loan).first()
    if land:
        land_payload = {
            'id': land.pk,
            'land_size_sqm': _json_dec(land.land_size_sqm) or '',
            'unit_price_per_sqm': _json_dec(land.unit_price_per_sqm) or '',
            'total_value': _json_dec(land.total_value) or '0',
            'field_visit_path': f'/collateral/loan/{loan.pk}/land/field-visit/',
        }

    other_items = []
    for item in OtherCollateralItem.objects.filter(loan_request=loan).order_by('id'):
        other_items.append({
            'id': item.pk,
            'name': item.name,
            'estimated_value': _json_dec(item.estimated_value) or '0',
            'field_visit_path': f'/collateral/other-collateral/{item.pk}/field-visit/',
        })

    from partners.market_bands import (
        default_market_city_id,
        movable_asset_classes_for_loan,
        serialize_movable_bands,
    )

    return {
        'loan_request_id': loan.pk,
        'loan_request_code': loan.loan_request_id,
        'amount_requested': _json_dec(amount) or '0',
        'min_coverage_ratio': _json_dec(policy.min_coverage_ratio) or '1',
        'coverage_pct': coverage_pct,
        'grand_total': _json_dec(grand) or '0',
        'buildings': buildings,
        'land': land_payload,
        'other_items': other_items,
        'geo': build_offline_geo_catalog(),
        'unit_prices_by_city': build_offline_unit_price_catalog(),
        'market_bands': serialize_movable_bands(),
        'market_asset_classes': movable_asset_classes_for_loan(loan),
        'default_market_city_id': default_market_city_id(loan),
    }
