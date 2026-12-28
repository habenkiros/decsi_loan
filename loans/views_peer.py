"""Unusual files: peer checks across the files in the user's reporting scope."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from .loan_age import open_loans_queryset
from .peer_checks import PeerIndex, findings_for_row, officer_patterns, user_can_see_peer_report
from .reporting import reporting_base_queryset, report_scope_label
from django.utils.translation import gettext as _


def peer_checks_data(user, params) -> dict:
    which = params.get('which') or 'open'
    level = params.get('level') or 'any'
    qs = reporting_base_queryset(user)
    if which == 'open':
        qs = open_loans_queryset(qs)
    scope_ids = set(qs.values_list('pk', flat=True))
    index = PeerIndex.build()
    rows = [r for r in index.rows if r.pk in scope_ids]
    files = []
    for r in rows:
        d = findings_for_row(r, index)
        found = d['findings']
        if level == 'high':
            found = [f for f in found if f.severity == 'high']
        if found:
            files.append({'row': r, 'findings': found, 'high': sum(1 for f in found if f.severity == 'high'),
                          'peer_group': d['peer_group'], 'peer_count': d['peer_count']})
    files.sort(key=lambda x: (-x['high'], -len(x['findings']), x['row'].code))
    officers = officer_patterns(index, rows)
    return {
        'which': which, 'level': level,
        'checked': len(rows), 'flagged': len(files), 'flagged_high': sum(1 for f in files if f['high']),
        'files': files, 'officers': officers, 'scope': report_scope_label(user),
        'total_index': len(index.rows),
    }


@login_required
def peer_checks_report(request):
    if not user_can_see_peer_report(request.user):
        messages.warning(request, _('The unusual files report is for Risk & Compliance, credit and management.'))
        return redirect('home')
    ctx = peer_checks_data(request.user, request.GET)
    return render(request, 'loans/peer_checks_report.html', ctx)
