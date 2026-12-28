from decimal import Decimal, InvalidOperation

from django.contrib import messages
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from group_lending import services
from group_lending.forms import GroupMemberForm, LoanGroupForm, StartApplicationForm
from group_lending.models import (
    CAPACITY_MAX_SHARE,
    COHESION_ITEMS,
    COHESION_PASS_PCT,
    GroupApplicationMember,
    GroupLoanApplication,
    GroupMember,
    LoanGroup,
)


def managers_only(view):
    """Branch and district managers only; everyone else goes home with a short message."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not services.user_can_use_group_lending(request.user):
            messages.warning(request, services.GROUP_ACCESS_MESSAGE)
            return redirect('home')
        return view(request, *args, **kwargs)
    return wrapped


def _decimal(raw):
    raw = (raw or '').strip().replace(',', '')
    if raw == '':
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value >= 0 else None


def _get_group(user, pk) -> LoanGroup:
    group = get_object_or_404(LoanGroup.objects.select_related('branch'), pk=pk)
    if not services.user_can_manage_group(user, group):
        raise Http404('No group found')
    return group


def _get_application(user, pk) -> GroupLoanApplication:
    app = get_object_or_404(
        GroupLoanApplication.objects.select_related('group__branch', 'category', 'loan_request'), pk=pk,
    )
    if not services.user_can_manage_group(user, app.group):
        raise Http404('No application found')
    return app


@login_required
@managers_only
@require_http_methods(['GET', 'POST'])
def group_list(request):
    groups = services.groups_visible_to(request.user)
    q = (request.GET.get('q') or '').strip()
    if q:
        groups = groups.filter(name__icontains=q)
    form = LoanGroupForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        group = form.save(commit=False)
        group.created_by = request.user
        group.save()
        if not services.user_can_manage_group(request.user, group):
            group.delete()
            messages.error(request, 'You can only create groups for your own branch.')
            return redirect('group_lending:group_list')
        messages.success(request, f'Group “{group.name}” created. Add at least {services.min_members()} members.')
        return redirect('group_lending:group_detail', pk=group.pk)
    return render(request, 'group_lending/group_list.html', {
        'groups': groups.prefetch_related('members').order_by('branch__name', 'name'),
        'form': form,
        'q': q,
        'min_members': services.min_members(),
    })


@login_required
@managers_only
@require_http_methods(['GET', 'POST'])
def group_detail(request, pk):
    group = _get_group(request.user, pk)
    member_form = GroupMemberForm(prefix='m')
    member_form.group = group
    start_form = StartApplicationForm(group=group, prefix='a')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_member':
            member_form = GroupMemberForm(request.POST, prefix='m')
            member_form.group = group
            if member_form.is_valid():
                member = member_form.save(commit=False)
                member.group = group
                member.save()
                messages.success(request, f'{member.full_name} added.')
                return redirect('group_lending:group_detail', pk=group.pk)
        elif action == 'deactivate_member':
            member = get_object_or_404(GroupMember, pk=request.POST.get('member_id'), group=group)
            if member.application_lines.filter(
                application__status__in=[GroupLoanApplication.STATUS_DRAFT, GroupLoanApplication.STATUS_APPRAISED],
            ).exists():
                messages.error(request, f'{member.full_name} is in an open loan application.')
            else:
                member.is_active = False
                member.save(update_fields=['is_active'])
                messages.success(request, f'{member.full_name} removed from the group.')
            return redirect('group_lending:group_detail', pk=group.pk)
        elif action == 'start_application':
            start_form = StartApplicationForm(request.POST, group=group, prefix='a')
            amounts = {}
            for member in group.active_members():
                value = _decimal(request.POST.get(f'amount_{member.id}'))
                if value:
                    amounts[member.id] = value
            if start_form.is_valid():
                data = start_form.cleaned_data
                try:
                    app = services.create_application(
                        group=group,
                        category=data['category'],
                        purpose=data['purpose'],
                        term_months=data['term_months'],
                        annual_rate_pct=data['annual_rate_pct'],
                        member_amounts=amounts,
                        officer=data['officer'],
                        user=request.user,
                    )
                except ValueError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, f'Loan application (cycle {app.cycle_number}) opened.')
                    return redirect('group_lending:application_detail', pk=app.pk)

    return render(request, 'group_lending/group_detail.html', {
        'group': group,
        'members': group.members.all(),
        'active_count': group.active_members().count(),
        'total_savings': group.active_members().aggregate(total=Sum('savings_balance'))['total'] or 0,
        'applications': group.applications.select_related('category').all(),
        'member_form': member_form,
        'start_form': start_form,
        'min_members': services.min_members(),
    })


@login_required
@managers_only
@require_http_methods(['GET', 'POST'])
def application_detail(request, pk):
    app = _get_application(request.user, pk)
    editable = app.status == GroupLoanApplication.STATUS_DRAFT

    if request.method == 'POST':
        action = request.POST.get('action')
        back = redirect('group_lending:application_detail', pk=app.pk)
        if action == 'upload_document' and editable:
            from loans.models import LoanApplicationDocumentType

            doc_type = get_object_or_404(LoanApplicationDocumentType, pk=request.POST.get('document_type'))
            upload = request.FILES.get('file')
            if not upload:
                messages.error(request, 'Choose a file to upload.')
            else:
                services.upload_group_document(app, document_type=doc_type, uploaded_file=upload, user=request.user)
                messages.success(request, f'{doc_type.name} added to every loan file in this group.')
            return back
        guarantee_line_id = action[len('guarantee:'):] if (action or '').startswith('guarantee:') else ''
        if (action in ('save_appraisal', 'finish') or guarantee_line_id) and editable:
            lines = {}
            for line in app.member_lines.all():
                lines[line.id] = {
                    'monthly_income': _decimal(request.POST.get(f'income_{line.id}')),
                    'monthly_expenses': _decimal(request.POST.get(f'expenses_{line.id}')),
                    'other_debt_payments': _decimal(request.POST.get(f'debt_{line.id}')),
                    'recommended_amount': _decimal(request.POST.get(f'recommended_{line.id}')),
                }
            services.save_appraisal(
                app,
                lines=lines,
                cohesion=request.POST.getlist('cohesion'),
                recommendation=request.POST.get('recommendation') or '',
                comment=request.POST.get('appraisal_comment') or '',
            )
            if guarantee_line_id:
                line = get_object_or_404(GroupApplicationMember, pk=guarantee_line_id, application=app)
                services.confirm_guarantee(line, request.user)
                messages.success(request, f'Joint guarantee confirmed for {line.member.full_name}.')
            elif action == 'finish':
                errors = services.finish_appraisal(app, request.user)
                if errors:
                    for err in errors[:12]:
                        messages.error(request, err)
                else:
                    messages.success(request, 'Group appraisal finished. You can now submit to the committee.')
            else:
                messages.success(request, 'Appraisal saved.')
            return back
        if action == 'submit' and app.status == GroupLoanApplication.STATUS_APPRAISED:
            errors = services.submit_to_committee(app, request.user, notes=request.POST.get('notes') or '')
            if errors:
                for err in errors[:12]:
                    messages.error(request, err)
            else:
                messages.success(request, 'All loans of this group were submitted to the approval committee.')
            return back
        if action == 'reopen' and app.status == GroupLoanApplication.STATUS_APPRAISED:
            if services.reopen_appraisal(app):
                messages.info(request, 'Appraisal reopened for changes.')
            return back
        if action == 'cancel':
            ok, msg = services.cancel_application(app)
            (messages.success if ok else messages.error)(request, msg)
            return back
        messages.error(request, 'That action is not available now.')
        return back

    from loans.document_checklist import checklist_for_category

    from group_lending.coverage import group_collateral_cover

    checklist = checklist_for_category(app.category)
    return render(request, 'group_lending/application_detail.html', {
        'app': app,
        'cover': group_collateral_cover(app),
        'group': app.group,
        'lines': list(app.participating()),
        'loans': app.loan_requests(),
        'editable': editable,
        'cohesion_items': [(k, label, (app.cohesion or {}).get(k, False)) for k, label in COHESION_ITEMS],
        'cohesion_pass_pct': COHESION_PASS_PCT,
        'capacity_pct': int(CAPACITY_MAX_SHARE * 100),
        'blockers': services.appraisal_blockers(app) if editable else [],
        'document_types': list(checklist),
        'group_documents': app.documents.select_related('document_type').all(),
    })
