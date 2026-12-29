"""CBS loan file import pages (see loans/cbs_import.py)."""
from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from loans import cbs_import as ci
from loans.models import CbsImportBatch, CbsLoanPosition, LoanRequest

MAX_UPLOAD = 20 * 1024 * 1024


@login_required
@user_passes_test(ci.can_import)
def cbs_import(request):
    if request.method == 'POST':
        upload = request.FILES.get('file')
        if not upload:
            messages.error(request, 'Choose the CBS loan file (CSV or .xlsx).')
            return redirect('cbs_import')
        if upload.size > MAX_UPLOAD:
            messages.error(request, 'The file is larger than 20 MB.')
            return redirect('cbs_import')
        as_of = parse_date(request.POST.get('as_of') or '') or timezone.localdate()
        batch = ci.create_batch(upload.read(), upload.name, request.user, as_of=as_of)
        if batch.status == CbsImportBatch.STATUS_FAILED:
            messages.error(request, batch.error)
        else:
            messages.info(request, 'File checked. Nothing is saved yet: review the changes, then click Apply.')
        return redirect('cbs_import_detail', batch_id=batch.pk)
    cfg = ci.get_settings()
    return render(request, 'loans/cbs_import.html', {
        'batches': CbsImportBatch.objects.select_related('uploaded_by', 'applied_by')[:30],
        'fields': ci.FIELDS,
        'column_map': cfg.column_map or {},
        'settings_row': cfg,
        'stale': ci.stale_info(),
        'latest': ci.latest_applied(),
        'pending_count': ci.repaid_pending_positions(request.user).count(),
        'folder': ci.import_folder(),
        'today': timezone.localdate(),
    })


@login_required
@user_passes_test(ci.can_import)
def cbs_import_detail(request, batch_id):
    batch = get_object_or_404(CbsImportBatch.objects.select_related('uploaded_by', 'applied_by'), pk=batch_id)
    preview = batch.preview or {}
    candidates = []
    if batch.status == CbsImportBatch.STATUS_PREVIEW and preview.get('unknown'):
        candidates = preview.get('no_account', [])
    return render(request, 'loans/cbs_import_detail.html', {
        'batch': batch,
        'p': preview or {},
        'counts': (preview or {}).get('counts', {}),
        'candidates': candidates,
        'arrears_labels': dict(LoanRequest.ARREARS_CHOICES),
    })


@login_required
@user_passes_test(ci.can_import)
@require_POST
def cbs_import_apply(request, batch_id):
    batch = get_object_or_404(CbsImportBatch, pk=batch_id)
    try:
        s = ci.apply_batch(batch, request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, (
            f'Applied: {s["snapshots"]} loans updated, {s["arrears_changed"]} arrears changes '
            f'({s["worse"]} worse), {s["closed"]} closed loans waiting for your confirmation.'))
    return redirect('cbs_import_detail', batch_id=batch.pk)


@login_required
@user_passes_test(ci.can_import)
@require_POST
def cbs_import_discard(request, batch_id):
    batch = get_object_or_404(CbsImportBatch, pk=batch_id)
    try:
        ci.discard_batch(batch)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'File discarded. Nothing was changed.')
    return redirect('cbs_import')


@login_required
@user_passes_test(ci.can_import)
@require_POST
def cbs_import_link(request, batch_id):
    batch = get_object_or_404(CbsImportBatch, pk=batch_id, status=CbsImportBatch.STATUS_PREVIEW)
    try:
        ci.link_account(batch, int(request.POST.get('loan_id') or 0), request.POST.get('account') or '', request.user)
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'Account linked to the loan. The file was checked again.')
    return redirect('cbs_import_detail', batch_id=batch.pk)


@login_required
@user_passes_test(ci.can_import)
def cbs_import_template(request):
    resp = HttpResponse(ci.template_csv(), content_type='text/csv; charset=utf-8')
    resp['Content-Disposition'] = 'attachment; filename="cbs_loan_file_template.csv"'
    return resp


@login_required
@user_passes_test(ci.can_import)
@require_POST
def cbs_import_settings(request):
    cfg = ci.get_settings()
    cmap = {}
    for f in ci.FIELDS:
        value = (request.POST.get(f'col_{f.key}') or '').strip()[:120]
        if value:
            cmap[f.key] = value
    cfg.column_map = cmap
    try:
        days = int(request.POST.get('stale_after_days') or cfg.stale_after_days)
    except ValueError:
        days = cfg.stale_after_days
    cfg.stale_after_days = max(1, min(days, 60))
    cfg.alert_on_worse_arrears = request.POST.get('alert_on_worse_arrears') == '1'
    cfg.save()
    messages.success(request, 'CBS import settings saved.')
    return redirect('cbs_import')


@login_required
@user_passes_test(ci.can_import)
def cbs_repaid_pending(request):
    qs = ci.repaid_pending_positions(request.user)
    if request.method == 'POST':
        ids = [int(x) for x in request.POST.getlist('position') if x.isdigit()]
        done, errors = ci.confirm_repaid_from_cbs(qs.filter(pk__in=ids), request.user)
        if done:
            messages.success(request, f'{done} loan(s) confirmed as fully repaid. The branches can now ask for the '
                                      'collateral release.')
        for e in errors:
            messages.error(request, e)
        if not done and not errors:
            messages.warning(request, 'Tick the loans to confirm.')
        return redirect('cbs_repaid_pending')
    return render(request, 'loans/cbs_repaid_pending.html', {'positions': qs})


def position_context(loan) -> dict:
    """For the monitoring / collections loan pages."""
    pos = CbsLoanPosition.objects.filter(loan_request=loan).select_related('snapshot__batch').first()
    return {'cbs_position': pos, 'cbs_stale': ci.stale_info() if pos else None}
