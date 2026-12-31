"""Remember what was last sent per key, so unchanged data is not sent again."""

from __future__ import annotations

import hashlib
import json

from django.db import transaction


def digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode('utf-8')).hexdigest()


def changed(key: str, payload, *, force: bool = False) -> bool:
    """True (and remembered) when payload differs from what was last sent under key."""
    from frontlink.models import SyncHash

    value = digest(payload)
    with transaction.atomic():
        row = SyncHash.objects.select_for_update().filter(key=key[:80]).first()
        if row is not None and row.value == value and not force:
            return False
        if row is None:
            SyncHash.objects.create(key=key[:80], value=value)
        else:
            row.value = value
            row.save(update_fields=['value', 'updated_at'])
    return True


def forget(key: str) -> None:
    from frontlink.models import SyncHash

    SyncHash.objects.filter(key=key[:80]).delete()
