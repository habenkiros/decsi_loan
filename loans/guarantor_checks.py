"""Guarantor checks: identity, exposure, own arrears, capacity and the product's rules.

Every finding is shown on the loan. A finding is a *block* only when the product's
guarantor rules make it one (LoanCategory.guarantor_*); blocks stop the file going to
committee (committee.officer_can_submit_to_committee) and show in the file blockers.

Nothing here calls Fayda or T24 on its own: run_cbs_check and record_fayda_profile
store what the lookups returned, and the checks read those stored values.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from django.db.models import Q
from django.utils import timezone

OK = 'ok'
INFO = 'info'
WARN = 'warn'
BLOCK = 'block'

CLOSED_LOAN_STATUSES = ('rejected', 'cancelled', 'withdrawn')


# ---------------------------------------------------------------- helpers

def _tokens(name: str) -> set:
    return {t for t in str(name or '').lower().replace('-', ' ').replace('.', ' ').split() if len(t) > 1}


def names_match(a: str, b: str) -> Optional[bool]:
    """True when two names share at least two words (or all words of the shorter one)."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return None
    common = ta & tb
    return len(common) >= min(2, len(ta), len(tb))


def _q2(v) -> Decimal:
    return Decimal(v).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _finding(key: str, level: str, text: str, area: str) -> Dict[str, str]:
    return {'key': key, 'level': level, 'text': text, 'area': area}


def open_loan_q(prefix: str = '') -> Q:
    """Loans still live: not rejected or declined, and not closed in T24."""
    from loans.models import CbsLoanPosition, LoanRequest

    p = prefix
    dead = Q(**{f'{p}status__iexact': CLOSED_LOAN_STATUSES[0]})
    for s in CLOSED_LOAN_STATUSES[1:]:
        dead |= Q(**{f'{p}status__iexact': s})
    dead |= Q(**{f'{p}committee_status': LoanRequest.COMMITTEE_DECLINED})
    dead |= Q(**{f'{p}cbs_position__cbs_status': CbsLoanPosition.STATUS_CLOSED})
    return ~dead


def _person_q(g, *, fin_field: str, cust_field: str, phone_field: str) -> Optional[Q]:
    q = None
    for field, value in ((fin_field, (g.fayda_fin or '').strip()),
                         (cust_field, (g.customer_number or '').strip()),
                         (phone_field, (g.phone_number or '').strip())):
        if not value:
            continue
        part = Q(**{f'{field}__iexact': value}) if field == cust_field else Q(**{field: value})
        q = part if q is None else (q | part)
    return q


def loan_amount(loan) -> Decimal:
    from loans.repeat_loans import base_amount

    return base_amount(loan)


def amount_guaranteed(g, guarantor_count: int) -> Decimal:
    if g.guaranteed_amount:
        return _q2(g.guaranteed_amount)
    n = max(1, guarantor_count)
    return _q2(loan_amount(g.loan_request) / n)


def other_guarantees(g) -> List[Any]:
    """Other open loans (any branch) the same person already guarantees."""
    from loans.models import LoanGuarantor

    q = _person_q(g, fin_field='fayda_fin', cust_field='customer_number', phone_field='phone_number')
    if q is None:
        return []
    return list(
        LoanGuarantor.objects.filter(q).filter(open_loan_q('loan_request__'))
        .exclude(loan_request_id=g.loan_request_id)
        .select_related('loan_request', 'loan_request__branch')
        .order_by('-created_at')[:20]
    )


def own_loans(g) -> List[Any]:
    """The guarantor's own loans as a borrower (Loan Hub files, with T24 position when imported)."""
    from loans.models import LoanRequest

    q = None
    if (g.customer_number or '').strip():
        q = Q(customer_number__iexact=g.customer_number.strip())
    if (g.fayda_fin or '').strip():
        part = Q(fayda_fin=g.fayda_fin.strip())
        q = part if q is None else (q | part)
    if (g.phone_number or '').strip() and (g.full_name or '').strip():
        part = Q(phone_number=g.phone_number.strip(), applicant_name__iexact=g.full_name.strip())
        q = part if q is None else (q | part)
    if q is None:
        return []
    return list(
        LoanRequest.objects.filter(q).filter(open_loan_q())
        .exclude(pk=g.loan_request_id)
        .select_related('branch')
        .order_by('-date_requested')[:20]
    )


def _position(loan):
    try:
        return loan.cbs_position
    except Exception:
        return None


# ---------------------------------------------------------------- per guarantor

