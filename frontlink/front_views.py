"""
Front endpoints the core calls. Only on CREDITNEXA_ROLE=front, every request signed.

  POST /frontlink/pull/    collect waiting work (waits up to `wait` seconds for some)
  POST /frontlink/ack/     answers for collected work
  POST /frontlink/push/    messages from the core (reference data, notices, status)
  GET  /frontlink/file/    one document of a collected application
  GET  /frontlink/health/  counts and versions
"""

from __future__ import annotations

import json
import time
from datetime import timedelta
from functools import wraps

from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from frontlink import roles, signing
from frontlink.models import FrontOutbox, LinkLog, LinkState

LEASE_SECONDS = 120
MAX_WAIT = 30
POLL_INTERVAL = 0.3


def signed_front_endpoint(direction):
    def deco(view):
        @csrf_exempt
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not roles.is_front():
                raise Http404()
            ok, reason = signing.verify(request)
            if not ok:
                LinkLog.note(LinkLog.DIR_REFUSED, kind=direction, ok=False, detail=reason,
                             remote_ip=signing.client_ip(request) or None)
                return JsonResponse({'ok': False, 'error': reason}, status=403)
            state = LinkState.get()
            state.last_contact_at = timezone.now()
            state.save(update_fields=['last_contact_at', 'updated_at'])
            return view(request, *args, **kwargs)
        return wrapper
    return deco


def _body(request) -> dict:
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return {}


def _lease(limit: int):
    from frontlink.front_payload import item_payload

    now = timezone.now()
    with transaction.atomic():
        qs = (
            FrontOutbox.objects.select_for_update(skip_locked=True)
            .filter(
                # Waiting (not in a retry pause), or collected but never answered.
                Q(status=FrontOutbox.ST_PENDING, lease_until__isnull=True)
                | Q(status=FrontOutbox.ST_PENDING, lease_until__lt=now)
                | Q(status=FrontOutbox.ST_LEASED, lease_until__lt=now)
            )
            .order_by('created_at')
        )
        # Lookups first: an applicant is waiting on the page.
        rpc_first = sorted(qs[:limit * 3], key=lambda i: (i.kind != FrontOutbox.KIND_RPC, i.created_at))[:limit]
        items = []
        for item in rpc_first:
            item.status = FrontOutbox.ST_LEASED
            item.lease_until = now + timedelta(seconds=LEASE_SECONDS)
            item.attempts = (item.attempts or 0) + 1
            item.save(update_fields=['status', 'lease_until', 'attempts'])
            items.append(item)
    out = []
    for item in items:
        out.append({
            'id': str(item.pk),
            'kind': item.kind,
            'ref': item.ref,
            'attempts': item.attempts,
            'created_at': item.created_at.isoformat(),
            'payload': item_payload(item),
        })
    return out


@signed_front_endpoint(LinkLog.DIR_PULL)
def pull(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'POST only'}, status=405)
    body = _body(request)
    wait = max(0, min(int(body.get('wait') or 0), MAX_WAIT))
    limit = max(1, min(int(body.get('limit') or 10), 50))
    deadline = time.monotonic() + wait
    items = _lease(limit)
    while not items and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL)
        items = _lease(limit)
    if items:
        LinkLog.note(LinkLog.DIR_PULL, kind=','.join(sorted({i['kind'] for i in items})),
                     count=len(items), remote_ip=signing.client_ip(request) or None)
    return JsonResponse({'ok': True, 'items': items, 'server_time': timezone.now().isoformat()})


@signed_front_endpoint(LinkLog.DIR_ACK)
def ack(request):
    from frontlink.front_apply import apply_result

    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'POST only'}, status=405)
    body = _body(request)
    done, unknown = [], []
    for row in body.get('results') or []:
        item = FrontOutbox.objects.filter(pk=row.get('id')).first()
        if item is None:
            unknown.append(row.get('id'))
            continue
        status = apply_result(
            item,
            ok=bool(row.get('ok')),
            permanent=bool(row.get('permanent')),
            result=row.get('result') or {},
            error=str(row.get('error') or ''),
        )
        done.append({'id': str(item.pk), 'status': status})
    LinkLog.note(LinkLog.DIR_ACK, count=len(done), ok=not unknown,
                 detail=f'unknown: {len(unknown)}' if unknown else '',
                 remote_ip=signing.client_ip(request) or None)
    return JsonResponse({'ok': True, 'done': done, 'unknown': unknown})


@signed_front_endpoint(LinkLog.DIR_PUSH)
def push(request):
    from frontlink.front_apply import apply_message

    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'POST only'}, status=405)
    body = _body(request)
    applied, failed = [], []
    kinds = set()
    for msg in body.get('messages') or []:
        mid = msg.get('id')
        try:
            apply_message(mid, msg.get('kind') or '', msg.get('payload') or {})
            applied.append(mid)
            kinds.add(msg.get('kind') or '')
        except Exception as exc:  # report back; the core keeps it and retries
            failed.append({'id': mid, 'error': str(exc)[:500]})
    LinkLog.note(LinkLog.DIR_PUSH, kind=','.join(sorted(kinds)), count=len(applied), ok=not failed,
                 detail='; '.join(f['error'] for f in failed)[:500],
                 remote_ip=signing.client_ip(request) or None)
    return JsonResponse({'ok': True, 'applied': applied, 'failed': failed})


@signed_front_endpoint(LinkLog.DIR_FILE)
def file(request):
    from applicant_portal.models import OnlineApplication
    from frontlink.front_payload import file_for_key

    item = FrontOutbox.objects.filter(
        pk=request.GET.get('item') or None, kind__in=(FrontOutbox.KIND_SUBMIT, 'field.capture'),
        status=FrontOutbox.ST_LEASED,
    ).first()
    if item is None:
        return JsonResponse({'ok': False, 'error': 'No such collected item.'}, status=404)
    if item.kind == 'field.capture':
        from fieldapi.front_side import capture_file

        field_file = capture_file(item.ref) if request.GET.get('key') == f'capture:{item.ref}' else None
    else:
        app = OnlineApplication.objects.filter(public_id=item.ref).first()
        field_file = file_for_key(app, request.GET.get('key') or '') if app else None
    if field_file is None:
        return JsonResponse({'ok': False, 'error': 'No such file.'}, status=404)
    field_file.open('rb')
    return FileResponse(field_file, content_type='application/octet-stream')


@signed_front_endpoint(LinkLog.DIR_HEALTH)
def health(request):
    from applicant_portal.models import ApplicantAccount, OnlineApplication

    state = LinkState.get()
    waiting = FrontOutbox.objects.filter(status__in=[FrontOutbox.ST_PENDING, FrontOutbox.ST_LEASED])
    stuck = waiting.filter(attempts__gte=10).count()
    return JsonResponse({
        'ok': True,
        'role': roles.role(),
        'server_time': timezone.now().isoformat(),
        'waiting': waiting.count(),
        'stuck': stuck,
        'sending_applications': OnlineApplication.objects.filter(
            front_state=OnlineApplication.FRONT_SENDING).count(),
        'accounts': ApplicantAccount.objects.count(),
        'drafts': OnlineApplication.objects.filter(
            front_state=OnlineApplication.FRONT_LOCAL,
        ).exclude(status=OnlineApplication.STATUS_CANCELLED).count(),
        'reference_received_at': state.reference_received_at.isoformat() if state.reference_received_at else '',
    })
