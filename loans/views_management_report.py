"""Management report page and its Excel export."""

from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import render

from loans.management_report import (
    COMPARE_SHEETS,
    active_management_filters,
    build_management_workbook,
    management_filter_choices,
    management_filter_values,
    management_queryset,
    management_report,
)
from loans.reporting import (
    excel_response,
    filter_choices_for_user,
    reporting_base_queryset,
    user_can_access_reports,
)


def _context(request):
    params = request.GET
    base_choices = filter_choices_for_user(request.user, district_id=params.get('district_id') or None)
    extra_choices = management_filter_choices(request.user, reporting_base_queryset(request.user))
    filters = management_filter_values(params)
    qs = management_queryset(request.user, params)
    return {
        'report': management_report(qs),
        'filters': filters,
        'active_filters': active_management_filters(filters, extra_choices),
        'querystring': params.urlencode(),
        'compare_sections': COMPARE_SHEETS,
        **base_choices,
        **extra_choices,
    }


@login_required
@user_passes_test(user_can_access_reports)
def management_report_view(request):
    """Decision-level report: portfolio quality, league tables, outreach, committee levels."""
    ctx = _context(request)
    compare = ctx['report']['compare']
    ctx['compare_tables'] = [(key, title, compare[key]) for key, title in COMPARE_SHEETS]
    from loans.provisioning import can_view as can_view_provisioning
    ctx['can_view_provisioning'] = can_view_provisioning(request.user)
    return render(request, 'loans/management_report.html', ctx)


@login_required
@user_passes_test(user_can_access_reports)
def management_report_excel(request):
    ctx = _context(request)
    bio = build_management_workbook(ctx['report'], ctx.get('scope_label') or '', ctx['active_filters'])
    return excel_response(bio, 'management_report.xlsx')