def guarantor_findings(g, category, guarantor_count: int) -> Dict[str, Any]:
    from loans.models import LoanGuarantor

    findings: List[Dict[str, str]] = []
    loan = g.loan_request
    amount = amount_guaranteed(g, guarantor_count)

    # Not the applicant
    same_person = (
        (g.fayda_fin and loan.fayda_fin and g.fayda_fin == loan.fayda_fin)
        or (g.customer_number and loan.customer_number
            and g.customer_number.strip().lower() == loan.customer_number.strip().lower())
    )
    if same_person:
        findings.append(_finding('is_applicant', BLOCK, 'Same Fayda FIN or customer number as the applicant.', 'identity'))

    # Identity: Fayda
    if g.fayda_verified_at:
        match = names_match(g.full_name, g.fayda_name)
        if match is False:
            findings.append(_finding('fayda_name', WARN, f'Name in Fayda is “{g.fayda_name}”.', 'identity'))
        else:
            demo = ' (demo data)' if (g.fayda_provider or '').startswith('mock') else ''
            findings.append(_finding('fayda_ok', OK, f'Fayda verified{demo}.', 'identity'))
    elif getattr(category, 'guarantor_require_fayda', False):
        findings.append(_finding('fayda_missing', BLOCK, 'Fayda FIN not verified.', 'identity'))
    elif not g.fayda_fin:
        findings.append(_finding('fayda_missing', WARN, 'No Fayda FIN recorded.', 'identity'))
    else:
        findings.append(_finding('fayda_unverified', WARN, 'Fayda FIN not verified yet.', 'identity'))

    # Identity: T24
    if g.customer_number:
        if g.cbs_checked_at:
            if g.cbs_name and names_match(g.full_name, g.cbs_name) is False:
                findings.append(_finding('cbs_name', WARN, f'Name in T24 is “{g.cbs_name}”.', 'identity'))
        else:
            findings.append(_finding('cbs_unchecked', WARN, 'DECSI customer — look them up in T24.', 'identity'))

    # Own loans and arrears
    max_dpd = getattr(category, 'guarantor_max_days_past_due', None)
    loans_own = own_loans(g)
    worst = None
    worst_ref = ''
    for ln in loans_own:
        pos = _position(ln)
        dpd = getattr(pos, 'days_past_due', None) if pos else None
        if dpd is not None and (worst is None or dpd > worst):
            worst, worst_ref = dpd, ln.loan_request_id
    if worst:
        level = BLOCK if (max_dpd is not None and worst > max_dpd) else WARN
        findings.append(_finding('own_arrears', level,
                                 f'Own loan {worst_ref} is {worst} days past due.', 'arrears'))
    if g.cbs_npl_amount and g.cbs_npl_amount > 0:
        level = BLOCK if max_dpd is not None else WARN
        demo = ' (demo data)' if (g.cbs_provider or '').startswith('mock') else ''
        findings.append(_finding('own_npl', level,
                                 f'T24 shows {g.cbs_npl_amount:,.2f} ETB non-performing{demo}.', 'arrears'))
    if loans_own and not worst:
        findings.append(_finding('own_loans', INFO,
                                 f'Borrower on {len(loans_own)} open loan{"s" if len(loans_own) != 1 else ""}, none in arrears.',
                                 'arrears'))

    # Exposure: other guarantees
    others = other_guarantees(g)
    limit = getattr(category, 'guarantor_max_open_guarantees', None)
    if others:
        refs = ', '.join(o.loan_request.loan_request_id for o in others[:4])
        more = f' and {len(others) - 4} more' if len(others) > 4 else ''
        level = BLOCK if (limit is not None and len(others) > limit) else WARN
        limit_txt = f' (limit {limit})' if limit is not None else ''
        findings.append(_finding('exposure', level,
                                 f'Already guarantees {len(others)} open loan{"s" if len(others) != 1 else ""}{limit_txt}: {refs}{more}.',
                                 'exposure'))

    # Capacity
    multiple = getattr(category, 'guarantor_income_multiple', None)
    income = g.monthly_income_etb
    if multiple:
        if not income:
            findings.append(_finding('income_missing', BLOCK, 'Monthly income needed for the capacity check.', 'capacity'))
        else:
            cap = _q2(Decimal(income) * Decimal(multiple))
            if amount > cap:
                findings.append(_finding('capacity', BLOCK,
                                         f'Guarantees {amount:,.2f} ETB; limit is {cap:,.2f} ({multiple:g} × monthly income).',
                                         'capacity'))
            else:
                findings.append(_finding('capacity_ok', OK,
                                         f'Guarantees {amount:,.2f} ETB, within {cap:,.2f}.', 'capacity'))
    elif not income:
        findings.append(_finding('income_missing', WARN, 'No monthly income recorded.', 'capacity'))
    if g.income_verified_at:
        findings.append(_finding('income_verified', OK, 'Income verified.', 'capacity'))
    elif getattr(category, 'guarantor_require_verified_income', False):
        findings.append(_finding('income_unverified', BLOCK, 'Income not verified from evidence.', 'capacity'))

    # Spouse consent
    if g.marital_status == LoanGuarantor.MARRIED and not g.spouse_consent_at:
        level = BLOCK if getattr(category, 'guarantor_require_spouse_consent', False) else WARN
        findings.append(_finding('spouse_consent', level, 'Married — spouse consent not recorded.', 'consent'))

    level = BLOCK if any(f['level'] == BLOCK for f in findings) else (
        WARN if any(f['level'] == WARN for f in findings) else OK)
    return {
        'guarantor': g,
        'amount': amount,
        'findings': findings,
        'level': level,
        'other_guarantees': others,
        'own_loans': loans_own,
        'worst_dpd': worst,
    }


