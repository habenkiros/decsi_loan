# loans/views.py

import logging

from django.shortcuts import render, redirect, get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse
from django.contrib.auth.decorators import login_required, user_passes_test
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_http_methods, require_POST
from .peer_checks import peer_context
from .services import fetch_customer_by_number
from django.utils import timezone
from .forms import (
    CustomUserCreationForm, CustomUserChangeForm, LoanRequestForm, AssignLoanOfficerForm, AssignEngineerForm,
    DistrictForm, BranchForm, DepartmentForm, RegionForm, ZoneForm, CityForm,
    LoanCategoryForm, CollateralTypeForm, LoanApplicationDocumentTypeForm,
    DocumentAuthenticationDefaultsForm, LoanApplicationDocumentTypeEditForm, LoanAppraisalForm,
    LoanRequestBasicInfoForm, get_credit_history_formset, get_qualitative_factors_formset,
    get_purpose_line_formset,
    get_es_checklist_formset, get_trade_item_formset, get_risk_mitigation_formset, get_conditions_formset,
    CollateralEstimationConfigForm,
    AppraisalSheet2Form, AppraisalSheet3Form,
    AppraisalESForm, AppraisalCollateralForm, AppraisalSummaryForm,
    CommitteeVoteForm,
    ApprovalCommitteeLevelForm, ApprovalCommitteeLevelCreateForm,
    get_approval_committee_member_rule_formset,
    ACTIVE_USER_ROLE_CHOICES,
)
from .appraisal_lock import appraisal_is_locked, get_appraisal_lock_state
from .collateral_worksheet import apply_collateral_worksheet, build_collateral_worksheet
from .sheet1_checks import build_sheet1_checks
from .cashflow_buildup import annotate_item_forms, buildup_for_appraisal
from .cashflow_projection import build_projection
from .excel_decision import (
    ES_ELIGIBILITY_FOR,
    build_excel_decision,
    es_answer_shares,
    es_desired_answers,
    es_override_warning,
    persist_excel_decision,
)
from .appraisal_pack import build_committee_appraisal_pack
from .appraisal_policy import get_loan_analysis_policy
from .analysis_assist import build_analysis_assist, officer_checklist_for_mode
from .appraisal_scorecard import (
    build_credit_scorecard, evaluate_analysis_gates, persist_credit_scorecard,
)
from .appraisal_features import persist_feature_snapshot
from .qualitative_scoring import (
    CREDIT_HISTORY_MAX,
    DEFAULT_FACTOR_WEIGHT,
    credit_status_points_for_js,
    factor_max_points,
    qualitative_assessment,
    qualitative_score_map_for_js,
    update_appraisal_qualitative_totals,
)
from .cashflow_utils import (
    payments_per_year_from_repayment_frequency,
    parse_monthly_cashflow_grid_from_post,
    seed_monthly_grid_from_averages,
)
from .sheet_requirements import furthest_open_sheet, get_appraisal_sheet_status, sheets_blocking_completion
from .loan_stage_filter import STAGE_GROUPS, apply_stage_filter, normalize_stage
from .models import (
    Region, Zone, City, District, Branch, Department, LoanCategory, CollateralType,
    LoanApplicationDocumentType, LoanRequestDocument, LoanDocumentRequest, LoanAppraisal,
    LoanRequest, CustomUser, CollateralEstimationConfig, SecurityAuditLog,
    LoanRequestBasicInfo, AppraisalCreditHistoryEntry, AppraisalQualitativeFactor, QUALITATIVE_FACTOR_KEYS,
    QUALITATIVE_RATING_CHOICES_BY_FACTOR,
    AppraisalAmortizationEntry, AppraisalESChecklistItem, AppraisalTradeItem, ES_CHECKLIST_STRUCTURE,
    ApprovalCommitteeLevel,
)
from .committee import (
    committee_filter_branches,
    committee_filter_districts,
    committee_loan_requests_queryset,
    committee_queue_queryset,
    get_committee_tally,
    officer_can_submit_to_committee,
    return_loan_to_officer,
    start_approval_workflow,
    try_finalize_committee_decision,
    user_can_return_to_officer,
    user_can_view_committee_loan,
    user_can_vote_at_level,
    user_is_approval_participant,
)
from django.utils.translation import gettext as _, gettext_noop
from .collateral_config import get_collateral_estimation_mode, allows_loan_officer, allows_engineering_team
from .reporting import user_can_access_reports
from django.http import JsonResponse
from django.core.paginator import Paginator
from django.db.models import Q, Count, Sum
import json
from django.http import HttpResponse
import csv
from django.contrib import messages
from loans.user_admin import can_manage_account, can_manage_users
from loans.ids import generate_incremental_loan_request_id


def _user_is_cooperative_manager(user) -> bool:
    from loans.delegation import user_has_cooperative_authority
    return user_has_cooperative_authority(user)


def _user_is_credit_staff(user) -> bool:
    return getattr(user, 'role', None) in ('credit_head', 'credit_loan_officer')


def _user_can_configure_committees(user) -> bool:
    if getattr(user, 'is_superuser', False):
        return True
    return getattr(user, 'role', None) in ('superadmin', 'admin', 'credit_head')


def _user_can_create_loan(user) -> bool:
    role = getattr(user, 'role', None)
    return role == 'branch_manager' or role in ('credit_head', 'credit_loan_officer')


def _user_is_finance_manager(user) -> bool:
    from loans.delegation import user_has_finance_authority
    return user_has_finance_authority(user)


def _user_can_work_appraisal(user) -> bool:
    if getattr(user, 'role', None) in ('loan_officer', 'credit_loan_officer'):
        return True
    from loans.delegation import SCOPE_APPRAISAL, principals_for
    return bool(principals_for(user, SCOPE_APPRAISAL))


def _user_can_assign_officer(user) -> bool:
    from loans.delegation import user_has_assign_officer_authority
    return user_has_assign_officer_authority(user)


def _user_can_view_loan_list(user) -> bool:
    if getattr(user, 'is_superuser', False):
        return True
    role = getattr(user, 'role', None)
    if role in (
        'branch_manager', 'loan_officer', 'credit_loan_officer', 'credit_head',
        'district_manager', 'engineer', 'engineering_head', 'superadmin', 'admin',
    ):
        return True
    from loans.delegation import (
        SCOPE_APPRAISAL,
        principals_for,
        user_has_assign_officer_authority,
    )
    if user_has_assign_officer_authority(user):
        return True
    if principals_for(user, SCOPE_APPRAISAL):
        return True
    return False


def _user_can_open_loan_detail(user) -> bool:
    if _user_can_view_loan_list(user):
        return True
    if _user_is_cooperative_manager(user) or _user_is_finance_manager(user):
        return True
    role = getattr(user, 'role', None)
    return role in (
        'cooperative_manager', 'operation_manager', 'finance_manager',
        'accountant', 'ceo', 'vp', 'vp_operations', 'vp_it', 'vp_customer_service',
        'board_member', 'risk_compliance', 'auditor',
    )


def _get_loan_for_officer(user, loan_request_id):
    """Assigned LO or appraisal-delegate covering that officer."""
    from loans.delegation import can_access_loan_as_officer, log_delegation_action

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    ok, principal = can_access_loan_as_officer(user, loan_request)
    if not ok:
        from django.http import Http404
        raise Http404('No loan request found matching the query')
    if principal and principal.id != user.id:
        log_delegation_action(
            actor=user,
            principal=principal,
            action='appraisal_access',
            loan_request=loan_request,
            detail={'path': 'officer_loan'},
        )
    return loan_request


def _log_user_change(request, event, target, changed=None):
    from loans.security import log_security_event

    log_security_event(
        event, request=request, user=request.user, username=request.user.username,
        detail={
            'target_user': target.username, 'target_user_id': target.pk,
            'role': target.role, 'changed': sorted(changed or []),
        },
    )


@login_required
@user_passes_test(can_manage_users)
def create_user(request):
    if request.method == 'POST':
        form = CustomUserCreationForm(request.POST, editor=request.user)
        if form.is_valid():
            new_user = form.save()
            _log_user_change(request, SecurityAuditLog.EVT_USER_CREATED, new_user)
            return redirect('manage_users')
    else:
        form = CustomUserCreationForm(editor=request.user)
    return render(request, 'loans/create_user.html', {'form': form})

@login_required
@user_passes_test(can_manage_users)
def manage_users(request):
    users = CustomUser.objects.all()

    # --- Search and filter handling ---
    query = request.GET.get("q")
    role = request.GET.get("role")

    if query:
        users = users.filter(
            Q(username__icontains=query) |
            Q(email__icontains=query) |
            Q(phone_number__icontains=query)
        )

    if role:
        users = users.filter(role=role)

    # Pagination
    paginator = Paginator(users.order_by('username'), 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    context = {
        "page_obj": page_obj,
        "roles": ACTIVE_USER_ROLE_CHOICES,
        "query": query or "",
        "selected_role": role or "",
        "can_edit_protected": request.user.is_superuser,
    }
    return render(request, "loans/manage_users.html", context)

@login_required
@user_passes_test(can_manage_users)
def edit_user(request, user_id):
    user = get_object_or_404(CustomUser, pk=user_id)
    if not can_manage_account(request.user, user):
        messages.error(request, _('Only a Super Administrator can change a Super Administrator account.'))
        return redirect('manage_users')
    if request.method == 'POST':
        form = CustomUserChangeForm(request.POST, instance=user, editor=request.user)
        if form.is_valid():
            form.save()
            _log_user_change(request, SecurityAuditLog.EVT_USER_UPDATED, user, form.changed_data)
            return redirect('manage_users')
    else:
        form = CustomUserChangeForm(instance=user, editor=request.user)
    return render(request, 'loans/edit_user.html', {'form': form, 'edited_user': user})

def _queue_ticket_for(request):
    """Branch queue ticket this loan request is being started from (?queue_ticket= / hidden field)."""
    raw = request.POST.get('queue_ticket') or request.GET.get('queue_ticket')
    if not raw:
        return None
    try:
        from branch_queue.models import QueueTicket
        from branch_queue.services import user_can_manage_ticket

        ticket = QueueTicket.objects.select_related('branch').get(pk=int(raw))
    except Exception:
        return None
    if not user_can_manage_ticket(request.user, ticket) or not ticket.is_open:
        return None
    return ticket


@login_required
@user_passes_test(_user_can_create_loan)
def create_loan_request(request):
    is_credit = _user_is_credit_staff(request.user)
    queue_ticket = _queue_ticket_for(request)
    if request.method == 'POST':
        form = LoanRequestForm(request.POST, credit_origin=is_credit)
        if form.is_valid():
            loan_request = form.save(commit=False)
            cn = (form.cleaned_data.get('customer_number') or '').strip()
            profile = getattr(form, '_lookup_profile', None)
            if profile is None and cn:
                profile = fetch_customer_by_number(cn)
            from loans.services.customer import attach_profile_snapshot_to_loan, customer_api_is_live
            from loans.services.fayda import attach_kyc_to_loan, get_verified_session
            if profile:
                attach_profile_snapshot_to_loan(loan_request, profile)
                # Form cleaned data already has name/phone from clean(); keep declared address.
                addr = (profile.get('home_address') or '').strip()
                if addr and not loan_request.declared_address_text:
                    loan_request.declared_address_text = addr[:2000]
                    loan_request.declared_address_source = 'home'
                if (profile.get('provider') or '') == 'mock_fallback':
                    messages.warning(
                        request,
                        _('Live core banking lookup failed — demo mock profile was used. Verify the customer number before proceeding.'),
                    )
            elif customer_api_is_live():
                form.add_error(
                    'customer_number',
                    'Customer number not found in DECSI core banking. Check the number or register at branch CBS first.',
                )
                return render(request, 'loans/create_loan_request.html', {
                    'form': form,
                    'is_credit_origin': is_credit,
                    'queue_ticket': queue_ticket,
                    'customer_api_live': customer_api_is_live(),
                    'fayda_api_live': False,
                    'fayda_otp_required': False,
                })

            if is_credit:
                branch = form.cleaned_data.get('branch') or request.user.branch
                if not branch:
                    messages.error(request, _('Select a branch for this head-office loan.'))
                    return render(request, 'loans/create_loan_request.html', {
                        'form': form,
                        'is_credit_origin': True,
                        'queue_ticket': queue_ticket,
                        'customer_api_live': customer_api_is_live(),
                        'fayda_api_live': False,
                        'fayda_otp_required': False,
                    })
                loan_request.branch = branch
                loan_request.district = branch.district
                loan_request.origin_level = LoanRequest.ORIGIN_HEAD_OFFICE
                loan_request.operation_manager_approval = True
                if request.user.role == 'credit_loan_officer':
                    loan_request.assigned_loan_officer = request.user
            else:
                loan_request.district = request.user.district
                loan_request.branch = request.user.branch
                loan_request.origin_level = LoanRequest.ORIGIN_BRANCH
            loan_request.loan_request_id = generate_incremental_loan_request_id()
            fayda = getattr(form, '_fayda_profile', None)
            fin = (form.cleaned_data.get('fayda_fin') or '').strip()
            sess = get_verified_session(request, fin) if fin else None
            if sess:
                fayda = sess
            if fayda:
                attach_kyc_to_loan(loan_request, fayda)
                kyc_addr = (fayda.get('home_address') or '').strip()
                if kyc_addr and not loan_request.declared_address_text:
                    loan_request.declared_address_text = kyc_addr[:2000]
                    loan_request.declared_address_source = 'home'
            loan_request.save()
            if fayda:
                try:
                    from loans.models import LoanRequestBasicInfo
                    from loans.services.appraisal_prefill import apply_fayda_profile
                    bi, _x = LoanRequestBasicInfo.objects.get_or_create(loan_request=loan_request)
                    apply_fayda_profile(loan_request, bi, fayda, only_empty=True)
                except Exception:
                    pass
            try:
                from loans.compliance.case_engine import screen_loan_and_open_case
                from loans.models import ComplianceCase
                screen_loan_and_open_case(
                    loan_request,
                    opened_by=request.user,
                    source=ComplianceCase.SOURCE_NAME_SCREEN,
                )
            except Exception:
                pass
            if queue_ticket is not None:
                from branch_queue.models import QueueTicket
                from branch_queue.services import complete_ticket

                complete_ticket(queue_ticket, outcome=QueueTicket.OUTCOME_LOAN_STARTED, loan_request=loan_request)
            if profile:
                msg = (
                    f'Loan request created for customer {cn} '
                    f'({profile.get("name") or loan_request.applicant_name}). '
                    'You can now add application documents.'
                )
            else:
                msg = 'Loan request created. You can now add application documents.'
            messages.success(request, msg)
            return redirect('upload_loan_request_documents', loan_request_id=loan_request.id)
    else:
        initial = {}
        if queue_ticket is not None:
            initial = {
                'customer_number': queue_ticket.customer_number,
                'applicant_name': queue_ticket.customer_name,
                'phone_number': queue_ticket.phone_number,
                'category': queue_ticket.category_id,
            }
        form = LoanRequestForm(credit_origin=is_credit, initial=initial)
    from loans.services.customer import customer_api_is_live
    from loans.services.fayda import fayda_api_is_live, fayda_otp_required
    return render(request, 'loans/create_loan_request.html', {
        'form': form,
        'queue_ticket': queue_ticket,
        'is_credit_origin': is_credit,
        'customer_api_live': customer_api_is_live(),
        'fayda_api_live': fayda_api_is_live(),
        'fayda_otp_required': fayda_otp_required(),
    })


@login_required
@user_passes_test(_user_can_create_loan)
@require_http_methods(['GET'])
def ajax_staff_lookup_customer(request):
    """Staff hub customer-number lookup for loan registration (branch manager / credit)."""
    from django.http import JsonResponse
    from loans.services.customer import (
        compact_customer_profile,
        customer_api_is_live,
        fetch_customer_by_number,
    )

    raw = (request.GET.get('customer_number') or request.GET.get('cn') or '').strip()
    cn = ''.join(ch for ch in raw if ch.isalnum())
    if len(cn) < 4:
        return JsonResponse({'ok': False, 'error': 'Enter a valid customer number.'}, status=400)

    profile = fetch_customer_by_number(cn)
    if not profile:
        return JsonResponse({
            'ok': False,
            'error': (
                'Customer not found in DECSI core banking.'
                if customer_api_is_live()
                else 'Customer not found (mock: try 2000050041 Tekeste or 2000050042 Samrawit).'
            ),
            'live': customer_api_is_live(),
        }, status=404)

    compact = compact_customer_profile(profile)
    from loans.services.customer import profile_data_source
    src = profile_data_source(profile)
    return JsonResponse({
        'ok': True,
        'live': customer_api_is_live() and src.get('code') == 'live',
        'data_source': src,
        'message': src.get('label') or (
            'Customer loaded from core banking.' if customer_api_is_live() else 'Customer loaded (demo / mock).'
        ),
        'profile': {
            'customer_number': profile.get('customer_number') or cn,
            'name': profile.get('name') or '',
            'phone_number': profile.get('phone_number') or '',
            'home_address': profile.get('home_address') or '',
            'status': profile.get('status') or '',
            'customer_status': profile.get('customer_status') or '',
            'gender': profile.get('gender') or '',
            'date_of_birth': profile.get('date_of_birth') or '',
            'age': profile.get('age') or '',
            'marital_status': profile.get('marital_status') or '',
            'city': profile.get('city') or '',
            'branch_code': profile.get('branch_code') or '',
            'provider': profile.get('provider') or '',
            'highlights': compact,
        },
    })


def _user_can_fayda_kyc(user) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    return (
        _user_can_create_loan(user)
        or _user_can_work_appraisal(user)
        or _user_can_view_loan_list(user)
    )


def _json_body(request):
    import json
    if request.content_type and 'json' in request.content_type:
        try:
            return json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return {}
    return request.POST


def _fayda_profile_payload(profile, cbs=None):
    from loans.services.fayda import compare_fayda_to_cbs, profile_data_source, public_kyc_fields
    src = profile_data_source(profile)
    payload = public_kyc_fields(profile)
    payload['data_source'] = src
    if cbs:
        payload['cbs_compare'] = compare_fayda_to_cbs(profile, cbs)
    return payload


@login_required
@user_passes_test(_user_can_fayda_kyc)
@require_http_methods(['GET'])
def ajax_staff_fayda_lookup(request):
    """Staff Fayda FIN lookup. Returns KYC when OTP is not required; else otp_required."""
    from django.http import JsonResponse
    from loans.services.customer import fetch_customer_by_number
    from loans.services.fayda import (
        SAMPLE_FIN,
        fayda_api_is_live,
        fayda_otp_required,
        fetch_kyc,
        store_verified_session,
        validate_fin,
    )

    raw = (request.GET.get('fin') or request.GET.get('fayda_fin') or '').strip()
    try:
        fin = validate_fin(raw)
    except ValueError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)

    if fayda_otp_required():
        return JsonResponse({
            'ok': True,
            'otp_required': True,
            'live': fayda_api_is_live(),
            'fin': fin,
            'message': 'Request an OTP to the mobile registered on this Fayda ID.',
        })

    profile = fetch_kyc(fin)
    if not profile:
        hint = '' if fayda_api_is_live() else f' Demo FIN: {SAMPLE_FIN} (Tekeste).'
        return JsonResponse({
            'ok': False,
            'error': 'Fayda ID not found.' + hint,
            'live': fayda_api_is_live(),
        }, status=404)

    profile['verified'] = True
    store_verified_session(request, profile)
    cbs = None
    cn = (request.GET.get('customer_number') or '').strip()
    if cn:
        cbs = fetch_customer_by_number(cn)
    src = profile.get('data_source') or {}
    return JsonResponse({
        'ok': True,
        'otp_required': False,
        'live': fayda_api_is_live() and src.get('code') == 'live',
        'data_source': src,
        'message': src.get('label') or 'Fayda identity loaded.',
        'profile': _fayda_profile_payload(profile, cbs),
    })


@login_required
@user_passes_test(_user_can_fayda_kyc)
@require_http_methods(['POST'])
def ajax_staff_fayda_otp(request):
    """Send or verify Fayda OTP; stores verified KYC in session."""
    from django.http import JsonResponse
    from loans.services.customer import fetch_customer_by_number
    from loans.services.fayda import (
        fayda_api_is_live,
        send_otp,
        store_verified_session,
        validate_fin,
        verify_otp,
    )

    body = _json_body(request)
    action = (body.get('action') or request.POST.get('action') or 'send').strip().lower()
    raw = (body.get('fin') or body.get('fayda_fin') or '').strip()
    try:
        fin = validate_fin(raw)
    except ValueError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)

    if action in ('send', 'send_otp'):
        ok, msg, extra = send_otp(fin)
        return JsonResponse({
            'ok': ok,
            'otp_required': True,
            'live': fayda_api_is_live(),
            'message': msg,
            'challenge_id': extra.get('challenge_id') or '',
            'masked_phone': extra.get('masked_phone') or '',
            'demo_otp': extra.get('demo_otp') or '',
            'expires_in': extra.get('expires_in') or 0,
        }, status=200 if ok else 400)

    otp = (body.get('otp') or '').strip()
    challenge_id = (body.get('challenge_id') or '').strip()
    profile, msg = verify_otp(fin, otp, challenge_id=challenge_id)
    if not profile:
        return JsonResponse({'ok': False, 'error': msg, 'otp_required': True}, status=400)
    store_verified_session(request, profile)
    cbs = None
    cn = (body.get('customer_number') or '').strip()
    if cn:
        cbs = fetch_customer_by_number(cn)
    src = profile.get('data_source') or {}
    return JsonResponse({
        'ok': True,
        'otp_required': False,
        'live': fayda_api_is_live() and src.get('code') == 'live',
        'data_source': src,
        'message': msg,
        'profile': _fayda_profile_payload(profile, cbs),
    })


