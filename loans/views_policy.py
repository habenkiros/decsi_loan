"""Superadmin Settings → Process policy."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import redirect, render
from django.utils import timezone

from loans.forms import ProcessPolicyForm
from loans.process_policy import get_or_create_analysis_policy, get_or_create_process_policy
from django.utils.translation import gettext as _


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
            messages.success(request, _('Process policy saved.'))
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
        messages.success(request, _('Sign-in hours saved (%(state)s).') % {'state': state})
        return redirect('manage_access_hours')
    return render(request, 'loans/manage_access_hours.html', {
        'form': form,
        'policy': policy,
        'window': describe_window(policy),
        'tz': timezone.get_current_timezone_name(),
    })


# Roles the review recommends next: broad read access or approval power.
MFA_RECOMMENDED_ROLES = (
    'ceo', 'vp', 'vp_operations', 'vp_it', 'vp_customer_service', 'board_member',
    'credit_head', 'finance_manager', 'risk_compliance', 'engineering_head', 'auditor',
)


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_mfa_policy(request):
    """Settings → Two-factor sign-in (access review finding 3)."""
    from django.conf import settings as dj_settings
    from django.db.models import Count, Q

    from loans.forms import ACTIVE_USER_ROLE_CHOICES, StaffMfaPolicyForm
    from loans.models import CustomUser, SecurityAuditLog
    from loans.security import get_mfa_policy, log_security_event, mfa_required_roles, server_mfa_required_roles

    policy = get_mfa_policy()
    server_roles = server_mfa_required_roles()
    form = StaffMfaPolicyForm(request.POST or None, instance=policy, server_roles=server_roles)
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        obj.updated_by = request.user
        obj.save()
        log_security_event(
            SecurityAuditLog.EVT_USER_UPDATED, request=request, user=request.user,
            detail={'setting': 'mfa_policy', 'require_everyone': obj.require_everyone,
                    'required_roles': obj.required_roles},
        )
        messages.success(request, _('Two-factor sign-in policy saved. It applies at each user’s next click or sign-in.'))
        return redirect('manage_mfa_policy')

    counts = {
        row['role']: row for row in CustomUser.objects.filter(is_active=True)
        .values('role').annotate(users=Count('id'), enrolled=Count('id', filter=Q(mfa_enabled=True)))
    }
    required = mfa_required_roles()
    everyone = bool(getattr(dj_settings, 'MFA_REQUIRED', False)) or policy.require_everyone
    rows = []
    for checkbox in form['required_roles']:
        code = checkbox.data['value']
        c = counts.get(code, {'users': 0, 'enrolled': 0})
        rows.append({
            'checkbox': checkbox, 'code': code, 'users': c['users'], 'enrolled': c['enrolled'],
            'missing': c['users'] - c['enrolled'],
            'server': code in server_roles,
            'required': everyone or code in required,
            'recommended': code in MFA_RECOMMENDED_ROLES,
        })
    totals = CustomUser.objects.filter(is_active=True).aggregate(
        users=Count('id'), enrolled=Count('id', filter=Q(mfa_enabled=True)),
    )
    return render(request, 'loans/manage_mfa_policy.html', {
        'form': form,
        'rows': rows,
        'totals': totals,
        'server_everyone': bool(getattr(dj_settings, 'MFA_REQUIRED', False)),
        'everyone': everyone,
        'required_count': sum(1 for r in rows if r['required']),
    })



@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_ai_settings(request):
    """Settings → AI assistant: OpenAI key (stored encrypted) and model."""
    from django.conf import settings as dj_settings

    from loans.ai_settings import get_ai_settings, key_source, openai_api_key, openai_model, test_openai_key
    from loans.forms import AIProviderSettingsForm
    from loans.models import AIProviderSettings, SecurityAuditLog
    from loans.security import encrypt_mfa_secret, log_security_event

    row = get_ai_settings() or AIProviderSettings()
    initial = {'enabled': row.enabled, 'model': row.model, 'mask_personal_data': row.mask_personal_data}
    form = AIProviderSettingsForm(request.POST or None, initial=initial)

    if request.method == 'POST' and form.is_valid():
        typed_key = form.cleaned_data['api_key']
        if request.POST.get('action') == 'test':
            ok, reason = test_openai_key(typed_key or openai_api_key())
            if ok:
                messages.success(request, _('The key works: OpenAI answered.'))
            else:
                messages.error(request, _('The key did not work: %(reason)s.') % {'reason': reason})
            if not typed_key:
                return redirect('manage_ai_settings')
            # Keep the typed key out of the page; show the result with the rest of the form unsaved.
        else:
            changed_key = removed_key = False
            row.enabled = form.cleaned_data['enabled']
            row.model = form.cleaned_data['model']
            row.mask_personal_data = form.cleaned_data['mask_personal_data']
            if form.cleaned_data['remove_key']:
                row.api_key_encrypted, row.api_key_last4 = '', ''
                removed_key = True
            elif typed_key:
                row.api_key_encrypted = encrypt_mfa_secret(typed_key)
                row.api_key_last4 = typed_key[-4:]
                changed_key = True
            row.updated_by = request.user
            row.save()
            log_security_event(
                SecurityAuditLog.EVT_USER_UPDATED, request=request, user=request.user,
                detail={'setting': 'ai_provider', 'enabled': row.enabled, 'model': row.model,
                        'mask_personal_data': row.mask_personal_data,
                        'key_saved': changed_key, 'key_removed': removed_key},
            )
            messages.success(request, _('AI assistant settings saved. They apply from the next question.'))
            return redirect('manage_ai_settings')

    source = key_source()
    return render(request, 'loans/manage_ai_settings.html', {
        'form': form,
        'row': row,
        'key_source': source,
        'server_key_set': bool((getattr(dj_settings, 'OPENAI_API_KEY', None) or '').strip()),
        'active': bool(openai_api_key()),
        'model_in_use': openai_model(),
        'server_model': getattr(dj_settings, 'OPENAI_MODEL', None) or 'gpt-4o-mini',
        'provider_forced_off': (getattr(dj_settings, 'AGENT_LLM_PROVIDER', '') or '').lower() == 'stub',
    })
