"""Hub pages: pair and revoke field phones; review field data that differs from CreditNexa."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from fieldapi import devices as dev
from fieldapi.models import CaptureImport, FieldDevice, FieldReview
from frontlink import roles


def _hub_only():
    if roles.is_front():
        raise Http404()


@login_required
@require_http_methods(['GET', 'POST'])
def my_devices(request):
    _hub_only()
    if not (dev.can_pair(request.user) or dev.can_manage_all(request.user)):
        raise Http404()
    new = None
    if request.method == 'POST' and request.POST.get('action') == 'address':
        if not dev.address_editable():
            raise Http404()
        error = dev.set_phone_address(request.POST.get('address') or '')
        if error:
            messages.error(request, error)
        else:
            messages.success(request, f'Phones now use {dev.api_base_url(request)}. Pair the phone again if a '
                                      'code was shown before.')
        return redirect('field_hub:devices')
    if request.method == 'POST' and request.POST.get('action') == 'add':
        try:
            device, key = dev.create_device(request.user, name=request.POST.get('name') or '')
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect('field_hub:devices')
        new = {'device': device, 'key': key, 'qr': dev.qr_svg(dev.setup_url(key, request)),
               'url': dev.api_base_url(request) + '/field/api/v1/'}
    mine = list(FieldDevice.objects.filter(user=request.user).order_by('-created_at')[:30])
    return render(request, 'fieldapi/my_devices.html', {
        'devices': mine, 'new': new, 'can_pair': dev.can_pair(request.user),
        'can_manage_all': dev.can_manage_all(request.user), 'days': dev.device_days(),
        'max_live': dev.MAX_LIVE_DEVICES,
        'app_url': dev.api_base_url(request) + '/field/api/v1/setup/',
        'phone_base': dev.api_base_url(request),
        'unreachable': dev.phones_cannot_reach(request),
        'address_editable': dev.address_editable(),
    })


@login_required
@user_passes_test(dev.can_manage_all)
def all_devices(request):
    _hub_only()
    rows = list(FieldDevice.objects.select_related('user', 'revoked_by').order_by('-created_at')[:500])
    show = request.GET.get('show') or 'live'
    if show == 'live':
        rows = [d for d in rows if d.state in ('active', 'pending')]
    return render(request, 'fieldapi/all_devices.html', {'devices': rows, 'show': show})


@login_required
@require_POST
def revoke_device(request, device_id):
    _hub_only()
    device = get_object_or_404(FieldDevice, pk=device_id)
    if device.user_id != request.user.id and not dev.can_manage_all(request.user):
        raise Http404()
    dev.revoke(device, by=request.user, reason=(request.POST.get('reason') or '').strip())
    messages.success(request, f'“{device.name}” is revoked. It can no longer send field data.')
    if request.POST.get('next') == 'all' and dev.can_manage_all(request.user):
        return redirect('field_hub:all_devices')
    return redirect('field_hub:devices')


def _loan_for(request, loan_id):
    from collateral.views import _can_access_collateral, _collateral_eligible_loans

    if not _can_access_collateral(request.user):
        raise Http404()
    from loans.models import LoanRequest

    loan = get_object_or_404(LoanRequest, pk=loan_id)
    eligible = _collateral_eligible_loans(request.user).filter(pk=loan.pk).exists()
    has_reviews = FieldReview.objects.filter(loan_request=loan).exists()
    if not eligible and not (has_reviews and request.user.is_superuser):
        raise Http404()
    return loan


@login_required
@require_http_methods(['GET', 'POST'])
def review(request, loan_id):
    _hub_only()
    from collateral.governance import collateral_is_locked
    from collateral.views import _user_can_edit_loan_collateral
    from fieldapi.importer import decide

    loan = _loan_for(request, loan_id)
    can_decide = _user_can_edit_loan_collateral(request.user, loan) and not collateral_is_locked(loan)
    if request.method == 'POST':
        if not can_decide:
            messages.error(request, 'You can read this collateral but not change it.')
            return redirect('field_hub:review', loan_id=loan.pk)
        accept = request.POST.get('decision') == 'accept'
        ids = request.POST.getlist('review')
        done, errors = 0, []
        for r in FieldReview.objects.filter(loan_request=loan, pk__in=ids, status=FieldReview.ST_PENDING):
            err = decide(r, accept=accept, user=request.user)
            if err:
                errors.append(f'{r.label}: {err}')
            else:
                done += 1
        if done:
            messages.success(request, f'{done} item(s) {"accepted" if accept else "kept as in CreditNexa"}.')
        for e in errors:
            messages.error(request, e)
        return redirect('field_hub:review', loan_id=loan.pk)
    pending = list(FieldReview.objects.filter(loan_request=loan, status=FieldReview.ST_PENDING)
                   .select_related('captured_by'))
    decided = list(FieldReview.objects.filter(loan_request=loan).exclude(status=FieldReview.ST_PENDING)
                   .select_related('captured_by', 'decided_by').order_by('-decided_at')[:50])
    imports = list(CaptureImport.objects.filter(loan_request=loan).select_related('user')[:50])
    return render(request, 'fieldapi/review.html', {
        'loan_request': loan, 'pending': pending, 'decided': decided, 'imports': imports,
        'can_decide': can_decide, 'summary_url': reverse('collateral:summary', args=[loan.pk]),
    })