@login_required
@user_passes_test(
    lambda u: (
        getattr(u, 'role', None) == 'branch_manager'
        or _user_is_credit_staff(u)
        or _user_can_work_loan_documents(u)
    )
)
def upload_loan_request_documents(request, loan_request_id):
    """Upload or view application documents for a loan request."""
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_can_upload_loan_documents(request.user, loan_request):
        messages.warning(request, _('You can only manage documents for loans you cover.'))
        return redirect('view_loan_requests')
    if request.user.role == 'branch_manager' and loan_request.branch_id != request.user.branch_id:
        messages.warning(request, _('You can only manage documents for loans in your branch.'))
        return redirect('view_loan_requests')
    if _user_is_credit_staff(request.user) and loan_request.origin_level != LoanRequest.ORIGIN_HEAD_OFFICE:
        # Appraisal delegates / LOs may still upload when covering the loan
        if not _user_covers_loan_documents(request.user, loan_request):
            messages.warning(request, _('Credit staff can only manage head-office Credit loans.'))
            return redirect('view_loan_requests')
    existing = loan_request.application_documents.select_related(
        'document_type', 'uploaded_by',
    ).order_by('-uploaded_at')
    existing_by_type = {}
    for doc in existing:
        if doc.document_type_id not in existing_by_type:
            existing_by_type[doc.document_type_id] = doc
    from .document_checklist import checklist_for_loan, checklist_type_ids
    document_checklist = checklist_for_loan(loan_request)
    allowed_type_ids = checklist_type_ids(document_checklist)
    if request.method == 'POST':
        from .services.document_auth import (
            replace_documents_for_type,
            run_automated_document_checks,
            validate_upload_bytes,
            _read_upload_bytes,
        )
        from django.core.files.base import ContentFile
        from .services.document_notifications import notify_document_uploaded

        uploaded = 0
        rejected = 0
        for key, f in request.FILES.items():
            if key.startswith('doc_type_') and f:
                try:
                    doc_type_id = int(key.replace('doc_type_', ''))
                    if doc_type_id not in allowed_type_ids:
                        rejected += 1
                        messages.error(
                            request,
                            _('That document type is not part of this loan type’s checklist.'),
                        )
                        continue
                    doc_type = LoanApplicationDocumentType.objects.get(pk=doc_type_id)
                except (ValueError, LoanApplicationDocumentType.DoesNotExist):
                    continue
                raw = _read_upload_bytes(f)
                if not raw:
                    rejected += 1
                    messages.error(
                        request,
                        _('%(name)s: Could not read the uploaded file. Try again or use JPG/PNG.') % {'name': doc_type.name},
                    )
                    continue
                ok, errs = validate_upload_bytes(raw, f.name, doc_type, loan_request=loan_request)
                if not ok:
                    rejected += 1
                    for err in errs:
                        messages.error(request, _('%(name)s: %(err)s') % {'name': doc_type.name, 'err': err})
                    continue
                replaced = replace_documents_for_type(loan_request, doc_type)
                save_file = ContentFile(raw, name=f.name)
                doc = LoanRequestDocument.objects.create(
                    loan_request=loan_request,
                    document_type=doc_type,
                    file=save_file,
                    original_filename=f.name,
                    uploaded_by=request.user,
                )
                run_automated_document_checks(doc)
                notify_document_uploaded(doc)
                try:
                    from .services.document_extraction_defaults import sync_sheet1_from_documents
                    report = sync_sheet1_from_documents(loan_request, only_empty=True)
                    filled = []
                    for d in (report.get('documents') or []):
                        filled.extend((d.get('fields') or {}).keys())
                    if filled:
                        messages.info(
                            request,
                            'Sheet 1 updated from document text: ' + ', '.join(sorted(set(filled))[:12]),
                        )
                except Exception:
                    pass
                uploaded += 1
                if replaced:
                    messages.info(request, _('"%(name)s" replaced the previous upload.') % {'name': doc_type.name})
        if uploaded and rejected:
            messages.warning(
                request,
                _('%(uploaded)s file(s) uploaded, %(rejected)s rejected — see errors above.') % {'uploaded': uploaded, 'rejected': rejected},
            )
        elif uploaded:
            messages.success(
                request,
                _('%(uploaded)s document(s) uploaded — automated authentication checks completed.') % {'uploaded': uploaded},
            )
        elif rejected:
            messages.error(
                request,
                _('No files were uploaded (%(rejected)s rejected). Fix the errors above and try again.') % {'rejected': rejected},
            )
        return redirect('upload_loan_request_documents', loan_request_id=loan_request.id)
    document_requests = loan_request.document_requests.select_related('document_type', 'requested_by').all()
    required_by_id = {i.id: i.is_required for i in document_checklist}
    existing_list = list(existing_by_type.values())
    for doc in existing_list:
        doc.checklist_required = required_by_id.get(doc.document_type_id, doc.document_type.is_required)
    requested_type_ids = {r.document_type_id for r in document_requests}
    return render(request, 'loans/upload_loan_request_documents.html', {
        'loan_request': loan_request,
        'document_types': document_checklist,
        'loan_category_name': getattr(loan_request.category, 'name', ''),
        'using_category_pack': bool(
            loan_request.category_id
            and loan_request.category.document_requirements.exists()
        ),
        'existing_documents': existing_list,
        'existing_by_type': existing_by_type,
        'existing_type_ids': set(existing_by_type.keys()),
        'document_requests': document_requests,
        'requested_type_ids': requested_type_ids,
    })


@login_required
@user_passes_test(_user_is_cooperative_manager)
def update_loan_request_status(request, loan_request_id):
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if request.method == 'POST':
        was_approved = loan_request.managers_queue_approved()
        loan_request.operation_manager_approval = request.POST.get('operation_manager_approval') == 'True'
        loan_request.save()
        if loan_request.managers_queue_approved():
            messages.success(
                request,
                _('Loan approved by Branch Cooperative. Branch can assign loan officer and proceed.'),
            )
            if not was_approved:
                try:
                    from applicant_portal.notify import notify_applicant_loan_event
                    notify_applicant_loan_event(loan_request, event='intake')
                except Exception:
                    pass
        return redirect('view_loan_requests_operation_manager')
    return render(request, 'loans/update_loan_request_status.html', {'loan_request': loan_request})

@login_required
@user_passes_test(_user_is_cooperative_manager)
def update_operation_manager_approval(request, loan_request_id):
    """Branch Cooperative intake-queue approval (URL kept for compatibility)."""
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if loan_request.origin_level == LoanRequest.ORIGIN_HEAD_OFFICE:
        messages.info(request, _('Head-office Credit loans skip the Cooperative intake queue.'))
        return redirect('view_loan_requests_operation_manager')
    if request.method == 'POST':
        was_approved = loan_request.managers_queue_approved()
        loan_request.operation_manager_approval = request.POST.get('operation_manager_approval') == 'True'
        loan_request.save()
        if loan_request.managers_queue_approved():
            messages.success(
                request,
                _('Loan approved by Branch Cooperative. Status is Approved — branch can assign loan officer.'),
            )
            if not was_approved:
                try:
                    from applicant_portal.notify import notify_applicant_loan_event
                    notify_applicant_loan_event(loan_request, event='intake')
                except Exception:
                    pass
        else:
            messages.success(request, _('Branch Cooperative approval saved.'))
        return redirect('view_loan_requests_operation_manager')
    return render(request, 'loans/update_operation_manager_approval.html', {'loan_request': loan_request})

@login_required
@user_passes_test(_user_is_finance_manager)
def update_finance_manager_approval(request, loan_request_id):
    """Finance disbursement approval (not intake queue)."""
    from .disbursement import (
        can_approve_finance_disbursement,
        finance_ready_to_book,
        set_finance_disbursement_approval,
    )

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    book = finance_ready_to_book(loan_request)
    if request.method == 'POST':
        approved = request.POST.get('finance_disbursement_approval') == 'True'
        if approved and not can_approve_finance_disbursement(request.user, loan_request):
            if loan_request.finance_disbursement_approval:
                messages.info(request, _('Finance disbursement already approved.'))
            else:
                messages.warning(
                    request,
                    _('Loan must be committee-approved and marked ready for disbursement first.'),
                )
            return redirect('view_loan_requests_finance_manager')
        if approved and not book['ok']:
            messages.warning(
                request,
                'Ready-to-book checklist incomplete: ' + '; '.join(book['blockers'][:5]),
            )
            return render(request, 'loans/update_finance_manager_approval.html', {
                'loan_request': loan_request,
                'ready_to_book': book,
            })
        set_finance_disbursement_approval(loan_request, request.user, approved=approved)
        if approved:
            messages.success(
                request,
                _('Finance approved disbursement. Assigned officer can confirm funds released.'),
            )
        else:
            messages.success(request, _('Finance disbursement approval cleared.'))
        return redirect('view_loan_requests_finance_manager')
    return render(request, 'loans/update_finance_manager_approval.html', {
        'loan_request': loan_request,
        'ready_to_book': book,
    })


def _is_assigned_officer_or_engineer(user, loan_request):
    """True if this user is the assigned loan officer or engineer for this loan."""
    if user.role in ('loan_officer', 'credit_loan_officer') and loan_request.assigned_loan_officer_id == user.id:
        return True
    if user.role == 'engineer' and loan_request.assigned_engineer_id == user.id:
        return True
    return False


def _user_covers_loan_documents(user, loan_request) -> bool:
    """Assigned LO/engineer or appraisal delegate covering the assigned officer."""
    if _is_assigned_officer_or_engineer(user, loan_request):
        return True
    from loans.delegation import can_access_loan_as_officer
    ok, _principal = can_access_loan_as_officer(user, loan_request)
    return bool(ok)


def _user_can_work_loan_documents(user) -> bool:
    """Decorator gate: native LO/engineer roles or anyone with appraisal delegation."""
    if getattr(user, 'role', None) in ('loan_officer', 'credit_loan_officer', 'engineer'):
        return True
    from loans.delegation import SCOPE_APPRAISAL, principals_for
    return bool(principals_for(user, SCOPE_APPRAISAL))


def _get_loan_for_document_worker(user, loan_request_id):
    """Loan accessible as assigned LO/engineer or appraisal delegate."""
    from django.http import Http404
    from loans.delegation import can_access_loan_as_officer, log_delegation_action

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_covers_loan_documents(user, loan_request):
        raise Http404('No loan request found matching the query')
    ok, principal = can_access_loan_as_officer(user, loan_request)
    if ok and principal and principal.id != user.id:
        log_delegation_action(
            actor=user,
            principal=principal,
            action='document_access',
            loan_request=loan_request,
            detail={'path': 'document_worker'},
        )
    return loan_request


def _user_can_upload_loan_documents(user, loan_request) -> bool:
    """BM / credit / assigned LO / appraisal delegate / assigned engineer."""
    if getattr(user, 'is_superuser', False) or getattr(user, 'role', None) in ('superadmin', 'admin'):
        return True
    if getattr(user, 'role', None) == 'branch_manager' and user.branch_id == loan_request.branch_id:
        return True
    if _user_is_credit_staff(user) and loan_request.origin_level == LoanRequest.ORIGIN_HEAD_OFFICE:
        return True
    return _user_covers_loan_documents(user, loan_request)


def _user_can_access_loan_documents(user, loan_request) -> bool:
    if getattr(user, 'is_superuser', False) or getattr(user, 'role', None) in ('superadmin', 'admin'):
        return True
    if getattr(user, 'role', None) == 'branch_manager' and user.branch_id == loan_request.branch_id:
        return True
    if _user_is_credit_staff(user) and loan_request.origin_level == LoanRequest.ORIGIN_HEAD_OFFICE:
        return True
    if _user_covers_loan_documents(user, loan_request):
        return True
    if _user_is_cooperative_manager(user) or getattr(user, 'role', None) == 'finance_manager':
        return True
    from .committee import user_can_view_committee_loan
    if user_can_view_committee_loan(user, loan_request):
        return True
    return False


def _document_access_denied_redirect(request, loan_request):
    messages.warning(request, _('You do not have access to view this document.'))
    if getattr(request.user, 'role', None) == 'branch_manager':
        return redirect('upload_loan_request_documents', loan_request_id=loan_request.id)
    return redirect('loan_request_detail', loan_request_id=loan_request.id)


def _log_loan_document_opened(request, loan_request, doc):
    from .security import log_file_opened
    log_file_opened(
        request, 'loan_document', loan=loan_request, ref=f'doc:{doc.pk}',
        name=doc.get_display_filename() or '',
        download=request.GET.get('download') == '1',
    )


def _build_loan_document_file_response(doc, *, download: bool = False):
    import mimetypes
    from django.http import FileResponse, Http404

    if not doc.file_is_available():
        raise Http404('Document file not found on server.')
    name = doc.get_display_filename() or 'document'
    ext = doc.get_file_extension()
    content_type, _x = mimetypes.guess_type(name)
    if ext == 'pdf':
        content_type = 'application/pdf'
    if not content_type:
        content_type = 'application/octet-stream'
    disposition = 'attachment' if download else 'inline'
    response = FileResponse(doc.file.open('rb'), content_type=content_type)
    response['Content-Disposition'] = f'{disposition}; filename="{name}"'
    return response


@login_required
def view_loan_document(request, loan_request_id, document_id):
    """Review an uploaded document in the browser (PDF / images)."""
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_can_access_loan_documents(request.user, loan_request):
        return _document_access_denied_redirect(request, loan_request)
    doc = get_object_or_404(
        LoanRequestDocument.objects.select_related('document_type'),
        pk=document_id,
        loan_request=loan_request,
    )

    if request.GET.get('raw') == '1' and doc.is_viewable_inline() and doc.file_is_available():
        _log_loan_document_opened(request, loan_request, doc)
        return _build_loan_document_file_response(doc, download=request.GET.get('download') == '1')

    return render(request, 'loans/view_loan_document.html', {
        'loan_request': loan_request,
        'doc': doc,
        'viewable_inline': doc.is_viewable_inline(),
        'file_ext': doc.get_file_extension(),
        'file_available': doc.file_is_available(),
    })


@login_required
@xframe_options_sameorigin
def serve_loan_document_inline(request, loan_request_id, document_id):
    """Authenticated inline file response for iframe / img / embed preview."""
    from django.http import Http404

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_can_access_loan_documents(request.user, loan_request):
        raise Http404()
    doc = get_object_or_404(LoanRequestDocument, pk=document_id, loan_request=loan_request)
    response = _build_loan_document_file_response(
        doc,
        download=request.GET.get('download') == '1',
    )
    _log_loan_document_opened(request, loan_request, doc)
    return response


def _user_can_collect_processing_fee(user, loan_request) -> bool:
    """Branch staff who handle the file (or the branch accountant) can collect the fee."""
    if _user_can_upload_loan_documents(user, loan_request):
        return True
    return getattr(user, 'role', None) == 'accountant' and user.branch_id == loan_request.branch_id


def _user_can_open_group(user, group_application) -> bool:
    try:
        from group_lending.services import user_can_manage_group
        return user_can_manage_group(user, group_application.group)
    except Exception:
        return False


def _group_application_for(loan_request):
    try:
        from group_lending.services import group_application_for_loan
        return group_application_for_loan(loan_request)
    except Exception:
        return None


def _processing_fee_context(user, loan_request) -> dict:
    from loans import processing_fee
    from loans.services import adopay

    status = loan_request.processing_fee_status
    shown = status not in ('', LoanRequest.FEE_NOT_REQUIRED)
    return {
        'fee_panel_shown': shown,
        'fee_can_collect': shown and _user_can_collect_processing_fee(user, loan_request),
        'fee_can_waive': shown and processing_fee.user_can_waive_fee(user, loan_request),
        'fee_pending_payment': processing_fee.latest_pending_push(loan_request) if shown else None,
        'fee_payments': list(processing_fee.payments_for(loan_request)[:6]) if shown else [],
        'adopay_live': adopay.adopay_live_enabled(),
        'adopay_merchant_code': adopay.merchant_code(),
    }


@login_required
@require_POST
def loan_processing_fee(request, loan_request_id):
    """Ado Pay processing fee for a branch loan: request / check / reference / waive."""
    from loans import processing_fee

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    action = (request.POST.get('action') or '').strip()
    redirect_to = redirect(f"{reverse('loan_request_detail', args=[loan_request.id])}#documents")
    if action == 'waive':
        if not processing_fee.user_can_waive_fee(request.user, loan_request):
            messages.error(request, _('Only the branch manager can waive the processing fee.'))
            return redirect_to
        ok, msg = processing_fee.waive_fee(
            loan_request, user=request.user, reason=request.POST.get('reason') or '',
        )
        (messages.success if ok else messages.error)(request, msg)
        return redirect_to
    if not _user_can_collect_processing_fee(request.user, loan_request):
        messages.error(request, _('You cannot collect the fee for this loan.'))
        return redirect_to
    if action == 'request':
        phone = (request.POST.get('phone') or loan_request.phone_number or '').strip()
        ok, msg, _payment = processing_fee.request_fee_payment(
            loan_request, phone=phone, user=request.user,
        )
        (messages.success if ok else messages.error)(request, msg)
    elif action == 'check':
        paid, msg = processing_fee.check_fee(loan_request)
        (messages.success if paid else messages.warning)(request, msg)
    elif action == 'reference':
        paid, msg = processing_fee.verify_reference(
            loan_request, reference=request.POST.get('reference') or '', user=request.user,
        )
        (messages.success if paid else messages.error)(request, msg)
    else:
        messages.error(request, _('Unknown fee action.'))
    return redirect_to


def user_can_view_loan(user, loan_request) -> bool:
    """Can this user open this loan's file? Same rule as the loan detail page.

    Also used for /media/ files that belong to a loan.
    """
    from loans.delegation import (
        SCOPE_ASSIGN_OFFICER,
        can_access_loan_as_officer,
        principals_for,
        user_can_access_loan_for_assign,
    )
    from .committee import user_can_view_committee_loan

    if not getattr(user, 'is_authenticated', False) or not _user_can_open_loan_detail(user):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    role = getattr(user, 'role', None)
    loan_district = loan_request.district_id or getattr(loan_request.branch, 'district_id', None)
    if role in ('loan_officer', 'credit_loan_officer'):
        if can_access_loan_as_officer(user, loan_request)[0]:
            return True
        # District LO may open district-branch files found via filter (read / pick up).
        return bool(
            role == 'loan_officer'
            and getattr(user, 'district_id', None)
            and not getattr(user, 'branch_id', None)
            and loan_district == user.district_id
        )
    if role == 'engineer':
        return loan_request.assigned_engineer_id == user.id
    if role in ('branch_manager', 'district_manager'):
        # Own branch / district only — or a file they sit on committee for,
        # or cover for another manager or officer through delegation.
        district_level_bm = (
            role == 'branch_manager' and not user.branch_id and user.district_id
            and loan_district == user.district_id
        )
        covers_manager = any(
            user_can_access_loan_for_assign(p, loan_request)
            for p in principals_for(user, SCOPE_ASSIGN_OFFICER)
        )
        return bool(
            district_level_bm
            or covers_manager
            or user_can_access_loan_for_assign(user, loan_request)
            or can_access_loan_as_officer(user, loan_request)[0]
            or user_can_view_committee_loan(user, loan_request)
        )
    if role == 'accountant':
        # Accountants only open loans when covering assign_officer (or similar)
        return user_can_access_loan_for_assign(user, loan_request)
    if role in (
        'credit_head', 'admin', 'superadmin',
        'cooperative_manager', 'operation_manager', 'finance_manager',
        'ceo', 'vp', 'vp_operations', 'vp_it', 'vp_customer_service', 'board_member',
        'risk_compliance', 'auditor', 'engineering_head',
    ):
        return True
    return bool(
        user_can_access_loan_for_assign(user, loan_request)
        or can_access_loan_as_officer(user, loan_request)[0]
    )


@login_required
@user_passes_test(_user_can_open_loan_detail)
def loan_request_detail(request, loan_request_id):
    user = request.user
    from loans.delegation import (
        can_access_loan_as_officer,
        user_can_access_loan_for_assign,
    )
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not user_can_view_loan(user, loan_request):
        messages.warning(request, _('You do not have access to this loan request.'))
        if user.role in (
            'loan_officer', 'credit_loan_officer', 'engineer', 'branch_manager', 'district_manager',
        ) and not getattr(user, 'is_superuser', False):
            return redirect('view_loan_requests')
        return redirect('home')
    collateral_mode = get_collateral_estimation_mode()
    from .document_checklist import checklist_for_loan
    document_types = checklist_for_loan(loan_request)
    _docs_qs = loan_request.application_documents.select_related(
        'document_type', 'uploaded_by', 'authenticated_by',
    ).order_by('-uploaded_at')
    application_documents = []
    _seen_types = set()
    for _doc in _docs_qs:
        if _doc.document_type_id not in _seen_types:
            _seen_types.add(_doc.document_type_id)
            application_documents.append(_doc)
    uploaded_type_ids = {_doc.document_type_id for _doc in application_documents}
    pending_document_requests = loan_request.document_requests.select_related('document_type', 'requested_by').all()
    requested_type_ids = set(pending_document_requests.values_list('document_type_id', flat=True))
    can_request_documents = _user_covers_loan_documents(user, loan_request)
    can_upload_documents = _user_can_upload_loan_documents(user, loan_request)
    document_types_missing = [dt for dt in document_types if dt.id not in uploaded_type_ids] if document_types else []
    docs_by_type = {d.document_type_id: d for d in application_documents}
    req_by_type = {r.document_type_id: r for r in pending_document_requests}
    document_desk_rows = []
    for dt in document_types or []:
        document_desk_rows.append({
            'doc_type': dt,
            'doc': docs_by_type.get(dt.id),
            'request': req_by_type.get(dt.id),
            'missing': dt.id not in uploaded_type_ids,
        })
    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).first()
    lock_state = get_appraisal_lock_state(loan_request)
    committee_submit = officer_can_submit_to_committee(loan_request) if (
        user.role == 'loan_officer' and loan_request.assigned_loan_officer_id == user.id
    ) else None
    # Appraisal delegates covering the assigned LO can also finish → committee when unlocked
    if committee_submit is None and _user_covers_loan_documents(user, loan_request):
        from loans.delegation import can_access_loan_as_officer
        ok, _x = can_access_loan_as_officer(user, loan_request)
        if ok:
            committee_submit = officer_can_submit_to_committee(loan_request)
    committee_tally = get_committee_tally(loan_request, current_user=user)
    from .services.document_auth import loan_documents_collateral_readiness

    doc_readiness = loan_documents_collateral_readiness(loan_request)
    can_authenticate_documents = _user_covers_loan_documents(user, loan_request)
    collateral_readiness = None
    collateral_totals = None
    collateral_blockers = []
    collateral_pipeline_stage_code = None
    collateral_pipeline_label = None
    if loan_request.documents_reviewed_at or loan_request.queue_approved or (loan_request.status or '').lower() == 'approved':
        from collateral.field_utils import get_loan_collateral_readiness, collateral_submit_blockers
        from collateral.pipeline import collateral_pipeline_stage, pipeline_stage_label
        from loans.services.appraisal_prefill import compute_collateral_totals

        collateral_readiness = get_loan_collateral_readiness(loan_request)
        collateral_totals = compute_collateral_totals(loan_request)
        if not collateral_readiness.get('locked'):
            collateral_blockers = collateral_submit_blockers(loan_request)
        collateral_pipeline_stage_code = collateral_pipeline_stage(loan_request)
        collateral_pipeline_label = pipeline_stage_label(collateral_pipeline_stage_code)
    coverage = None
    if collateral_readiness:
        from collateral.coverage import compute_coverage_adequacy
        coverage = compute_coverage_adequacy(loan_request)
    group_application = _group_application_for(loan_request)
    decision_card = None
    if appraisal:
        from .ci_decision import build_application_decision
        basic_info = getattr(loan_request, 'basic_info', None)
        decision_card = build_application_decision(loan_request, appraisal, basic_info)
    from .risk_desk import loan_risk_summary
    from loans.compliance.case_engine import open_cases_for_loan, user_can_manage_compliance_cases
    risk_summary = loan_risk_summary(loan_request)
    compliance_cases = list(open_cases_for_loan(loan_request, open_only=False)[:8])
    can_open_compliance_case = user_can_manage_compliance_cases(user)
    is_assigned_officer = (
        user.role == 'loan_officer' and loan_request.assigned_loan_officer_id == user.id
    )
    default_tab = 'overview'
    if is_assigned_officer:
        if loan_request.committee_status in (
            'returned_to_officer', 'pending_committee', 'committee_approved', 'committee_declined',
        ):
            default_tab = 'committee'
        elif not loan_request.documents_reviewed_at:
            default_tab = 'documents'
        elif collateral_readiness and not collateral_readiness.get('all_ready'):
            default_tab = 'collateral'
        else:
            default_tab = 'appraisal'
    from .guarantor_views import can_edit_guarantors
    from .guarantors import StaffGuarantorForm
    from .guarantor_checks import loan_guarantor_review

    _can_edit_guarantors = can_edit_guarantors(user, loan_request)
    from .security import log_loan_viewed
    log_loan_viewed(request, loan_request)
    from loans.stage_history import loan_timeline
    stage_timeline = loan_timeline(loan_request)
    return render(request, 'loans/loan_request_detail.html', {
        'loan_request': loan_request,
        'stage_timeline': stage_timeline,
        'stage_timeline_late': sum(1 for ev in stage_timeline if ev.late),
        'can_edit_guarantors': _can_edit_guarantors,
        'guarantor_form': StaffGuarantorForm(prefix='g', applicant_phone=loan_request.phone_number or '')
        if _can_edit_guarantors else None,
        'guarantor_review': loan_guarantor_review(loan_request),
        'collateral_estimation_mode': collateral_mode,
        'document_types': document_types,
        'application_documents': application_documents,
        'pending_document_requests': pending_document_requests,
        'can_request_documents': can_request_documents,
        'can_authenticate_documents': can_authenticate_documents,
        'can_upload_documents': can_upload_documents,
        'document_types_missing': document_types_missing,
        'document_desk_rows': document_desk_rows,
        'requested_type_ids': requested_type_ids,
        'doc_readiness': doc_readiness,
        **_processing_fee_context(user, loan_request),
        'group_application': group_application,
        'group_application_open': bool(group_application) and _user_can_open_group(user, group_application),
        'collateral_readiness': collateral_readiness,
        'collateral_totals': collateral_totals,
        'collateral_blockers': collateral_blockers,
        'coverage': coverage,
        'pipeline_stage': collateral_pipeline_stage_code,
        'pipeline_label': collateral_pipeline_label,
        'appraisal': appraisal,
        'appraisal_locked': lock_state['locked'],
        'appraisal_lock_reason': lock_state['reason'],
        'appraisal_lock_code': lock_state['code'],
        'committee_submit': committee_submit,
        'committee_tally': committee_tally,
        'decision_card': decision_card,
        'risk_summary': risk_summary,
        'peer': peer_context(loan_request) if appraisal else None,
        'compliance_cases': compliance_cases,
        'can_open_compliance_case': can_open_compliance_case,
        'default_tab': default_tab,
    })


