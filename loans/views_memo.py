"""Committee memo page: drafted from the file, editable by members, printable."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .committee import user_can_view_committee_loan
from .committee_memo import _money, draft_memo, gather_facts, latest_memo, memo_sections
from .models import LoanRequest
from django.utils.translation import gettext as _

# Figures worth flagging when the file has moved on since the memo was drafted.
WATCHED = [
    ('amount_requested', 'Amount requested'), ('amount_recommended', 'Recommended amount'),
    ('recommendation', 'Officer recommendation'), ('dscr', 'DSCR'), ('stressed_dscr', 'Stressed DSCR'),
    ('coverage', 'Collateral cover'), ('score', 'Credit score'), ('es_category', 'E&S category'),
    ('risk_reviewed', 'Risk sign-off'), ('current_level', 'Committee level'),
]


def user_can_use_memo(user, loan) -> bool:
    return user_can_view_committee_loan(user, loan)


def _changes(old: dict, new: dict):
    out = []
    for key, label in WATCHED:
        if old.get(key) != new.get(key):
            out.append(label)
    if len(old.get('conditions') or []) != len(new.get('conditions') or []):
        out.append('Conditions')
    if len(old.get('open_items') or []) != len(new.get('open_items') or []):
        out.append('Open items')
    return out


@login_required
def committee_memo_view(request, loan_request_id):
    loan = get_object_or_404(LoanRequest.objects.select_related('branch', 'district', 'category'), pk=loan_request_id)
    if not user_can_use_memo(request.user, loan):
        messages.warning(request, _('You do not have access to this committee memo.'))
        return redirect('view_loan_requests_manager')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'redraft':
            memo = draft_memo(loan, request.user)
            messages.success(request, _('Memo redrafted from the file as it stands now.'))
        elif action == 'save':
            memo = latest_memo(loan)
            summary = (request.POST.get('summary') or '').strip()
            if memo is None or not summary:
                messages.error(request, _('The summary cannot be empty.'))
                return redirect('committee_memo', loan_request_id=loan.pk)
            memo.summary = summary[:4000]
            memo.questions = [q.strip(' -•\t') for q in (request.POST.get('questions') or '').splitlines()
                              if q.strip(' -•\t')][:12]
            memo.edited_by = request.user
            memo.edited_at = timezone.now()
            memo.save(update_fields=['summary', 'questions', 'edited_by', 'edited_at'])
            messages.success(request, _('Memo saved.'))
        return redirect('committee_memo', loan_request_id=loan.pk)

    memo = latest_memo(loan)
    if memo is None:
        memo = draft_memo(loan, request.user)
    changed = _changes(memo.facts, gather_facts(loan))
    f = memo.facts
    return render(request, 'loans/committee_memo.html', {
        'loan_request': loan,
        'memo': memo,
        'f': f,
        'amount_text': _money(f.get('amount_requested')),
        'sections': memo_sections(memo),
        'changed': changed,
        'unmet_conditions': [c for c in f.get('conditions') or [] if c.get('before_disbursement') and not c.get('fulfilled')],
        'drafts': loan.committee_memos.count(),
        'editing': request.GET.get('edit') == '1',
        'auto_print': request.GET.get('print') == '1',
        'questions_text': '\n'.join(memo.questions or []),
    })
