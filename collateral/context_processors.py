"""Template context for collateral / maps."""


def gebeta_maps(request):
    from collateral.geocoding import map_provider_context

    return {'map_provider': map_provider_context()}


def collateral_access(request):
    """collateral_view_only: the user may read this loan's collateral but not change it."""
    return {'collateral_view_only': bool(getattr(request, 'collateral_view_only', False))}
