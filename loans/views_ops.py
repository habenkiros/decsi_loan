"""Staff go-live / integration status page."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import render

from loans.ops_status import go_live_summary


def user_can_view_ops_status(user) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    return getattr(user, 'role', None) in (
        'admin', 'superadmin', 'vp_it', 'auditor',
    )


@login_required
def ops_go_live(request):
    if not user_can_view_ops_status(request.user):
        return HttpResponseForbidden('Go-live status is limited to admin, VP IT, and auditor.')
    from loans import cbs_cutover

    summary = go_live_summary()
    target = cbs_cutover.detect_target()
    return render(request, 'loans/ops_go_live.html', {
        'summary': summary,
        'checks': summary['checks'],
        'cbs_target': target,
        'cbs_host': cbs_cutover.cbs_host(),
        'cbs_host_is_test': cbs_cutover.host_looks_like_test(),
        'cbs': cbs_cutover.summary(cbs_cutover.config_checks(target)),
    })
