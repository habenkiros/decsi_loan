"""Geocode declared addresses from Sheet 1 for map verification.

Providers:
  - Google Maps Geocoding (when GOOGLE_MAPS_API_KEY is set)
  - Gebeta Maps (optional Ethiopia-local; GEBETA_MAPS_API_KEY)
  - Nominatim / OSM (fallback, no key)
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'
USER_AGENT = 'DECSI-Loan-Collateral/1.0 (collateral verification)'


def _pick_declared_address(loan_request) -> Tuple[str, str]:
    """Return (address_text, source) where source is business|home|empty."""
    try:
        bi = loan_request.basic_info
    except Exception:
        return '', ''
    business = (bi.business_address or '').strip()
    home = (bi.home_address or '').strip()
    if business:
        return business, 'business'
    if home:
        return home, 'home'
    return '', ''


def _gebeta_api_key() -> str:
    return (getattr(settings, 'GEBETA_MAPS_API_KEY', None) or '').strip()


def gebeta_maps_configured() -> bool:
    return bool(_gebeta_api_key())


def _extract_lat_lon(item: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    if not isinstance(item, dict):
        return None
    lat = item.get('lat')
    if lat is None:
        lat = item.get('latitude')
    lon = item.get('lng')
    if lon is None:
        lon = item.get('lon')
    if lon is None:
        lon = item.get('longitude')
    if lat is None or lon is None:
        return None
    try:
        return float(lat), float(lon)
    except (TypeError, ValueError):
        return None


def _normalize_geocode_payload(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ('data', 'results', 'items', 'places'):
            nested = data.get(key)
            if isinstance(nested, list):
                return [x for x in nested if isinstance(x, dict)]
        if _extract_lat_lon(data):
            return [data]
    return []


def geocode_address_gebeta(address: str) -> Optional[Tuple[float, float]]:
    """Forward geocode via Gebeta Maps. Returns (lat, lon) or None."""
    api_key = _gebeta_api_key()
    if not api_key:
        return None
    address = (address or '').strip()
    if len(address) < 3:
        return None
    base = (
        getattr(settings, 'GEBETA_MAPS_GEOCODE_URL', None)
        or 'https://mapapi.gebeta.app/api/v1/route/geocoding'
    ).rstrip('/')
    params = urllib.parse.urlencode({'name': address, 'apiKey': api_key})
    req = urllib.request.Request(
        f'{base}?{params}',
        headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'},
    )
    timeout = int(getattr(settings, 'GEBETA_MAPS_TIMEOUT', 8) or 8)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8')
        data = json.loads(raw) if raw else None
        for item in _normalize_geocode_payload(data):
            coords = _extract_lat_lon(item)
            if coords:
                return coords
        logger.info('Gebeta geocode returned no coords for: %s', address[:80])
        return None
    except urllib.error.HTTPError as exc:
        body = ''
        try:
            body = exc.read().decode('utf-8', errors='replace')[:200]
        except Exception:
            pass
        logger.warning('Gebeta geocode HTTP %s for %s: %s', exc.code, address[:60], body)
        return None
    except Exception:
        logger.exception('Gebeta geocoding failed for address: %s', address[:80])
        return None


def geocode_address_nominatim(address: str, *, country: str = 'Ethiopia') -> Optional[Tuple[float, float]]:
    """Forward geocode via Nominatim. Returns (lat, lon) or None."""
    address = (address or '').strip()
    if len(address) < 5:
        return None
    query = f'{address}, {country}' if country and country.lower() not in address.lower() else address
    params = urllib.parse.urlencode({
        'q': query,
        'format': 'json',
        'limit': 1,
        'countrycodes': 'et',
    })
    req = urllib.request.Request(
        f'{NOMINATIM_URL}?{params}',
        headers={'User-Agent': USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        if not data:
            return None
        lat = float(data[0]['lat'])
        lon = float(data[0]['lon'])
        return lat, lon
    except Exception as exc:
        logger.warning('Nominatim geocoding failed (%s) for address: %s', exc, address[:80])
        return None


def _google_api_key() -> str:
    return (getattr(settings, 'GOOGLE_MAPS_API_KEY', None) or '').strip()


def google_maps_configured() -> bool:
    return bool(_google_api_key())


def geocode_address_google(address: str, *, country: str = 'Ethiopia') -> Optional[Tuple[float, float]]:
    """Google Geocoding API — needs GOOGLE_MAPS_API_KEY with Geocoding enabled."""
    api_key = _google_api_key()
    if not api_key or not address:
        return None
    q = address if country.lower() in address.lower() else f'{address}, {country}'
    params = urllib.parse.urlencode({
        'address': q,
        'key': api_key,
        'region': 'et',
    })
    url = f'https://maps.googleapis.com/maps/api/geocode/json?{params}'
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        if (data.get('status') or '') != 'OK':
            logger.info('Google geocode status=%s for %s', data.get('status'), address[:80])
            return None
        results = data.get('results') or []
        if not results:
            return None
        loc = results[0]['geometry']['location']
        return float(loc['lat']), float(loc['lng'])
    except Exception:
        logger.exception('Google geocoding failed for address: %s', address[:80])
        return None


GEOCODE_FAILURE_RETRY = timedelta(hours=6)


def geocode_address(address: str, *, country: str = 'Ethiopia') -> Optional[Tuple[float, float]]:
    """
    Forward geocode. Order in auto: Google → Gebeta → Nominatim.
    Returns (lat, lon) or None.
    """
    provider = _geocode_setting()
    if provider in ('google', 'google_maps'):
        return geocode_address_google(address, country=country)
    if provider == 'gebeta':
        return geocode_address_gebeta(address)
    if provider in ('nominatim', 'osm'):
        return geocode_address_nominatim(address, country=country)
    # auto: Google → Gebeta → Nominatim
    if google_maps_configured():
        coords = geocode_address_google(address, country=country)
        if coords:
            return coords
    if gebeta_maps_configured():
        coords = geocode_address_gebeta(address)
        if coords:
            return coords
    return geocode_address_nominatim(address, country=country)


def resolve_declared_address_coords(loan_request, *, force: bool = False) -> Optional[Tuple[Decimal, Decimal]]:
    """
    Return geocoded declared address coords, caching on LoanRequest.
    Skips network call when cached text matches current Sheet 1 address.
    """
    text, source = _pick_declared_address(loan_request)
    if not text:
        return None

    if (
        not force
        and loan_request.declared_address_text == text
        and loan_request.declared_address_lat is not None
        and loan_request.declared_address_lon is not None
    ):
        return loan_request.declared_address_lat, loan_request.declared_address_lon

    # A failed lookup for the same text is remembered for a while, so pages that
    # show the map do not call the geocoder (up to 8 s each) on every view.
    if (
        not force
        and loan_request.declared_address_text == text
        and loan_request.declared_address_lat is None
        and loan_request.declared_address_geocoded_at is not None
        and timezone.now() - loan_request.declared_address_geocoded_at < GEOCODE_FAILURE_RETRY
    ):
        return None

    coords = geocode_address(text)
    if not coords:
        if loan_request.pk:
            loan_request.declared_address_text = text
            loan_request.declared_address_lat = None
            loan_request.declared_address_lon = None
            loan_request.declared_address_geocoded_at = timezone.now()
            loan_request.save(update_fields=[
                'declared_address_text', 'declared_address_lat', 'declared_address_lon',
                'declared_address_geocoded_at',
            ])
        return None

    lat, lon = coords
    loan_request.declared_address_text = text
    loan_request.declared_address_lat = Decimal(str(lat)).quantize(Decimal('0.00000001'))
    loan_request.declared_address_lon = Decimal(str(lon)).quantize(Decimal('0.00000001'))
    loan_request.declared_address_geocoded_at = timezone.now()
    loan_request.declared_address_source = source
    loan_request.save(update_fields=[
        'declared_address_text', 'declared_address_lat', 'declared_address_lon',
        'declared_address_geocoded_at', 'declared_address_source',
    ])
    return loan_request.declared_address_lat, loan_request.declared_address_lon


def declared_address_for_loan(loan_request) -> str:
    text, _ = _pick_declared_address(loan_request)
    return text


def _tiles_setting() -> str:
    """Prefer COLLATERAL_MAP_TILES_PROVIDER / COLLATERAL_MAP_PROVIDER; legacy Gebeta env last."""
    for attr in ('COLLATERAL_MAP_PROVIDER', 'COLLATERAL_MAP_TILES_PROVIDER', 'GEBETA_MAPS_TILES_PROVIDER'):
        val = (getattr(settings, attr, None) or '').strip().lower()
        if val:
            return val
    return 'auto'


def _geocode_setting() -> str:
    for attr in ('COLLATERAL_MAP_GEOCODE_PROVIDER', 'GEBETA_MAPS_GEOCODE_PROVIDER'):
        val = (getattr(settings, attr, None) or '').strip().lower()
        if val:
            return val
    return 'auto'


def resolve_map_tiles_provider() -> str:
    """
    Effective map UI provider for collateral canvases.
    - google: Google Maps JavaScript API (needs GOOGLE_MAPS_API_KEY)
    - gebeta: MapLibre GL + Gebeta styles (needs GEBETA_MAPS_API_KEY)
    - leaflet_manual: Leaflet + CARTO/Esri — no key; type or click lat/lon
    - leaflet_osm: alias of leaflet_manual (legacy name)
    """
    setting = _tiles_setting()
    if setting in ('manual', 'coords', 'coordinates'):
        return 'manual'
    if setting in ('leaflet_osm', 'leaflet_manual', 'leaflet', 'carto', 'esri'):
        return 'leaflet_manual'
    if setting == 'google':
        return 'google' if google_maps_configured() else 'leaflet_manual'
    if setting == 'gebeta':
        return 'gebeta' if gebeta_maps_configured() else 'leaflet_manual'
    # auto: Google → Gebeta → free Leaflet (never OSM.org public tiles)
    if google_maps_configured():
        return 'google'
    if gebeta_maps_configured():
        return 'gebeta'
    return 'leaflet_manual'


def map_provider_context() -> Dict[str, Any]:
    """Template/JS config for collateral maps."""
    gebeta_ok = gebeta_maps_configured()
    google_ok = google_maps_configured()
    geocode_setting = _geocode_setting()
    tiles_provider = resolve_map_tiles_provider()

    if geocode_setting in ('google', 'google_maps') and google_ok:
        geocode_provider = 'google'
    elif geocode_setting == 'nominatim':
        geocode_provider = 'nominatim'
    elif geocode_setting == 'gebeta' and gebeta_ok:
        geocode_provider = 'gebeta'
    elif google_ok:
        geocode_provider = 'google'
    elif gebeta_ok:
        geocode_provider = 'gebeta'
    else:
        geocode_provider = 'nominatim'

    return {
        'gebeta_maps_configured': gebeta_ok,
        'google_maps_configured': google_ok,
        'geocode_provider': geocode_provider,
        'map_tiles_provider': tiles_provider,
        'map_tiles_setting': _tiles_setting() or 'auto',
        'gebeta_maps_api_key': _gebeta_api_key() if gebeta_ok else '',
        'google_maps_api_key': _google_api_key() if google_ok else '',
        'gebeta_style_standard': getattr(
            settings, 'GEBETA_MAPS_STYLE_STANDARD',
            'https://tiles.gebeta.app/styles/standard/style.json',
        ),
        'gebeta_style_satellite': getattr(
            settings, 'GEBETA_MAPS_STYLE_SATELLITE',
            'https://tiles.gebeta.app/styles/raster/raster.json',
        ),
        'gebeta_style_terrain': getattr(
            settings, 'GEBETA_MAPS_STYLE_TERRAIN',
            'https://tiles.gebeta.app/styles/standard/terrain/terrain.json',
        ),
        'gebeta_maps_docs': 'https://docs.gebeta.app/docs',
        'google_maps_docs': 'https://developers.google.com/maps/documentation/javascript',
    }
