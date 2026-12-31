"""Hub → Settings → Front link: health of the link to the external Digital Apply server."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from frontlink import client as link_client
from frontlink import roles, signing
from frontlink.models import CoreOutbox, LinkLog, LinkState, ProcessedItem


def _is_admin(user):
    return user.is_authenticated and (
        user.is_superuser or getattr(user, 'role', None) in ('superadmin', 'admin')
    )


@login_required
@user_passes_test(_is_admin)
@require_http_methods(['GET', 'POST'])
def front_link(request):
    if request.method == 'POST' and roles.is_core():
        action = request.POST.get('action') or ''
        if action == 'reference':
            from frontlink.core_publish import refresh_reference
            refresh_reference(force=True)
            messages.success(request, 'Reference data queued; the sync service sends it within seconds.')
        elif action == 'retry':
            n = CoreOutbox.objects.filter(status=CoreOutbox.ST_FAILED).update(
                status=CoreOutbox.ST_PENDING, attempts=0)
            messages.success(request, f'{n} message(s) queued again.')
        elif action == 'check' and link_client.configured():
            from frontlink.worker import refresh_health
            data = refresh_health(link_client.FrontClient())
            if data.get('ok'):
                messages.success(request, 'The front answered.')
            else:
                messages.error(request, f"The front did not answer: {data.get('error')}")
        return redirect('front_link')

    state = LinkState.get()
    outbox = {
        'pending': CoreOutbox.objects.filter(status=CoreOutbox.ST_PENDING).count(),
        'failed': CoreOutbox.objects.filter(status=CoreOutbox.ST_FAILED).count(),
    }
    failed_messages = list(CoreOutbox.objects.filter(status=CoreOutbox.ST_FAILED).order_by('-created_at')[:20])
    problems = list(
        ProcessedItem.objects.filter(ok=False).order_by('-processed_at')[:30]
    )
    return render(request, 'frontlink/hub_front_link.html', {
        'role': roles.role(),
        'is_core': roles.is_core(),
        'configured': link_client.configured(),
        'secret_ok': signing.configured(),
        'front_url': link_client.base_url(),
        'state': state,
        'health': state.remote_health or {},
        'outbox': outbox,
        'failed_messages': failed_messages,
        'problems': problems,
        'log': list(LinkLog.objects.order_by('-created_at')[:60]),
    })