# ---------------------------------------------------------------- per loan

def loan_guarantor_review(loan) -> Dict[str, Any]:
    """All guarantors on the loan, the loan-level rules, and the blockers for committee."""
    category = getattr(loan, 'category', None)
    guarantors = list(loan.guarantors.all().order_by('created_at', 'id'))
    rows = [guarantor_findings(g, category, len(guarantors)) for g in guarantors]

    loan_findings: List[Dict[str, str]] = []
    need = getattr(category, 'guarantors_required', 0) or 0
    if len(guarantors) < need:
        loan_findings.append(_finding('count', BLOCK,
                                      f'{len(guarantors)} of {need} required guarantor{"s" if need != 1 else ""}.',
                                      'count'))
    min_sal = getattr(category, 'guarantor_min_salaried', 0) or 0
    if min_sal:
        sal = sum(1 for g in guarantors if g.is_salaried)
        if sal < min_sal:
            loan_findings.append(_finding('salaried', BLOCK,
                                          f'{sal} of {min_sal} salaried guarantor{"s" if min_sal != 1 else ""}.',
                                          'count'))
    if guarantors:
        total = sum((r['amount'] for r in rows), Decimal('0'))
        amount = loan_amount(loan)
        if amount and total < amount and any(g.guaranteed_amount for g in guarantors):
            loan_findings.append(_finding('cover', WARN,
                                          f'Guarantees cover {total:,.2f} of {amount:,.2f} ETB.', 'count'))

    blockers: List[str] = [f['text'] for f in loan_findings if f['level'] == BLOCK]
    for r in rows:
        for f in r['findings']:
            if f['level'] == BLOCK:
                blockers.append(f'Guarantor {r["guarantor"].full_name}: {f["text"]}')
    return {
        'rows': rows,
        'loan_findings': loan_findings,
        'blockers': blockers,
        'ok': not blockers,
        'warnings': sum(1 for r in rows for f in r['findings'] if f['level'] == WARN)
        + sum(1 for f in loan_findings if f['level'] == WARN),
    }


def guarantor_blockers(loan) -> List[str]:
    try:
        return loan_guarantor_review(loan)['blockers']
    except Exception:
        return []


# ---------------------------------------------------------------- lookups (stored results)

def run_cbs_check(g) -> str:
    """Look the guarantor up in T24 by customer number; store name and outstanding."""
    from loans.services.cbs_client import fetch_customer_outstanding
    from loans.services.customer import fetch_customer_by_number

    cn = (g.customer_number or '').strip()
    if not cn:
        return 'Enter the guarantor’s DECSI customer number first.'
    profile = fetch_customer_by_number(cn)
    if not profile:
        g.cbs_checked_at = timezone.now()
        g.cbs_name = ''
        g.cbs_provider = ''
        g.save(update_fields=['cbs_checked_at', 'cbs_name', 'cbs_provider'])
        return 'Customer number not found in T24.'
    g.cbs_name = (profile.get('name') or '')[:255]
    g.cbs_provider = (profile.get('provider') or '')[:30]
    out = None
    try:
        out = fetch_customer_outstanding(cn)
    except Exception:
        out = None
    if out is not None:
        g.cbs_total_outstanding = out.total_outstanding
        g.cbs_npl_amount = out.npl_amount
        g.cbs_active_loans = out.active_loans
    g.cbs_checked_at = timezone.now()
    g.save(update_fields=['cbs_name', 'cbs_provider', 'cbs_total_outstanding', 'cbs_npl_amount',
                          'cbs_active_loans', 'cbs_checked_at'])
    return 'T24 details saved.'


def record_fayda_profile(g, profile: Dict[str, Any]) -> None:
    g.fayda_verified_at = timezone.now()
    g.fayda_name = (profile.get('name') or '')[:255]
    g.fayda_provider = (profile.get('provider') or '')[:30]
    g.save(update_fields=['fayda_verified_at', 'fayda_name', 'fayda_provider'])
