"""Pages for collateral after disbursement (see collateral/aftercare.py)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from collateral import aftercare as ac
from collateral.models import (
    AFTERCARE_ASSET_CHOICES,
    CollateralInsurancePolicy,
    CollateralRevaluation,
    CollateralRevaluationLine,
    CollateralRevaluationPhoto,
)
from collateral.policy import get_collateral_policy
from loans.models import LoanRequest


def _money(raw) -> Optional[Decimal]:
    raw = (raw or '').replace(',', '').strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    return value.quantize(Decimal('0.01'))


def _date(raw) -> Optional[date]:
    try:
        return parse_date((raw or '').strip())
    except ValueError:
        return None


def _loan_or_404(user, loan_request_id) -> LoanRequest:
    loan = get_object_or_404(
        LoanRequest.objects.select_related('branch', 'assigned_loan_officer', 'appraisal', 'collateral'),
        pk=loan_request_id,
    )
    if not ac.is_booked(loan) or not ac.user_can_view(user, loan):
        raise Http404()
    return loan


def _back(loan):
    return redirect('collateral:aftercare_loan', loan_request_id=loan.pk)


def _run(request, loan, fn, ok_message):
    try:
        fn()
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, ok_message)
    return _back(loan)


@login_required
def aftercare_loan(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    ac.refresh_attention(loan)
    data = ac.overview(loan)
    care = data['care']
    user = request.user
    return render(request, 'collateral/aftercare_loan.html', {
        'loan_request': loan,
        **data,
        'asset_choices': [(a.key, f'{a.kind_label}: {a.label}') for a in data['assets']],
        'can_edit': ac.can_edit(user),
        'can_request_revaluation': ac.can_request_revaluation(user) and data['open_revaluation'] is None,
        'can_enter_balance': ac.can_enter_balance(user),
        'can_confirm_repaid': ac.can_confirm_repaid(user) and not care.is_repaid,
        'can_request_release': ac.can_request_release(user) and not data['release_blockers']
        and care.status == care.STATUS_PLEDGED,
        'can_decide_release': care.status == care.STATUS_RELEASE_REQUESTED and ac.can_approve_release(user, care),
        'can_foreclose': ac.can_foreclose(user) and data['foreclosure_allowed']
        and care.status in (care.STATUS_PLEDGED,) and not care.is_repaid,
        'reason_choices': CollateralRevaluation.REASON_CHOICES,
        'audit': loan.collateral_audit_logs.filter(event_type__in=AFTERCARE_EVENTS).select_related('performed_by')[:30],
    })


AFTERCARE_EVENTS = (
    'insurance_recorded', 'insurance_removed', 'revaluation_requested', 'revaluation_assigned',
    'revaluation_submitted', 'revaluation_approved', 'revaluation_returned', 'revaluation_cancelled',
    'cbs_balance_recorded', 'loan_repaid_confirmed', 'release_requested', 'release_approved',
    'release_rejected', 'collateral_foreclosed',
)


@login_required
@require_POST
def insurance_add(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_edit(request.user):
        raise Http404()
    post = request.POST
    asset_type, _, asset_id = (post.get('asset') or '').partition(':')
    end = _date(post.get('end_date'))
    if not end or not (post.get('insurer') or '').strip() or not (post.get('policy_number') or '').strip():
        messages.error(request, 'Enter the insurer, the policy number and the end date.')
        return _back(loan)
    if asset_type not in dict(AFTERCARE_ASSET_CHOICES) or not asset_id.isdigit():
        messages.error(request, 'Choose the asset the policy covers.')
        return _back(loan)
    upload = request.FILES.get('file')
    if upload and upload.size > 10 * 1024 * 1024:
        messages.error(request, 'The policy file is larger than 10 MB.')
        return _back(loan)
    return _run(request, loan, lambda: ac.record_insurance(
        loan, request.user, asset_type=asset_type, asset_id=int(asset_id),
        insurer=post.get('insurer', ''), policy_number=post.get('policy_number', ''),
        end_date=end, start_date=_date(post.get('start_date')), insured_amount=_money(post.get('insured_amount')),
        notes=post.get('notes', ''), upload=upload,
    ), 'Insurance recorded.')


@login_required
@require_POST
def insurance_remove(request, loan_request_id, policy_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_edit(request.user):
        raise Http404()
    pol = get_object_or_404(CollateralInsurancePolicy, pk=policy_id, loan_request=loan)
    return _run(request, loan, lambda: ac.remove_insurance(pol, request.user), 'Insurance removed.')


@login_required
@require_POST
def revaluation_request(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_request_revaluation(request.user):
        raise Http404()
    reason = request.POST.get('reason') or CollateralRevaluation.REASON_REQUEST
    if reason not in dict(CollateralRevaluation.REASON_CHOICES):
        reason = CollateralRevaluation.REASON_REQUEST
    note = (request.POST.get('note') or '').strip()
    if len(note) < 5:
        messages.error(request, 'Say why the collateral should be revalued.')
        return _back(loan)
    return _run(request, loan, lambda: ac.request_revaluation(loan, request.user, reason=reason, note=note),
                'Revaluation requested. The Engineering Head will assign an engineer.')


@login_required
@require_POST
def balance_record(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_enter_balance(request.user):
        raise Http404()
    amount = _money(request.POST.get('balance'))
    as_of = _date(request.POST.get('as_of'))
    if amount is None or as_of is None:
        messages.error(request, 'Enter the CBS balance and the date it was read.')
        return _back(loan)
    return _run(request, loan, lambda: ac.record_balance(loan, request.user, amount=amount, as_of=as_of),
                'CBS balance saved.')


@login_required
@require_POST
def repaid_confirm(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_confirm_repaid(request.user):
        raise Http404()
    on = _date(request.POST.get('repaid_on'))
    if on is None:
        messages.error(request, 'Enter the date the loan was closed in CBS.')
        return _back(loan)
    return _run(request, loan, lambda: ac.confirm_repaid(
        loan, request.user, repaid_on=on, cbs_reference=request.POST.get('cbs_reference', '')),
        'Loan confirmed as fully repaid. The branch can now ask for the release.')


@login_required
@require_POST
def release_request(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_request_release(request.user):
        raise Http404()
    return _run(request, loan, lambda: ac.request_release(
        loan, request.user, note=request.POST.get('note', ''), recipient=request.POST.get('recipient', '')),
        'Release requested. Another person (the Branch Manager) must approve it.')


@login_required
@require_POST
def release_decide(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    approve = request.POST.get('decision') == 'approve'
    return _run(request, loan, lambda: ac.decide_release(
        loan, request.user, approve=approve, note=request.POST.get('note', '')),
        'Collateral released. Download the release letter, sign and stamp it.' if approve
        else 'Release refused.')


@login_required
@require_POST
def foreclose(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    if not ac.can_foreclose(request.user):
        raise Http404()
    on = _date(request.POST.get('foreclosed_on'))
    if on is None:
        messages.error(request, 'Enter the date the bank took the collateral.')
        return _back(loan)
    return _run(request, loan, lambda: ac.foreclose(loan, request.user, on=on, note=request.POST.get('note', '')),
                'Recorded: the collateral was taken by the bank.')


# ---------------------------------------------------------------- revaluations

def _revaluation_or_404(user, revaluation_id) -> CollateralRevaluation:
    reval = get_object_or_404(
        CollateralRevaluation.objects.select_related(
            'loan_request', 'loan_request__branch', 'assigned_engineer', 'requested_by', 'reviewed_by'),
        pk=revaluation_id,
    )
    if not ac.user_can_view(user, reval.loan_request):
        raise Http404()
    return reval


@login_required
def revaluation_queue(request):
    role = getattr(request.user, 'role', '')
    qs = CollateralRevaluation.objects.select_related('loan_request', 'loan_request__branch', 'assigned_engineer')
    if request.user.is_superuser or role in ac.ENGINEERING_HEAD_ROLES:
        pass
    elif role == 'engineer':
        qs = qs.filter(assigned_engineer=request.user)
    else:
        qs = qs.filter(loan_request__in=ac.booked_loans_for(request.user))
    show = request.GET.get('show') or 'open'
    if show == 'open':
        qs = qs.filter(status__in=CollateralRevaluation.OPEN_STATUSES)
    return render(request, 'collateral/revaluation_queue.html', {
        'revaluations': qs.order_by('-requested_at')[:200],
        'show': show,
    })


@login_required
def revaluation_detail(request, revaluation_id):
    reval = _revaluation_or_404(request.user, revaluation_id)
    loan = reval.loan_request
    user = request.user
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            if action == 'assign':
                if not ac._has(user, ac.ENGINEERING_HEAD_ROLES):
                    raise Http404()
                engineer = get_user_model().objects.filter(
                    pk=request.POST.get('engineer') or 0, is_active=True).first()
                if engineer is None:
                    raise ValueError('Choose an engineer.')
                ac.assign_revaluation(reval, user, engineer)
                messages.success(request, f'Assigned to {engineer.get_full_name() or engineer.username}.')
            elif action == 'submit':
                ac.submit_revaluation(reval, user)
                messages.success(request, 'Revaluation sent to the Engineering Head.')
            elif action in ('approve', 'return'):
                ac.review_revaluation(reval, user, approve=action == 'approve', note=request.POST.get('note', ''))
                messages.success(request, 'Revaluation approved. The new value is used for coverage.'
                                 if action == 'approve' else 'Returned to the engineer.')
            elif action == 'cancel':
                if not (ac._has(user, ac.ENGINEERING_HEAD_ROLES) or ac.can_request_revaluation(user)):
                    raise Http404()
                ac.cancel_revaluation(reval, user, request.POST.get('note', ''))
                messages.success(request, 'Revaluation cancelled.')
            else:
                messages.error(request, 'Unknown action.')
        except ValueError as exc:
            messages.error(request, str(exc))
        return redirect('collateral:revaluation_detail', revaluation_id=reval.pk)

    lines = list(reval.lines.prefetch_related('photos'))
    for line in lines:
        line.needs_photo = ac.line_needs_photo(line)
        line.photo_count = len(line.photos.all())
    engineers = []
    if ac._has(user, ac.ENGINEERING_HEAD_ROLES) and reval.is_open and reval.status != reval.STATUS_SUBMITTED:
        engineers = get_user_model().objects.filter(
            role__in=('engineer', 'engineering_head'), is_active=True).order_by('first_name', 'username')
    return render(request, 'collateral/revaluation_detail.html', {
        'reval': reval,
        'loan_request': loan,
        'lines': lines,
        'engineers': engineers,
        'can_work': ac.can_work_on(user, reval),
        'can_review': ac.can_review(user, reval),
        'can_cancel': reval.is_open and (ac._has(user, ac.ENGINEERING_HEAD_ROLES) or ac.can_request_revaluation(user)),
        'blockers': ac.submit_blockers(reval) if ac.can_work_on(user, reval) else [],
    })


@login_required
def revaluation_line(request, line_id):
    line = get_object_or_404(CollateralRevaluationLine.objects.select_related(
        'revaluation', 'revaluation__loan_request', 'revaluation__loan_request__branch'), pk=line_id)
    reval = line.revaluation
    if not ac.user_can_view(request.user, reval.loan_request):
        raise Http404()
    can_work = ac.can_work_on(request.user, reval)
    if request.method == 'POST':
        if not can_work:
            messages.error(request, 'This revaluation is not open for changes.')
            return redirect('collateral:revaluation_line', line_id=line.pk)
        action = request.POST.get('action')
        if action == 'upload_photo':
            ok, msg = ac.save_revaluation_photo(line, request.POST, request.FILES, request.user)
            (messages.success if ok and 'Warning' not in msg else messages.warning if ok else messages.error)(
                request, msg)
        elif action == 'delete_photo':
            photo = get_object_or_404(CollateralRevaluationPhoto, pk=request.POST.get('photo_id') or 0, line=line)
            photo.delete()
            messages.success(request, 'Photo removed.')
        else:
            try:
                ac.save_line(line, new_value=_money(request.POST.get('new_value')),
                             method=request.POST.get('method', ''), note=request.POST.get('note', ''))
                messages.success(request, 'Value saved.')
            except ValueError as exc:
                messages.error(request, str(exc))
        return redirect('collateral:revaluation_line', line_id=line.pk)

    policy = get_collateral_policy()
    lat, lon = ac.asset_site(line.asset_type, line.asset_id)
    return render(request, 'collateral/revaluation_line.html', {
        'line': line,
        'reval': reval,
        'loan_request': reval.loan_request,
        'can_work': can_work,
        'photo_rows': ac.photo_rows(line),
        'photo_types': CollateralRevaluationPhoto.PHOTO_TYPE_CHOICES,
        'method_choices': CollateralRevaluationLine.METHOD_CHOICES,
        'needs_photo': ac.line_needs_photo(line),
        'gps_optional': line.asset_type in ('movable', 'livestock'),
        'gps_weak_threshold_m': policy.gps_accuracy_weak_threshold_m,
        'site_lat': lat,
        'site_lon': lon,
    })
