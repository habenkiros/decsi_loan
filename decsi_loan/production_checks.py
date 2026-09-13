"""Production secret/host guards. Pure functions so settings.py can call them."""
from __future__ import annotations

from typing import Iterable, List, Sequence

WEAK_SECRET_KEYS = frozenset({
    '',
    'default_secret_key',
    'changeme',
    'secret',
    'django-insecure',
    'replace-with-a-long-random-secret',
})
WEAK_DB_PASSWORDS = frozenset({
    '',
    'decsiloandbpassword',
    'password',
    'postgres',
})
MIN_SECRET_LENGTH = 40


def production_setting_errors(
    *,
    debug: bool,
    secret_key: str,
    allowed_hosts: Sequence[str],
    db_password: str,
    allow_any_host: bool = False,
) -> List[str]:
    """Return blocking config errors. Empty when DEBUG or when production is sane."""
    if debug:
        return []
    errors: List[str] = []
    sk = (secret_key or '').strip()
    if sk in WEAK_SECRET_KEYS or len(sk) < MIN_SECRET_LENGTH:
        errors.append(
            'SECRET_KEY is missing or too weak for DEBUG=False. '
            'Generate one with django.core.management.utils.get_random_secret_key().'
        )
    if not allow_any_host:
        hosts = [h.strip() for h in allowed_hosts if str(h).strip()]
        if not hosts or '*' in hosts:
            errors.append(
                'ALLOWED_HOSTS must be explicit hostnames when DEBUG=False '
                '(not *). Field tablets may set HTTPS_ALLOW_ANY_HOST=1.'
            )
    if (db_password or '') in WEAK_DB_PASSWORDS:
        errors.append('DB_PASSWORD must not use the demo default when DEBUG=False.')
    return errors


def is_manage_py_test(argv: Iterable[str]) -> bool:
    args = list(argv)
    return 'test' in args or any(a.startswith('test') and a.endswith('.py') for a in args)
