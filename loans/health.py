"""Unauthenticated liveness for Compose / load balancers."""
from __future__ import annotations

import logging

from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def healthz(request):
    db_ok = False
    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        db_ok = True
    except Exception:
        # Details go to the server log only; this URL needs no login.
        logger.exception('healthz: database check failed')
    payload = {
        'ok': db_ok,
        'db': 'ok' if db_ok else 'error',
    }
    return JsonResponse(payload, status=200 if db_ok else 503)
