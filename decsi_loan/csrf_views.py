"""Friendly page for a failed CSRF check.

The usual cause is a form page opened before the user signed in again (another
tab, the Back button, or the offline cache), so it carries an old token.
Explain that and give a way back instead of Django's technical error page.
"""
from django.shortcuts import render
from django.utils.http import url_has_allowed_host_and_scheme


def csrf_failure(request, reason=''):
    back = request.META.get('HTTP_REFERER') or ''
    if not url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        back = ''
    return render(request, 'csrf_failure.html', {'back_url': back}, status=403)
