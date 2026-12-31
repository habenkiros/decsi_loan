"""
Each server only serves its own pages.

  front — Digital Apply, the link endpoints, health. Everything else (staff hub,
          admin, collateral, branch queue…) is 404: it does not exist out there.
  core  — Digital Apply moved out: its pages redirect to FRONTLINK_PUBLIC_URL
          (the Ado Pay webhook is 404 here; it goes to the front).
  all   — unchanged.
"""

from __future__ import annotations

from django.conf import settings
from django.http import Http404, HttpResponseRedirect
from django.urls import Resolver404, resolve

from frontlink import roles

FRONT_NAMESPACES = {'applicant_portal', 'frontlink', 'fieldapi'}
FRONT_URL_NAMES = {'healthz', 'favicon', 'product_license_status', 'legacy_applicant_portal'}
CORE_NOT_HERE = {'adopay_webhook'}


def public_url() -> str:
    return (getattr(settings, 'FRONTLINK_PUBLIC_URL', '') or '').strip().rstrip('/')


class RoleGateMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        current = roles.role()
        if current == roles.ALL:
            return self.get_response(request)
        try:
            match = resolve(request.path_info)
        except Resolver404:
            return self.get_response(request)
        namespace = match.namespace or ''
        if current == roles.FRONT:
            allowed = (
                namespace in FRONT_NAMESPACES
                or match.url_name in FRONT_URL_NAMES
                or request.path_info.startswith('/applicant-portal/')
            )
            if not allowed:
                raise Http404()
            return self.get_response(request)
        # core
        if namespace in ('frontlink', 'fieldapi'):
            raise Http404()  # phones talk to the front
        if namespace == 'applicant_portal':
            if match.url_name in CORE_NOT_HERE or not public_url():
                raise Http404()
            target = public_url() + request.get_full_path()
            return HttpResponseRedirect(target)
        return self.get_response(request)
