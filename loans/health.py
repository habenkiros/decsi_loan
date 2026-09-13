"""Unauthenticated liveness for Compose / load balancers."""
from __future__ import annotations

from django.db import connection
from django.http import JsonResponse


def healthz(request):
    db_ok = False
    db_error = ''
    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        db_ok = True
    except Exception as exc:
        db_error = str(exc)[:200]
    payload = {
        'ok': db_ok,
        'db': 'ok' if db_ok else 'error',
    }
    if db_error:
        payload['db_error'] = db_error
    return JsonResponse(payload, status=200 if db_ok else 503)