@login_required
@user_passes_test(_user_can_work_loan_documents)
def request_loan_document(request, loan_request_id):
    """Assigned LO/engineer or appraisal delegate requests a document type."""
    if request.method != 'POST':
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    loan_request = _get_loan_for_document_worker(request.user, loan_request_id)
    doc_type_id = request.POST.get('document_type_id')
    if not doc_type_id:
        messages.warning(request, _('Please select a document type.'))
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    from .document_checklist import checklist_for_loan, checklist_type_ids

    try:
        doc_type = LoanApplicationDocumentType.objects.get(pk=doc_type_id)
    except LoanApplicationDocumentType.DoesNotExist:
        messages.warning(request, _('Invalid document type.'))
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    allowed = checklist_type_ids(checklist_for_loan(loan_request))
    if doc_type.id not in allowed:
        messages.warning(
            request,
            _('That document type is not on this loan type’s checklist.'),
        )
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    LoanDocumentRequest.objects.update_or_create(
        loan_request=loan_request,
        document_type=doc_type,
        defaults={'requested_by': request.user, 'requested_at': timezone.now()},
    )
    from .services.document_notifications import notify_document_requested

    notify_document_requested(loan_request, doc_type, request.user)
    messages.success(
        request,
        _('Request for "%(name)s" recorded. Branch manager or covering officer can upload it.') % {'name': doc_type.name},
    )
    return redirect('loan_request_detail', loan_request_id=loan_request_id)


@login_required
@user_passes_test(_user_can_work_loan_documents)
def proceed_to_collateral(request, loan_request_id):
    """Assigned LO/engineer or appraisal delegate marks documents reviewed → collateral."""
    if request.method != 'POST':
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    loan_request = _get_loan_for_document_worker(request.user, loan_request_id)
    from .services.document_auth import loan_documents_collateral_readiness

    if not loan_request.processing_fee_satisfied():
        messages.error(
            request,
            _('Collect the %(processing_fee_amount)s ETB processing fee through Ado Pay (or have the branch manager waive it) before collateral.') % {'processing_fee_amount': loan_request.processing_fee_amount},
        )
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    readiness = loan_documents_collateral_readiness(loan_request)
    if not readiness['ready']:
        if readiness['missing_required']:
            messages.error(request, _('Missing required documents: %(missing_required)s.') % {'missing_required': ", ".join(readiness["missing_required"])})
        if readiness['not_authenticated']:
            messages.error(
                request,
                _('These required documents are not verified yet: %(not_authenticated)s.') % {'not_authenticated': ", ".join(readiness["not_authenticated"])},
            )
        if readiness['rejected']:
            messages.error(request, _('Rejected documents must be replaced: %(rejected)s.') % {'rejected': ", ".join(readiness["rejected"])})
        if readiness['pending_review']:
            messages.error(
                request,
                _('Documents still pending review: %(pending_review)s.') % {'pending_review': ", ".join(readiness["pending_review"])},
            )
        if not any([
            readiness['missing_required'],
            readiness['not_authenticated'],
            readiness['rejected'],
            readiness['pending_review'],
        ]):
            messages.error(request, _('Document authentication requirements are not met.'))
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    loan_request.documents_reviewed_at = timezone.now()
    loan_request.documents_reviewed_by = request.user
    loan_request.save(update_fields=['documents_reviewed_at', 'documents_reviewed_by'])
    messages.success(request, _('Documents reviewed. You can now proceed to collateral estimation.'))
    return redirect('loan_request_detail', loan_request_id=loan_request_id)


@login_required
@user_passes_test(_user_can_work_loan_documents)
def authenticate_loan_document(request, loan_request_id, document_id):
    """LO / engineer / appraisal delegate: verify or reject document authenticity."""
    if request.method != 'POST':
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    loan_request = _get_loan_for_document_worker(request.user, loan_request_id)
    doc = get_object_or_404(LoanRequestDocument, pk=document_id, loan_request=loan_request)
    action = request.POST.get('auth_action', '').strip()
    notes = request.POST.get('auth_notes', '').strip()
    verdict = request.POST.get('auth_verdict', '').strip()

    from .models import LoanRequestDocument as LRD
    from .services.document_notifications import (
        notify_document_rejected,
        notify_document_verified,
        notify_document_needs_review,
        notify_document_uploaded,
    )

    if action == 'verify':
        doc.auth_status = LRD.AUTH_VERIFIED
        doc.auth_verdict = verdict or LRD.VERDICT_AUTHENTIC
        doc.auth_notes = notes
        doc.authenticated_by = request.user
        doc.authenticated_at = timezone.now()
        doc.save()
        notify_document_verified(doc, request.user)
        messages.success(request, _('"%(name)s" marked as verified.') % {'name': doc.document_type.name})
    elif action == 'reject':
        doc.auth_status = LRD.AUTH_REJECTED
        doc.auth_verdict = verdict or LRD.VERDICT_NOT_AUTHENTIC
        doc.auth_notes = notes
        doc.authenticated_by = request.user
        doc.authenticated_at = timezone.now()
        doc.save()
        notify_document_rejected(doc, request.user)
        if doc.auth_verdict == LRD.VERDICT_SUSPICIOUS:
            try:
                from loans.compliance.case_engine import maybe_open_document_case
                case = maybe_open_document_case(
                    doc, suspicious=True, opened_by=request.user,
                )
                if case:
                    messages.info(request, _('Fraud case %(case_number)s opened for investigation.') % {'case_number': case.case_number})
            except Exception:
                pass
        messages.warning(request, _('"%(name)s" rejected.') % {'name': doc.document_type.name})
    elif action == 'requeue':
        try:
            from .services.document_auth import run_automated_document_checks
            from .services.document_extraction_defaults import sync_sheet1_from_documents
            run_automated_document_checks(doc)
            doc.refresh_from_db()
            sync_sheet1_from_documents(loan_request, only_empty=True)
            if doc.auth_status == LRD.AUTH_NEEDS_REVIEW:
                notify_document_needs_review(doc)
            else:
                notify_document_uploaded(doc)
            messages.info(
                request,
                _('Automated checks re-run for "%(name)s" and Sheet 1 re-synced from documents.') % {'name': doc.document_type.name},
            )
        except Exception as exc:
            messages.error(request, _('Could not re-run checks: %(exc)s') % {'exc': exc})
    else:
        messages.warning(request, _('Unknown action.'))
    return redirect('loan_request_detail', loan_request_id=loan_request_id)


@login_required
@user_passes_test(_user_can_work_appraisal)
def loan_appraisal_steps(request):
    """Loan officers only: static clickable steps from Cashflow based MSME loan appraisal tool (V1.8.3). Presentation only."""
    return render(request, 'loans/loan_appraisal_steps.html')


def _sheet2_scoring_context(appraisal):
    """Excel scoring tables and the current result for the live Sheet 2 total."""
    result = qualitative_assessment(appraisal)
    return {
        'qual_score_map_json': json.dumps(qualitative_score_map_for_js()),
        'qual_factor_max_json': json.dumps({
            key: float(factor_max_points(key)) for key in QUALITATIVE_RATING_CHOICES_BY_FACTOR
        }),
        'credit_status_points_json': json.dumps(credit_status_points_for_js()),
        'qual_factor_weight': float(DEFAULT_FACTOR_WEIGHT),
        'qual_result': result,
        'qual_threshold': float(result['threshold']),
        'qual_credit_max': float(CREDIT_HISTORY_MAX),
    }


def _ensure_qualitative_factors(appraisal):
    """Seed mode-specific qualitative factor rows (MSME or Corporate Sheet 2)."""
    from .appraisal_mode import ensure_appraisal_mode, qualitative_factor_keys_for_mode

    mode = ensure_appraisal_mode(appraisal, appraisal.loan_request)
    expected = qualitative_factor_keys_for_mode(mode)
    expected_keys = {k for k, _x in expected}
    # Drop factors that belong to the other mode
    appraisal.qualitative_factors.exclude(factor_key__in=expected_keys).delete()
    existing_keys = set(appraisal.qualitative_factors.values_list('factor_key', flat=True))
    for order, (key, name) in enumerate(expected):
        if key not in existing_keys:
            AppraisalQualitativeFactor.objects.create(
                appraisal=appraisal,
                factor_key=key,
                factor_name=name,
                display_order=order,
            )
        else:
            AppraisalQualitativeFactor.objects.filter(
                appraisal=appraisal, factor_key=key,
            ).update(factor_name=name, display_order=order)


def _ensure_es_checklist_items(appraisal):
    """Seed 21 E&S checklist rows from ES_CHECKLIST_STRUCTURE."""
    existing = set(appraisal.es_checklist_items.values_list('item_key', flat=True))
    order = 0
    for section_key, section_label, rows in ES_CHECKLIST_STRUCTURE:
        for item_key, question in rows:
            order += 1
            if item_key in existing:
                continue
            AppraisalESChecklistItem.objects.create(
                appraisal=appraisal,
                section_key=section_key,
                section_label=section_label,
                item_key=item_key,
                question_text=question,
                display_order=order,
            )


def _es_checklist_groups(appraisal):
    """Group checklist items for Sheet 4 template."""
    groups = []
    by_section = {}
    for item in appraisal.es_checklist_items.all().order_by('display_order', 'id'):
        by_section.setdefault(item.section_key, {
            'section_key': item.section_key,
            'section_label': item.section_label,
            'items': [],
        })
        by_section[item.section_key]['items'].append(item)
    for section_key, _label, _rows in ES_CHECKLIST_STRUCTURE:
        if section_key in by_section:
            groups.append(by_section[section_key])
    return groups


APPRAISAL_STEPS = [
    (1, gettext_noop('Basic Info & loan request')),
    (2, gettext_noop('Business & character assessment')),
    (3, gettext_noop('Cashflow analysis')),
    (4, gettext_noop('E&S assessment')),
    (5, gettext_noop('Collateral worksheet')),
    (6, gettext_noop('Summary & decision')),
    (7, gettext_noop('Repayment schedule (optional)')),
]
TOTAL_APPRAISAL_STEPS = len(APPRAISAL_STEPS)


def _try_finish_appraisal(request, loan_request, appraisal, basic_info, policy):
    """
    Mark appraisal complete after Sheets 1–6 gates pass.
    Auto-generates Sheet 7 schedule if missing (optional pack support).
    Returns (ok: bool, error_message: str|None).
    """
    blocks, _w = evaluate_analysis_gates(appraisal, basic_info)
    if policy.require_sheets_complete_before_finish:
        status = get_appraisal_sheet_status(loan_request, appraisal, basic_info)
        sheet_blocks = sheets_blocking_completion(status, max_step=6)
        if sheet_blocks:
            return False, 'Cannot finish: ' + '; '.join(sheet_blocks[:3])
    if blocks:
        return False, 'Cannot finish while hard blocks remain: ' + '; '.join(blocks[:3])
    if not appraisal.amortization_entries.exists():
        from loans.repayment_schedule import ScheduleTermError

        try:
            _generate_amortization_schedule(appraisal, basic_info, loan_request)
        except ScheduleTermError as exc:
            return False, f'Cannot finish: {exc}'
    persist_credit_scorecard(appraisal)
    persist_feature_snapshot(loan_request, appraisal=appraisal, basic_info=basic_info)
    loan_request.appraisal_completed_at = timezone.now()
    loan_request.save(update_fields=['appraisal_completed_at'])
    return True, None


def _try_submit_to_committee(request, loan_request, notes=''):
    """Submit finished appraisal to committee. Returns (ok, error_list)."""
    check = officer_can_submit_to_committee(loan_request)
    if not check['ok']:
        return False, check['errors']
    loan_request.submitted_to_committee_at = timezone.now()
    loan_request.submitted_to_committee_by = request.user
    loan_request.committee_submission_notes = (notes or '').strip()
    loan_request.save(
        update_fields=[
            'submitted_to_committee_at',
            'submitted_to_committee_by',
            'committee_submission_notes',
        ]
    )
    start_approval_workflow(loan_request)
    return True, []


@login_required
@user_passes_test(_user_can_work_appraisal)
def loan_appraisal_edit(request, loan_request_id):
    """Redirect to step-based appraisal (step 1)."""
    return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=1)


logger = logging.getLogger(__name__)


def _wants_json(request):
    """True for the in-page fetch calls (they send X-Requested-With)."""
    return request.headers.get('x-requested-with') == 'XMLHttpRequest'


@login_required
@user_passes_test(_user_can_work_appraisal)
def loan_appraisal_step(request, loan_request_id, step):
    """Sheet view, plus "Save draft": save the sheet and stay on it.

    Each sheet's normal save moves on to the next sheet. The draft button
    (name="save_draft") posts the same form; when that save succeeds and
    would move on, stay here instead so the officer can keep working and see
    the computed results.
    """
    response = _loan_appraisal_step_view(request, loan_request_id, step)
    if (
        request.method == 'POST'
        and request.POST.get('save_draft')
        and response.status_code == 302
        and response.url == reverse('loan_appraisal_step', args=[loan_request_id, step + 1])
    ):
        messages.info(request, _('Draft saved. You can carry on with this sheet or come back later.'))
        return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=step)
    return response


