"""Request middleware for MFA enrollment + idle session timeout."""
from __future__ import annotations

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse

from .models import SecurityAuditLog
from .security import log_security_event, mfa_required_for
from django.utils.translation import gettext as _

SESSION_LAST_ACTIVITY = 'security_last_activity'


def idle_timeout_seconds() -> int:
    return int(getattr(settings, 'SESSION_IDLE_TIMEOUT', 1800) or 1800)


def idle_warning_seconds() -> int:
    return int(getattr(settings, 'SESSION_IDLE_WARNING_SECONDS', 120) or 120)


class EnforceMfaMiddleware:
    """
    When MFA is required for a user (MFA_REQUIRED, or their role in
    MFA_REQUIRED_ROLES), they must enrol before using the hub.
    Skips login/logout/MFA/password-reset and static/media/admin paths.
    """

    EXEMPT_PREFIXES = (
        '/hub/login/',
        '/hub/logout/',
        '/hub/mfa/',
        '/hub/password-reset/',
        '/hub/password-change/',
        '/hub/session/',
        '/login/',
        '/logout/',
        '/security/mfa/',
        '/password-reset/',
        '/reset/',
        '/static/',
        '/media/',
        '/healthz/',
        '/admin/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated and mfa_required_for(user):
            path = request.path or '/'
            if not any(path.startswith(p) for p in self.EXEMPT_PREFIXES):
                if not getattr(request.user, 'mfa_enabled', False):
                    return redirect(reverse('mfa_setup'))
        return self.get_response(request)


class DelegationPrincipalLockoutMiddleware:
    """
    Principals with an active approved outgoing delegation cannot use the hub
    until the cover window ends (or an admin revokes).
    """

    EXEMPT_PREFIXES = (
        '/hub/login/',
        '/hub/logout/',
        '/hub/password-reset/',
        '/hub/mfa/',
        '/login/',
        '/logout/',
        '/password-reset/',
        '/reset/',
        '/static/',
        '/media/',
        '/healthz/',
        '/admin/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        path = request.path or '/'
        if user and user.is_authenticated and not any(path.startswith(p) for p in self.EXEMPT_PREFIXES):
            from loans.delegation import (
                principal_locked_out_by_delegation,
                principal_lockout_message,
            )
            locked, ends_at, _x = principal_locked_out_by_delegation(user)
            if locked:
                logout(request)
                messages.warning(request, principal_lockout_message(ends_at))
                return redirect(reverse('login'))
        return self.get_response(request)


class StaffAccessHoursMiddleware:
    """Sign staff out when they use the hub outside the configured sign-in hours.

    Off unless Settings → Sign-in hours is switched on. Exempt roles and
    superusers are never affected.
    """

    EXEMPT_PREFIXES = (
        '/hub/login/',
        '/hub/logout/',
        '/hub/password-reset/',
        '/login/',
        '/logout/',
        '/password-reset/',
        '/reset/',
        '/static/',
        '/healthz/',
        '/license/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        path = request.path or '/'
        if (
            user is not None and user.is_authenticated
            and not any(path.startswith(p) for p in self.EXEMPT_PREFIXES)
        ):
            from loans.access_hours import outside_hours_for, outside_hours_message
            if outside_hours_for(user):
                log_security_event(
                    SecurityAuditLog.EVT_OUTSIDE_HOURS, request=request, user=user,
                    detail={'reason': 'session_outside_hours', 'path': path[:255]},
                )
                logout(request)
                messages.warning(request, outside_hours_message())
                return redirect(reverse('login'))
        return self.get_response(request)


class IdleSessionMiddleware:
    """End authenticated sessions after SESSION_IDLE_TIMEOUT seconds idle."""

    EXEMPT_PREFIXES = (
        '/static/',
        '/media/',
        '/healthz/',
        '/hub/password-reset/',
        '/hub/login/',
        '/hub/logout/',
        '/hub/mfa/',
        '/password-reset/',
        '/reset/',
        '/login/',
        '/logout/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or '/'
        user = getattr(request, 'user', None)
        authenticated = bool(user and user.is_authenticated)
        timeout = idle_timeout_seconds()
        exempt = any(path.startswith(p) for p in self.EXEMPT_PREFIXES)

        if authenticated and timeout > 0 and not exempt:
            now = int(time.time())
            last = request.session.get(SESSION_LAST_ACTIVITY)
            if last is not None:
                try:
                    idle_for = now - int(last)
                except (TypeError, ValueError):
                    idle_for = 0
                if idle_for >= timeout:
                    log_security_event(
                        SecurityAuditLog.EVT_SESSION_TIMEOUT,
                        request=request,
                        user=user,
                        username=getattr(user, 'username', ''),
                        detail={'idle_seconds': idle_for, 'timeout': timeout},
                    )
                    logout(request)
                    messages.warning(
                        request,
                        _('Your session ended due to inactivity. Please sign in again.'),
                    )
                    return redirect(reverse('login'))
            request.session[SESSION_LAST_ACTIVITY] = now
            request.session.modified = True

        return self.get_response(request)
