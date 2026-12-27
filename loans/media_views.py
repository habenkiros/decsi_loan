"""Login-gated, loan-scoped /media/ so KYC and GPS photos are not public files."""
from __future__ import annotations

import logging
from pathlib import Path

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import FileResponse, Http404, HttpRequest
from django.utils._os import safe_join

logger = logging.getLogger(__name__)

# Nothing under MEDIA_ROOT is public. Signature drawings used to be, but no
# public page shows them (the remote OTP sign page confirms by code only) and
# their file names are guessable, so they now need a login like KYC files.
PUBLIC_MEDIA_PREFIXES: tuple = ()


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
    if not _is_public_media(relative):
        from loans.media_access import user_can_open_media
        if not user_can_open_media(request.user, relative):
            # 404, not 403: don't confirm the file exists to someone who can't see it.
            logger.warning('media refused: user=%s path=%s', getattr(request.user, 'username', ''), relative)
            raise Http404()
    response = FileResponse(full.open('rb'))
    if _is_authenticated(request):
        from loans.security import log_file_opened
        log_file_opened(request, 'media', ref=relative, name=full.name)
    return response
