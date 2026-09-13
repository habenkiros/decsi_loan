"""Login-gated /media/ so KYC and GPS photos are not public files."""
from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import FileResponse, Http404, HttpRequest
from django.utils._os import safe_join

# Signature pad drawings used on the public remote-OTP sign page.
PUBLIC_MEDIA_PREFIXES = ('agreement_signatures/',)


def _is_authenticated(request: HttpRequest) -> bool:
    user = getattr(request, 'user', None)
    return bool(user and getattr(user, 'is_authenticated', False))


def _is_public_media(relative: str) -> bool:
    rel = (relative or '').replace('\\', '/').lstrip('/')
    return any(rel.startswith(prefix) for prefix in PUBLIC_MEDIA_PREFIXES)


def serve_protected_media(request: HttpRequest, path: str):
    relative = (path or '').replace('\\', '/').lstrip('/')
    if not relative or '..' in relative.split('/'):
        raise Http404()
    if not _is_authenticated(request) and not _is_public_media(relative):
        return redirect_to_login(request.get_full_path())

    media_root = Path(settings.MEDIA_ROOT)
    try:
        full = Path(safe_join(str(media_root), relative))
    except (ValueError, OSError):
        raise Http404()
    if not full.is_file():
        raise Http404()
    return FileResponse(full.open('rb'))