def _loan_appraisal_step_view(request, loan_request_id, step):
    """
    Page-based loan appraisal: one sheet per step (1–7).
    GET: show that step's form. POST: save and redirect to next step (or stay on error).
    """
    if step < 1 or step > TOTAL_APPRAISAL_STEPS:
        return redirect('loan_appraisal_edit', loan_request_id=loan_request_id)

    loan_request = _get_loan_for_officer(request.user, loan_request_id)
    basic_info, _x = LoanRequestBasicInfo.objects.get_or_create(loan_request=loan_request)
    from .appraisal_mode import (
        MODE_CORPORATE, ensure_appraisal_mode, is_corporate, mode_label, resolve_appraisal_mode,
    )
    category_mode = resolve_appraisal_mode(loan_request)
    appraisal, created = LoanAppraisal.objects.get_or_create(
        loan_request=loan_request,
        defaults={'created_by': request.user, 'appraisal_mode': category_mode},
    )
    if not created:
        ensure_appraisal_mode(appraisal, loan_request)
    else:
        appraisal.appraisal_mode = category_mode
        appraisal.save(update_fields=['appraisal_mode', 'updated_at'])
    _ensure_qualitative_factors(appraisal)
    _ensure_es_checklist_items(appraisal)

    CreditHistoryFormSet = get_credit_history_formset()
    QualitativeFormSet = get_qualitative_factors_formset()
    PurposeLineFormSet = get_purpose_line_formset()
    ESFormSet = get_es_checklist_formset()
    TradeItemFormSet = get_trade_item_formset()

    def _trade_formsets(data=None):
        """Sheet 3 sales and purchase item tables (one model, split by kind)."""
        return tuple(
            TradeItemFormSet(
                data, instance=appraisal, prefix=kind,
                queryset=AppraisalTradeItem.objects.filter(appraisal=appraisal, kind=kind)
                if appraisal.pk else AppraisalTradeItem.objects.none(),
            )
            for kind in (AppraisalTradeItem.KIND_SALE, AppraisalTradeItem.KIND_PURCHASE)
        )

    def _kept_items(formset):
        return [
            f.cleaned_data for f in formset.forms
            if f.cleaned_data and not f.cleaned_data.get('DELETE')
        ]

    def _save_trade_items(formset, kind):
        for item in formset.save(commit=False):
            item.kind = kind
            item.save()
        for item in formset.deleted_objects:
            item.delete()
    RiskFormSet = get_risk_mitigation_formset()
    CondFormSet = get_conditions_formset()
    policy = get_loan_analysis_policy()
    ppy = payments_per_year_from_repayment_frequency(basic_info.repayment_frequency)

    corp = is_corporate(loan_request, appraisal)
    steps = [(n, _(title)) for n, title in APPRAISAL_STEPS]
    if corp:
        steps[1] = (2, 'Governance & character')
        steps[2] = (3, 'Financial statements & cashflow')

    sheet_status = get_appraisal_sheet_status(loan_request, appraisal, basic_info)
    lock_state = get_appraisal_lock_state(loan_request)
    common_ctx = {
        'loan_request': loan_request,
        'appraisal': appraisal,
        'basic_info': basic_info,
        'appraisal_mode': appraisal.appraisal_mode or category_mode,
        'is_corporate': corp,
        'mode_label': mode_label(appraisal.appraisal_mode or category_mode),
        'step': step,
        'total_steps': TOTAL_APPRAISAL_STEPS,
        'steps': steps,
        'step_title': steps[step - 1][1],
        'loan_analysis_policy': policy,
        'payments_per_year': ppy,
        'sheet_status_list': sorted(sheet_status.items()),
        'current_sheet_status': sheet_status.get(step),
        'officer_checklist': officer_checklist_for_mode(appraisal.appraisal_mode or category_mode),
        'appraisal_locked': lock_state['locked'],
        'appraisal_lock_reason': lock_state['reason'],
        'appraisal_lock_code': lock_state['code'],
    }

    # Sheets go in order: a later sheet opens once every earlier one is complete.
    # Read-only (locked) appraisals can be browsed freely.
    in_order = getattr(policy, 'require_sheets_in_order', True) and not lock_state['locked']
    max_open_step = furthest_open_sheet(sheet_status, TOTAL_APPRAISAL_STEPS) if in_order else TOTAL_APPRAISAL_STEPS
    common_ctx['max_open_step'] = max_open_step
    if step > max_open_step:
        gap = sheet_status.get(max_open_step) or {}
        missing = ', '.join((gap.get('missing') or [])[:4])
        msg = _('Complete Sheet %(n)s first — sheets are filled in order.') % {'n': max_open_step} + (
            ' ' + _('Still needed: %(missing)s.') % {'missing': missing} if missing else ''
        )
        if _wants_json(request):
            return JsonResponse({'ok': False, 'error': msg, 'redirect_step': max_open_step}, status=409)
        messages.warning(request, msg)
        return redirect('loan_appraisal_step', loan_request_id=loan_request.id, step=max_open_step)

    # Finalized appraisal / in committee / decided — read-only (POST blocked).
    if request.method == 'POST' and lock_state['locked'] and _wants_json(request):
        return JsonResponse({
            'ok': False,
            'message': lock_state['reason'] or 'This appraisal is locked and cannot be edited.',
        }, status=403)
    if request.method == 'POST' and lock_state['locked']:
        messages.error(
            request,
            lock_state['reason'] or 'This appraisal is locked and cannot be edited.',
        )
        return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=step)

    def _step1_ctx(**extra):
        return {
            **common_ctx,
            'basic_form': extra.pop('basic_form', None) or LoanRequestBasicInfoForm(instance=basic_info),
            'purpose_formset': extra.pop('purpose_formset', None) or PurposeLineFormSet(
                instance=basic_info, prefix='purpose',
            ),
            'field_sources': dict(basic_info.field_sources or {}),
            'sheet1_checks': build_sheet1_checks(basic_info, loan_request),
            'banking_conflicts': extra.pop('banking_conflicts', []),
            'document_conflicts': extra.pop('document_conflicts', []),
            **extra,
        }

    def _step6_context(form=None, risk_formset=None, cond_formset=None):
        from .ci_decision import build_application_decision

        card = build_credit_scorecard(appraisal)
        blocks, warnings = evaluate_analysis_gates(appraisal, basic_info)
        assist = build_analysis_assist(appraisal, basic_info)
        return {
            **common_ctx,
            'form': form or AppraisalSummaryForm(instance=appraisal),
            'risk_formset': risk_formset or RiskFormSet(instance=appraisal, prefix='risk'),
            'cond_formset': cond_formset or CondFormSet(instance=appraisal, prefix='cond'),
            'scorecard': card,
            'analysis_blocks': blocks,
            'analysis_warnings': warnings,
            'analysis_assist': assist,
            'decision_card': build_application_decision(loan_request, appraisal, basic_info),
            # The Excel decision sheet is the MSME workbook; corporate has none.
            'excel_decision': (
                None if appraisal.appraisal_mode == 'corporate'
                else build_excel_decision(appraisal, basic_info)
            ),
        }

    if request.method == 'POST':
        if step == 1 and request.POST.get('banking_lookup'):
            from .services.appraisal_prefill import lookup_and_apply_banking

            cid = (request.POST.get('customer_number') or '').strip()
            banking = lookup_and_apply_banking(
                loan_request, customer_number=cid or None, only_empty=True,
            )
            loan_request.refresh_from_db()
            basic_info.refresh_from_db()
            if banking.get('error'):
                messages.warning(request, banking['error'])
            elif banking.get('applied'):
                provider = banking.get('provider') or 'banking'
                src_note = {
                    'decsi_party': 'live',
                    'mock_fallback': 'mock — live failed',
                    'mock': 'demo mock',
                }.get(provider, provider)
                messages.success(
                    request,
                    _('Core banking filled %(applied)s field(s) (%(src_note)s).') % {'applied': len(banking["applied"]), 'src_note': src_note},
                )
                if provider == 'mock_fallback':
                    messages.warning(
                        request,
                        _('Live API failed; Sheet 1 was filled from mock data. Confirm values before appraisal.'),
                    )
            if banking.get('conflicts'):
                messages.info(
                    request,
                    _('%(conflicts)s field(s) differ from core banking — review and accept below.') % {'conflicts': len(banking["conflicts"])},
                )
            elif not banking.get('error') and not banking.get('applied'):
                messages.info(request, _('Core banking profile matched; no empty fields to fill.'))
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                banking_conflicts=banking.get('conflicts') or [],
                banking_profile=banking.get('profile'),
            ))

        if step == 1 and request.POST.get('fayda_lookup'):
            from .services.appraisal_prefill import lookup_and_apply_fayda

            fin = (request.POST.get('fayda_fin') or '').strip()
            otp = (request.POST.get('fayda_otp') or '').strip()
            fayda = lookup_and_apply_fayda(
                loan_request, fin=fin or None, otp=otp, only_empty=True,
            )
            loan_request.refresh_from_db()
            basic_info.refresh_from_db()
            if fayda.get('otp_required') and fayda.get('otp_sent'):
                extra = fayda.get('demo_otp')
                messages.info(
                    request,
                    fayda.get('message') or 'OTP sent to the Fayda-registered mobile.',
                )
            elif fayda.get('error'):
                messages.warning(request, fayda['error'])
            elif fayda.get('applied'):
                messages.success(
                    request,
                    _('Fayda National ID filled %(applied)s field(s).') % {'applied': len(fayda["applied"])},
                )
            if fayda.get('conflicts'):
                messages.info(
                    request,
                    _('%(conflicts)s field(s) differ from Fayda — review and accept below.') % {'conflicts': len(fayda["conflicts"])},
                )
            elif not fayda.get('error') and not fayda.get('applied') and not fayda.get('otp_required'):
                messages.info(request, _('Fayda identity matched; no empty fields to fill.'))
            cmp = (fayda.get('cbs_compare') or {})
            if cmp.get('match') is False:
                messages.warning(request, cmp.get('summary') or 'Fayda and core banking differ.')
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                fayda_conflicts=fayda.get('conflicts') or [],
                fayda_profile=fayda.get('profile'),
                fayda_otp_pending=bool(fayda.get('otp_required')),
                fayda_cbs_compare=cmp,
            ))

        if step == 1 and request.POST.get('accept_fayda'):
            from .services.appraisal_prefill import lookup_and_apply_fayda

            accept_fields = request.POST.getlist('accept_fayda_field')
            if request.POST.get('accept_all_fayda'):
                accept_fields = request.POST.getlist('all_fayda_conflict_field') or accept_fields
            fayda = lookup_and_apply_fayda(
                loan_request,
                fin=(request.POST.get('fayda_fin') or loan_request.fayda_fin or None),
                otp=(request.POST.get('fayda_otp') or ''),
                only_empty=True,
                accept_fields=accept_fields,
            )
            loan_request.refresh_from_db()
            basic_info.refresh_from_db()
            n = len(fayda.get('applied') or [])
            if n:
                messages.success(request, _('Accepted %(n)s Fayda value(s).') % {'n': n})
            else:
                messages.info(request, _('No Fayda fields accepted.'))
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                fayda_conflicts=fayda.get('conflicts') or [],
                fayda_profile=fayda.get('profile'),
                fayda_cbs_compare=fayda.get('cbs_compare') or {},
            ))

        if step == 1 and request.POST.get('accept_banking'):
            from .services.appraisal_prefill import lookup_and_apply_banking

            accept_fields = request.POST.getlist('accept_field')
            if request.POST.get('accept_all_banking'):
                accept_fields = request.POST.getlist('all_conflict_field') or accept_fields
            banking = lookup_and_apply_banking(
                loan_request,
                customer_number=(request.POST.get('customer_number') or loan_request.customer_number or None),
                only_empty=True,
                accept_fields=accept_fields,
            )
            loan_request.refresh_from_db()
            basic_info.refresh_from_db()
            n = len(banking.get('applied') or [])
            if n:
                messages.success(request, _('Accepted %(n)s core banking value(s).') % {'n': n})
            else:
                messages.info(request, _('No banking fields accepted.'))
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                banking_conflicts=banking.get('conflicts') or [],
                banking_profile=banking.get('profile'),
            ))

        if step == 1 and request.POST.get('import_documents'):
            from .services.appraisal_prefill import reimport_sheet1_from_documents

            prefill_report = reimport_sheet1_from_documents(loan_request, only_empty=True)
            n = prefill_report.get('total_fields', 0)
            doc_conflicts = prefill_report.get('conflicts') or []
            if n:
                messages.success(request, _('Re-imported %(n)s Sheet 1 field(s) from documents.') % {'n': n})
            elif doc_conflicts:
                messages.info(
                    request,
                    _('%(doc_conflicts)s document field(s) differ from Sheet 1 — review and accept below.') % {'doc_conflicts': len(doc_conflicts)},
                )
            else:
                messages.info(
                    request,
                    _('No new document fields to import — existing values kept, or documents have no extractable data.'),
                )
            basic_info.refresh_from_db()
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                prefill_report=prefill_report,
                document_conflicts=doc_conflicts,
            ))

        if step == 1 and request.POST.get('accept_documents'):
            from .services.appraisal_prefill import reimport_sheet1_from_documents

            accept_fields = request.POST.getlist('accept_doc_field')
            if request.POST.get('accept_all_documents'):
                accept_fields = request.POST.getlist('all_doc_conflict_field') or accept_fields
            prefill_report = reimport_sheet1_from_documents(
                loan_request, only_empty=True, accept_fields=accept_fields,
            )
            basic_info.refresh_from_db()
            n = prefill_report.get('total_fields', 0)
            if n:
                messages.success(request, _('Accepted %(n)s document value(s).') % {'n': n})
            else:
                messages.info(request, _('No document fields accepted.'))
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                prefill_report=prefill_report,
                document_conflicts=prefill_report.get('conflicts') or [],
            ))

        if step == 1 and request.POST.get('import_sources'):
            from .services.appraisal_prefill import sync_appraisal_from_sources

            prefill_report = sync_appraisal_from_sources(loan_request, only_empty=True)
            n = prefill_report.get('total_fields', 0)
            if n:
                messages.success(request, _('Imported %(n)s field(s) from banking, registration, documents, and collateral.') % {'n': n})
            else:
                messages.info(request, _('No new fields to import — existing data kept, or sources are empty.'))
            basic_info.refresh_from_db()
            appraisal.refresh_from_db()
            loan_request.refresh_from_db()
            common_ctx['loan_request'] = loan_request
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                prefill_report=prefill_report,
                banking_conflicts=prefill_report.get('conflicts') or [],
                document_conflicts=prefill_report.get('document_conflicts') or [],
                banking_profile=(prefill_report.get('banking') or {}).get('profile'),
            ))

        if step == 1:
            from .appraisal_mode import is_corporate as _is_corporate
            basic_form = LoanRequestBasicInfoForm(request.POST, instance=basic_info)
            purpose_formset = PurposeLineFormSet(request.POST, instance=basic_info, prefix='purpose')
            corp = _is_corporate(loan_request, appraisal)
            purpose_ok = True if corp else purpose_formset.is_valid()
            if basic_form.is_valid() and purpose_ok:
                basic_form.save()
                if not corp:
                    purpose_formset.save()
                    for warning in build_sheet1_checks(basic_info, loan_request)['warnings']:
                        messages.warning(request, _('Sheet 1: %(warning)s') % {'warning': warning})
                messages.success(request, _('Sheet 1 saved.'))
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=2)
            return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
                basic_form=basic_form,
                purpose_formset=purpose_formset,
            ))

        if step == 2:
            if request.POST.get('refresh_banking'):
                from .services.banking_transactions import refresh_appraisal_banking
                ok = False
                if not (loan_request.customer_number or '').strip():
                    text = 'Set a core banking customer number on the loan / Sheet 1 before refreshing transactions.'
                else:
                    try:
                        metrics = refresh_appraisal_banking(appraisal, loan_request)
                    except Exception:
                        logger.exception('Banking refresh failed for loan %s', loan_request.pk)
                        text = 'Core banking did not answer. Try again in a moment.'
                    else:
                        ok = True
                        text = (
                            f'Banking metrics refreshed ({metrics.get("provider")}: '
                            f'{metrics.get("tx_count", 0)} txs, '
                            f'avg credit {metrics.get("avg_monthly_credit")}).'
                        )
                if _wants_json(request):
                    # The button refreshes only its section; unsaved edits on the sheet stay.
                    html = render_to_string('loans/_appraisal_banking_figures.html', {
                        'banking_behavior': appraisal.banking_behavior or {},
                        'appraisal': appraisal,
                    }, request=request)
                    return JsonResponse({'ok': ok, 'message': text, 'html': html})
                (messages.success if ok else messages.warning)(request, text)
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=2)
            form = AppraisalSheet2Form(request.POST, instance=appraisal)
            credit_formset = CreditHistoryFormSet(request.POST, instance=appraisal, prefix='credit')
            qual_formset = QualitativeFormSet(request.POST, instance=appraisal, prefix='qual')
            if form.is_valid() and credit_formset.is_valid() and qual_formset.is_valid():
                form.save()
                credit_formset.save()
                qual_formset.save()
                total, passed = update_appraisal_qualitative_totals(appraisal)
                if passed:
                    messages.success(request, _('Sheet 2 saved. Character score %(total)s/100: passed.') % {'total': total})
                else:
                    result = qualitative_assessment(appraisal)
                    messages.warning(
                        request,
                        f'Sheet 2 saved. Character score {total}/100: not passed. '
                        + ' '.join(result['reasons']),
                    )
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=3)
            return render(request, 'loans/loan_appraisal_step2.html', {
                **common_ctx,
                'form': form,
                'credit_formset': credit_formset,
                'qual_formset': qual_formset,
                **_sheet2_scoring_context(appraisal),
                'banking_behavior': appraisal.banking_behavior or {},
            })

        if step == 3:
            # Corporate Sheet 3 has no item tables; leave the saved items as they are.
            posted_items = 'sale-TOTAL_FORMS' in request.POST and 'purchase-TOTAL_FORMS' in request.POST
            sale_fs, purchase_fs = _trade_formsets(request.POST if posted_items else None)
            items_ok = (sale_fs.is_valid() and purchase_fs.is_valid()) if posted_items else True
            form = AppraisalSheet3Form(
                request.POST, instance=appraisal, basic_info=basic_info,
                trade_items=(_kept_items(sale_fs), _kept_items(purchase_fs)) if posted_items and items_ok else None,
            )
            if form.is_valid() and items_ok:
                if posted_items:
                    _save_trade_items(sale_fs, AppraisalTradeItem.KIND_SALE)
                    _save_trade_items(purchase_fs, AppraisalTradeItem.KIND_PURCHASE)
                obj = form.save(commit=False)
                if request.POST.get('seed_monthly_grid'):
                    sales = obj.cf_monthly_sales or obj.monthly_business_income
                    expenses = obj.monthly_business_expenses
                    obj.monthly_cashflow_grid = seed_monthly_grid_from_averages(sales, expenses)
                    obj.save()
                    messages.success(request, _('12-month grid seeded from monthly averages. Adjust seasonality then save.'))
                    return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=3)
                obj.monthly_cashflow_grid = parse_monthly_cashflow_grid_from_post(request.POST)
                obj.save()
                messages.success(request, _('Sheet 3 saved (cashflow, DSCR, capacity, BS ratios, 12-month grid).'))
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=4)
            annotate_item_forms(sale_fs, appraisal, AppraisalTradeItem.KIND_SALE)
            annotate_item_forms(purchase_fs, appraisal, AppraisalTradeItem.KIND_PURCHASE)
            return render(request, 'loans/loan_appraisal_step3.html', {
                **common_ctx, 'form': form,
                'monthly_grid': parse_monthly_cashflow_grid_from_post(request.POST),
                'sale_formset': sale_fs, 'purchase_formset': purchase_fs,
                'buildup': form.buildup or buildup_for_appraisal(appraisal),
                'projection_ctx': build_projection(appraisal, basic_info),
            })

        if step == 4:
            form = AppraisalESForm(request.POST, instance=appraisal, officer=request.user)
            es_formset = ESFormSet(request.POST, instance=appraisal, prefix='es')
            if form.is_valid() and es_formset.is_valid():
                obj = form.save(commit=False)
                # Loan officer owns E&S screening / check / confirmation on Sheet 4
                for attr in ('es_screened_by', 'es_checked_by', 'es_approved_by'):
                    if not getattr(obj, f'{attr}_id', None):
                        setattr(obj, attr, request.user)
                if not obj.es_assessment_date:
                    obj.es_assessment_date = timezone.localdate()
                obj.save()
                es_formset.save()
                shares = es_answer_shares(obj)
                # Excel Sheet 4 D38: the checklist sets the eligibility when the officer has not.
                defaults = []
                if not obj.es_eligibility_decision and shares['eligibility']:
                    obj.es_eligibility_decision = shares['eligibility']
                    defaults.append('es_eligibility_decision')
                if not obj.es_risk_category and shares['risk_category']:
                    obj.es_risk_category = shares['risk_category']
                    defaults.append('es_risk_category')
                if defaults:
                    obj.save(update_fields=defaults + ['updated_at'])
                messages.success(
                    request,
                    _('Sheet 4 (E&S) saved — loan officer screening complete. Credit committee will sign on the committee pack when submitted.'),
                )
                override = es_override_warning(obj, shares)
                if override:
                    messages.warning(request, override)
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=5)
            return render(request, 'loans/loan_appraisal_step4.html', {
                **common_ctx,
                'form': form,
                'es_formset': es_formset,
                'es_checklist_groups': _group_es_formset(es_formset),
                **_sheet4_result_context(appraisal),
            })

        if step == 5:
            form = AppraisalCollateralForm(request.POST, instance=appraisal)
            if form.is_valid():
                obj = form.save()
                ws = apply_collateral_worksheet(obj, basic_info)
                if ws['coverage'] is not None:
                    messages.success(
                        request,
                        _('Sheet 5 (Collateral) saved. Coverage %(coverage)s of loan plus interest (%(below)s the 0.80 norm).') % {'coverage': format(ws['coverage'], '.2f'), 'below': 'meets' if ws['ok'] else 'below'},
                    )
                else:
                    messages.success(request, _('Sheet 5 (Collateral) saved.'))
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=6)
            return render(request, 'loans/loan_appraisal_step5.html', {
                **common_ctx, 'form': form,
                'worksheet': build_collateral_worksheet(appraisal, basic_info),
            })

        if step == 6:
            form = AppraisalSummaryForm(request.POST, instance=appraisal)
            risk_formset = RiskFormSet(request.POST, instance=appraisal, prefix='risk')
            cond_formset = CondFormSet(request.POST, instance=appraisal, prefix='cond')
            # Always allow saving Sheet 6 draft first. Hard blocks were previously checked
            # before save, which blocked entering recommendation/strengths/weaknesses
            # (those empty fields were themselves listed as hard blocks).
            if form.is_valid() and risk_formset.is_valid() and cond_formset.is_valid():
                obj = form.save(commit=False)
                if not obj.created_by_id:
                    obj.created_by = request.user
                obj.save()
                risk_formset.save()
                cond_formset.save()
                persist_credit_scorecard(appraisal)
                persist_excel_decision(appraisal, basic_info)
                appraisal.refresh_from_db()

                finishing = bool(
                    request.POST.get('finish_and_submit') or request.POST.get('finish_appraisal')
                )
                if finishing:
                    ok, err = _try_finish_appraisal(
                        request, loan_request, appraisal, basic_info, policy,
                    )
                    if not ok:
                        messages.error(request, err)
                        return render(
                            request, 'loans/loan_appraisal_step6.html',
                            _step6_context(form=form, risk_formset=risk_formset, cond_formset=cond_formset),
                        )
                    if request.POST.get('finish_and_submit'):
                        loan_request.refresh_from_db()
                        notes = request.POST.get('committee_submission_notes', '')
                        submitted, submit_errs = _try_submit_to_committee(
                            request, loan_request, notes=notes,
                        )
                        if submitted:
                            messages.success(
                                request,
                                _('Appraisal finished and submitted to the approval committee (branch → district → head office → management as configured).'),
                            )
                            return redirect('loan_request_detail', loan_request_id=loan_request_id)
                        messages.success(request, _('Appraisal finished.'))
                        for e in submit_errs:
                            messages.warning(request, e)
                        return redirect('loan_request_detail', loan_request_id=loan_request_id)
                    messages.success(
                        request,
                        _('Appraisal finished. Submit to the approval committee from the loan detail page (or use “Finish & submit to committee” next time).'),
                    )
                    return redirect('loan_request_detail', loan_request_id=loan_request_id)

                if request.POST.get('save_and_schedule'):
                    messages.success(
                        request,
                        _('Sheet 6 saved. Optional repayment schedule — generate if needed, then return to finish.'),
                    )
                    return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=7)

                messages.success(request, _('Sheet 6 saved. Credit scorecard updated.'))
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=6)
            return render(
                request, 'loans/loan_appraisal_step6.html',
                _step6_context(form=form, risk_formset=risk_formset, cond_formset=cond_formset),
            )

        if step == 7:
            if request.POST.get('generate_schedule'):
                from loans.repayment_schedule import ScheduleTermError

                try:
                    _generate_amortization_schedule(appraisal, basic_info, loan_request)
                except ScheduleTermError as exc:
                    messages.error(request, _('Schedule not generated. %(exc)s') % {'exc': exc})
                else:
                    messages.success(request, _('Repayment schedule generated.'))
                return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=7)
            if request.POST.get('finish') or request.POST.get('finish_and_submit'):
                ok, err = _try_finish_appraisal(
                    request, loan_request, appraisal, basic_info, policy,
                )
                if not ok:
                    messages.error(request, err)
                    return redirect(
                        'loan_appraisal_step',
                        loan_request_id=loan_request_id,
                        step=6 if 'hard blocks' in (err or '').lower() else 7,
                    )
                if request.POST.get('finish_and_submit'):
                    loan_request.refresh_from_db()
                    notes = request.POST.get('committee_submission_notes', '')
                    submitted, submit_errs = _try_submit_to_committee(request, loan_request, notes=notes)
                    if submitted:
                        messages.success(
                            request,
                            _('Appraisal finished and submitted to the approval committee.'),
                        )
                        return redirect('loan_request_detail', loan_request_id=loan_request_id)
                    messages.success(request, _('Appraisal finished.'))
                    for e in submit_errs:
                        messages.warning(request, e)
                    return redirect('loan_request_detail', loan_request_id=loan_request_id)
                messages.success(
                    request,
                    _('Appraisal complete. Submit to the approval committee from the loan detail page.'),
                )
                return redirect('loan_request_detail', loan_request_id=loan_request_id)
            return render(request, 'loans/loan_appraisal_step7.html', {
                **common_ctx,
                'scorecard': build_credit_scorecard(appraisal),
                'feature_snapshot': appraisal.feature_snapshot,
                'analysis_assist': build_analysis_assist(appraisal, basic_info),
            })

    # GET
    if step == 1:
        from .services.appraisal_prefill import sync_appraisal_from_sources

        prefill_report = sync_appraisal_from_sources(loan_request, only_empty=True)
        if (
            prefill_report.get('total_fields')
            or prefill_report.get('conflicts')
            or prefill_report.get('document_conflicts')
        ):
            basic_info.refresh_from_db()
            appraisal.refresh_from_db()
            loan_request.refresh_from_db()
            common_ctx['loan_request'] = loan_request
            sheet_status = get_appraisal_sheet_status(loan_request, appraisal, basic_info)
            common_ctx['sheet_status_list'] = sorted(sheet_status.items())
            common_ctx['current_sheet_status'] = sheet_status.get(step)
        return render(request, 'loans/loan_appraisal_step1.html', _step1_ctx(
            prefill_report=prefill_report,
            banking_conflicts=prefill_report.get('conflicts') or [],
            document_conflicts=prefill_report.get('document_conflicts') or [],
            banking_profile=(prefill_report.get('banking') or {}).get('profile'),
        ))
    if step == 2:
        # Keep earned scores in sync when ratings already exist (e.g. after seed / partial save).
        # A locked appraisal keeps the score it was decided on.
        if not lock_state['locked'] and appraisal.qualitative_factors.filter(
            rating__isnull=False,
        ).exclude(rating='').exists():
            update_appraisal_qualitative_totals(appraisal)
            appraisal.refresh_from_db()
        # Auto-pull banking metrics once when customer number exists and never refreshed.
        if (
            (loan_request.customer_number or '').strip()
            and not (appraisal.banking_behavior or {}).get('tx_count')
        ):
            try:
                from .services.banking_transactions import refresh_appraisal_banking
                refresh_appraisal_banking(appraisal, loan_request)
                appraisal.refresh_from_db()
            except Exception:
                pass
        form = AppraisalSheet2Form(instance=appraisal)
        credit_formset = CreditHistoryFormSet(instance=appraisal, prefix='credit')
        qual_formset = QualitativeFormSet(instance=appraisal, prefix='qual')
        return render(request, 'loans/loan_appraisal_step2.html', {
            **common_ctx,
            'form': form,
            'credit_formset': credit_formset,
            'qual_formset': qual_formset,
            **_sheet2_scoring_context(appraisal),
            'banking_behavior': appraisal.banking_behavior or {},
        })
    if step == 3:
        form = AppraisalSheet3Form(instance=appraisal, basic_info=basic_info)
        grid = appraisal.monthly_cashflow_grid or []
        if not grid:
            grid = [{'month': m, 'sales': None, 'expenses': None, 'net': None} for m in range(1, 13)]
        sale_fs, purchase_fs = _trade_formsets()
        annotate_item_forms(sale_fs, appraisal, AppraisalTradeItem.KIND_SALE)
        annotate_item_forms(purchase_fs, appraisal, AppraisalTradeItem.KIND_PURCHASE)
        return render(request, 'loans/loan_appraisal_step3.html', {
            **common_ctx, 'form': form, 'monthly_grid': grid,
            'sale_formset': sale_fs, 'purchase_formset': purchase_fs,
            'buildup': buildup_for_appraisal(appraisal),
            'projection_ctx': build_projection(appraisal, basic_info),
        })
    if step == 4:
        form = AppraisalESForm(instance=appraisal, officer=request.user)
        es_formset = ESFormSet(instance=appraisal, prefix='es')
        return render(request, 'loans/loan_appraisal_step4.html', {
            **common_ctx,
            'form': form,
            'es_formset': es_formset,
            'es_checklist_groups': _group_es_formset(es_formset),
            **_sheet4_result_context(appraisal),
        })
    if step == 5:
        from .services.appraisal_prefill import sync_collateral_to_appraisal

        collateral_prefill = sync_collateral_to_appraisal(loan_request, appraisal, only_empty=True)
        if collateral_prefill:
            appraisal.refresh_from_db()
        common_ctx['prefill_report'] = {'collateral': collateral_prefill}
        form = AppraisalCollateralForm(instance=appraisal)
        return render(request, 'loans/loan_appraisal_step5.html', {
            **common_ctx, 'form': form,
            'worksheet': build_collateral_worksheet(appraisal, basic_info),
        })
    if step == 6:
        return render(request, 'loans/loan_appraisal_step6.html', _step6_context())
    if step == 7:
        return render(request, 'loans/loan_appraisal_step7.html', {
            **common_ctx,
            'scorecard': build_credit_scorecard(appraisal),
            'feature_snapshot': appraisal.feature_snapshot,
            'analysis_assist': build_analysis_assist(appraisal, basic_info),
        })

    return redirect('loan_appraisal_edit', loan_request_id=loan_request_id)


