"""License enforcement middleware + license status view helpers."""
from __future__ import annotations

from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.safestring import mark_safe

from loans.licensing import get_license_status


def can_see_license_details(user) -> bool:
    """Licensee, dates, features and install path are for system admins only.

    The status page and the blocked page stay reachable without login (a lapsed
    licence blocks sign-in too), but anonymous users and other staff only see
    whether the licence is active.
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    return getattr(user, 'role', None) in ('superadmin', 'admin')


class LicenseEnforcementMiddleware:
    """
    Block the product when the on-prem license is missing, invalid, or past grace.
    Always allow static/media and the license status page (details for admins only).
    """

    EXEMPT_PREFIXES = (
        '/static/',
        '/license/',
        '/healthz/',
        '/favicon.ico',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or '/'
        status = get_license_status()
        request.license_status = status

        if path.startswith(self.EXEMPT_PREFIXES) or any(path.startswith(p) for p in self.EXEMPT_PREFIXES):
            return self.get_response(request)

        if status.ok_to_run:
            return self.get_response(request)

        # Hard lock — render blocking page (HTML) or JSON-ish plain text for APIs
        accept = (request.headers.get('Accept') or '').lower()
        if 'application/json' in accept or path.startswith('/api/'):
            return HttpResponse(
                '{"detail":"Product license inactive. Contact Seqela for renewal."}',
                status=403,
                content_type='application/json',
            )
        return render(
            request,
            'licensing/blocked.html',
            {
                'license_status': status,
                'license_url': '/license/',
                'show_details': can_see_license_details(getattr(request, 'user', None)),
            },
            status=403,
        )


def license_status_view(request):
    status = get_license_status(force_refresh=True)
    return render(request, 'licensing/status.html', {
        'license_status': status,
        'show_details': can_see_license_details(getattr(request, 'user', None)),
    })
