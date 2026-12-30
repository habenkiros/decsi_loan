"""Collections follow-up pages: My collections, promises, demand notice, SMS switch, scoreboard, policy."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from loans import collections_followup as cf
from loans.book_ops import disbursed_loans_qs, user_can_access_book_ops
from loans.models import CollectionsPolicy, LoanCollectionAction, LoanCollectionCase, PromiseToPay
from loans.pagination import paginate

VIEWS = [('', 'All overdue'), ('new', 'New today'), ('late', 'Action late'), ('promises', 'Open promises'),
         ('flagged', 'Broken promises')]


def _loan(user, loan_id):
    return get_object_or_404(disbursed_loans_qs(user), pk=loan_id)


def _dec(value):
    try:
        return Decimal(str(value).replace(',', '').strip()) if str(value or '').strip() else None
    except InvalidOperation:
        return None


@login_required
@user_passes_test(user_can_access_book_ops)
def my_collections(request):
    view = (request.GET.get('view') or '').strip()
    if view not in dict(VIEWS):
        view = ''
    officer_id = None
    if request.user.role != 'loan_officer':
        try:
            officer_id = int(request.GET.get('officer') or 0) or None
        except ValueError:
            officer_id = None
    qs = cf.list_queryset(request.user, officer_id=officer_id, view=view)
    page_obj = paginate(request, qs)
    officers = []
    if request.user.role != 'loan_officer':
        ids = (disbursed_loans_qs(request.user).filter(collection_case__isnull=False)
               .exclude(collection_case__stage='current')
               .values_list('assigned_loan_officer_id', flat=True).distinct())
        officers = get_user_model().objects.filter(pk__in=[i for i in ids if i]).order_by('first_name', 'username')
    return render(request, 'loans/my_collections.html', {
        'page_obj': page_obj,
        'rows': cf.rows_for(page_obj.object_list),
        'view': view, 'views': VIEWS,
        'counts': cf.list_counts(request.user, officer_id),
        'officers': officers, 'officer_id': officer_id,
        'title': 'My collections' if request.user.role == 'loan_officer' else 'Collections follow-up',
    })


def case_context(loan) -> dict:
    """For the collections loan page."""
    case = cf.refresh_case(loan, notify=False)
    return {
        'case': case,
        'case_missing': cf.missing_actions(loan, case),
        'case_required': cf.REQUIRED_TEXT.get(case.stage, ''),
        'promises': loan.promises_to_pay.select_related('made_by')[:10],
        'open_promise': cf.open_promise(loan),
        'promise_channels': PromiseToPay.CHANNEL_CHOICES,
        'action_kinds': LoanCollectionAction.KIND_CHOICES,
        'action_results': LoanCollectionAction.RESULT_CHOICES,
        'sms_rows': loan.collection_sms.select_related('guarantor')[:10],
        'guarantor_rows': cf.guarantor_notice_rows(loan, case),
    }


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def promise_add(request, loan_request_id):
    loan = _loan(request.user, loan_request_id)
    try:
        promised = parse_date(request.POST.get('promised_date') or '')
        if promised is None:
            raise ValueError('Enter the promised date.')
        cf.make_promise(loan, request.user, amount=_dec(request.POST.get('amount')), promised_date=promised,
                        channel=request.POST.get('channel') or '', note=request.POST.get('note') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'Promise to pay recorded. It is checked against the CBS file after the date.')
    return redirect('collections_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def promise_cancel(request, loan_request_id, promise_id):
    loan = _loan(request.user, loan_request_id)
    promise = get_object_or_404(PromiseToPay, pk=promise_id, loan_request=loan)
    try:
        cf.cancel_promise(promise, request.user, request.POST.get('reason') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'Promise cancelled.')
    return redirect('collections_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def sms_toggle(request, loan_request_id):
    loan = _loan(request.user, loan_request_id)
    off = request.POST.get('off') == '1'
    try:
        cf.set_sms_off(loan, request.user, off=off, reason=request.POST.get('reason') or '')
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'SMS reminders stopped for this loan.' if off else 'SMS reminders turned back on.')
    return redirect('collections_loan', loan_request_id=loan.id)


@login_required
@user_passes_test(user_can_access_book_ops)
@require_POST
def demand_notice(request, loan_request_id):
    loan = _loan(request.user, loan_request_id)
    ctx = cf.demand_context(loan, request.user)
    pdf = cf.demand_pdf(ctx)
    cf.record_action(loan, request.user, kind=LoanCollectionAction.KIND_DEMAND,
                     notes=f'Demand notice {ctx["reference"]} printed; pay by {ctx["pay_by"]:%d %b %Y}.')
    resp = HttpResponse(pdf, content_type='application/pdf')
    resp['Content-Disposition'] = f'inline; filename="demand_notice_{loan.loan_request_id or loan.pk}.pdf"'
    return resp


@login_required
@user_passes_test(user_can_access_book_ops)
def scoreboard(request):
    by = 'officer' if request.GET.get('by') == 'officer' else 'branch'
    return render(request, 'loans/collections_scoreboard.html', {'s': cf.scoreboard(request.user, by=by)})


POLICY_INT_FIELDS = (
    'reminder_max_days', 'demand_max_days', 'escalated_max_days', 'reminder_action_days', 'demand_action_days',
    'escalated_action_days', 'recovery_action_days', 'promise_tolerance_percent', 'broken_promises_flag',
    'demand_pay_days', 'sms_days_before_due', 'sms_quiet_start_hour', 'sms_quiet_end_hour',
    'guarantor_sms_after_days',
)
SMS_KINDS = (('due_soon', 'Payment due soon'), ('overdue', 'Overdue'), ('promise_thanks', 'Promise noted'),
             ('promise_reminder', 'Promise reminder (day before)'), ('repeat_invite', 'Repeat loan invitation'),
             ('guarantor_arrears', 'Guarantor: loan in arrears'))


@login_required
@user_passes_test(cf.can_edit_policy)
def policy_edit(request):
    policy = cf.get_policy()
    if request.method == 'POST':
        errors = []
        values = {}
        for name in POLICY_INT_FIELDS:
            try:
                values[name] = int(request.POST.get(name) or getattr(policy, name))
            except ValueError:
                errors.append(f'{CollectionsPolicy._meta.get_field(name).verbose_name}: enter a whole number.')
        if not errors:
            if not (0 < values['reminder_max_days'] < values['demand_max_days'] < values['escalated_max_days']):
                errors.append('Stage limits must go up: reminder < demand < escalated.')
            if not (0 <= values['sms_quiet_start_hour'] < values['sms_quiet_end_hour'] <= 24):
                errors.append('SMS hours: the start must be before the end (0–24).')
            if values['promise_tolerance_percent'] > 50:
                errors.append('Promise tolerance can be at most 50%.')
            if values['guarantor_sms_after_days'] < 1:
                errors.append('Guarantor SMS: days past due must be at least 1.')
        if errors:
            for e in errors:
                messages.error(request, e)
            return redirect('collections_policy')
        for name, v in values.items():
            setattr(policy, name, v)
        policy.sms_enabled = request.POST.get('sms_enabled') == '1'
        policy.guarantor_sms_enabled = request.POST.get('guarantor_sms_enabled') == '1'
        lang = request.POST.get('sms_default_language')
        policy.sms_default_language = lang if lang in ('en', 'ti') else policy.sms_default_language
        policy.sms_contact_phone = (request.POST.get('sms_contact_phone') or '').strip()[:30]
        text = (request.POST.get('demand_letter_text') or '').strip()
        if text:
            policy.demand_letter_text = text
        templates = dict(policy.sms_templates or {})
        for kind, _label in SMS_KINDS:
            for lang in ('en', 'ti'):
                t = (request.POST.get(f'sms_{kind}_{lang}') or '').strip()
                if t:
                    templates.setdefault(kind, {})[lang] = t[:480]
        policy.sms_templates = templates
        policy.save()
        messages.success(request, 'Collections policy saved. Stages are recalculated in the next hourly run.')
        return redirect('collections_policy')
    from loans.models import DEFAULT_SMS_TEMPLATES

    sms_rows = []
    for kind, label in SMS_KINDS:
        cur = (policy.sms_templates or {}).get(kind, {})
        sms_rows.append({'kind': kind, 'label': label,
                         'en': cur.get('en') or DEFAULT_SMS_TEMPLATES[kind]['en'],
                         'ti': cur.get('ti') or DEFAULT_SMS_TEMPLATES[kind]['ti']})
    return render(request, 'loans/collections_policy.html', {'policy': policy, 'sms_rows': sms_rows})
