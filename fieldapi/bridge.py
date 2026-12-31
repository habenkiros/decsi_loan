"""
Route field data by deployment role.

  core  — messages for the front go into the front link outbox (CoreOutbox)
  front — captures and activations go into the front's outbox for the core to collect
  all   — one server: messages are applied and captures imported straight away
"""

from __future__ import annotations

from django.db import transaction

from frontlink import roles

# Core → front messages
MSG_DEVICES = 'field.devices'
MSG_WORKLIST = 'field.worklist'
MSG_STATUS = 'field.status'
MESSAGES = (MSG_DEVICES, MSG_WORKLIST, MSG_STATUS)

# Front → core items
ITEM_CAPTURE = 'field.capture'
ITEM_ACTIVATED = 'field.activated'
ITEMS = (ITEM_CAPTURE, ITEM_ACTIVATED)


def publish(kind: str, payload: dict, *, dedupe_key: str = '') -> None:
    if roles.is_core():
        from frontlink.core_publish import _enqueue

        with transaction.atomic():
            _enqueue(kind, payload, dedupe_key=dedupe_key)
    elif roles.is_all():
        from fieldapi.front_side import apply_message

        apply_message(kind, payload)


def queue_activation(device_key) -> None:
    payload = {'device_id': str(device_key.device_id),
               'at': device_key.activated_at.isoformat() if device_key.activated_at else ''}
    if roles.is_front():
        from frontlink.models import FrontOutbox

        FrontOutbox.objects.create(kind=ITEM_ACTIVATED, ref=str(device_key.device_id), payload=payload)
    else:
        from fieldapi.importer import process_activation

        process_activation(payload)


def queue_capture(capture) -> None:
    """A capture is complete on the front side: hand it to the core."""
    if roles.is_front():
        from frontlink.models import FrontOutbox

        FrontOutbox.objects.create(kind=ITEM_CAPTURE, ref=str(capture.pk))
        return
    # One server: import now, reading the photo from local storage.
    from fieldapi.front_side import apply_capture_result, capture_payload
    from fieldapi.importer import process_capture

    def fetch(_item_id, _key):
        capture.photo.open('rb')
        try:
            return capture.photo.read()
        finally:
            capture.photo.close()

    ok, permanent, result, error = process_capture(
        {'id': str(capture.pk), 'payload': capture_payload(capture)}, fetch,
    )
    apply_capture_result(capture, ok=ok, permanent=permanent, result=result, error=error)
