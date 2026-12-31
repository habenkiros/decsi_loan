"""
Deployment roles.

  all   — one server runs the Hub and Digital Apply together (default, as before).
  core  — the Hub inside the DECSI data centre. Digital Apply lives on the front;
          the core pulls work from it (it opens every connection).
  front — the external server: Digital Apply (and later the field API) only.
          It never connects to the core; it waits to be asked.

CREDITNEXA_ROLE picks the role. Tests switch sides with ``as_role``.
"""

from __future__ import annotations

import contextlib
import contextvars

from django.conf import settings

ALL = 'all'
CORE = 'core'
FRONT = 'front'
ROLES = (ALL, CORE, FRONT)

_override: contextvars.ContextVar = contextvars.ContextVar('creditnexa_role', default=None)
# Database alias for the current side (tests only; production has one DB per server).
_db_alias: contextvars.ContextVar = contextvars.ContextVar('creditnexa_db_alias', default=None)


def role() -> str:
    forced = _override.get()
    if forced:
        return forced
    value = (getattr(settings, 'CREDITNEXA_ROLE', ALL) or ALL).strip().lower()
    return value if value in ROLES else ALL


def is_front() -> bool:
    return role() == FRONT


def is_core() -> bool:
    return role() == CORE


def is_all() -> bool:
    return role() == ALL


def current_db_alias():
    return _db_alias.get()


@contextlib.contextmanager
def as_role(name: str, *, db_alias=None):
    """Run a block as another role (tests: one process plays both servers)."""
    token = _override.set(name)
    token_db = _db_alias.set(db_alias)
    try:
        yield
    finally:
        _override.reset(token)
        _db_alias.reset(token_db)
