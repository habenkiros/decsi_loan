"""Template context for collateral / maps."""


def gebeta_maps(request):
    from collateral.geocoding import map_provider_context

    return {'map_provider': map_provider_context()}


def collateral_access(request):
    """collateral_view_only: the user may read this loan's collateral but not change it."""
    return {'collateral_view_only': bool(getattr(request, 'collateral_view_only', False))}


def field_https(request):
    """Port of the HTTPS address phones should use for GPS and camera."""
    from django.conf import settings

    return {'field_https_port': getattr(settings, 'FIELD_HTTPS_PORT', '8443')}
