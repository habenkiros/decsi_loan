"""Staff view, add and remove guarantors on a loan."""

from __future__ import annotations

import mimetypes
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_GET, require_POST

from loans.guarantors import GuarantorForm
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
    form = GuarantorForm(request.POST, request.FILES, prefix='g', applicant_phone=loan.phone_number or '')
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
