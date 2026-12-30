"""Staff view, add and remove guarantors on a loan."""

from __future__ import annotations

import mimetypes
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from loans.guarantors import GuarantorDetailsForm, StaffGuarantorForm
from loans.models import LoanGuarantor, LoanRequest
from django.utils.translation import gettext as _

MAX_GUARANTORS = 5


def _back(loan):
    from django.urls import reverse

    return redirect(reverse('loan_request_detail', args=[loan.pk]) + '#guarantors')


def can_edit_guarantors(user, loan) -> bool:
    from loans.views import _user_can_upload_loan_documents

    if loan.committee_status in ('committee_approved', 'committee_declined'):
        return False
    return _user_can_upload_loan_documents(user, loan)


@login_required
@require_POST
def loan_guarantor_add(request, loan_request_id):
    loan = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_edit_guarantors(request.user, loan):
        messages.error(request, _('You cannot change guarantors on this loan.'))
        return _back(loan)
    if loan.guarantors.count() >= MAX_GUARANTORS:
        messages.error(request, _('A loan can have up to %(MAX_GUARANTORS)s guarantors.') % {'MAX_GUARANTORS': MAX_GUARANTORS})
        return _back(loan)
    form = StaffGuarantorForm(request.POST, request.FILES, prefix='g', applicant_phone=loan.phone_number or '')
    if form.is_valid():
        if loan.guarantors.filter(phone_number=form.cleaned_data['phone_number']).exists():
            messages.error(request, _('This guarantor is already on the loan.'))
            return _back(loan)
        g = form.apply_to(LoanGuarantor(
            loan_request=loan, source=LoanGuarantor.SOURCE_STAFF, added_by=request.user,
        ))
        messages.success(request, _('Guarantor %(full_name)s added.') % {'full_name': g.full_name})
    else:
        errors = '; '.join(f'{form.fields[k].label if k in form.fields else k}: {" ".join(v)}'
                           for k, v in form.errors.items())
        messages.error(request, _('Guarantor not added. %(errors)s') % {'errors': errors})
    return _back(loan)


@login_required
@require_POST
def loan_guarantor_remove(request, loan_request_id, guarantor_id):
    loan = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_edit_guarantors(request.user, loan):
        messages.error(request, _('You cannot change guarantors on this loan.'))
        return _back(loan)
    g = get_object_or_404(LoanGuarantor, pk=guarantor_id, loan_request=loan)
    name = g.full_name
    if g.guarantee_document:
        g.guarantee_document.delete(save=False)
    g.delete()
    messages.success(request, _('Guarantor %(name)s removed.') % {'name': name})
    return _back(loan)


@login_required
@require_GET
def loan_guarantor_file(request, loan_request_id, guarantor_id):
    from loans.views import _user_can_access_loan_documents

    loan = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_can_access_loan_documents(request.user, loan):
        raise Http404()
    g = get_object_or_404(LoanGuarantor, pk=guarantor_id, loan_request=loan)
    if not g.guarantee_document:
        raise Http404()
    name = g.guarantee_document_name or os.path.basename(g.guarantee_document.name)
    content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    response = FileResponse(g.guarantee_document.open('rb'), content_type=content_type, filename=name)
    from loans.security import log_file_opened
    log_file_opened(request, 'guarantor_document', loan=loan, ref=f'guarantor:{g.pk}', name=name)
    return response


# ---------------------------------------------------------------- details and checks

FAYDA_SESSION_KEY = 'guarantor_fayda_challenge_{pk}'


def _edit_url(loan, g):
    return reverse('loan_guarantor_edit', args=[loan.pk, g.pk])


def _guarantor_for(request, loan_request_id, guarantor_id, *, edit: bool):
    from loans.views import _user_can_access_loan_documents

    loan = get_object_or_404(LoanRequest, pk=loan_request_id)
    g = get_object_or_404(LoanGuarantor, pk=guarantor_id, loan_request=loan)
    allowed = can_edit_guarantors(request.user, loan) if edit else _user_can_access_loan_documents(request.user, loan)
    if not allowed:
        raise Http404()
    return loan, g


@login_required
def loan_guarantor_edit(request, loan_request_id, guarantor_id):
    """One guarantor: details, Fayda and T24 lookups, and the check results."""
    from loans.guarantor_checks import guarantor_findings
    from loans.services.fayda import fayda_api_is_live

    loan, g = _guarantor_for(request, loan_request_id, guarantor_id, edit=False)
    can_edit = can_edit_guarantors(request.user, loan)
    form = None
    if can_edit:
        if request.method == 'POST':
            form = GuarantorDetailsForm(request.POST, instance=g, applicant_phone=loan.phone_number or '')
            if form.is_valid():
                if (loan.guarantors.exclude(pk=g.pk)
                        .filter(phone_number=form.cleaned_data['phone_number']).exists()):
                    form.add_error('phone_number', _('Another guarantor on this loan has this phone number.'))
                else:
                    form.save_with(request.user)
                    messages.success(request, _('Guarantor details saved.'))
                    return redirect(_edit_url(loan, g))
        else:
            form = GuarantorDetailsForm(instance=g, applicant_phone=loan.phone_number or '')
    elif request.method == 'POST':
        raise Http404()
    review = guarantor_findings(g, loan.category if loan.category_id else None, loan.guarantors.count())
    return render(request, 'loans/guarantor_edit.html', {
        'loan_request': loan,
        'guarantor': g,
        'form': form,
        'can_edit_guarantors': can_edit,
        'review': review,
        'fayda_pending': bool(request.session.get(FAYDA_SESSION_KEY.format(pk=g.pk))),
        'fayda_live': fayda_api_is_live(),
    })


@login_required
@require_POST
def loan_guarantor_cbs_check(request, loan_request_id, guarantor_id):
    from loans.guarantor_checks import run_cbs_check

    loan, g = _guarantor_for(request, loan_request_id, guarantor_id, edit=True)
    messages.info(request, run_cbs_check(g))
    return redirect(_edit_url(loan, g))


@login_required
@require_POST
def loan_guarantor_fayda_send(request, loan_request_id, guarantor_id):
    """Send the Fayda OTP to the phone registered for the guarantor's FIN."""
    from loans.services.fayda import send_otp

    loan, g = _guarantor_for(request, loan_request_id, guarantor_id, edit=True)
    if not g.fayda_fin:
        messages.error(request, _('Enter the guarantor’s Fayda FIN first.'))
        return redirect(_edit_url(loan, g))
    ok, msg, extra = send_otp(g.fayda_fin)
    if ok:
        request.session[FAYDA_SESSION_KEY.format(pk=g.pk)] = {
            'fin': g.fayda_fin, 'challenge_id': extra.get('challenge_id', ''),
        }
        messages.info(request, msg)
    else:
        messages.error(request, msg)
    return redirect(_edit_url(loan, g))


@login_required
@require_POST
def loan_guarantor_fayda_verify(request, loan_request_id, guarantor_id):
    from loans.guarantor_checks import record_fayda_profile
    from loans.services.fayda import verify_otp

    loan, g = _guarantor_for(request, loan_request_id, guarantor_id, edit=True)
    key = FAYDA_SESSION_KEY.format(pk=g.pk)
    pending = request.session.get(key) or {}
    if not pending or pending.get('fin') != g.fayda_fin:
        messages.error(request, _('Send a new code first.'))
        return redirect(_edit_url(loan, g))
    profile, msg = verify_otp(g.fayda_fin, request.POST.get('otp') or '', challenge_id=pending.get('challenge_id', ''))
    if profile:
        record_fayda_profile(g, profile)
        request.session.pop(key, None)
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect(_edit_url(loan, g))
