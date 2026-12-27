"""Optional staff sign-in hours (access review finding 8).

Off by default. When an admin switches it on, staff whose role isn't exempt can
only sign in — and keep using the hub — on the chosen days between the start and
end time, in the hub's time zone (settings.TIME_ZONE, Addis Ababa by default).
"""
from __future__ import annotations

import datetime
from typing import Optional

from django.utils import timezone

DAY_NAMES = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
DAY_CHOICES = [(str(i), name) for i, name in enumerate(
    ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'),
)]


def get_access_hours_policy():
    """The singleton policy row, or an unsaved default (off) when none is saved yet.

    One cheap lookup; nothing is written on an ordinary page view.
    """
    from loans.models import StaffAccessHoursPolicy

    return StaffAccessHoursPolicy.objects.order_by('pk').first() or StaffAccessHoursPolicy()


def user_is_exempt(user, policy) -> bool:
    if getattr(user, 'is_superuser', False):
        return True
    return getattr(user, 'role', None) in set(policy.exempt_roles or [])


def _in_window(policy, local: datetime.datetime) -> bool:
    start, end, now_t = policy.start_time, policy.end_time, local.time()
    days = {int(d) for d in (policy.working_days or [])}
    if start <= end:
        return local.weekday() in days and start <= now_t < end
    # Overnight window, e.g. 22:00–06:00: the early-morning part belongs to the
    # previous day's shift.
    if now_t >= start:
        return local.weekday() in days
    if now_t < end:
        return (local.weekday() - 1) % 7 in days
    return False


def outside_hours_for(user, *, at: Optional[datetime.datetime] = None) -> bool:
    """True when the policy is on, the user isn't exempt, and now is outside the window."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    policy = get_access_hours_policy()
    if not policy.enabled or user_is_exempt(user, policy):
        return False
    local = timezone.localtime(at or timezone.now())
    return not _in_window(policy, local)


def describe_window(policy=None) -> str:
    policy = policy or get_access_hours_policy()
    days = sorted({int(d) for d in (policy.working_days or [])})
    if not days:
        day_text = 'no days'
    elif days == list(range(days[0], days[-1] + 1)) and len(days) > 2:
        day_text = f'{DAY_NAMES[days[0]]}–{DAY_NAMES[days[-1]]}'
    else:
        day_text = ', '.join(DAY_NAMES[d] for d in days)
    return f'{day_text}, {policy.start_time:%H:%M}–{policy.end_time:%H:%M}'


def outside_hours_message(policy=None) -> str:
    return (
        f'The hub is only open to staff {describe_window(policy)} ({timezone.get_current_timezone_name()} time). '
        'Please sign in again during those hours, or ask a system administrator.'
    )
