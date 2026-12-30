"""Post-disbursement monitoring and collections desks."""

import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from loans.book_ops import (
    disbursed_loans_qs,
    overdue_covenants,
    set_watchlist,
    user_can_access_book_ops,
    user_can_decide_workout,
)
from loans.disbursement import set_condition_fulfilled
from loans.models import (
    AppraisalCondition,
    LoanCollectionAction,
    LoanMonitoringVisit,
    LoanRequest,
)
from loans.pagination import paginate
from django.utils.translation import gettext as _


logger = logging.getLogger(__name__)

def position_context(loan):
    from loans.views_cbs_import import position_context as _pc
    return _pc(loan)


def _classification_context(loan, user):
    from loans.views_provisioning import panel_context
    try:
        return panel_context(loan, user)
    except Exception:
        logger.warning('classification panel failed for loan %s', loan.pk, exc_info=True)
        return {}


def _early_warning_context(loan, user):
    from loans.views_early_warning import panel_context
    try:
        return panel_context(loan, user)
    except Exception:
        logger.warning('early warning panel failed for loan %s', loan.pk, exc_info=True)
        return {}


def _repeat_context(loan, user):
    from loans.views_repeat import panel_context
    return panel_context(loan, user)


def _case_context(loan):
    from loans.views_collections import case_context
    return case_context(loan)


def _get_disbursed_loan(user, loan_request_id):
    return get_object_or_404(disbursed_loans_qs(user), pk=loan_request_id)


@login_required
@user_passes_test(user_can_access_book_ops)
def monitoring_desk(request):
    qs = disbursed_loans_qs(request.user).select_related('collateral_aftercare', 'cbs_position')
    watch = (request.GET.get('watch') or '').strip()
    collateral = (request.GET.get('collateral') or '').strip()
    if watch == '1':
        qs = qs.filter(watchlist=True)
    if collateral == '1':
        qs = qs.filter(collateral_aftercare__needs_attention=True)
    page_obj = paginate(request, qs)
    return render(request, 'loans/monitoring_desk.html', {
        'page_obj': page_obj,
        'watch': watch,
        'collateral': collateral,
    })


