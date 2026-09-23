"""General collateral registration: identity + typed lat/lon (including POA)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional, Tuple

from django.utils import timezone

from collateral.models import GPS_SOURCE_MANUAL, GPS_SOURCE_DEVICE, GPS_SOURCE_MAP


def parse_lat_lon(lat_raw, lon_raw) -> Tuple[Optional[Decimal], Optional[Decimal], Optional[str]]:
    """Return (lat, lon, error). Empty pair is (None, None, None)."""
    lat_s = ('' if lat_raw is None else str(lat_raw)).strip()
    lon_s = ('' if lon_raw is None else str(lon_raw)).strip()
    if not lat_s and not lon_s:
        return None, None, None
    if not lat_s or not lon_s:
        return None, None, 'Enter both latitude and longitude.'
    try:
        lat = Decimal(lat_s)
        lon = Decimal(lon_s)
    except (InvalidOperation, ValueError):
        return None, None, 'Latitude and longitude must be numbers (example: 13.4969, 39.4769).'
    if lat < Decimal('-90') or lat > Decimal('90'):
        return None, None, 'Latitude must be between -90 and 90.'
    if lon < Decimal('-180') or lon > Decimal('180'):
        return None, None, 'Longitude must be between -180 and 180.'
    return lat, lon, None


def apply_registered_gps(instance, post, *, source: str = '', user=None) -> Tuple[bool, Optional[str]]:
    """
    Save site lat/lon from registration or typed field-visit coordinates.
    Manual/map coordinates do not require device-accuracy attestation.
    """
    from collateral.field_utils import apply_site_gps_to_instance

    lat, lon, err = parse_lat_lon(post.get('site_gps_lat'), post.get('site_gps_lon'))
    if err:
        return False, err
    if lat is None or lon is None:
        return True, None

    source = (source or post.get('site_gps_source') or GPS_SOURCE_MANUAL).strip()
    if source not in (GPS_SOURCE_DEVICE, GPS_SOURCE_MANUAL, GPS_SOURCE_MAP):
        source = GPS_SOURCE_MANUAL
    bag = dict(post)
    bag['site_gps_lat'] = str(lat)
    bag['site_gps_lon'] = str(lon)
    bag['site_gps_source'] = source
    return apply_site_gps_to_instance(instance, bag, user=user)


def identity_from_post(post) -> dict:
    return {
        'owner_name': (post.get('owner_name') or '').strip()[:255],
        'title_or_parcel_ref': (post.get('title_or_parcel_ref') or '').strip()[:160],
        'kebele_or_site': (post.get('kebele_or_site') or '').strip()[:255],
    }
