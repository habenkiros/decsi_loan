"""My day (the live daily digest) and Settings → Daily digest."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils import timezone

from loans.daily_digest import (
    MAX_ITEMS, WEEKDAY_NAMES, build_digest, digest_recipients, due_today, get_digest_policy, send_digest,
)
from django.utils.translation import gettext as _


@login_required
def my_day_view(request):
    """Everything the morning digest would say, live: files waiting on you and your area."""
    if not digest_recipients().filter(pk=request.user.pk).exists():
        raise PermissionDenied
    d = build_digest(request.user)
    for r in d.waiting:
        r.status_label = {'escalated': 'Escalated', 'overdue': 'Overdue', 'due_soon': 'Due soon'}.get(r.status, 'On time')
    return render(request, 'loans/my_day.html', {
        'd': d, 'weekday': WEEKDAY_NAMES[d.date.weekday()], 'policy': get_digest_policy(),
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_daily_digest(request):
    from loans.models import DailyDigestLog, SecurityAuditLog
    from loans.security import log_security_event

    policy = get_digest_policy()
    if request.method == 'POST':
        if request.POST.get('action') == 'send_me':
            result = send_digest(request.user, force=True)
            messages.success(request, _('Sent your digest now.') if result == 'sent' else _('Nothing to send.'))
            return redirect('manage_daily_digest')
        try:
            hour = int(request.POST.get('send_hour', '7'))
            if not 0 <= hour <= 23:
                raise ValueError
        except ValueError:
            messages.error(request, _('Send hour must be a whole hour from 0 to 23.'))
            return redirect('manage_daily_digest')
        days = sorted({int(x) for x in request.POST.getlist('days') if x.isdigit() and 0 <= int(x) <= 6})
        policy.enabled = request.POST.get('enabled') == 'on'
        policy.send_email = request.POST.get('send_email') == 'on'
        policy.skip_empty = request.POST.get('skip_empty') == 'on'
        policy.send_hour = hour
        policy.days = days
        policy.updated_by = request.user
        policy.save()
        log_security_event(
            SecurityAuditLog.EVT_USER_UPDATED, user=request.user, username=request.user.username,
            detail={'setting': 'daily_digest', 'enabled': policy.enabled, 'send_hour': hour, 'days': days,
                    'send_email': policy.send_email, 'skip_empty': policy.skip_empty},
        )
        messages.success(request, _('Daily digest settings saved.'))
        return redirect('manage_daily_digest')

    today = timezone.localdate()
    logs_today = DailyDigestLog.objects.filter(date=today)
    return render(request, 'loans/manage_daily_digest.html', {
        'policy': policy,
        'day_choices': list(enumerate(WEEKDAY_NAMES)),
        'hour_choices': range(24),
        'recipients': digest_recipients().count(),
        'sent_today': logs_today.filter(skipped=False).count(),
        'emailed_today': logs_today.filter(emailed=True).count(),
        'skipped_today': logs_today.filter(skipped=True).count(),
        'due_now': due_today(policy),
        'max_items': MAX_ITEMS,
    })