@login_required
@user_passes_test(user_can_access_book_ops)
def monitoring_loan(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    appraisal = getattr(loan, 'appraisal', None)
    covenants = []
    if appraisal:
        covenants = list(
            appraisal.conditions.filter(condition_type=AppraisalCondition.TYPE_COVENANT).order_by('due_date', 'id')
        )
    visits = loan.monitoring_visits.select_related('recorded_by')[:20]
    from collateral.aftercare import refresh_attention
    return render(request, 'loans/monitoring_loan.html', {
        'loan_request': loan,
        'collateral_care': refresh_attention(loan),
        **position_context(loan),
        **_repeat_context(loan, request.user),
        **_classification_context(loan, request.user),
        **_early_warning_context(loan, request.user),
        'covenants': covenants,
        'overdue': overdue_covenants(loan),
        'visits': visits,
    })


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def monitoring_add_visit(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    notes = (request.POST.get('notes') or '').strip()
    visited = (request.POST.get('visited_at') or '').strip()
    if len(notes) < 5:
        messages.error(request, _('Enter a visit note (at least 5 characters).'))
        return redirect('monitoring_loan', loan_request_id=loan.id)
    try:
        from datetime import datetime
        visited_at = datetime.strptime(visited, '%Y-%m-%d').date() if visited else timezone.localdate()
    except ValueError:
        visited_at = timezone.localdate()
    lat = lon = None
    try:
        if request.POST.get('gps_lat'):
            lat = Decimal(request.POST.get('gps_lat'))
        if request.POST.get('gps_lon'):
            lon = Decimal(request.POST.get('gps_lon'))
    except (InvalidOperation, TypeError):
        lat = lon = None
    problems = request.POST.get('problems_found') == '1'
    LoanMonitoringVisit.objects.create(
        loan_request=loan,
        visited_at=visited_at,
        notes=notes,
        gps_lat=lat,
        gps_lon=lon,
        problems_found=problems,
        problem_note=(request.POST.get('problem_note') or '').strip()[:255] if problems else '',
        recorded_by=request.user,
    )
    from loans.early_warning import refresh_one
    refresh_one(loan)  # early warning: visit overdue / problems found
    messages.success(request, _('Visit recorded.'))
    return redirect('monitoring_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def monitoring_covenant_toggle(request, loan_request_id, condition_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    condition = get_object_or_404(
        AppraisalCondition,
        pk=condition_id,
        appraisal__loan_request=loan,
        condition_type=AppraisalCondition.TYPE_COVENANT,
    )
    fulfilled = request.POST.get('fulfilled') == '1'
    evidence = (request.POST.get('evidence_note') or '').strip()
    set_condition_fulfilled(condition, request.user, fulfilled=fulfilled, evidence_note=evidence)
    messages.success(request, _('Covenant updated.'))
    return redirect('monitoring_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def monitoring_watchlist(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    flagged = request.POST.get('watchlist') == '1'
    reason = (request.POST.get('watchlist_reason') or '').strip()
    if flagged and len(reason) < 5:
        messages.error(request, _('Give a short reason for the watchlist.'))
        return redirect('monitoring_loan', loan_request_id=loan.id)
    set_watchlist(loan, request.user, flagged=flagged, reason=reason)
    messages.success(request, _('Watchlist updated.'))
    return redirect('monitoring_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
def collections_desk(request):
    qs = disbursed_loans_qs(request.user).exclude(arrears_status=LoanRequest.ARREARS_CURRENT)
    if request.GET.get('all') == '1':
        qs = disbursed_loans_qs(request.user)
    qs = qs.select_related('cbs_position', 'collection_case')
    page_obj = paginate(request, qs.order_by('arrears_status', '-disbursed_at'))
    return render(request, 'loans/collections_desk.html', {
        'page_obj': page_obj,
        'show_all': request.GET.get('all') == '1',
    })


@login_required
@user_passes_test(user_can_access_book_ops)
def collections_loan(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    actions = loan.collection_actions.select_related('recorded_by')[:30]
    return render(request, 'loans/collections_loan.html', {
        'loan_request': loan,
        'actions': actions,
        **position_context(loan),
        **_case_context(loan),
        'arrears_choices': LoanRequest.ARREARS_CHOICES,
        'can_decide': user_can_decide_workout(request.user),
    })


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def collections_add_action(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    kind = (request.POST.get('kind') or '').strip()
    notes = (request.POST.get('notes') or '').strip()
    from loans.collections_followup import record_action

    def num(name):
        try:
            return Decimal(request.POST.get(name)) if request.POST.get(name) else None
        except (InvalidOperation, TypeError):
            return None

    try:
        record_action(loan, request.user, kind=kind, result=(request.POST.get('result') or '').strip(),
                      notes=notes, lat=num('gps_lat'), lon=num('gps_lon'), accuracy=num('gps_accuracy'))
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect('collections_loan', loan_request_id=loan.id)
    messages.success(request, _('Collection action recorded.'))
    return redirect('collections_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def collections_set_arrears(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    status = (request.POST.get('arrears_status') or '').strip()
    valid = {c[0] for c in LoanRequest.ARREARS_CHOICES}
    if status not in valid:
        messages.error(request, _('Invalid arrears status.'))
        return redirect('collections_loan', loan_request_id=loan.id)
    previous = loan.arrears_status or ''
    loan.arrears_status = status
    loan.save(update_fields=['arrears_status'])
    if previous != status:
        from loans.models import LoanArrearsEvent

        LoanArrearsEvent.objects.create(
            loan_request=loan, from_status=previous, to_status=status, changed_by=request.user,
        )
        from loans.collections_followup import refresh_case
        refresh_case(loan, notify=False)
    messages.success(request, _('Arrears status updated.'))
    return redirect('collections_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def collections_workout(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    action = (request.POST.get('action') or '').strip()
    if action == 'request':
        note = (request.POST.get('workout_note') or '').strip()
        if len(note) < 10:
            messages.error(request, _('Describe the proposed reschedule (at least 10 characters).'))
            return redirect('collections_loan', loan_request_id=loan.id)
        amount = request.POST.get('workout_proposed_amount') or None
        term = request.POST.get('workout_proposed_term_months') or None
        try:
            loan.workout_proposed_amount = Decimal(amount) if amount else None
        except (InvalidOperation, TypeError):
            loan.workout_proposed_amount = None
        try:
            loan.workout_proposed_term_months = int(term) if term else None
        except (TypeError, ValueError):
            loan.workout_proposed_term_months = None
        loan.workout_note = note
        loan.workout_status = LoanRequest.WORKOUT_REQUESTED
        loan.save(update_fields=[
            'workout_status', 'workout_note', 'workout_proposed_amount', 'workout_proposed_term_months',
        ])
        messages.success(request, _('Reschedule request submitted.'))
        return redirect('collections_loan', loan_request_id=loan.id)
    if action in ('approve', 'reject') and user_can_decide_workout(request.user):
        if loan.workout_status != LoanRequest.WORKOUT_REQUESTED:
            messages.warning(request, _('No pending reschedule request.'))
            return redirect('collections_loan', loan_request_id=loan.id)
        loan.workout_status = (
            LoanRequest.WORKOUT_APPROVED if action == 'approve' else LoanRequest.WORKOUT_REJECTED
        )
        loan.workout_decided_at = timezone.now()
        loan.workout_decided_by = request.user
        loan.save(update_fields=['workout_status', 'workout_decided_at', 'workout_decided_by'])
        messages.success(request, _('Workout decision saved. CBS posting is not done from the hub.'))
        return redirect('collections_loan', loan_request_id=loan.id)
    messages.warning(request, _('You cannot decide workout on this loan.'))
    return redirect('collections_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def collections_writeoff(request, loan_request_id):
    loan = _get_disbursed_loan(request.user, loan_request_id)
    action = (request.POST.get('action') or '').strip()
    if action == 'request':
        note = (request.POST.get('writeoff_note') or '').strip()
        if len(note) < 10:
            messages.error(request, _('Describe the write-off request.'))
            return redirect('collections_loan', loan_request_id=loan.id)
        amount = request.POST.get('writeoff_amount') or None
        try:
            loan.writeoff_amount = Decimal(amount) if amount else None
        except (InvalidOperation, TypeError):
            loan.writeoff_amount = None
        loan.writeoff_note = note
        loan.writeoff_status = LoanRequest.WRITEOFF_REQUESTED
        loan.save(update_fields=['writeoff_status', 'writeoff_note', 'writeoff_amount'])
        messages.success(request, _('Write-off request submitted.'))
        return redirect('collections_loan', loan_request_id=loan.id)
    if action in ('approve', 'write_back') and user_can_decide_workout(request.user):
        if action == 'approve':
            if loan.writeoff_status != LoanRequest.WRITEOFF_REQUESTED:
                messages.warning(request, _('No pending write-off request.'))
                return redirect('collections_loan', loan_request_id=loan.id)
            loan.writeoff_status = LoanRequest.WRITEOFF_APPROVED
        else:
            loan.writeoff_status = LoanRequest.WRITEOFF_WRITTEN_BACK
        loan.writeoff_decided_at = timezone.now()
        loan.writeoff_decided_by = request.user
        loan.save(update_fields=['writeoff_status', 'writeoff_decided_at', 'writeoff_decided_by'])
        messages.success(request, _('Write-off status updated. CBS posting is not done from the hub.'))
        return redirect('collections_loan', loan_request_id=loan.id)
    messages.warning(request, _('You cannot decide write-off on this loan.'))
    return redirect('collections_loan', loan_request_id=loan.id)
