"""Superadmin Settings → Process policy."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import redirect, render
from django.utils import timezone

from loans.forms import ProcessPolicyForm
from loans.process_policy import get_or_create_analysis_policy, get_or_create_process_policy


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_process_policy(request):
    analysis = get_or_create_analysis_policy()
    process = get_or_create_process_policy()
    if request.method == 'POST':
        form = ProcessPolicyForm(request.POST)
        if form.is_valid():
            analysis.require_risk_review_before_committee = form.cleaned_data[
                'require_risk_review_before_committee'
            ]
            analysis.require_sheets_in_order = form.cleaned_data['require_sheets_in_order']
            analysis.save(update_fields=['require_risk_review_before_committee', 'require_sheets_in_order'])
            process.book_ops_roles = form.cleaned_data['book_ops_roles']
            process.workout_decide_roles = form.cleaned_data['workout_decide_roles']
            process.require_collateral_restriction = form.cleaned_data['require_collateral_restriction']
            process.require_agreement_signatures = form.cleaned_data['require_agreement_signatures']
            process.require_title_search = form.cleaned_data['require_title_search']
            process.require_mortgage_registration = form.cleaned_data['require_mortgage_registration']
            process.require_notary_stamp = form.cleaned_data['require_notary_stamp']
            process.require_own_contribution = form.cleaned_data['require_own_contribution']
            process.require_legal_clearance = form.cleaned_data['require_legal_clearance']
            process.enable_disbursement_tranches = form.cleaned_data['enable_disbursement_tranches']
            process.save(update_fields=[
                'book_ops_roles', 'workout_decide_roles',
                'require_collateral_restriction', 'require_agreement_signatures',
                'require_title_search', 'require_mortgage_registration',
                'require_notary_stamp', 'require_own_contribution',
                'require_legal_clearance', 'enable_disbursement_tranches',
            ])
            messages.success(request, 'Process policy saved.')
            return redirect('manage_process_policy')
    else:
        form = ProcessPolicyForm(initial={
            'require_risk_review_before_committee': analysis.require_risk_review_before_committee,
            'require_sheets_in_order': analysis.require_sheets_in_order,
            'book_ops_roles': process.book_ops_roles or [],
            'workout_decide_roles': process.workout_decide_roles or [],
            'require_collateral_restriction': process.require_collateral_restriction,
            'require_agreement_signatures': process.require_agreement_signatures,
            'require_title_search': process.require_title_search,
            'require_mortgage_registration': process.require_mortgage_registration,
            'require_notary_stamp': process.require_notary_stamp,
            'require_own_contribution': process.require_own_contribution,
            'require_legal_clearance': process.require_legal_clearance,
            'enable_disbursement_tranches': process.enable_disbursement_tranches,
        })
    return render(request, 'loans/manage_process_policy.html', {
        'form': form,
        'analysis': analysis,
        'process': process,
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_access_hours(request):
    """Settings → Sign-in hours (access review finding 8)."""
    from loans.access_hours import describe_window, get_access_hours_policy
    from loans.forms import StaffAccessHoursForm
    from loans.models import SecurityAuditLog
    from loans.security import log_security_event

    policy = get_access_hours_policy()
    form = StaffAccessHoursForm(request.POST or None, instance=policy)
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        obj.updated_by = request.user
        obj.save()
        log_security_event(
            SecurityAuditLog.EVT_USER_UPDATED, request=request, user=request.user,
            detail={
                'setting': 'sign_in_hours', 'enabled': obj.enabled,
                'window': describe_window(obj), 'exempt_roles': obj.exempt_roles,
            },
        )
        state = f'on — {describe_window(obj)}' if obj.enabled else 'off'
        messages.success(request, f'Sign-in hours saved ({state}).')
        return redirect('manage_access_hours')
    return render(request, 'loans/manage_access_hours.html', {
        'form': form,
        'policy': policy,
        'window': describe_window(policy),
        'tz': timezone.get_current_timezone_name(),
    })