def _sheet4_result_context(appraisal):
    """Excel Sheet 4 checklist result (rows 35-38) and the desired answer per question."""
    shares = es_answer_shares(appraisal)
    return {
        'es_result': shares,
        'es_desired_json': json.dumps(es_desired_answers()),
        'es_override_warning': es_override_warning(appraisal, shares),
        'es_eligibility_for_json': json.dumps(ES_ELIGIBILITY_FOR),
    }


def _group_es_formset(es_formset):
    """Attach forms to section groups for Sheet 4 template."""
    forms_by_key = {}
    desired = es_desired_answers()
    for f in es_formset.forms:
        key = f.instance.item_key or f.initial.get('item_key')
        if key:
            f.es_desired = desired.get(key)
            forms_by_key[key] = f
    groups = []
    for section_key, section_label, rows in ES_CHECKLIST_STRUCTURE:
        items = []
        for item_key, _q in rows:
            if item_key in forms_by_key:
                items.append(forms_by_key[item_key])
        if items:
            groups.append({
                'section_key': section_key,
                'section_label': section_label,
                'forms': items,
            })
    return groups


def _generate_amortization_schedule(appraisal, basic_info, loan_request):
    """Generate the repayment schedule from final terms and Sheet 1 repayment settings."""
    from loans.repayment_schedule import generate_schedule

    generate_schedule(appraisal, basic_info, loan_request)


@login_required
@user_passes_test(_user_can_assign_officer)
def assign_loan_officer(request, loan_request_id):
    from loans.delegation import assign_officer_scope_user, log_delegation_action
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    scope_user = assign_officer_scope_user(request.user)
    role = scope_user.role
    if role == 'branch_manager' and loan_request.branch_id != scope_user.branch_id:
        return redirect('view_loan_requests')
    if role == 'district_manager':
        loan_district = loan_request.district_id or getattr(loan_request.branch, 'district_id', None)
        if loan_district != scope_user.district_id:
            return redirect('view_loan_requests')
    if role == 'credit_head' and loan_request.origin_level != LoanRequest.ORIGIN_HEAD_OFFICE:
        messages.warning(request, _('Credit Head assigns officers on head-office Credit loans only.'))
        return redirect('view_loan_requests')
    if scope_user.id != request.user.id:
        log_delegation_action(
            actor=request.user, principal=scope_user, action='assign_officer_access',
            loan_request=loan_request,
        )
    if not loan_request.queue_approved:
        messages.warning(
            request,
            _('Assign a loan officer only after Branch Cooperative has approved the loan (head-office Credit loans are auto-approved for intake).'),
        )
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    if loan_request.status and loan_request.status.strip().lower() != 'approved':
        messages.warning(request, _('You can assign a loan officer only when the loan request status is Approved.'))
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    form_kwargs = {
        'branch': loan_request.branch,
        'district': loan_request.district or getattr(loan_request.branch, 'district', None),
        'credit_origin': loan_request.origin_level == LoanRequest.ORIGIN_HEAD_OFFICE,
    }
    form = AssignLoanOfficerForm(**form_kwargs)
    if request.method == 'POST':
        form = AssignLoanOfficerForm(request.POST, **form_kwargs)
        if form.is_valid():
            loan_request.assigned_loan_officer = form.cleaned_data.get('assigned_loan_officer')
            loan_request.save(update_fields=['assigned_loan_officer'])
            messages.success(request, _('Assigned loan officer updated.'))
            return redirect('loan_request_detail', loan_request_id=loan_request.id)
    else:
        form = AssignLoanOfficerForm(
            initial={'assigned_loan_officer': loan_request.assigned_loan_officer},
            **form_kwargs,
        )
    return render(request, 'loans/assign_loan_officer.html', {'loan_request': loan_request, 'form': form})


@login_required
@user_passes_test(lambda u: u.role in ['branch_manager', 'admin', 'superadmin'])
def send_to_engineering_head(request, loan_request_id):
    """Branch manager sends approved loan to engineering head for collateral estimation (when mode is Engineering Team)."""
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if request.user.role == 'branch_manager' and loan_request.branch_id != request.user.branch_id:
        return redirect('view_loan_requests')
    if not allows_engineering_team():
        messages.warning(request, _('Collateral estimation is not using engineering team. Change config in Admin if needed.'))
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    if not loan_request.queue_approved:
        messages.warning(
            request,
            _('Send to engineering only after Branch Cooperative has approved the loan.'),
        )
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    if loan_request.status and loan_request.status.strip().lower() != 'approved':
        messages.warning(request, _('You can send to engineering only when the loan request status is Approved.'))
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    if request.method == 'POST':
        loan_request.sent_to_engineering_at = timezone.now()
        loan_request.save(update_fields=['sent_to_engineering_at'])
        messages.success(request, _('Loan sent to engineering head for collateral estimation.'))
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    return render(request, 'loans/send_to_engineering_head_confirm.html', {'loan_request': loan_request})


@login_required
@user_passes_test(lambda u: u.role in ['engineering_head', 'admin', 'superadmin'])
def loans_sent_for_collateral(request):
    """Engineering head: list loans sent for collateral (to assign engineer)."""
    if not allows_engineering_team():
        return redirect('view_loan_requests')
    qs = LoanRequest.objects.filter(
        sent_to_engineering_at__isnull=False
    ).filter(
        Q(queue_approved=True) | Q(status__iexact='Approved')
    ).select_related('branch', 'collateral', 'assigned_engineer').order_by('-sent_to_engineering_at')
    q = request.GET.get('q')
    if q:
        qs = qs.filter(
            Q(loan_request_id__icontains=q) | Q(applicant_name__icontains=q) | Q(applicant_name_en__icontains=q) | Q(phone_number__icontains=q)
        )
    from loans.pagination import page_querystring, paginate
    page_obj = paginate(request, qs)
    return render(request, 'loans/loans_sent_for_collateral.html', {
        'loan_requests': page_obj,
        'page_obj': page_obj,
        'query': q or '',
        'querystring': page_querystring(request),
    })


@login_required
@user_passes_test(lambda u: u.role in ['engineering_head', 'admin', 'superadmin'])
def assign_engineer(request, loan_request_id):
    """Engineering head assigns an engineer to a loan sent for collateral."""
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not loan_request.sent_to_engineering_at:
        messages.warning(request, _('This loan was not sent for collateral estimation.'))
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    if not allows_engineering_team():
        messages.warning(request, _('Collateral estimation is not using engineering team.'))
        return redirect('loan_request_detail', loan_request_id=loan_request.id)
    form = AssignEngineerForm()
    if request.method == 'POST':
        form = AssignEngineerForm(request.POST)
        if form.is_valid():
            loan_request.assigned_engineer = form.cleaned_data.get('assigned_engineer')
            loan_request.save(update_fields=['assigned_engineer'])
            if loan_request.assigned_engineer_id:
                from collateral.services.notifications import notify_collateral_assigned
                notify_collateral_assigned(loan_request, loan_request.assigned_engineer)
            messages.success(request, _('Assigned engineer updated.'))
            return redirect('loan_request_detail', loan_request_id=loan_request.id)
    else:
        form = AssignEngineerForm(initial={'assigned_engineer': loan_request.assigned_engineer})
    return render(request, 'loans/assign_engineer.html', {'loan_request': loan_request, 'form': form})


@login_required
@user_passes_test(lambda u: u.role == 'superadmin')
def collateral_estimation_config(request):
    """Superadmin only: set who performs collateral estimation (loan officer vs engineering team)."""
    config, _x = CollateralEstimationConfig.objects.get_or_create(defaults={'mode': CollateralEstimationConfig.MODE_LOAN_OFFICER})
    if request.method == 'POST':
        form = CollateralEstimationConfigForm(request.POST, instance=config)
        if form.is_valid():
            form.save()
            messages.success(request, _('Collateral estimation config saved.'))
            return redirect('collateral_estimation_config')
    else:
        form = CollateralEstimationConfigForm(instance=config)
    return render(request, 'loans/collateral_estimation_config.html', {'form': form, 'config': config})


@login_required
@user_passes_test(_user_is_cooperative_manager)
def loan_request_detail_operation_manager(request, loan_request_id):
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    return render(request, 'loans/loan_request_detail_operation_manager.html', {'loan_request': loan_request})

@login_required
@user_passes_test(_user_is_finance_manager)
def loan_request_detail_finance(request, loan_request_id):
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    return render(request, 'loans/loan_request_detail_finance.html', {'loan_request': loan_request})
#manager
@login_required
def loan_request_detail_manager(request, loan_request_id):
    from .committee_evidence import build_committee_vote_evidence

    loan_request = get_object_or_404(
        LoanRequest.objects.select_related('branch', 'collateral', 'assigned_loan_officer'),
        pk=loan_request_id,
    )
    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).select_related('created_by').first()
    basic_info = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    committee_tally = get_committee_tally(loan_request, current_user=request.user)
    vote_form = CommitteeVoteForm()
    if appraisal and appraisal.amount_approved:
        vote_form.fields['amount_supported'].initial = appraisal.amount_approved
    can_access = (
        getattr(request.user, 'is_superuser', False)
        or request.user.role in ('superadmin', 'admin')
        or user_can_view_committee_loan(request.user, loan_request)
        or committee_tally.get('can_vote')
    )
    if not can_access:
        messages.warning(request, _('You do not have access to this approval review.'))
        return redirect('view_loan_requests_manager')
    can_return = user_can_return_to_officer(request.user, loan_request)
    evidence = build_committee_vote_evidence(loan_request)
    scorecard = evidence.get('scorecard')
    if appraisal and not scorecard:
        scorecard = appraisal.scorecard_detail or build_credit_scorecard(appraisal)
    return render(request, 'loans/loan_request_detail_manager.html', {
        'loan_request': loan_request,
        'appraisal': appraisal,
        'basic_info': basic_info,
        'committee_tally': committee_tally,
        'vote_form': vote_form,
        'can_return_to_officer': can_return,
        'scorecard': scorecard,
        'evidence': evidence,
        'peer': peer_context(loan_request),
        'guarantor_review': _guarantor_review(loan_request),
    })


def _guarantor_review(loan_request):
    from .guarantor_checks import loan_guarantor_review

    return loan_guarantor_review(loan_request)


@login_required
@user_passes_test(_user_can_work_appraisal)
def submit_to_committee(request, loan_request_id):
    """Loan officer submits completed appraisal package to the approval committee."""
    if request.method != 'POST':
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    loan_request = _get_loan_for_officer(request.user, loan_request_id)
    notes = request.POST.get('committee_submission_notes', '').strip()
    submitted, errors = _try_submit_to_committee(request, loan_request, notes=notes)
    if not submitted:
        for err in errors:
            messages.error(request, err)
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    messages.success(
        request,
        _('Submitted to the approval committee workflow (branch → district → head office → management as configured).'),
    )
    return redirect('loan_request_detail', loan_request_id=loan_request_id)


