"""
Front side of the field API: what the core sends, device checks, capture hand-over.
(On a single server the same code runs beside the Hub.)
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from django.db import transaction
from django.utils import timezone

from fieldapi.models import DeviceKey, FieldCapture, WorkList
from frontlink import roles
from frontlink.serial import fields_of, to_datetime

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- core messages

def apply_message(kind: str, payload: Dict[str, Any]) -> None:
    from fieldapi.bridge import MSG_DEVICES, MSG_STATUS, MSG_WORKLIST

    if kind == MSG_DEVICES:
        _apply_devices(payload)
    elif kind == MSG_WORKLIST:
        _apply_worklist(payload)
    elif kind == MSG_STATUS:
        _apply_status(payload)
    else:
        raise ValueError(f'Unknown field message {kind!r}')


@transaction.atomic
def _apply_devices(payload):
    keep = set()
    user_refs = set()
    for row in payload.get('devices') or []:
        keep.add(row['device_id'])
        user_refs.add(int(row['user_ref']))
        key = DeviceKey.objects.filter(device_id=row['device_id']).first() or DeviceKey(device_id=row['device_id'])
        key.key_hash = row['key_hash']
        key.user_ref = int(row['user_ref'])
        key.user_name = row.get('user_name') or ''
        key.user_role = row.get('user_role') or ''
        key.name = row.get('name') or ''
        key.activate_by = to_datetime(row['activate_by'])
        key.expires_at = to_datetime(row['expires_at'])
        if row.get('activated') and not key.activated_at:
            key.activated_at = timezone.now()
        key.revoked = False
        key.save()
    # Anything not listed is revoked, expired or belongs to a deactivated user.
    DeviceKey.objects.exclude(device_id__in=keep).update(revoked=True)
    WorkList.objects.exclude(user_ref__in=user_refs).delete()


def _apply_worklist(payload):
    user_ref = int(payload.get('user_ref') or 0)
    if not user_ref:
        return
    WorkList.objects.update_or_create(user_ref=user_ref, defaults={'payload': payload})


def _apply_status(payload):
    FieldCapture.objects.filter(pk=payload.get('capture_id')).update(
        status=payload.get('status') or FieldCapture.ST_IMPORTED,
        detail=(payload.get('detail') or '')[:500],
        updated_at=timezone.now(),
    )


# --------------------------------------------------------------------------- devices

def authenticate(header_value: str) -> Tuple[Optional[DeviceKey], str]:
    """(device, '') or (None, reason) from an 'Authorization: Device <key>' header."""
    from fieldapi.devices import secret_matches, split_key

    scheme, _, key = (header_value or '').partition(' ')
    if scheme.lower() != 'device' or not key:
        return None, 'Send the device key: Authorization: Device <key>.'
    device_id, secret = split_key(key)
    try:
        device = DeviceKey.objects.filter(device_id=device_id).first()
    except Exception:  # not a UUID
        device = None
    if device is None or not secret_matches(secret, device.key_hash):
        return None, 'Unknown device key. Pair this phone again in CreditNexa.'
    now = timezone.now()
    if device.revoked:
        return None, 'This phone was revoked. Pair it again in CreditNexa.'
    if device.expires_at <= now:
        return None, 'This phone’s key has expired. Pair it again in CreditNexa.'
    if not roles.is_front():
        # Same server as the Hub: check the Hub's own record too (revoked, owner deactivated).
        from fieldapi.models import FieldDevice

        hub = FieldDevice.objects.select_related('user').filter(pk=device.device_id).first()
        if hub is None or hub.status == FieldDevice.ST_REVOKED or not hub.user.is_active:
            return None, 'This phone was revoked. Pair it again in CreditNexa.'
    return device, ''


def activate(device: DeviceKey) -> bool:
    """First use of a key. False when the 15-minute pairing window has passed."""
    from fieldapi.bridge import queue_activation

    if device.activated_at:
        return True
    if device.activate_by <= timezone.now():
        return False
    device.activated_at = timezone.now()
    device.save(update_fields=['activated_at', 'updated_at'])
    queue_activation(device)
    return True


def worklist_for(device: DeviceKey) -> Dict[str, Any]:
    if not roles.is_front():
        # Same server as the Hub: always the current list.
        from django.contrib.auth import get_user_model
        from fieldapi.worklist import build

        user = get_user_model().objects.filter(pk=device.user_ref, is_active=True).first()
        return build(user) if user else {'visits': [], 'forms': {}}
    row = WorkList.objects.filter(user_ref=device.user_ref).first()
    return dict(row.payload) if row else {'visits': [], 'forms': {}}


def find_item(device: DeviceKey, loan_id: int, kind: str, subject_id: int) -> Optional[Dict[str, Any]]:
    if not roles.is_front():
        # Same server: the importer checks rights itself; just make sure the item exists.
        from fieldapi.spec import subject_model

        exists = subject_model(kind).objects.filter(pk=subject_id, loan_request_id=loan_id).exists()
        return {'kind': kind, 'id': subject_id} if exists else None
    for visit in worklist_for(device).get('visits') or []:
        if int(visit.get('loan_id') or 0) != int(loan_id):
            continue
        for item in visit.get('items') or []:
            if item.get('kind') == kind and int(item.get('id') or 0) == int(subject_id):
                return item
    return None


# --------------------------------------------------------------------------- captures

def capture_payload(capture: FieldCapture) -> Dict[str, Any]:
    data = fields_of(capture, ('id', 'client_uid', 'user_ref', 'loan_id', 'subject_kind', 'subject_id',
                               'kind', 'fields', 'captured_at', 'photo_name', 'photo_size', 'photo_sha256'))
    data['device_id'] = str(capture.device.device_id)
    data['files'] = []
    if capture.kind == FieldCapture.KIND_PHOTO and capture.photo:
        data['files'] = [{'key': f'capture:{capture.pk}', 'name': capture.photo_name or 'photo.jpg',
                          'sha256': capture.photo_sha256, 'size': capture.photo_size}]
    return data


def capture_file(capture_id: str):
    capture = FieldCapture.objects.filter(pk=capture_id).first()
    return capture.photo if capture and capture.photo else None


def apply_capture_result(capture: FieldCapture, *, ok: bool, permanent: bool, result: Dict[str, Any],
                         error: str) -> None:
    """The core's answer for a capture. Transient trouble leaves it queued (it is retried)."""
    if not ok and not permanent:
        capture.detail = (error or '')[:500]
        capture.save(update_fields=['detail', 'updated_at'])
        return
    if ok:
        capture.status = result.get('status') or FieldCapture.ST_IMPORTED
        capture.detail = (result.get('detail') or '')[:500]
    else:
        capture.status = FieldCapture.ST_REFUSED
        capture.detail = (error or 'Refused.')[:500]
    capture.save(update_fields=['status', 'detail', 'updated_at'])
    # The photo is in CreditNexa now (or refused): the front keeps no copy.
    if capture.photo:
        try:
            capture.photo.delete(save=False)
        except Exception:
            logger.warning('Could not delete front copy of capture photo %s', capture.pk)
        FieldCapture.objects.filter(pk=capture.pk).update(photo='')
    _discard_part(capture)


def part_path(capture: FieldCapture) -> str:
    import os

    from django.conf import settings

    folder = os.path.join(settings.MEDIA_ROOT, 'field_uploads')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f'{capture.pk}.part')


def _discard_part(capture):
    import os

    try:
        os.remove(part_path(capture))
    except OSError:
        pass
