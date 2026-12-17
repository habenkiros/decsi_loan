"""Aggregate observations → MarketPriceBand; lookup for engineering unit-price suggest."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from statistics import median
from typing import Any, Dict, List, Optional, Sequence, Tuple

from django.db.models import Q
from django.utils import timezone

from partners.models import MarketObservation, MarketPriceBand


def _percentile(sorted_vals: Sequence[Decimal], p: float) -> Optional[Decimal]:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    d0 = sorted_vals[f] * Decimal(str(c - k))
    d1 = sorted_vals[c] * Decimal(str(k - f))
    return d0 + d1


def normalize_item_key(label: str) -> str:
    return ' '.join((label or '').strip().lower().split())[:255]


def band_group_key(obs: MarketObservation) -> Tuple:
    unit = (obs.unit or '').strip().lower()[:40]
    if obs.sub_sub_work_id:
        return (obs.city_id, obs.asset_class, obs.sub_work_id or None,
                obs.sub_sub_work_id, '', unit)
    if obs.sub_work_id:
        return (obs.city_id, obs.asset_class, obs.sub_work_id, None, '', unit)
    return (
        obs.city_id,
        obs.asset_class,
        None,
        None,
        normalize_item_key(obs.item_label),
        unit,
    )


def recompute_all_bands(window_days: int = MarketPriceBand.WINDOW_DAYS_DEFAULT) -> int:
    """Rebuild all bands from active observations in the rolling window. Returns band count."""
    since = timezone.localdate() - timedelta(days=window_days)
    qs = (
        MarketObservation.objects.filter(
            status=MarketObservation.STATUS_ACTIVE,
            observed_at__gte=since,
        )
        .select_related('city', 'sub_work', 'sub_sub_work')
        .order_by('id')
    )
    groups: Dict[Tuple, List[MarketObservation]] = {}
    for obs in qs:
        key = band_group_key(obs)
        if key[0] is None:
            continue
        # skip empty free-text keys with no catalog
        if not key[2] and not key[3] and not key[4]:
            continue
        groups.setdefault(key, []).append(obs)

    # Drop old bands then recreate (simple, correct)
    MarketPriceBand.objects.all().delete()
    created = 0
    for key, rows in groups.items():
        city_id, asset_class, sw_id, ssw_id, item_key, unit = key
        prices = sorted(Decimal(str(r.unit_price_etb)) for r in rows if r.unit_price_etb)
        if not prices:
            continue
        med = Decimal(str(median(prices)))
        last_date = max(r.observed_at for r in rows)
        MarketPriceBand.objects.create(
            city_id=city_id,
            asset_class=asset_class,
            sub_work_id=sw_id,
            sub_sub_work_id=ssw_id,
            item_key=item_key or '',
            unit=unit or '',
            sample_count=len(prices),
            median_price=med.quantize(Decimal('0.01')),
            p25_price=_percentile(prices, 0.25),
            p75_price=_percentile(prices, 0.75),
            min_price=prices[0],
            max_price=prices[-1],
            last_observed_at=last_date,
            window_days=window_days,
        )
        created += 1
    return created


def find_band_for_unit_price(
    *,
    city_id: int,
    sub_work_id: Optional[int] = None,
    sub_sub_work_id: Optional[int] = None,
) -> Optional[MarketPriceBand]:
    """Lookup band matching unit-price catalog row (prefer sub_sub, then sub work)."""
    if not city_id:
        return None
    qs = MarketPriceBand.objects.filter(city_id=city_id, asset_class=MarketObservation.ASSET_BUILDING)
    if sub_sub_work_id:
        band = qs.filter(sub_sub_work_id=sub_sub_work_id).order_by('-sample_count').first()
        if band:
            return band
    if sub_work_id:
        return (
            qs.filter(sub_work_id=sub_work_id, sub_sub_work__isnull=True)
            .order_by('-sample_count')
            .first()
            or qs.filter(sub_work_id=sub_work_id).order_by('-sample_count').first()
        )
    return None


MOVABLE_ASSET_CLASSES = (
    MarketObservation.ASSET_VEHICLE,
    MarketObservation.ASSET_MACHINERY,
    MarketObservation.ASSET_OTHER,
)


def _band_to_dict(band: MarketPriceBand) -> Dict[str, Any]:
    label = (band.item_key or '').strip()
    if not label:
        if band.sub_sub_work_id:
            label = str(band.sub_sub_work)
        elif band.sub_work_id:
            label = str(band.sub_work)
    return {
        'id': band.pk,
        'city_id': band.city_id,
        'city_name': band.city.name if getattr(band, 'city', None) else '',
        'asset_class': band.asset_class,
        'item_key': band.item_key or '',
        'label': label,
        'unit': band.unit or '',
        'median': str(band.median_price) if band.median_price is not None else '',
        'p25': str(band.p25_price) if band.p25_price is not None else '',
        'p75': str(band.p75_price) if band.p75_price is not None else '',
        'sample_count': band.sample_count,
        'is_suggestible': band.is_suggestible,
        'last_observed_at': band.last_observed_at.isoformat() if band.last_observed_at else '',
        'freshness_days': band.freshness_days,
    }


def serialize_movable_bands() -> List[Dict[str, Any]]:
    """All vehicle/machinery/other bands for the offline pack."""
    qs = (
        MarketPriceBand.objects.filter(asset_class__in=MOVABLE_ASSET_CLASSES)
        .select_related('city', 'sub_work', 'sub_sub_work')
        .order_by('city__name', 'item_key')
    )
    return [_band_to_dict(b) for b in qs]


def _query_score(query: str, item_key: str) -> int:
    q = normalize_item_key(query)
    k = normalize_item_key(item_key)
    if not q or not k:
        return 0
    if q == k:
        return 100
    if q in k or k in q:
        return 80
    qtoks = set(q.split())
    ktoks = set(k.split())
    overlap = len(qtoks & ktoks)
    if overlap:
        return 40 + (10 * overlap)
    return 0


def match_movable_bands(
    query: str,
    *,
    city_id: Optional[int] = None,
    asset_classes: Optional[Sequence[str]] = None,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """Rank Seqela Market bands for a vehicle/machinery description."""
    classes = list(asset_classes or MOVABLE_ASSET_CLASSES)
    qs = MarketPriceBand.objects.filter(asset_class__in=classes).select_related(
        'city', 'sub_work', 'sub_sub_work',
    )
    if city_id:
        qs = qs.filter(city_id=city_id)
    scored = []
    for band in qs:
        score = _query_score(query, band.item_key or str(band.sub_work or ''))
        if score <= 0:
            continue
        row = _band_to_dict(band)
        row['score'] = score
        scored.append(row)
    scored.sort(key=lambda r: (-r['score'], -r['sample_count'], r['label']))
    return scored[:limit]


def default_market_city_id(loan) -> Optional[int]:
    """Best woreda for market lookup: a building on this loan, else branch-named city/zone."""
    from collateral.models import Building
    from loans.models import City

    building = (
        Building.objects.filter(loan_request=loan, city_id__isnull=False)
        .select_related('city')
        .first()
    )
    if building:
        return building.city_id
    branch_name = (getattr(getattr(loan, 'branch', None), 'name', None) or '').strip()
    if not branch_name:
        return None
    city = City.objects.filter(name__iexact=branch_name).first()
    if city:
        return city.pk
    city = (
        City.objects.filter(zone__name__icontains=branch_name)
        .order_by('name')
        .first()
    )
    if city:
        return city.pk
    # "Mekelle Main Branch" → city "Mekelle"
    first_word = branch_name.split()[0]
    if len(first_word) >= 3:
        city = City.objects.filter(name__iexact=first_word).first()
        if city:
            return city.pk
    return None


def movable_asset_classes_for_loan(loan) -> List[str]:
    name = ''
    if getattr(loan, 'collateral', None):
        name = (loan.collateral.name or '').lower()
    if any(w in name for w in ('vehicle', 'car', 'truck', 'pickup', 'bus')):
        return [MarketObservation.ASSET_VEHICLE]
    if any(w in name for w in ('machin', 'equip', 'tractor', 'generat')):
        return [MarketObservation.ASSET_MACHINERY]
    return list(MOVABLE_ASSET_CLASSES)


def suggest_payload(band: Optional[MarketPriceBand]) -> Optional[Dict[str, Any]]:
    if not band:
        return None
    return {
        'band_id': band.pk,
        'median': band.median_price,
        'p25': band.p25_price,
        'p75': band.p75_price,
        'sample_count': band.sample_count,
        'last_observed_at': band.last_observed_at,
        'freshness_days': band.freshness_days,
        'is_suggestible': band.is_suggestible,
        'unit': band.unit,
        'min_samples': MarketPriceBand.MIN_SAMPLES_SUGGEST,
    }


def attach_bands_to_unit_prices(prices) -> list:
    """Annotate unit-price rows with .market_band / .market_suggest for templates."""
    out = []
    for p in prices:
        sw_id = p.sub_work_id
        ssw_id = p.sub_sub_work_id
        if ssw_id and not sw_id and getattr(p, 'sub_sub_work', None):
            sw_id = p.sub_sub_work.sub_work_id
        band = find_band_for_unit_price(
            city_id=p.city_id,
            sub_work_id=sw_id,
            sub_sub_work_id=ssw_id,
        )
        p.market_band = band
        p.market_suggest = suggest_payload(band)
        out.append(p)
    return out
