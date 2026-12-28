"""Legal Administration desk views."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from loans.collateral_legal import (
    collateral_legal_blockers,
    collateral_legal_summary,
    legal_clearance_required,
    legal_papers_required,
)
from loans.legal_desk import (
    QUEUE_CHOICES,
    clear_for_disbursement,
    legal_desk_counts,
    legal_queue_queryset,
    return_to_branch,
    user_can_access_legal_desk,
    user_can_manage_legal,
)
from loans.models import LoanRequest
from django.utils.translation import gettext as _


@login_required
@user_passes_test(user_can_access_legal_desk)
def legal_desk(request):
    queue = (request.GET.get('queue') or 'awaiting').strip()
    if queue not in dict(QUEUE_CHOICES):
        queue = 'awaiting'
    qs, label = legal_queue_queryset(request.user, queue)
    page_obj = Paginator(qs, 15).get_page(request.GET.get('page'))
    return render(request, 'loans/legal_desk.html', {
        'queue': queue,
        'queue_choices': QUEUE_CHOICES,
        'counts': legal_desk_counts(request.user),
        'page_obj': page_obj,
        'scope_label': label,
    })


@login_required
@user_passes_test(user_can_access_legal_desk)
def legal_loan_detail(request, loan_request_id):
    loan = get_object_or_404(
        LoanRequest.objects.select_related('branch', 'assigned_loan_officer', 'legal_cleared_by'),
        pk=loan_request_id,
    )
    legal = collateral_legal_summary(loan)
    from loans.prohibition_letter import default_recipient, registrable_assets

    assets = registrable_assets(loan)
    return render(request, 'loans/legal_loan_detail.html', {
        'loan_request': loan,
        'legal': legal,
        'letter_assets': assets,
        'letter_recipient': default_recipient(loan, assets),
        'can_generate_letter': can_generate_prohibition_letter(request.user, loan),
        'papers_required': legal_papers_required(loan),
        'clearance_required': legal_clearance_required(loan),
        'paper_blockers': collateral_legal_blockers(loan),
        'can_manage': user_can_manage_legal(request.user),
    })


@login_required
@user_passes_test(user_can_manage_legal)
@require_POST
def legal_loan_action(request, loan_request_id):
    loan = get_object_or_404(LoanRequest, pk=loan_request_id)
    action = (request.POST.get('action') or '').strip()
    note = (request.POST.get('note') or '').strip()
    try:
        if action == 'clear':
            clear_for_disbursement(loan, request.user, note=note)
            messages.success(request, _('Legal cleared for disbursement.'))
        elif action == 'return':
            return_to_branch(loan, request.user, note=note)
            messages.warning(request, _('Returned to branch — Legal clearance removed.'))
        else:
            messages.warning(request, _('Unknown action.'))
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect('legal_loan_detail', loan_request_id=loan.pk)


def can_generate_prohibition_letter(user, loan) -> bool:
    from loans.disbursement import can_manage_conditions

    return user_can_manage_legal(user) or can_manage_conditions(user, loan)


@login_required
@require_POST
def prohibition_letter_generate(request, loan_request_id):
    """Generate the prohibition request letter PDF and attach it to the loan's legal papers."""
    from loans.disbursement import is_post_approval
    from loans.prohibition_letter import generate_prohibition_letter

    loan = get_object_or_404(LoanRequest.objects.select_related('branch'), pk=loan_request_id)
    back = 'legal_loan_detail' if request.POST.get('back') == 'legal' else 'post_approval_detail'
    if not is_post_approval(loan) or not can_generate_prohibition_letter(request.user, loan):
        messages.warning(request, _('You cannot generate a prohibition letter on this loan.'))
        return redirect(back, loan_request_id=loan.pk)
    doc = generate_prohibition_letter(loan, request.user, recipient=(request.POST.get('recipient') or '')[:200])
    messages.success(
        request,
        _('Prohibition letter %(reference_number)s generated and attached. Download it, sign and stamp it, and send it to the office. Upload their restriction paper when it comes back.') % {'reference_number': doc.reference_number},
    )
    return redirect(back, loan_request_id=loan.pk)
