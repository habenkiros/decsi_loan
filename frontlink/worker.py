"""
Core: one sync cycle with the front.

  1. send waiting messages (reference data, notices, status snapshots)
  2. collect waiting work (long wait: the front answers as soon as there is some)
  3. process each item and send the answers back

`run_front_sync` repeats this forever; every minute it also refreshes the
reference data and the status of open online applications.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Dict

from django.utils import timezone

from frontlink.client import FrontClient, LinkError
from frontlink.models import CoreOutbox, LinkLog, LinkState

logger = logging.getLogger(__name__)

PUSH_BATCH = 50
MAX_PUSH_ATTEMPTS = 50


def push_outbox(client: FrontClient) -> int:
    sent = 0
    while True:
        batch = list(CoreOutbox.objects.filter(status=CoreOutbox.ST_PENDING).order_by('created_at')[:PUSH_BATCH])
        if not batch:
            return sent
        messages = [{'id': str(m.pk), 'kind': m.kind, 'payload': m.payload} for m in batch]
        answer = client.push(messages)
        applied = set(answer.get('applied') or [])
        failed = {f.get('id'): f.get('error') or '' for f in answer.get('failed') or []}
        now = timezone.now()
        for m in batch:
            mid = str(m.pk)
            if mid in applied:
                m.status = CoreOutbox.ST_SENT
                m.sent_at = now
                m.last_error = ''
                # Keep the record, drop the content (it may hold personal data).
                if m.kind != CoreOutbox.KIND_REFERENCE:
                    m.payload = {'application': (m.payload or {}).get('application', '')}
                else:
                    m.payload = {}
            else:
                m.attempts = (m.attempts or 0) + 1
                m.last_error = (failed.get(mid) or 'Not applied by the front.')[:2000]
                if m.attempts >= MAX_PUSH_ATTEMPTS:
                    m.status = CoreOutbox.ST_FAILED
            m.save(update_fields=['status', 'sent_at', 'last_error', 'payload', 'attempts'])
        sent += len(applied)
        LinkLog.note(LinkLog.DIR_PUSH, kind=','.join(sorted({m.kind for m in batch})),
                     count=len(applied), ok=not failed,
                     detail='; '.join(v for v in failed.values() if v)[:500])
        if failed:
            return sent  # do not spin on a message the front keeps refusing


def pull_and_process(client: FrontClient, *, wait: int = 25) -> int:
    from frontlink.core_process import process

    items = client.pull(wait=wait)
    if not items:
        return 0
    results = []
    for item in items:
        ok, permanent, result, error = process(item, client)
        results.append({'id': item['id'], 'ok': ok, 'permanent': permanent,
                        'result': result, 'error': error})
    client.ack(results)
    from frontlink.models import ProcessedItem
    ProcessedItem.objects.filter(item_id__in=[r['id'] for r in results]).update(acked=True)
    LinkLog.note(LinkLog.DIR_PULL, kind=','.join(sorted({i.get('kind') or '' for i in items})),
                 count=len(items), ok=all(r['ok'] or r['permanent'] for r in results))
    return len(items)


REFERENCE_EVERY = timedelta(minutes=1)
SWEEP_EVERY = timedelta(minutes=5)


def _due(state_cache, key, every, now) -> bool:
    last = state_cache.get(key)
    if last and now - last < every:
        return False
    state_cache[key] = now
    return True


def periodic(state_cache: Dict[str, object]) -> None:
    from frontlink.core_publish import refresh_reference, sweep_snapshots

    now = timezone.now()
    if _due(state_cache, 'reference_at', REFERENCE_EVERY, now):
        try:
            refresh_reference()
        except Exception:
            logger.exception('Front reference refresh failed')
    if _due(state_cache, 'sweep_at', SWEEP_EVERY, now):
        try:
            sweep_snapshots()
        except Exception:
            logger.exception('Front status sweep failed')
    if _due(state_cache, 'field_devices_at', REFERENCE_EVERY, now):
        try:
            from fieldapi.devices import publish_devices
            publish_devices()
        except Exception:
            logger.exception('Field phone list refresh failed')
    if _due(state_cache, 'field_worklists_at', SWEEP_EVERY, now):
        try:
            from fieldapi.worklist import publish_all
            publish_all()
        except Exception:
            logger.exception('Field visit list refresh failed')


def _record(ok: bool, error: str = '') -> None:
    state = LinkState.get()
    now = timezone.now()
    state.last_contact_at = now
    if ok:
        state.last_ok_at = now
    else:
        state.last_error = error[:2000]
        state.last_error_at = now
    state.save()


def run_cycle(client: FrontClient, *, wait: int = 25, state_cache=None) -> Dict[str, int]:
    """One round. Returns counts; records link health; never raises for link trouble."""
    if state_cache is not None:
        periodic(state_cache)
    out = {'pushed': 0, 'processed': 0}
    try:
        out['pushed'] = push_outbox(client)
        out['processed'] = pull_and_process(client, wait=wait)
        if out['processed']:
            # Answers often create notices / snapshots: send them now, not next round.
            out['pushed'] += push_outbox(client)
        _record(True)
    except LinkError as exc:
        _record(False, str(exc))
        out['error'] = str(exc)
    return out


def refresh_health(client: FrontClient) -> dict:
    try:
        data = client.health()
    except LinkError as exc:
        _record(False, str(exc))
        return {'ok': False, 'error': str(exc)}
    state = LinkState.get()
    state.remote_health = data
    state.save(update_fields=['remote_health', 'updated_at'])
    _record(True)
    return data