@login_required
def cast_committee_vote(request, loan_request_id):
    if request.method != 'POST':
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not user_can_view_committee_loan(request.user, loan_request):
        messages.warning(request, _('You do not have access to this loan in the approval workflow.'))
        return redirect('view_loan_requests_manager')
    level = loan_request.current_approval_level
    if not level or loan_request.committee_status != LoanRequest.COMMITTEE_PENDING:
        messages.warning(request, _('This loan is not open for voting at any committee level.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)

    if not user_can_vote_at_level(request.user, loan_request, level):
        messages.warning(request, _('You cannot vote on this loan at the current approval level.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)

    form = CommitteeVoteForm(request.POST)
    if not form.is_valid():
        messages.error(request, _('Invalid vote — check your entries.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)

    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).first()
    amount = form.cleaned_data.get('amount_supported')
    if not amount and form.cleaned_data['vote'] == 'approve' and appraisal:
        amount = appraisal.amount_approved

    from loans.delegation import (
        find_delegation,
        log_delegation_action,
        resolve_vote_principal,
        SCOPE_COMMITTEE,
    )
    from .models import LoanCommitteeVote

    member, cast_by = resolve_vote_principal(request.user, loan_request, level)
    if not member:
        messages.warning(request, _('You cannot vote on this loan at the current approval level.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)

    LoanCommitteeVote.objects.create(
        loan_request=loan_request,
        approval_level=level,
        member=member,
        cast_by=cast_by,
        vote=form.cleaned_data['vote'],
        amount_supported=amount,
        comments=form.cleaned_data.get('comments') or '',
    )
    if cast_by:
        log_delegation_action(
            actor=cast_by,
            principal=member,
            action='committee_vote',
            loan_request=loan_request,
            delegation=find_delegation(cast_by, member, SCOPE_COMMITTEE),
            detail={'vote': form.cleaned_data['vote'], 'level': level.key},
        )
        messages.info(
            request,
            _('Vote recorded for %(username)s (you are acting by delegation).') % {'username': member.get_full_name() or member.username},
        )

    from .committee import get_level_tally, resolve_level_vote_decision

    finalized = try_finalize_committee_decision(loan_request)
    if finalized:
        loan_request.refresh_from_db()
        if loan_request.committee_status == LoanRequest.COMMITTEE_APPROVED:
            messages.success(request, _('Required approvals reached — loan fully approved by all committee levels.'))
        elif loan_request.committee_status == LoanRequest.COMMITTEE_DECLINED:
            messages.warning(request, _('Required declines reached — loan rejected at this committee level.'))
        else:
            messages.success(request, _('Level “%(name)s” complete. Advanced to the next approval committee.') % {'name': level.name})
    else:
        tally = get_level_tally(loan_request, level)
        _decision, reason = resolve_level_vote_decision(loan_request, level, tally)
        if tally.get('is_tied'):
            messages.info(request, _('Your vote at %(name)s has been recorded. %(reason)s') % {'name': level.name, 'reason': reason})
        else:
            messages.success(request, _('Your vote at %(name)s has been recorded.') % {'name': level.name})
    return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)


@login_required
def return_loan_to_officer_view(request, loan_request_id):
    if request.method != 'POST':
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not user_can_view_committee_loan(request.user, loan_request):
        messages.warning(request, _('You do not have access to this loan.'))
        return redirect('view_loan_requests_manager')
    if not user_can_return_to_officer(request.user, loan_request):
        messages.warning(request, _('You cannot return this loan at the current stage.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)
    notes = request.POST.get('return_notes', '').strip()
    if len(notes) < 10:
        messages.error(request, _('Please provide return notes (at least 10 characters) for the loan officer.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)
    return_loan_to_officer(loan_request, request.user, notes)
    messages.success(request, _('Loan returned to the loan officer for corrections.'))
    return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)


@login_required
def committee_appraisal_pack(request, loan_request_id):
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not user_can_view_committee_loan(request.user, loan_request):
        messages.warning(request, _('You do not have access to this appraisal package.'))
        return redirect('view_loan_requests_manager')
    pack = build_committee_appraisal_pack(loan_request)
    if not pack.get('appraisal'):
        messages.warning(request, _('No appraisal record found for this loan.'))
        return redirect('loan_request_detail_manager', loan_request_id=loan_request_id)
    pack['auto_print'] = request.GET.get('print') == '1'
    return render(request, 'loans/committee_appraisal_pack.html', pack)


@login_required
def export_appraisal_pack_excel(request, loan_request_id):
    """Excel export of appraisal pack (summary, scorecard, conditions, schedule)."""
    from .reporting import build_appraisal_pack_workbook, excel_response

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_can_export_appraisal_pack(request.user, loan_request):
        messages.warning(request, _('You do not have access to export this appraisal pack.'))
        return redirect('view_loan_requests')
    if not LoanAppraisal.objects.filter(loan_request=loan_request).exists():
        messages.warning(request, _('No appraisal record found for this loan.'))
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    bio = build_appraisal_pack_workbook(loan_request)
    filename = f'appraisal_pack_{loan_request.loan_request_id}.xlsx'
    return excel_response(bio, filename)


def _sheet3_import_target(request, loan_request_id):
    """(loan, appraisal, basic_info) for the officer, or None when Sheet 3 cannot take an import."""
    from .appraisal_mode import is_corporate

    loan_request = _get_loan_for_officer(request.user, loan_request_id)
    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).first()
    basic_info, _x = LoanRequestBasicInfo.objects.get_or_create(loan_request=loan_request)
    if appraisal is None:
        messages.warning(request, _('Open the appraisal first.'))
        return None
    if is_corporate(loan_request, appraisal):
        messages.warning(request, _('The Sheet 3 template is for the MSME cash flow workbook, not corporate appraisals.'))
        return None
    return loan_request, appraisal, basic_info


@login_required
def sheet3_template_download(request, loan_request_id):
    """Excel template for Sheet 3, filled with what the sheet has now."""
    from .reporting import excel_response
    from .sheet3_import import build_sheet3_template

    target = _sheet3_import_target(request, loan_request_id)
    if target is None:
        return redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=3)
    loan_request, appraisal, basic_info = target
    return excel_response(
        build_sheet3_template(appraisal, basic_info), f'sheet3_cashflow_{loan_request.loan_request_id}.xlsx',
    )


@login_required
def sheet3_import_upload(request, loan_request_id):
    """Fill Sheet 3 from a filled-in template (saved through the Sheet 3 form)."""
    from .sheet3_import import apply_sheet3_import, read_sheet3_file

    back = redirect('loan_appraisal_step', loan_request_id=loan_request_id, step=3)
    if request.method != 'POST':
        return back
    target = _sheet3_import_target(request, loan_request_id)
    if target is None:
        return back
    loan_request, appraisal, basic_info = target
    lock_state = get_appraisal_lock_state(loan_request)
    if lock_state['locked']:
        messages.error(request, lock_state['reason'] or 'This appraisal is locked and cannot be edited.')
        return back
    upload = request.FILES.get('sheet3_file')
    if not upload:
        messages.error(request, _('Choose the filled-in Sheet 3 template (.xlsx) to upload.'))
        return back
    values, items, problems = read_sheet3_file(upload)
    if problems:
        messages.error(request, 'Nothing was imported. ' + ' '.join(problems[:8]))
        return back
    if not values and not items:
        messages.warning(request, _('The file has no values to import.'))
        return back
    ok, errors, counts = apply_sheet3_import(appraisal, basic_info, values, items)
    if not ok:
        messages.error(request, 'Nothing was imported. ' + ' '.join(errors[:8]))
        return back
    messages.success(
        request,
        _('Sheet 3 filled from %(name)s: %(values)s values, %(sales)s sales items, %(purchases)s purchase items. Check the figures below.') % {'name': upload.name, 'values': counts['values'], 'sales': counts['sales'], 'purchases': counts['purchases']},
    )
    return back


@login_required
def export_appraisal_pack_pdf(request, loan_request_id):
    """Server-side PDF attachment of the appraisal pack (WeasyPrint or ReportLab)."""
    from .appraisal_pack_pdf import build_appraisal_pack_pdf, pdf_response

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _user_can_export_appraisal_pack(request.user, loan_request):
        messages.warning(request, _('You do not have access to export this appraisal pack.'))
        return redirect('view_loan_requests')
    if not LoanAppraisal.objects.filter(loan_request=loan_request).exists():
        messages.warning(request, _('No appraisal record found for this loan.'))
        return redirect('loan_request_detail', loan_request_id=loan_request_id)
    try:
        pdf_bytes, _engine = build_appraisal_pack_pdf(
            loan_request,
            base_url=request.build_absolute_uri('/'),
        )
    except Exception:
        messages.error(request, _('Could not generate the appraisal pack PDF.'))
        return redirect('committee_appraisal_pack', loan_request_id=loan_request_id)
    filename = f'appraisal_pack_{loan_request.loan_request_id}.pdf'
    return pdf_response(pdf_bytes, filename)


def _user_can_export_appraisal_pack(user, loan_request) -> bool:
    role = getattr(user, 'role', None)
    if user_can_view_committee_loan(user, loan_request):
        return True
    if role in ('loan_officer', 'credit_loan_officer') and loan_request.assigned_loan_officer_id == user.id:
        return True
    if getattr(user, 'is_superuser', False) or role in ('admin', 'superadmin', 'credit_head'):
        return True
    if role == 'branch_manager' and user.branch_id and loan_request.branch_id == user.branch_id:
        return True
    return False


def _can_view_post_approval(user, loan_request) -> bool:
    from .disbursement import (
        can_manage_conditions, can_mark_disbursed, can_mark_ready, post_approval_queue_queryset,
    )
    if loan_request.committee_status != LoanRequest.COMMITTEE_APPROVED:
        return False
    if can_manage_conditions(user, loan_request) or can_mark_ready(user, loan_request) or can_mark_disbursed(user, loan_request):
        return True
    role = getattr(user, 'role', None)
    if role in ('risk_compliance', 'auditor') or role in CustomUser.MANAGEMENT_VP_ROLES:
        return True
    # The officer who owns the file, and the branch manager, keep a read-only view after
    # disbursement (conditions, schedule, booking reference); actions are gated separately.
    if role in ('loan_officer', 'credit_loan_officer') and loan_request.assigned_loan_officer_id == user.id:
        return True
    if role == 'branch_manager' and user.branch_id and loan_request.branch_id == user.branch_id:
        return True
    return post_approval_queue_queryset(user).filter(pk=loan_request.pk).exists()


@login_required
def post_approval_queue(request):
    """Loans awaiting conditions / schedule / disbursement after committee approve."""
    from .disbursement import post_approval_queue_queryset

    qs = post_approval_queue_queryset(request.user)
    status_filter = (request.GET.get('disbursement_status') or '').strip()
    if status_filter:
        qs = qs.filter(disbursement_status=status_filter)
    from loans.pagination import page_querystring, paginate
    page_obj = paginate(request, qs)
    return render(request, 'loans/post_approval_queue.html', {
        'loan_requests': page_obj,
        'page_obj': page_obj,
        'disbursement_status_choices': LoanRequest.DISBURSE_STATUS_CHOICES,
        'selected_status': status_filter,
        'querystring': page_querystring(request),
    })


@login_required
def loan_audit_pack_zip(request, loan_request_id):
    """Download compliance audit ZIP for a loan (docs, appraisal, votes, legal, agreement, CBS)."""
    from django.http import HttpResponse

    from loans.audit_export_pack import build_loan_audit_pack_zip, user_can_export_audit_pack
    from loans.models import SecurityAuditLog
    from loans.security import log_security_event

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not user_can_export_audit_pack(request.user, loan_request):
        messages.warning(request, _('You do not have access to export the audit pack for this loan.'))
        return redirect('view_loan_requests')

    zip_bytes, manifest = build_loan_audit_pack_zip(loan_request, exported_by=request.user)
    try:
        log_security_event(
            SecurityAuditLog.EVT_LOAN_AUDIT_PACK,
            request=request,
            user=request.user,
            username=request.user.username,
            detail={
                'loan_request_id': loan_request.loan_request_id,
                'loan_pk': loan_request.pk,
                'file_count': len(manifest.get('files_sha256') or {}),
            },
        )
    except Exception:
        pass

    filename = f'audit_pack_{loan_request.loan_request_id}.zip'
    response = HttpResponse(zip_bytes, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['Content-Length'] = str(len(zip_bytes))
    return response


@login_required
def post_approval_detail(request, loan_request_id):
    from .disbursement import (
        can_confirm_schedule, can_manage_conditions, can_mark_disbursed, can_mark_ready,
        disbursement_readiness, final_loan_amount,
    )
    from .models import AppraisalCondition, LoanRequestBasicInfo

    loan_request = get_object_or_404(
        LoanRequest.objects.select_related(
            'branch', 'assigned_loan_officer', 'appraisal', 'schedule_confirmed_by',
            'ready_for_disbursement_by', 'disbursed_by',
        ),
        pk=loan_request_id,
    )
    if not _can_view_post_approval(request.user, loan_request):
        messages.warning(request, _('You do not have access to this post-approval workspace.'))
        return redirect('view_loan_requests')

    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).first()
    basic_info = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    readiness = disbursement_readiness(loan_request)
    conditions = list(appraisal.conditions.order_by('display_order', 'id')) if appraisal else []

    from .collateral_legal import closing_pack_summary
    from .disbursement import can_approve_finance_disbursement
    from .process_policy import closing_locks, requirement_on, tranches_enabled
    pack = closing_pack_summary(loan_request)
    tranches = list(loan_request.disbursement_tranches.order_by('sequence', 'id'))
    return render(request, 'loans/post_approval_detail.html', {
        'loan_request': loan_request,
        'appraisal': appraisal,
        'basic_info': basic_info,
        'readiness': readiness,
        'conditions': conditions,
        'closing_pack': pack,
        'collateral_legal': pack['legal'],
        'agreement_signing': pack['agreement'],
        'final_amount': final_loan_amount(loan_request, appraisal),
        'tranches': tranches,
        'closing_locks': closing_locks(),
        'own_contribution_required': requirement_on(loan_request, 'own_contribution_required'),
        'tranches_enabled': tranches_enabled(),
        'can_manage_conditions': can_manage_conditions(request.user, loan_request),
        'can_confirm_schedule': can_confirm_schedule(request.user, loan_request),
        'can_mark_ready': can_mark_ready(request.user, loan_request),
        'can_mark_disbursed': can_mark_disbursed(request.user, loan_request),
        'cbs_manual_booking': __import__('loans.disbursement', fromlist=['x']).cbs_manual_booking(),
        'can_approve_finance_disbursement': can_approve_finance_disbursement(request.user, loan_request),
        'TYPE_CP': AppraisalCondition.TYPE_CP,
        'TYPE_COVENANT': AppraisalCondition.TYPE_COVENANT,
    })


@login_required
def post_approval_condition_toggle(request, loan_request_id, condition_id):
    from .disbursement import can_manage_conditions, set_condition_fulfilled
    from .models import AppraisalCondition

    if request.method != 'POST':
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot update conditions on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    condition = get_object_or_404(
        AppraisalCondition,
        pk=condition_id,
        appraisal__loan_request=loan_request,
    )
    fulfilled = request.POST.get('fulfilled') == '1'
    evidence = request.POST.get('evidence_note', '').strip()
    if fulfilled and condition.required_before_disbursement and len(evidence) < 5:
        messages.error(request, _('Add a short evidence note when marking a required condition fulfilled.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    set_condition_fulfilled(condition, request.user, fulfilled=fulfilled, evidence_note=evidence)
    messages.success(request, _('Condition updated.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
@require_http_methods(['POST'])
def post_approval_collateral_flags(request, loan_request_id):
    """Toggle require restriction / POA on the loan (officer / BM)."""
    from .disbursement import can_manage_conditions

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot update collateral legal flags on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request.require_collateral_restriction = request.POST.get('require_collateral_restriction') == '1'
    loan_request.collateral_held_via_poa = request.POST.get('collateral_held_via_poa') == '1'
    loan_request.require_agreement_signatures = request.POST.get('require_agreement_signatures') == '1'
    loan_request.require_title_search = request.POST.get('require_title_search') == '1'
    loan_request.require_mortgage_registration = request.POST.get('require_mortgage_registration') == '1'
    loan_request.require_notary_stamp = request.POST.get('require_notary_stamp') == '1'
    loan_request.own_contribution_required = request.POST.get('own_contribution_required') == '1'
    from loans.process_policy import LOAN_TO_POLICY_FLAG, policy_forces
    for attr in LOAN_TO_POLICY_FLAG:
        if policy_forces(attr):
            setattr(loan_request, attr, True)
    loan_request.save(update_fields=[
        'require_collateral_restriction',
        'collateral_held_via_poa',
        'require_agreement_signatures',
        'require_title_search',
        'require_mortgage_registration',
        'require_notary_stamp',
        'own_contribution_required',
    ])
    messages.success(request, _('Closing requirements updated.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
@require_http_methods(['POST'])
def post_approval_agreement_generate(request, loan_request_id):
    from .agreement_signing import generate_loan_agreement
    from .disbursement import can_manage_conditions

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot generate agreements on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    agr = generate_loan_agreement(
        loan_request,
        request.user,
        require_guarantor=request.POST.get('require_guarantor') == '1',
        require_branch_manager=request.POST.get('require_branch_manager') == '1',
    )
    messages.success(request, _('Agreement generated — ready for digital signatures (%(agr)s).') % {'agr': agr.title})
    return redirect('post_approval_agreement_sign', loan_request_id=loan_request_id, agreement_id=agr.pk)


def _guarantor_prefill(loan_request, agreement) -> dict:
    """First guarantor not yet signed on this agreement, for the signing form."""
    from .guarantors import first_unsigned_guarantor

    g = first_unsigned_guarantor(loan_request, agreement)
    if not g:
        return {}
    return {'name': g.full_name, 'id_number': g.id_number, 'phone': g.phone_number}


@login_required
def post_approval_agreement_sign(request, loan_request_id, agreement_id):
    """Signature pad page — borrower / guarantor / officer / BM draw on canvas."""
    from .agreement_signing import record_signature
    from .disbursement import can_manage_conditions
    from .models import LoanAgreement, LoanAgreementSignature

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    agreement = get_object_or_404(
        LoanAgreement, pk=agreement_id, loan_request=loan_request,
    )
    # A restructure addendum is signed after disbursement, by the loan's officer or Branch Manager.
    is_addendum = agreement.kind == LoanAgreement.KIND_RESTRUCTURE
    if is_addendum:
        from .restructuring import can_sign_addendum, can_view as can_view_restructure, in_scope
        if not (can_view_restructure(request.user) and in_scope(request.user, loan_request)):
            messages.warning(request, _('You do not have access to this addendum.'))
            return redirect('restructure_register')
        can_sign = can_sign_addendum(request.user, agreement)
    else:
        if not _can_view_post_approval(request.user, loan_request):
            messages.warning(request, _('You do not have access to this post-approval workspace.'))
            return redirect('view_loan_requests')
        can_sign = can_manage_conditions(request.user, loan_request)

    if request.method == 'POST':
        if not can_sign:
            messages.warning(request, _('You cannot capture signatures on this loan.'))
            return redirect('post_approval_detail', loan_request_id=loan_request_id)

        if request.POST.get('send_remote_otp') == '1':
            from django.conf import settings as dj_settings
            from .agreement_signing import parse_slot
            from .remote_sign import issue_remote_sign_challenge
            slot_role, slot_guarantor = parse_slot(request.POST.get('role'))
            try:
                challenge, code, path = issue_remote_sign_challenge(
                    agreement,
                    role=slot_role,
                    guarantor_id=slot_guarantor,
                    signer_name=(request.POST.get('signer_name') or '').strip(),
                    signer_phone=(request.POST.get('signer_phone') or '').strip(),
                    signer_id_number=(request.POST.get('signer_id_number') or '').strip(),
                    created_by=request.user,
                    request=request,
                )
                abs_url = request.build_absolute_uri(path)
                messages.success(
                    request,
                    _('Remote sign OTP sent to %(signer_phone)s. Link: %(abs_url)s') % {'signer_phone': challenge.signer_phone, 'abs_url': abs_url},
                )
                if getattr(dj_settings, 'DEBUG', False):
                    messages.info(request, _('DEBUG OTP (tests only): %(code)s') % {'code': code})
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect(
                'post_approval_agreement_sign',
                loan_request_id=loan_request_id,
                agreement_id=agreement.pk,
            )

        from .agreement_signing import parse_slot
        role, slot_guarantor = parse_slot(request.POST.get('role'))
        signer_name = (request.POST.get('signer_name') or '').strip()
        data_url = request.POST.get('signature_data') or ''
        # Staff roles bind to logged-in user when officer/BM signs
        signer_user = None
        if role in (
            LoanAgreementSignature.ROLE_OFFICER,
            LoanAgreementSignature.ROLE_BRANCH_MANAGER,
        ):
            signer_user = request.user
            if not signer_name:
                signer_name = (
                    getattr(request.user, 'get_full_name', lambda: '')()
                    or request.user.username
                )
        try:
            record_signature(
                agreement,
                role=role,
                signer_name=signer_name,
                data_url=data_url,
                request=request,
                signer_user=signer_user,
                typed_name=(request.POST.get('typed_name') or '').strip(),
                signer_id_number=(request.POST.get('signer_id_number') or '').strip(),
                declaration_accepted=request.POST.get('declaration_accepted') == '1',
                guarantor_id=slot_guarantor,
            )
            messages.success(request, _('Signature recorded (%(role)s).') % {'role': role})
        except ValueError as exc:
            messages.error(request, str(exc))
        agreement.refresh_from_db()
        if agreement.status == LoanAgreement.STATUS_SIGNED:
            messages.success(request, _('Agreement is fully signed.'))
            if is_addendum:
                from .models import LoanRestructure
                from .restructuring import addendum_signed_hook
                addendum_signed_hook(agreement)
                r = LoanRestructure.objects.filter(agreement=agreement).first()
                if r is not None:
                    return redirect('restructure_detail', pk=r.pk)
            return redirect('post_approval_detail', loan_request_id=loan_request_id)
        return redirect(
            'post_approval_agreement_sign',
            loan_request_id=loan_request_id,
            agreement_id=agreement.pk,
        )

    from .agreement_signing import signature_slots
    from .models import LoanRequestBasicInfo
    basic = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    officer_name = (
        getattr(request.user, 'get_full_name', lambda: '')()
        or request.user.username
    )
    addendum_of = None
    if is_addendum:
        from .models import LoanRestructure
        addendum_of = LoanRestructure.objects.filter(agreement=agreement).first()
    return render(request, 'loans/agreement_sign.html', {
        'loan_request': loan_request,
        'agreement': agreement,
        'addendum_of': addendum_of,
        'signatures': list(agreement.signatures.filter(is_valid=True).order_by('signed_at')),
        'slots': signature_slots(agreement),
        'can_sign': can_sign,
        'applicant_tin': (basic.tin_number if basic else '') or '',
        'officer_name': officer_name,
        'guarantor_prefill': _guarantor_prefill(loan_request, agreement),
        'ROLE_BORROWER': LoanAgreementSignature.ROLE_BORROWER,
        'ROLE_GUARANTOR': LoanAgreementSignature.ROLE_GUARANTOR,
        'ROLE_OFFICER': LoanAgreementSignature.ROLE_OFFICER,
        'ROLE_BRANCH_MANAGER': LoanAgreementSignature.ROLE_BRANCH_MANAGER,
        'role_choices': LoanAgreementSignature.ROLE_CHOICES,
        'qualified_esign': __import__('loans.esign', fromlist=['qualified_status']).qualified_status(),
    })


@require_http_methods(['GET', 'POST'])
def remote_agreement_sign(request, token):
    """Public (no login) remote OTP acceptance for a loan agreement."""
    from .models import LoanAgreementRemoteChallenge
    from .remote_sign import complete_remote_sign

    challenge = get_object_or_404(
        LoanAgreementRemoteChallenge.objects.select_related(
            'agreement', 'agreement__loan_request',
        ),
        token=token,
    )
    agreement = challenge.agreement
    loan_request = agreement.loan_request
    error = ''
    done = bool(challenge.consumed_at)

    if request.method == 'POST' and not done:
        try:
            complete_remote_sign(
                challenge,
                otp=request.POST.get('otp') or '',
                declaration_accepted=request.POST.get('declaration_accepted') == '1',
                request=request,
            )
            done = True
            challenge.refresh_from_db()
        except ValueError as exc:
            error = str(exc)

    return render(request, 'loans/remote_agreement_sign.html', {
        'challenge': challenge,
        'agreement': agreement,
        'loan_request': loan_request,
        'error': error,
        'done': done,
    })


@login_required
@require_POST
def post_approval_agreement_qualified_start(request, loan_request_id, agreement_id):
    """Send the signer to the qualified e-sign provider (PKI). Off unless ESIGN_QUALIFIED_PROVIDER is set."""
    from .disbursement import can_manage_conditions
    from .esign import start_qualified_signature
    from .models import LoanAgreement

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    agreement = get_object_or_404(LoanAgreement, pk=agreement_id, loan_request=loan_request)
    back = redirect('post_approval_agreement_sign', loan_request_id=loan_request_id, agreement_id=agreement.pk)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot capture signatures on this loan.'))
        return back
    callback = request.build_absolute_uri(reverse(
        'post_approval_agreement_qualified_callback', args=[loan_request_id, agreement.pk]))
    from .agreement_signing import parse_slot
    slot_role, slot_guarantor = parse_slot(request.POST.get('role'))
    try:
        url, _provider = start_qualified_signature(
            agreement,
            role=slot_role,
            guarantor_id=slot_guarantor,
            signer_name=(request.POST.get('signer_name') or '').strip(),
            signer_id_number=(request.POST.get('signer_id_number') or '').strip(),
            callback_url=callback,
            user=request.user,
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return back
    return redirect(url)


@login_required
def post_approval_agreement_qualified_callback(request, loan_request_id, agreement_id):
    """Provider returns here after the signer signed with their certificate."""
    from .disbursement import can_manage_conditions
    from .esign import complete_qualified_signature
    from .models import LoanAgreement

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    agreement = get_object_or_404(LoanAgreement, pk=agreement_id, loan_request=loan_request)
    back = redirect('post_approval_agreement_sign', loan_request_id=loan_request_id, agreement_id=agreement.pk)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot capture signatures on this loan.'))
        return back
    try:
        sig = complete_qualified_signature(
            agreement, params=request.GET.dict(), request=request, user=request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
        return back
    messages.success(
        request,
        _('%(get_role_display)s signed with a qualified e-signature (certificate %(pki_certificate_serial)s).') % {'get_role_display': sig.get_role_display(), 'pki_certificate_serial': sig.pki_certificate_serial},
    )
    return back


@login_required
def post_approval_agreement_print(request, loan_request_id, agreement_id):
    from .agreement_signing import signature_slots
    from .models import LoanAgreement

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _can_view_post_approval(request.user, loan_request):
        messages.warning(request, _('You do not have access to this post-approval workspace.'))
        return redirect('view_loan_requests')
    agreement = get_object_or_404(
        LoanAgreement, pk=agreement_id, loan_request=loan_request,
    )
    return render(request, 'loans/agreement_print.html', {
        'loan_request': loan_request,
        'agreement': agreement,
        'slots': signature_slots(agreement),
        'is_pdf': False,
    })


@login_required
def post_approval_agreement_pdf(request, loan_request_id, agreement_id):
    from .agreement_pdf import agreement_pdf_response
    from .models import LoanAgreement

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not _can_view_post_approval(request.user, loan_request):
        messages.warning(request, _('You do not have access to this post-approval workspace.'))
        return redirect('view_loan_requests')
    agreement = get_object_or_404(
        LoanAgreement, pk=agreement_id, loan_request=loan_request,
    )
    return agreement_pdf_response(agreement, request=request)


@login_required
@require_http_methods(['POST'])
def post_approval_collateral_legal_upload(request, loan_request_id):
    from .disbursement import can_manage_conditions
    from .models import LoanCollateralLegalDocument

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot upload collateral legal documents on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)

    kind = (request.POST.get('kind') or '').strip()
    if kind not in dict(LoanCollateralLegalDocument.KIND_CHOICES) or kind == LoanCollateralLegalDocument.KIND_PROHIBITION_LETTER:
        messages.warning(request, _('Select a valid legal document type.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)

    upload = request.FILES.get('file')
    if not upload:
        messages.warning(request, _('Attach a scan or photo of the paper.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)

    from .collateral_legal import validate_legal_upload
    payload = {
        'reference_number': (request.POST.get('reference_number') or '').strip()[:120],
        'issuing_office': (request.POST.get('issuing_office') or '').strip()[:255],
        'grantor_name': (request.POST.get('grantor_name') or '').strip()[:255],
        'attorney_name': (request.POST.get('attorney_name') or '').strip()[:255],
    }
    err = validate_legal_upload(kind, payload)
    if err:
        messages.warning(request, err)
        return redirect('post_approval_detail', loan_request_id=loan_request_id)

    def _parse_date(raw):
        raw = (raw or '').strip()
        if not raw:
            return None
        from datetime import datetime
        try:
            return datetime.strptime(raw, '%Y-%m-%d').date()
        except ValueError:
            return None

    LoanCollateralLegalDocument.objects.create(
        loan_request=loan_request,
        kind=kind,
        reference_number=payload['reference_number'],
        issuing_office=payload['issuing_office'],
        issue_date=_parse_date(request.POST.get('issue_date')),
        expiry_date=_parse_date(request.POST.get('expiry_date')),
        grantor_name=payload['grantor_name'],
        attorney_name=payload['attorney_name'],
        parcel_reference=(request.POST.get('parcel_reference') or '').strip()[:160],
        property_location=(request.POST.get('property_location') or '').strip()[:255],
        notes=(request.POST.get('notes') or '').strip(),
        file=upload,
        uploaded_by=request.user,
        status=LoanCollateralLegalDocument.STATUS_UPLOADED,
    )
    messages.success(request, _('Legal paper uploaded — pending verification.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
@require_http_methods(['POST'])
def post_approval_collateral_legal_verify(request, loan_request_id, doc_id):
    from .collateral_legal import verify_legal_document
    from .disbursement import can_manage_conditions
    from .legal_desk import user_can_manage_legal
    from .models import LoanCollateralLegalDocument

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not (
        can_manage_conditions(request.user, loan_request)
        or user_can_manage_legal(request.user)
    ):
        messages.warning(request, _('You cannot verify collateral legal documents on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    doc = get_object_or_404(
        LoanCollateralLegalDocument, pk=doc_id, loan_request=loan_request,
    )
    approve = request.POST.get('approve') == '1'
    note = (request.POST.get('note') or '').strip()
    try:
        verify_legal_document(doc, request.user, approve=approve, note=note)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    messages.success(
        request,
        _('Legal paper verified.') if approve else _('Legal paper rejected.'),
    )
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
def post_approval_regen_schedule(request, loan_request_id):
    from .disbursement import can_confirm_schedule
    from .models import LoanRequestBasicInfo

    if request.method != 'POST':
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_confirm_schedule(request.user, loan_request):
        messages.warning(request, _('You cannot regenerate the schedule for this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).first()
    if not appraisal:
        messages.error(request, _('No appraisal found.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    basic_info = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    from loans.repayment_schedule import ScheduleTermError

    try:
        _generate_amortization_schedule(appraisal, basic_info, loan_request)
    except ScheduleTermError as exc:
        # The current schedule and its confirmation stay as they were.
        messages.error(request, _('Schedule not regenerated. %(exc)s Correct the term first.') % {'exc': exc})
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request.schedule_confirmed_at = None
    loan_request.schedule_confirmed_by = None
    if loan_request.disbursement_status in (
        LoanRequest.DISBURSE_SCHEDULE_CONFIRMED,
        LoanRequest.DISBURSE_READY,
    ):
        loan_request.disbursement_status = LoanRequest.DISBURSE_AWAITING_CONDITIONS
        loan_request.ready_for_disbursement_at = None
        loan_request.ready_for_disbursement_by = None
    loan_request.save(update_fields=[
        'schedule_confirmed_at', 'schedule_confirmed_by', 'disbursement_status',
        'ready_for_disbursement_at', 'ready_for_disbursement_by',
    ])
    messages.success(request, _('Repayment schedule regenerated from final approved terms. Please confirm it.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
def post_approval_confirm_schedule(request, loan_request_id):
    from .disbursement import can_confirm_schedule, confirm_schedule

    if request.method != 'POST':
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_confirm_schedule(request.user, loan_request):
        messages.warning(request, _('You cannot confirm the schedule for this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    ok, errors = confirm_schedule(loan_request, request.user)
    if not ok:
        for err in errors:
            messages.error(request, err)
    else:
        messages.success(request, _('Repayment schedule confirmed.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
def post_approval_mark_ready(request, loan_request_id):
    from .disbursement import can_mark_ready, mark_ready_for_disbursement

    if request.method != 'POST':
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_mark_ready(request.user, loan_request):
        messages.warning(request, _('You cannot mark this loan ready for disbursement.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    notes = request.POST.get('disbursement_notes', '').strip()
    ok, errors = mark_ready_for_disbursement(loan_request, request.user, notes=notes)
    if not ok:
        for err in errors:
            messages.error(request, err)
    else:
        messages.success(request, _('Loan marked ready for disbursement. Accountant / ops notified.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
def post_approval_mark_disbursed(request, loan_request_id):
    from .disbursement import can_mark_disbursed, mark_disbursed

    if request.method != 'POST':
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_mark_disbursed(request.user, loan_request):
        messages.warning(request, _('You cannot mark this loan as disbursed.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    notes = request.POST.get('disbursement_notes', '').strip()
    ok, errors = mark_disbursed(
        loan_request, request.user, notes=notes,
        cbs_loan_account=request.POST.get('cbs_loan_account', ''),
        cbs_reference=request.POST.get('cbs_reference', ''),
    )
    if not ok:
        for err in errors:
            messages.error(request, err)
    else:
        messages.success(request, _('Loan marked as disbursed.'))
        loan_request.refresh_from_db()
        if not _can_view_post_approval(request.user, loan_request):
            # The post-approval workspace closes for some roles once funds are out.
            return redirect('loan_request_detail', loan_request_id=loan_request_id)
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
@require_http_methods(['POST'])
def post_approval_verify_equity(request, loan_request_id):
    from decimal import Decimal, InvalidOperation
    from .disbursement import can_manage_conditions, verify_own_contribution

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot verify own-contribution on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    note = (request.POST.get('own_contribution_note') or '').strip()
    raw = request.POST.get('own_contribution_amount') or ''
    amount = None
    try:
        if raw.strip():
            amount = Decimal(raw)
    except (InvalidOperation, TypeError):
        amount = None
    verify_own_contribution(loan_request, request.user, amount=amount, note=note)
    messages.success(request, _('Own-contribution verified.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
@require_http_methods(['POST'])
def post_approval_add_tranche(request, loan_request_id):
    from decimal import Decimal, InvalidOperation
    from .disbursement import add_disbursement_tranche, can_manage_conditions

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    if not can_manage_conditions(request.user, loan_request):
        messages.warning(request, _('You cannot add tranches on this loan.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    from loans.process_policy import tranches_enabled
    if not tranches_enabled():
        messages.warning(request, _('Staged disbursement is turned off in Settings → Process policy.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    raw = (request.POST.get('amount') or '').strip()
    try:
        amount = Decimal(raw)
    except (InvalidOperation, TypeError):
        messages.error(request, _('Enter a valid tranche amount.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    if amount <= 0:
        messages.error(request, _('Tranche amount must be greater than zero.'))
        return redirect('post_approval_detail', loan_request_id=loan_request_id)
    note = (request.POST.get('note') or '').strip()
    add_disbursement_tranche(loan_request, amount, note=note)
    messages.success(request, _('Tranche added.'))
    return redirect('post_approval_detail', loan_request_id=loan_request_id)


@login_required
def appraisal_features_json(request, loan_request_id):
    """Download appraisal_features_v1 JSON (officer assigned or committee viewer)."""
    from django.http import JsonResponse
    from .appraisal_features import build_appraisal_features

    loan_request = get_object_or_404(LoanRequest, pk=loan_request_id)
    role = getattr(request.user, 'role', None)
    allowed = False
    if role == 'loan_officer' and loan_request.assigned_loan_officer_id == request.user.id:
        allowed = True
    elif user_can_view_committee_loan(request.user, loan_request):
        allowed = True
    elif role in ('admin', 'superadmin'):
        allowed = True
    if not allowed:
        messages.warning(request, _('You do not have access to this appraisal feature export.'))
        return redirect('view_loan_requests')

    appraisal = LoanAppraisal.objects.filter(loan_request=loan_request).first()
    basic_info = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    snap = None
    if appraisal and appraisal.feature_snapshot:
        snap = appraisal.feature_snapshot
    else:
        snap = build_appraisal_features(loan_request, appraisal=appraisal, basic_info=basic_info)
    filename = f'appraisal-features-{loan_request.loan_request_id}.json'
    response = JsonResponse(snap, json_dumps_params={'indent': 2, 'ensure_ascii': False})
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def loan_notifications_list(request):
    from .models import LoanNotification

    kind_filter = (request.GET.get('kind') or '').strip()
    notifications = LoanNotification.objects.filter(user=request.user).select_related('loan_request')
    if kind_filter:
        notifications = notifications.filter(kind=kind_filter)
    if request.method == 'POST' and request.POST.get('mark_all_read'):
        LoanNotification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        messages.success(request, _('All notifications marked as read.'))
        return redirect('loan_notifications_list')
    from loans.pagination import page_querystring, paginate
    page_obj = paginate(request, notifications)
    return render(request, 'loans/loan_notifications.html', {
        'notifications': page_obj,
        'page_obj': page_obj,
        'kind_choices': LoanNotification.KIND_CHOICES,
        'selected_kind': kind_filter,
        'querystring': page_querystring(request),
    })


@login_required
def loan_notification_mark_read(request, notification_id):
    from .models import LoanNotification

    n = get_object_or_404(LoanNotification, pk=notification_id, user=request.user)
    n.is_read = True
    n.save(update_fields=['is_read'])
    if n.url:
        return redirect(n.url)
    return redirect('loan_notifications_list')


def _is_district_loan_officer(user) -> bool:
    return (
        getattr(user, 'role', None) == 'loan_officer'
        and bool(getattr(user, 'district_id', None))
        and not getattr(user, 'branch_id', None)
    )


def _loan_list_is_filter_first(user) -> bool:
    """Wide scopes: do not dump all district/HO/branch loans until a filter is applied."""
    role = getattr(user, 'role', None)
    if role in ('credit_head', 'district_manager'):
        return True
    return _is_district_loan_officer(user)


def _loan_requests_queryset_for_user(user):
    """Personal / default list scope (branch BM, assigned officer, etc.)."""
    role = getattr(user, 'role', None)
    if getattr(user, 'is_superuser', False) or role in ('superadmin', 'admin'):
        qs = LoanRequest.objects.all()
    elif role == 'credit_head':
        # Filter-first: empty until branch/district/search — see browse helper.
        qs = LoanRequest.objects.none()
    elif role == 'engineering_head':
        if allows_engineering_team():
            qs = LoanRequest.objects.filter(sent_to_engineering_at__isnull=False)
        else:
            qs = LoanRequest.objects.none()
    elif role in ('loan_officer', 'credit_loan_officer'):
        # District LO: assigned only by default (branch browse via filters).
        qs = LoanRequest.objects.filter(assigned_loan_officer=user)
    elif role == 'engineer':
        if allows_engineering_team():
            qs = LoanRequest.objects.filter(assigned_engineer=user)
        else:
            qs = LoanRequest.objects.none()
    elif role == 'branch_manager':
        if getattr(user, 'branch_id', None):
            qs = LoanRequest.objects.filter(branch=user.branch)
        elif getattr(user, 'district_id', None):
            # District-level BM without branch: filter-first browse.
            qs = LoanRequest.objects.none()
        else:
            qs = LoanRequest.objects.none()
    elif role == 'district_manager':
        qs = LoanRequest.objects.none()
    else:
        qs = LoanRequest.objects.none()

    from loans.delegation import (
        loan_visibility_q_for_assign_principals,
        officer_loan_filter_q,
    )
    extra_q = officer_loan_filter_q(user)
    assign_q = loan_visibility_q_for_assign_principals(user)
    if assign_q is not None:
        extra_q = extra_q | assign_q
    return LoanRequest.objects.filter(
        Q(pk__in=qs.values('pk')) | extra_q
    ).distinct()


def _loan_browse_queryset_for_user(user, *, branch_id=None, district_id=None):
    """
    Scope available when the user applies geo/search filters.
    District officers → their district branches; Credit head → any branch/district or HO.
    """
    role = getattr(user, 'role', None)
    qs = LoanRequest.objects.none()

    if _is_district_loan_officer(user):
        qs = LoanRequest.objects.filter(branch__district_id=user.district_id)
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
    elif role == 'district_manager' and getattr(user, 'district_id', None):
        qs = LoanRequest.objects.filter(branch__district_id=user.district_id)
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
    elif role == 'branch_manager' and not getattr(user, 'branch_id', None) and getattr(user, 'district_id', None):
        qs = LoanRequest.objects.filter(branch__district_id=user.district_id)
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
    elif role == 'credit_head':
        if branch_id:
            qs = LoanRequest.objects.filter(branch_id=branch_id)
        elif district_id:
            qs = LoanRequest.objects.filter(
                Q(district_id=district_id) | Q(branch__district_id=district_id)
            )
        else:
            # Search-only: HO credit book
            qs = LoanRequest.objects.filter(origin_level=LoanRequest.ORIGIN_HEAD_OFFICE)
    elif getattr(user, 'is_superuser', False) or role in ('superadmin', 'admin'):
        qs = LoanRequest.objects.all()
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        elif district_id:
            qs = qs.filter(Q(district_id=district_id) | Q(branch__district_id=district_id))

    return qs


def _filter_choices_for_loan_list(user, district_id=None):
    """District/branch pickers for filter-first roles. Branches follow selected district."""
    from loans.models import Branch, District

    role = getattr(user, 'role', None)
    districts = District.objects.none()
    branches = Branch.objects.none()
    can_pick_district = False
    can_pick_branch = False

    if _is_district_loan_officer(user) or role == 'district_manager':
        districts = District.objects.filter(pk=user.district_id)
        branches = Branch.objects.filter(district_id=user.district_id).order_by('name')
        can_pick_branch = True
    elif role == 'branch_manager' and not user.branch_id and user.district_id:
        districts = District.objects.filter(pk=user.district_id)
        branches = Branch.objects.filter(district_id=user.district_id).order_by('name')
        can_pick_branch = True
    elif role == 'credit_head' or getattr(user, 'is_superuser', False) or role in ('superadmin', 'admin'):
        districts = District.objects.order_by('name')
        can_pick_district = True
        can_pick_branch = True
        if district_id:
            branches = Branch.objects.filter(district_id=district_id).order_by('name')
        else:
            # Do not list every branch until a district is chosen.
            branches = Branch.objects.none()

    return {
        'filter_districts': districts,
        'filter_branches': branches,
        'can_pick_district': can_pick_district,
        'can_pick_branch': can_pick_branch,
    }


@login_required
@user_passes_test(_user_can_view_loan_list)
def view_loan_requests(request):
    if getattr(request.user, 'role', None) == 'engineering_head' and allows_engineering_team():
        return redirect('loans_sent_for_collateral')
    if getattr(request.user, 'role', None) == 'engineer' and allows_engineering_team():
        return redirect(reverse('collateral:dashboard'))

    user = request.user
    query = (request.GET.get('q') or '').strip()
    date_requested = request.GET.get('date_requested')
    status = request.GET.get('status')
    loan_request_id = request.GET.get('loan_request_id')
    branch_id = request.GET.get('branch') or request.GET.get('branch_id')
    district_id = request.GET.get('district') or request.GET.get('district_id')

    filter_first = _loan_list_is_filter_first(user)
    has_browse_filter = bool(
        branch_id or district_id or query or loan_request_id or date_requested or status
    )

    personal = _loan_requests_queryset_for_user(user)
    if filter_first and has_browse_filter:
        browse = _loan_browse_queryset_for_user(
            user, branch_id=branch_id or None, district_id=district_id or None,
        )
        loan_requests = LoanRequest.objects.filter(
            Q(pk__in=personal.values('pk')) | Q(pk__in=browse.values('pk'))
        ).distinct()
    else:
        loan_requests = personal

    loan_requests = loan_requests.select_related(
        'branch', 'assigned_loan_officer',
    ).order_by('-date_requested', '-id')

    if query:
        loan_requests = loan_requests.filter(
            Q(applicant_name__icontains=query) | Q(applicant_name_en__icontains=query) |
            Q(phone_number__icontains=query) |
            Q(loan_request_id__icontains=query)
        )
    if date_requested:
        loan_requests = loan_requests.filter(date_requested__date=date_requested)
    if loan_request_id:
        loan_requests = loan_requests.filter(loan_request_id__icontains=loan_request_id)
    if status:
        loan_requests = apply_stage_filter(loan_requests, status)
    if branch_id and not filter_first:
        loan_requests = loan_requests.filter(branch_id=branch_id)
    if district_id and not filter_first:
        loan_requests = loan_requests.filter(
            Q(district_id=district_id) | Q(branch__district_id=district_id)
        )

    paginator = Paginator(loan_requests, 10)
    page_obj = paginator.get_page(request.GET.get('page'))
    filter_choices = _filter_choices_for_loan_list(user, district_id=district_id or None)

    context = {
        'page_obj': page_obj,
        'loan_requests': loan_requests,
        'query': query,
        'selected_date_requested': date_requested,
        'selected_loan_request_id': loan_request_id,
        'selected_status': normalize_stage(status),
        'stage_groups': STAGE_GROUPS,
        'selected_branch': branch_id or '',
        'selected_district': district_id or '',
        'collateral_estimation_mode': get_collateral_estimation_mode(),
        'loan_list_filter_first': filter_first,
        'loan_list_needs_filter': filter_first and not has_browse_filter,
        **filter_choices,
    }
    return render(request, 'loans/view_loan_requests.html', context)


@login_required
@user_passes_test(lambda u: getattr(u, 'is_superuser', False) or u.role in ['branch_manager', 'loan_officer', 'credit_loan_officer', 'credit_head', 'district_manager', 'superadmin', 'admin'])
def filter_loan_requests(request):
    loan_requests = _loan_requests_queryset_for_user(request.user)

    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')

    if start_date and end_date:
        loan_requests = loan_requests.filter(date_requested__range=[start_date, end_date])

    return render(request, 'loans/view_loan_requests.html', {'loan_requests': loan_requests})

@login_required
# @user_passes_test(lambda u: u.role in ['branch_manager', 'operation_manager', 'finance_manager', 'credit_committee', 'loan_officer'])
def load_branches_op(request):
    district_id = request.GET.get('district')
    user = request.user

    branches = Branch.objects.filter(district_id=district_id, district=user.district) if district_id else Branch.objects.none()
    branch_list = [{"id": branch.id, "name": branch.name} for branch in branches]
    return JsonResponse(branch_list, safe=False)

@login_required
@user_passes_test(_user_is_cooperative_manager)
def view_loan_requests_operation_manager(request):
    user = request.user  # Fetch the logged-in user
    district_id = request.GET.get('district')
    branch_id = request.GET.get('branch')
    date_requested = request.GET.get('date_requested')
    loan_request_id = request.GET.get('loan_request_id')
    status = request.GET.get('status')

    # Branch-originated loans only (HO Credit skips Cooperative intake).
    loan_requests = LoanRequest.objects.filter(
        origin_level=LoanRequest.ORIGIN_BRANCH,
    ).order_by('-date_requested', '-id')
    query = request.GET.get("q")
    if query:
        loan_requests = loan_requests.filter(
            Q(applicant_name__icontains=query) | Q(applicant_name_en__icontains=query) |
            Q(phone_number__icontains=query) |
            Q(loan_request_id__icontains=query)
        )
    if district_id:
        loan_requests = loan_requests.filter(district_id=district_id)
    if branch_id:
        loan_requests = loan_requests.filter(branch_id=branch_id)
    if date_requested:
        loan_requests = loan_requests.filter(date_requested__date=date_requested)
    if loan_request_id:
        loan_requests = loan_requests.filter(loan_request_id__icontains=loan_request_id)
    if status:
        loan_requests = apply_stage_filter(loan_requests, status)
    show = request.GET.get('show') or 'pending'
    if show == 'pending':
        loan_requests = loan_requests.filter(operation_manager_approval=False).exclude(
            status__iexact='Rejected',
        )
    elif show == 'approved':
        loan_requests = loan_requests.filter(operation_manager_approval=True)
    paginator = Paginator(loan_requests, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    from .cooperative_performance import annotate_intake_aging
    annotate_intake_aging(list(page_obj.object_list))
    districts = District.objects.all()
    branches = Branch.objects.filter(district_id=district_id) if district_id else Branch.objects.none()
    context = {
        'page_obj': page_obj,
        'loan_requests': loan_requests,
        "query": query or "",
        'districts': districts,
        'branches': branches,
        'selected_district': district_id,
        'selected_branch': branch_id,
        'selected_date_requested': date_requested,
        'selected_loan_request_id': loan_request_id,
        'selected_status': normalize_stage(status),
        'stage_groups': STAGE_GROUPS,
        'selected_show': show,
    }
    return render(request, 'loans/view_loan_requests_operation_manager.html', context)


@login_required
@user_passes_test(_user_is_finance_manager)
def view_loan_requests_finance_manager(request):
    """Finance disbursement approval queue (not intake)."""
    from .disbursement import finance_disbursement_queue_queryset

    query = request.GET.get("q")
    district_id = request.GET.get('district')
    branch_id = request.GET.get('branch')
    date_requested = request.GET.get('date_requested')
    loan_request_id = request.GET.get('loan_request_id')
    show = request.GET.get('show') or 'pending'

    if show == 'all_ready':
        loan_requests = LoanRequest.objects.filter(
            committee_status=LoanRequest.COMMITTEE_APPROVED,
            disbursement_status=LoanRequest.DISBURSE_READY,
        )
    else:
        loan_requests = finance_disbursement_queue_queryset(request.user)

    if district_id:
        loan_requests = loan_requests.filter(district_id=district_id)
    if branch_id:
        loan_requests = loan_requests.filter(branch_id=branch_id)
    if date_requested:
        loan_requests = loan_requests.filter(date_requested__date=date_requested)
    if loan_request_id:
        loan_requests = loan_requests.filter(loan_request_id__icontains=loan_request_id)
    if query:
        loan_requests = loan_requests.filter(
            Q(applicant_name__icontains=query) | Q(applicant_name_en__icontains=query) |
            Q(phone_number__icontains=query) |
            Q(loan_request_id__icontains=query)
        )
    loan_requests = loan_requests.select_related('branch', 'assigned_loan_officer').order_by(
        '-ready_for_disbursement_at', '-id'
        )
    paginator = Paginator(loan_requests, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    districts = District.objects.all()
    branches = Branch.objects.filter(district_id=district_id) if district_id else Branch.objects.none()
    context = {
        'page_obj': page_obj,
        'loan_requests': loan_requests,
        'districts': districts,
        'branches': branches,
        'selected_district': district_id,
        'selected_branch': branch_id,
        'selected_date_requested': date_requested,
        'selected_loan_request_id': loan_request_id,
        'selected_status': '',
        'show': show,
        "query": query or "",
        'finance_disbursement_queue': True,
    }
    return render(request, 'loans/view_loan_requests_finance_manager.html', context)


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_districts(request):
    districts = District.objects.all().order_by('name')
    if request.method == 'POST':
        form = DistrictForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_districts')
    else:
        form = DistrictForm()
    from loans.pagination import page_querystring, paginate
    page_obj = paginate(request, districts)
    return render(request, 'loans/manage_districts.html', {
        'districts': page_obj,
        'page_obj': page_obj,
        'form': form,
        'querystring': page_querystring(request),
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_departments(request):
    departments = Department.objects.all().order_by('sort_order', 'name')
    if request.method == 'POST':
        form = DepartmentForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _('Department saved.'))
            return redirect('manage_departments')
    else:
        form = DepartmentForm()
    from loans.pagination import page_querystring, paginate
    page_obj = paginate(request, departments)
    return render(request, 'loans/manage_departments.html', {
        'departments': page_obj,
        'page_obj': page_obj,
        'form': form,
        'querystring': page_querystring(request),
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_department(request, department_id):
    department = get_object_or_404(Department, pk=department_id)
    if request.method == 'POST':
        form = DepartmentForm(request.POST, instance=department)
        if form.is_valid():
            form.save()
            messages.success(request, _('Department updated.'))
            return redirect('manage_departments')
    else:
        form = DepartmentForm(instance=department)
    return render(request, 'loans/edit_department.html', {
        'form': form,
        'department': department,
    })


@login_required
def view_loan_requests_manager(request):
    from urllib.parse import urlencode

    from loans.nav import user_can_access_committee_queues

    if not user_can_access_committee_queues(request.user):
        messages.warning(request, _('Committee approval queues are not part of your role.'))
        return redirect('home')

    district_id = request.GET.get('district')
    branch_id = request.GET.get('branch')
    date_requested = request.GET.get('date_requested')
    loan_request_id = request.GET.get('loan_request_id')
    status = request.GET.get('status')
    committee_status = request.GET.get('committee_status')
    queue = request.GET.get('queue')
    # Always use the voter queue for non-admins — avoid a second “committee loans” list.
    if (
        queue == 'my_votes'
        or not (
            getattr(request.user, 'is_superuser', False)
            or request.user.role in ('superadmin', 'admin')
        )
    ):
        loan_requests = committee_queue_queryset(request.user)
        queue = 'my_votes'
    else:
        loan_requests = LoanRequest.objects.filter(
            ~Q(committee_status='') & ~Q(committee_status__isnull=True)
        )
    loan_requests = loan_requests.select_related(
        'branch', 'current_approval_level', 'appraisal',
    )
    query = request.GET.get("q")
    if query:
        loan_requests = loan_requests.filter(
            Q(applicant_name__icontains=query) | Q(applicant_name_en__icontains=query) |
            Q(phone_number__icontains=query) |
            Q(loan_request_id__icontains=query)
        )
    if district_id:
        loan_requests = loan_requests.filter(district_id=district_id)
    if branch_id:
        loan_requests = loan_requests.filter(branch_id=branch_id)
    if date_requested:
        loan_requests = loan_requests.filter(date_requested__date=date_requested)
    if loan_request_id:
        loan_requests = loan_requests.filter(loan_request_id__icontains=loan_request_id)
    if status:
        loan_requests = apply_stage_filter(loan_requests, status)
    if committee_status:
        loan_requests = loan_requests.filter(committee_status=committee_status)
    paginator = Paginator(loan_requests.order_by('-date_requested', '-pk'), 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    districts = committee_filter_districts(request.user)
    branches = committee_filter_branches(request.user, district_id)
    scope_limited = not (
        getattr(request.user, 'is_superuser', False)
        or request.user.role in ('superadmin', 'admin')
    )
    list_params = request.GET.copy()
    list_params.pop('page', None)
    context = {
        'page_obj': page_obj,
        'loan_requests': loan_requests,
        "query": query or "",
        'districts': districts,
        'branches': branches,
        'selected_district': district_id,
        'selected_branch': branch_id,
        'selected_date_requested': date_requested,
        'selected_loan_request_id': loan_request_id,
        'selected_status': normalize_stage(status),
        'stage_groups': STAGE_GROUPS,
        'selected_committee_status': committee_status,
        'committee_status_choices': LoanRequest.COMMITTEE_STATUS_CHOICES,
        'queue_my_votes': queue == 'my_votes',
        'is_participant': user_is_approval_participant(request.user),
        'scope_limited': scope_limited,
        'list_query': urlencode(list_params, doseq=True),
    }
    return render(request, 'loans/view_loan_requests_manager.html', context)


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_district(request, district_id):
    district = get_object_or_404(District, pk=district_id)
    if request.method == 'POST':
        form = DistrictForm(request.POST, instance=district)
        if form.is_valid():
            form.save()
            return redirect('manage_districts')
    else:
        form = DistrictForm(instance=district)
    return render(request, 'loans/edit_district.html', {'form': form, 'district': district})


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_regions(request):
    regions = Region.objects.all()
    if request.method == 'POST':
        form = RegionForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_regions')
    else:
        form = RegionForm()
    return render(request, 'loans/manage_regions.html', {'regions': regions, 'form': form})


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_region(request, region_id):
    region = get_object_or_404(Region, pk=region_id)
    if request.method == 'POST':
        form = RegionForm(request.POST, instance=region)
        if form.is_valid():
            form.save()
            return redirect('manage_regions')
    else:
        form = RegionForm(instance=region)
    return render(request, 'loans/edit_region.html', {'form': form, 'region': region})


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_geo_zones(request):
    zones = Zone.objects.select_related('region').all()
    if request.method == 'POST':
        form = ZoneForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_geo_zones')
    else:
        form = ZoneForm()
    return render(request, 'loans/manage_geo_zones.html', {'zones': zones, 'form': form})


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_geo_zone(request, zone_id):
    zone = get_object_or_404(Zone, pk=zone_id)
    if request.method == 'POST':
        form = ZoneForm(request.POST, instance=zone)
        if form.is_valid():
            form.save()
            return redirect('manage_geo_zones')
    else:
        form = ZoneForm(instance=zone)
    return render(request, 'loans/edit_geo_zone.html', {'form': form, 'zone': zone})


@login_required
def load_zones_by_region(request):
    """AJAX: return zones for a region (for Region → Zone → City cascade)."""
    region_id = (request.GET.get('region_id') or '').strip()
    if not region_id.isdigit():
        return JsonResponse([], safe=False)
    zones = Zone.objects.filter(region_id=region_id).order_by('name')
    return JsonResponse(list(zones.values('id', 'name')), safe=False)


@login_required
def load_cities_by_zone(request):
    """AJAX: return cities (woredas) for a zone (for Region → Zone → City cascade)."""
    zone_id = (request.GET.get('zone_id') or '').strip()
    if not zone_id.isdigit():
        return JsonResponse([], safe=False)
    cities = City.objects.filter(zone_id=zone_id).order_by('name')
    return JsonResponse(list(cities.values('id', 'name')), safe=False)


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_cities(request):
    cities = City.objects.select_related('zone', 'zone__region').all()
    if request.method == 'POST':
        form = CityForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_cities')
    else:
        form = CityForm()
        form.fields['zone'].queryset = Zone.objects.none()
    regions = Region.objects.all().order_by('name')
    return render(request, 'loans/manage_cities.html', {'cities': cities, 'form': form, 'regions': regions})


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_city(request, city_id):
    city = get_object_or_404(City, pk=city_id)
    if request.method == 'POST':
        form = CityForm(request.POST, instance=city)
        if form.is_valid():
            form.save()
            return redirect('manage_cities')
    else:
        form = CityForm(instance=city)
        form.fields['zone'].queryset = Zone.objects.filter(region=city.zone.region).order_by('name')
    regions = Region.objects.all().order_by('name')
    return render(request, 'loans/edit_city.html', {'form': form, 'city': city, 'regions': regions})


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_branches(request):
    branches = Branch.objects.select_related('district').all()
    
    paginator = Paginator(branches, 10)  # Show 10 branches per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    if request.method == 'POST':
        form = BranchForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_branches')
    else:
        form = BranchForm()

    context = {
        'form': form,
        'page_obj': page_obj
    }
    return render(request, 'loans/manage_branches.html', context)


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_branch(request, branch_id):
    branch = get_object_or_404(Branch, pk=branch_id)
    if request.method == 'POST':
        form = BranchForm(request.POST, instance=branch)
        if form.is_valid():
            form.save()
            return redirect('manage_branches')
    else:
        form = BranchForm(instance=branch)
    return render(request, 'loans/edit_branch.html', {'form': form, 'branch': branch})

@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_loan_categories(request):
    categories = LoanCategory.objects.all()
    
    paginator = Paginator(categories, 10)  # Show 10 branches per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    if request.method == 'POST':
        form = LoanCategoryForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_loan_categories')
    else:
        form = LoanCategoryForm()
        
    context = {
        'form': form,
        'page_obj': page_obj
    }   
    return render(request, 'loans/manage_loan_categories.html', context)

@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_loan_category_documents(request, category_id):
    """Configure which document types apply to a loan category (loan type)."""
    category = get_object_or_404(LoanCategory, pk=category_id)
    from .models import LoanCategoryDocumentRequirement
    from .document_checklist import ensure_default_requirements_for_category

    if request.method == 'POST':
        action = (request.POST.get('action') or 'save').strip()
        if action == 'seed_defaults':
            n = ensure_default_requirements_for_category(category)
            messages.success(
                request,
                _('Added %(n)s document type(s) from the global catalog (or pack was already set).') % {'n': n},
            )
            return redirect('manage_loan_category_documents', category_id=category.id)

        # Full replace of pack from posted type ids
        selected = request.POST.getlist('document_type_id')
        required_ids = set(request.POST.getlist('is_required'))
        order_map = {}
        for key, val in request.POST.items():
            if key.startswith('order_'):
                try:
                    tid = int(key.replace('order_', '', 1))
                    order_map[tid] = int(val or 0)
                except (ValueError, TypeError):
                    continue

        LoanCategoryDocumentRequirement.objects.filter(category=category).delete()
        created = 0
        for raw_id in selected:
            try:
                tid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if not LoanApplicationDocumentType.objects.filter(pk=tid).exists():
                continue
            LoanCategoryDocumentRequirement.objects.create(
                category=category,
                document_type_id=tid,
                is_required=str(tid) in required_ids,
                order=order_map.get(tid, 0),
            )
            created += 1

        messages.success(request, _('Saved document pack for “%(name)s” (%(created)s type(s)).') % {'name': category.name, 'created': created})
        return redirect('manage_loan_category_documents', category_id=category.id)

    all_types = list(LoanApplicationDocumentType.objects.order_by('order', 'name'))
    existing = {
        r.document_type_id: r
        for r in category.document_requirements.select_related('document_type')
    }
    rows = []
    for dt in all_types:
        req = existing.get(dt.id)
        rows.append({
            'document_type': dt,
            'selected': req is not None,
            'is_required': req.is_required if req else dt.is_required,
            'order': req.order if req else dt.order,
        })
    # Selected-only types that may have been deleted from catalog won't appear — ok
    return render(request, 'loans/manage_loan_category_documents.html', {
        'category': category,
        'rows': rows,
        'pack_count': len(existing),
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_loan_category(request, category_id):
    category = get_object_or_404(LoanCategory, pk=category_id)
    if request.method == 'POST':
        form = LoanCategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            return redirect('manage_loan_categories')
    else:
        form = LoanCategoryForm(instance=category)
    return render(request, 'loans/edit_loan_category.html', {'form': form, 'category': category})

@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_collateral_types(request):
    collateral_types = CollateralType.objects.all()
    
    paginator = Paginator(collateral_types.order_by('name'), 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    if request.method == 'POST':
        form = CollateralTypeForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('manage_collateral_types')
    else:
        form = CollateralTypeForm()
        
    context = {
        'form': form,
        'page_obj': page_obj
    }  
    return render(request, 'loans/manage_collateral_types.html', context)

@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_collateral_type(request, collateral_type_id):
    collateral_type = get_object_or_404(CollateralType, pk=collateral_type_id)
    if request.method == 'POST':
        form = CollateralTypeForm(request.POST, instance=collateral_type)
        if form.is_valid():
            form.save()
            return redirect('manage_collateral_types')
    else:
        form = CollateralTypeForm(instance=collateral_type)
    return render(request, 'loans/edit_collateral_type.html', {'form': form, 'collateral_type': collateral_type})


@login_required
@user_passes_test(_user_can_configure_committees)
def manage_approval_committees(request):
    """Settings: list approval committee levels and who may vote at each."""
    levels = list(
        ApprovalCommitteeLevel.objects.prefetch_related('member_rules')
        .order_by('sequence_order', 'id')
    )
    active_count = sum(1 for lv in levels if lv.is_active)
    level_count = len(levels)
    return render(request, 'loans/manage_approval_committees.html', {
        'levels': levels,
        'level_count': level_count,
        'active_count': active_count,
        'inactive_count': level_count - active_count,
    })


@login_required
@user_passes_test(_user_can_configure_committees)
def add_approval_committee_level(request):
    """Settings: create a level with full options (same as edit, including voters)."""
    from django.db import transaction

    RuleFormSet = get_approval_committee_member_rule_formset(extra=2)

    if request.method == 'POST':
        form = ApprovalCommitteeLevelCreateForm(request.POST)
        formset = RuleFormSet(request.POST, instance=ApprovalCommitteeLevel())
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                level = form.save()
                formset.instance = level
                formset.save()
            messages.success(request, _('Created level “%(name)s”.') % {'name': level.name})
            return redirect('manage_approval_committees')
        messages.error(request, _('Please fix the errors below.'))
        scope_help = dict(ApprovalCommitteeLevel.VOTER_SCOPE_CHOICES).get(
            form.data.get('voter_scope') or ApprovalCommitteeLevel.SCOPE_ORGANIZATION, ''
        )
    else:
        form = ApprovalCommitteeLevelCreateForm(initial={
            'is_active': True,
            'min_approvals_required': 2,
            'min_declines_required': 2,
            'voter_scope': ApprovalCommitteeLevel.SCOPE_ORGANIZATION,
        })
        formset = RuleFormSet(instance=ApprovalCommitteeLevel())
        scope_help = ApprovalCommitteeLevel(
            voter_scope=ApprovalCommitteeLevel.SCOPE_ORGANIZATION,
        ).member_scope_description

    return render(request, 'loans/edit_approval_committee_level.html', {
        'is_create': True,
        'level': None,
        'form': form,
        'formset': formset,
        'scope_help': scope_help,
    })


@login_required
@user_passes_test(_user_can_configure_committees)
def edit_approval_committee_level(request, level_id):
    """Settings: edit thresholds + member rules for one committee level."""
    level = get_object_or_404(ApprovalCommitteeLevel, pk=level_id)
    RuleFormSet = get_approval_committee_member_rule_formset(extra=1)
    if request.method == 'POST':
        form = ApprovalCommitteeLevelForm(request.POST, instance=level)
        formset = RuleFormSet(request.POST, instance=level)
        if form.is_valid() and formset.is_valid():
            form.save()
            formset.save()
            messages.success(request, _('Saved “%(name)s” and its voting rules.') % {'name': level.name})
            return redirect('manage_approval_committees')
        messages.error(request, _('Please fix the errors below.'))
    else:
        form = ApprovalCommitteeLevelForm(instance=level)
        formset = RuleFormSet(instance=level)
    return render(request, 'loans/edit_approval_committee_level.html', {
        'is_create': False,
        'level': level,
        'form': form,
        'formset': formset,
        'scope_help': level.member_scope_description,
    })


@login_required
@user_passes_test(_user_can_configure_committees)
def delete_approval_committee_level(request, level_id):
    """Delete a level only when unused by votes / in-progress loans."""
    if request.method != 'POST':
        return redirect('manage_approval_committees')
    level = get_object_or_404(ApprovalCommitteeLevel, pk=level_id)
    from .models import LoanCommitteeVote, LoanApprovalLevelProgress, LoanRequest

    in_use = (
        LoanCommitteeVote.objects.filter(approval_level=level).exists()
        or LoanApprovalLevelProgress.objects.filter(level=level).exists()
        or LoanRequest.objects.filter(current_approval_level=level).exists()
    )
    if in_use:
        messages.error(
            request,
            _('Cannot delete “%(name)s” — it has votes or loans in progress. Deactivate it instead.') % {'name': level.name},
        )
        return redirect('edit_approval_committee_level', level_id=level.id)
    name = level.name
    level.delete()
    messages.success(request, _('Deleted level “%(name)s”.') % {'name': name})
    return redirect('manage_approval_committees')


@login_required
@user_passes_test(lambda u: u.is_superuser)
def manage_loan_application_document_types(request):
    """Superadmin: document types + per-type auth rules + bank-wide defaults."""
    document_types = LoanApplicationDocumentType.objects.all()
    paginator = Paginator(document_types, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    defaults_form = DocumentAuthenticationDefaultsForm()
    form = LoanApplicationDocumentTypeForm()
    if request.method == 'POST':
        if request.POST.get('form_kind') == 'defaults':
            defaults_form = DocumentAuthenticationDefaultsForm(request.POST)
            if defaults_form.is_valid():
                defaults_form.save()
                messages.success(request, _('Bank-wide document defaults saved.'))
                return redirect('manage_loan_application_document_types')
        else:
            form = LoanApplicationDocumentTypeForm(request.POST)
            if form.is_valid():
                form.save()
                messages.success(request, _('Document type added.'))
                return redirect('manage_loan_application_document_types')
    total_types = LoanApplicationDocumentType.objects.count()
    required_count = LoanApplicationDocumentType.objects.filter(is_required=True).count()
    ref_sample_count = LoanApplicationDocumentType.objects.exclude(
        reference_sample='',
    ).exclude(reference_sample=None).count()
    return render(request, 'loans/manage_loan_application_document_types.html', {
        'form': form,
        'defaults_form': defaults_form,
        'page_obj': page_obj,
        'total_types': total_types,
        'required_count': required_count,
        'ref_sample_count': ref_sample_count,
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def edit_loan_application_document_type(request, document_type_id):
    from .services.reference_sample import process_reference_sample

    doc_type = get_object_or_404(LoanApplicationDocumentType, pk=document_type_id)
    analysis_report = None
    if request.method == 'POST':
        form = LoanApplicationDocumentTypeEditForm(
            request.POST, request.FILES, instance=doc_type,
        )
        if form.is_valid():
            obj = form.save()
            reanalyze = request.POST.get('reanalyze_reference') == '1'
            force_reseed = request.POST.get('force_reseed_phrases') == '1'
            if obj.reference_sample and (reanalyze or 'reference_sample' in request.FILES):
                analysis_report = process_reference_sample(
                    obj,
                    seed_empty_fields=not force_reseed,
                    force_reseed_phrases=force_reseed,
                )
                if analysis_report.get('error'):
                    messages.warning(request, _('Reference sample: %(error)s') % {'error': analysis_report["error"]})
                else:
                    n = len(analysis_report.get('validation_phrases') or [])
                    messages.success(
                        request,
                        _('Reference sample analyzed — %(n)s validation phrase(s) learned from OCR.') % {'n': n},
                    )
            else:
                messages.success(request, _('Document type updated.'))
            return redirect('edit_loan_application_document_type', document_type_id=obj.id)
    else:
        form = LoanApplicationDocumentTypeEditForm(instance=doc_type)
    profile = doc_type.reference_sample_profile or {}
    return render(request, 'loans/edit_loan_application_document_type.html', {
        'form': form,
        'doc_type': doc_type,
        'reference_profile': profile,
        'analysis_report': analysis_report,
    })


@login_required
@user_passes_test(lambda u: u.is_superuser)
def serve_document_type_reference_sample(request, document_type_id):
    """Superadmin: view official reference sample inline."""
    from django.http import FileResponse, Http404
    import mimetypes

    doc_type = get_object_or_404(LoanApplicationDocumentType, pk=document_type_id)
    if not doc_type.reference_sample:
        raise Http404()
    name = doc_type.reference_sample.name.split('/')[-1]
    content_type, _x = mimetypes.guess_type(name)
    if not content_type:
        content_type = 'application/octet-stream'
    response = FileResponse(doc_type.reference_sample.open('rb'), content_type=content_type)
    response['Content-Disposition'] = f'inline; filename="{name}"'
    return response


@login_required
def load_branches(request):
    district_id = request.GET.get('district') or request.GET.get('district_id')
    branches = Branch.objects.filter(district_id=district_id).order_by('name') if district_id else Branch.objects.none()
    return JsonResponse(list(branches.values('id', 'name')), safe=False)

@login_required
@user_passes_test(user_can_access_reports)
def view_report(request):
    from .reporting import filter_choices_for_user, filtered_reporting_queryset, report_filter_values

    params = request.GET
    loan_requests = filtered_reporting_queryset(request.user, params)
    paginator = Paginator(loan_requests, 10)
    page_obj = paginator.get_page(request.GET.get('page'))
    choices = filter_choices_for_user(request.user, district_id=params.get('district_id') or None)
    return render(request, 'loans/view_report.html', {
        'page_obj': page_obj,
        'filters': report_filter_values(params),
        **choices,
    })


@login_required
@user_passes_test(user_can_access_reports)
def generate_report(request):
    """Export filtered loan pipeline as Excel (.xlsx)."""
    from .reporting import (
        build_pipeline_workbook, excel_response, filtered_reporting_queryset, pipeline_export_filename,
    )

    params = request.GET
    qs = filtered_reporting_queryset(request.user, params)
    fmt = (params.get('format') or 'xlsx').lower()
    if fmt == 'csv':
        # Legacy CSV kept for compatibility
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="loan_pipeline.csv"'
        writer = csv.writer(response)
        writer.writerow([
            'ID', 'Applicant', 'Branch', 'Amount', 'Status', 'Committee',
            'Disbursement', 'Date requested', 'Date reviewed',
        ])
        for lr in qs.iterator(chunk_size=2000):
            writer.writerow([
                lr.loan_request_id,
                lr.applicant_name,
                lr.branch.name if lr.branch_id else '',
                lr.amount_requested,
                lr.status,
                lr.get_committee_status_display() if lr.committee_status else '',
                lr.get_disbursement_status_display() if lr.disbursement_status else '',
                lr.date_requested,
                lr.date_reviewed,
            ])
        return response

    bio = build_pipeline_workbook(qs)
    return excel_response(bio, pipeline_export_filename(params))


@login_required
@user_passes_test(user_can_access_reports)
def view_report_options(request):
    """Reports portal is the chart dashboard; keep this URL as a stable alias."""
    target = reverse('branch_report_dashboard')
    qs = request.GET.urlencode()
    if qs:
        target = f'{target}?{qs}'
    return redirect(target)


@login_required
@user_passes_test(user_can_access_reports)
def branch_report_dashboard(request):
    """Branch / portfolio MIS dashboard with export links."""
    from .reporting import (
        active_report_filters, branch_dashboard_stats, dashboard_charts_json,
        engineering_workload_stats, filter_choices_for_user, filtered_reporting_queryset,
        is_engineering_reporter, report_filter_values,
    )

    params = request.GET
    qs = filtered_reporting_queryset(request.user, params)
    stats = branch_dashboard_stats(qs)
    from .dashboard_metrics import approval_tat_by_level, document_fulfillment_stats

    approval_tat = approval_tat_by_level(qs)
    doc_fulfillment = document_fulfillment_stats(qs)
    choices = filter_choices_for_user(request.user, district_id=params.get('district_id') or None)
    eng_stats = None
    if is_engineering_reporter(request.user) or choices.get('show_engineering_workload'):
        eng_stats = engineering_workload_stats(qs)
    recent = list(qs[:12])
    filters = report_filter_values(params)
    return render(request, 'loans/branch_report_dashboard.html', {
        'stats': stats,
        'approval_tat': approval_tat,
        'doc_fulfillment': doc_fulfillment,
        'eng_stats': eng_stats,
        'recent_loans': recent,
        'filters': filters,
        'active_filters': active_report_filters(filters),
        'querystring': request.GET.urlencode(),
        'charts_json': dashboard_charts_json(stats),
        **choices,
    })

@login_required(login_url='login')  # redirect to login page if not logged in
def home(request):
    """Role home: one product landing — not a second dashboard beside CI/Reports."""
    from django.shortcuts import redirect

    role = getattr(request.user, 'role', None)
    if role in ('cooperative_manager', 'operation_manager'):
        return redirect('view_loan_requests_operation_manager')
    if role == 'risk_compliance':
        return redirect('risk_desk')
    if role == 'legal_officer':
        return redirect('legal_desk')
    if role == 'finance_manager':
        return redirect('view_loan_requests_finance_manager')

    from .views_credit_intelligence import credit_intelligence_overview
    return credit_intelligence_overview(request)


@login_required(login_url='login')
def classic_home(request):
    """Legacy status-count dashboard (kept for comparison / fallback)."""
    user = request.user
    role = getattr(user, 'role', None)

    if getattr(user, 'is_superuser', False) or role in ('superadmin', 'admin'):
        loans = LoanRequest.objects.all()
        scope_label = 'Organization-wide'
    elif role == 'loan_officer':
        loans = LoanRequest.objects.filter(assigned_loan_officer=user)
        scope_label = 'Assigned to you'
    elif role == 'branch_manager':
        branch = getattr(user, 'branch', None)
        if branch:
            loans = LoanRequest.objects.filter(branch=branch)
            scope_label = branch.name
        elif getattr(user, 'district_id', None):
            loans = LoanRequest.objects.filter(branch__district=user.district)
            scope_label = getattr(user.district, 'name', 'Your district')
        else:
            loans = LoanRequest.objects.none()
            scope_label = 'No branch assigned'
    else:
        loans = LoanRequest.objects.all()
        scope_label = 'Organization-wide'

    loans = loans.select_related('branch', 'category')
    total_loans = loans.count()
    approved_loans = loans.filter(status='Approved').count()
    pending_loans = loans.filter(status='Pending').count()
    rejected_loans = loans.filter(status='Rejected').count()
    queue_approved = loans.filter(queue_approved=True).count()
    in_appraisal = loans.filter(appraisal_completed_at__isnull=True, assigned_loan_officer__isnull=False).exclude(
        status='Rejected'
    ).count()
    total_amount = loans.aggregate(total=Sum('amount_requested'))['total'] or 0
    approval_rate = round((approved_loans / total_loans) * 100, 1) if total_loans else 0

    if role == 'loan_officer':
        branch_names, branch_counts = ['Assigned to me'], [total_loans]
    elif role == 'branch_manager' and getattr(user, 'branch', None):
        branch_names, branch_counts = [user.branch.name], [total_loans]
    else:
        branch_data = list(
            loans.values('branch__name').annotate(total=Count('id')).order_by('-total')[:12]
        )
        branch_names = [b['branch__name'] or 'Unassigned' for b in branch_data]
        branch_counts = [b['total'] for b in branch_data]

    recent_loans = list(loans.order_by('-date_requested')[:8])

    context = {
        'total_loans': total_loans,
        'approved_loans': approved_loans,
        'pending_loans': pending_loans,
        'rejected_loans': rejected_loans,
        'queue_approved': queue_approved,
        'in_appraisal': in_appraisal,
        'total_amount': total_amount,
        'approval_rate': approval_rate,
        'scope_label': scope_label,
        'recent_loans': recent_loans,
        'branch_names_json': json.dumps(branch_names),
        'branch_counts_json': json.dumps(branch_counts),
    }
    return render(request, 'home.html', context)

EXCEL_UPLOAD_PAGES = {
    'regions': {
        'kind': 'regions',
        'title': 'Upload regions',
        'columns': 'name',
        'url_name': 'upload_regions',
    },
    'zones': {
        'kind': 'zones',
        'title': 'Upload geographic zones',
        'columns': 'region, name  —  for operational districts use Upload districts',
        'url_name': 'upload_zones',
    },
    'cities': {
        'kind': 'cities',
        'title': 'Upload cities / woredas',
        'columns': 'region, zone, name',
        'url_name': 'upload_cities',
    },
    'districts': {
        'kind': 'districts',
        'title': 'Upload districts',
        'columns': 'name  —  legacy name-only “zones” files belong here',
        'url_name': 'upload_districts',
    },
    'branches': {
        'kind': 'branches',
        'title': 'Upload branches',
        'columns': 'district, name  (legacy column “zone” is treated as district)',
        'url_name': 'upload_branches',
    },
    'loan_categories': {
        'kind': 'loan_categories',
        'title': 'Upload loan categories',
        'columns': 'name, appraisal_mode (msme or corporate)',
        'url_name': 'upload_loan_categories',
    },
    'collateral_types': {
        'kind': 'collateral_types',
        'title': 'Upload collateral types',
        'columns': 'name (or collateral), kind (building / land / movable / mixed)',
        'url_name': 'upload_collaterals',
    },
    'users': {
        'kind': 'users',
        'title': 'Upload users',
        'columns': 'username, email, phone_number, role, district, branch, department',
        'url_name': 'upload_users',
        'needs_password': True,
    },
    'loan_requests': {
        'kind': 'loan_requests',
        'title': 'Upload loan requests',
        'columns': 'applicant_name, category, collateral, amount_requested, branch, …',
        'url_name': 'upload_loan_requests',
    },
}


def _excel_upload_view(page_key):
    spec = EXCEL_UPLOAD_PAGES[page_key]

    @login_required
    @user_passes_test(lambda u: u.is_superuser)
    def view(request):
        from loans.excel_import import import_pack, run_import

        if request.method == 'POST' and request.FILES.get('file'):
            uploaded = request.FILES['file']
            update = request.POST.get('update') == '1'
            default_password = (request.POST.get('default_password') or '').strip()
            try:
                if spec.get('pack'):
                    result = import_pack(uploaded, update=update, default_password=default_password)
                else:
                    result = run_import(
                        spec['kind'], uploaded,
                        update=update, default_password=default_password,
                    )
            except Exception as exc:
                messages.error(request, str(exc))
                return redirect(spec['url_name'])
            messages.info(request, result.summary())
            for warning in result.warnings:
                messages.warning(request, warning)
            for error in result.errors:
                messages.error(request, error)
            return redirect(spec['url_name'])
        return render(request, 'backup/upload_excel.html', {'spec': spec})

    view.__name__ = f'upload_{page_key}'
    view.__doc__ = spec['title']
    return view


upload_regions = _excel_upload_view('regions')
upload_zones = _excel_upload_view('zones')
upload_cities = _excel_upload_view('cities')
upload_districts = _excel_upload_view('districts')
upload_branches = _excel_upload_view('branches')
upload_loan_categories = _excel_upload_view('loan_categories')
upload_users = _excel_upload_view('users')
upload_loan_requests = _excel_upload_view('loan_requests')
upload_collaterals = _excel_upload_view('collateral_types')