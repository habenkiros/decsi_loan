"""
Front: ask the core for something live (customer lookup, Fayda ID, OTP) and wait.

The front cannot call the core, so a lookup is written to the outbox and the
page waits while the core (which keeps a request open to the front) collects
it, does the call inside DECSI and answers — usually within a second or two.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any, Dict

from django.conf import settings
from django.utils import timezone

POLL_INTERVAL = 0.25


class CoreUnavailable(Exception):
    """The core did not answer in time (link down or core busy)."""


UNAVAILABLE_MESSAGE = (
    'DECSI systems are not answering right now. Please try again in a few minutes.'
)


def wait_seconds() -> float:
    return float(getattr(settings, 'FRONTLINK_LOOKUP_WAIT', 12) or 12)


def request(name: str, **args) -> str:
    """Queue a lookup; returns its id."""
    from frontlink.models import FrontOutbox

    item = FrontOutbox.objects.create(
        kind=FrontOutbox.KIND_RPC, ref=name[:64], payload={'name': name, 'args': args},
    )
    return str(item.pk)


def answer(item_id: str, *, consume: bool = True):
    """(ready, result). The stored answer holds personal data, so it is removed once read."""
    from frontlink.models import FrontOutbox

    item = FrontOutbox.objects.filter(pk=item_id).first()
    if item is None:
        return True, {'ok': False, 'error': 'Lookup expired.'}
    if item.status not in (FrontOutbox.ST_DONE, FrontOutbox.ST_FAILED):
        return False, None
    result = dict(item.result or {})
    if item.status == FrontOutbox.ST_FAILED and 'ok' not in result:
        result = {'ok': False, 'error': item.error or 'Lookup failed.'}
    if consume:
        item.delete()
    return True, result


def _give_up(item_id: str):
    """Withdraw a lookup nobody waits for any more (the core may still answer it)."""
    from frontlink.models import FrontOutbox

    FrontOutbox.objects.filter(pk=item_id, status=FrontOutbox.ST_PENDING).delete()


def call(name: str, **args) -> Dict[str, Any]:
    """Queue and wait. Raises CoreUnavailable after FRONTLINK_LOOKUP_WAIT seconds."""
    item_id = request(name, **args)
    deadline = time.monotonic() + wait_seconds()
    while True:
        ready, result = answer(item_id)
        if ready:
            if result.get('ok') is False or 'value' not in result:
                raise CoreUnavailable(result.get('error') or UNAVAILABLE_MESSAGE)
            return result['value']
        if time.monotonic() >= deadline:
            _give_up(item_id)
            raise CoreUnavailable(UNAVAILABLE_MESSAGE)
        time.sleep(POLL_INTERVAL)


def capability(name: str, default=False):
    from frontlink.models import LinkState

    try:
        return LinkState.get().capabilities.get(name, default)
    except Exception:
        return default


def prune_lookups(max_age_minutes: int = 30) -> int:
    from frontlink.models import FrontOutbox

    cutoff = timezone.now() - timedelta(minutes=max_age_minutes)
    deleted, _ = FrontOutbox.objects.filter(kind=FrontOutbox.KIND_RPC, created_at__lt=cutoff).delete()
    return deleted
