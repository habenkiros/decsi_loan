"""Simple KYC / document / AML status chips for Digital Apply and staff screens.

Only reads results the existing checks already stored (Fayda eKYC, document
authenticity checks, sanctions/PEP screening and compliance cases). Nothing here
runs a check. Each chip: {'key', 'label', 'state': ok|warn|bad|neutral, 'text', 'title'}.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from django.utils.translation import gettext as _, ngettext

OK, WARN, BAD, NEUTRAL = 'ok', 'warn', 'bad', 'neutral'


def _chip(key, label, state, text, title=''):
    return {'key': key, 'label': label, 'state': state, 'text': text, 'title': title or f'{label}: {text}'}


def _fayda_chip(status: str, fin: str = '') -> dict:
    status = (status or '').strip().lower()
    if status == 'verified':
        return _chip('fayda', _('Fayda KYC'), OK, _('Verified'))
    if status == 'mismatch':
        return _chip('fayda', _('Fayda KYC'), BAD, _('Details do not match'))
    if status == 'failed':
        return _chip('fayda', _('Fayda KYC'), BAD, _('Failed'))
    if status == 'pending':
        return _chip('fayda', _('Fayda KYC'), WARN, _('Pending'))
    if fin:
        return _chip('fayda', _('Fayda KYC'), WARN, _('Not verified yet'))
    return _chip('fayda', _('Fayda KYC'), NEUTRAL, _('Not done'))


def _sanctions_enabled() -> bool:
    from frontlink.roles import is_front

    if is_front():
        from frontlink.remote import capability

        return bool(capability('sanctions_enabled'))
    from loans.compliance.sanctions_screen import provider_mode

    return provider_mode() != 'off'


# --------------------------------------------------------------------------- Digital Apply

def chips_for_application(application) -> List[dict]:
    """Before submit: Fayda from the account, document check from uploads, AML after submit."""
    from frontlink.roles import is_front

    if is_front() and application.in_bank:
        from frontlink.snapshot import front_chips

        return front_chips(application)
    if application.loan_request_id:
        # Never show screening results or open cases to the applicant (no tipping-off).
        chips = [c for c in chips_for_loan(application.loan_request) if c['key'] != 'aml']
        if _sanctions_enabled():
            chips.append(_chip('aml', _('AML / sanctions'), NEUTRAL, _('Part of branch review')))
        return chips

    acct = application.applicant if application.applicant_id else None
    chips = [_fayda_chip(getattr(acct, 'fayda_status', ''), getattr(acct, 'fayda_fin', ''))]

    from applicant_portal.services import missing_required_documents

    uploaded = application.documents.count()
    missing = missing_required_documents(application) if application.category_id else []
    if not uploaded:
        chips.append(_chip('documents', _('Document check'), NEUTRAL, _('No files yet')))
    elif missing:
        chips.append(_chip(
            'documents', _('Document check'), WARN, _('%(n)s required missing') % {'n': len(missing)},
            title=_('Uploaded files passed the file checks. Still missing: %(docs)s') % {'docs': ', '.join(missing)},
        ))
    else:
        chips.append(_chip('documents', _('Document check'), OK, _('Files accepted'),
            title=_('All required files passed the file type, size and content checks. '
                    'The branch confirms authenticity after you submit.'),
        ))

    if _sanctions_enabled():
        chips.append(_chip('aml', _('AML / sanctions'), NEUTRAL, _('Checked after submit'),
            title=_('Screening runs automatically when you submit.'),
        ))
    return chips


# --------------------------------------------------------------------------- staff loan

def _documents_chip(statuses: List[str]) -> dict:
    if not statuses:
        return _chip('documents', _('Document check'), NEUTRAL, _('No files'))
    if 'rejected' in statuses:
        return _chip('documents', _('Document check'), BAD, _('Rejected file'))
    if 'needs_review' in statuses:
        n = statuses.count('needs_review')
        return _chip('documents', _('Document check'), WARN, _('%(n)s to review') % {'n': n})
    if 'pending' in statuses:
        return _chip('documents', _('Document check'), NEUTRAL, _('Checks running'))
    if all(s == 'verified' for s in statuses):
        return _chip('documents', _('Document check'), OK, _('Verified'))
    return _chip('documents', _('Document check'), OK, _('Auto-passed'),
                 title=_('Document check: integrity checks passed; staff verification may still be pending.'))


def _aml_chip(latest_screen, open_cases: int, enabled: bool) -> Optional[dict]:
    if open_cases:
        return _chip('aml', _('AML / sanctions'), BAD, ngettext('%(n)s open case', '%(n)s open cases', open_cases) % {'n': open_cases})
    if latest_screen is None:
        if not enabled:
            return None
        return _chip('aml', _('AML / sanctions'), NEUTRAL, _('Not screened'))
    if latest_screen.get('hit'):
        return _chip('aml', _('AML / sanctions'), WARN, _('Possible match (case closed)'))
    meta = latest_screen.get('metadata') or {}
    if meta.get('error') or meta.get('live_error'):
        return _chip('aml', _('AML / sanctions'), WARN, _('Screening error'))
    if meta.get('skipped'):
        return _chip('aml', _('AML / sanctions'), NEUTRAL, _('Not screened'))
    return _chip('aml', _('AML / sanctions'), OK, _('Clear'))


_OPEN_CASE_STATUSES = ('open', 'investigating', 'escalated')
_AML_CASE_TYPES = ('aml', 'sanctions')


def chips_for_loans(loans) -> Dict[int, List[dict]]:
    """Chips for many loans in four queries (for list pages)."""
    from django.db.models import Count

    from loans.models import ComplianceCase, LoanRequestDocument, SanctionsScreeningResult

    loans = list(loans)
    ids = [ln.pk for ln in loans]
    if not ids:
        return {}
    doc_statuses: Dict[int, List[str]] = {i: [] for i in ids}
    for lid, status in LoanRequestDocument.objects.filter(loan_request_id__in=ids).values_list(
        'loan_request_id', 'auth_status',
    ):
        doc_statuses[lid].append(status)
    latest: Dict[int, dict] = {}
    for row in (
        SanctionsScreeningResult.objects.filter(loan_request_id__in=ids)
        .order_by('loan_request_id', '-screened_at', '-id')
        .values('loan_request_id', 'hit', 'metadata')
    ):
        latest.setdefault(row['loan_request_id'], row)
    open_cases = dict(
        ComplianceCase.objects.filter(
            loan_request_id__in=ids, status__in=_OPEN_CASE_STATUSES, case_type__in=_AML_CASE_TYPES,
        ).values_list('loan_request_id').annotate(n=Count('id')).values_list('loan_request_id', 'n')
    )
    enabled = _sanctions_enabled()
    out = {}
    for ln in loans:
        chips = [
            _fayda_chip(getattr(ln, 'fayda_status', ''), getattr(ln, 'fayda_fin', '')),
            _documents_chip(doc_statuses.get(ln.pk, [])),
        ]
        aml = _aml_chip(latest.get(ln.pk), open_cases.get(ln.pk, 0), enabled)
        if aml:
            chips.append(aml)
        out[ln.pk] = chips
    return out


def chips_for_loan(loan) -> List[dict]:
    return chips_for_loans([loan]).get(loan.pk, [])
