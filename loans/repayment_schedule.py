"""Repayment schedule (amortization) from the loan's final terms and Sheet 1 repayment settings.

Rules (pending DECSI's written repayment policy):

* Frequency: periods and due dates follow Sheet 1 repayment frequency (bi-weekly = every 14 days,
  monthly, quarterly, semi-annual, annual). Sheet 1 "instalments per year" is used only when the
  frequency is blank.
* Term: ``term_months`` is the whole tenor, grace and interest-only months included.
* Grace: no payment for ``grace_months`` after disbursement. Interest still accrues and is
  collected with the first instalment (it is not added to the principal).
* Interest-only: the first ``interest_only_months`` after grace pay interest and no principal.
  Grace must be shorter than the term, and interest-only must leave at least two principal
  instalments; terms that break either rule are refused, never shortened.
* Declining basis (default): equal principal per period, interest on the outstanding balance.
* Flat basis: interest = amount x annual rate x tenor in years, spread evenly over all payments.
* Principal (and flat interest) are split with cumulative rounding: no share is negative and
  they sum exactly to the amount. The last instalment is due on the maturity date.
* Terms must be whole repayment periods (``term_problem``), so the last due date is the
  maturity date. ``build_schedule`` raises ``ScheduleTermError`` for terms that do not fit,
  so no flow can produce such a schedule; forms and disbursement checks refuse them earlier.
"""

from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import List, Optional

from loans.cashflow_utils import payments_per_year_from_repayment_frequency

CENT = Decimal('0.01')
SUPPORTED_PAYMENTS_PER_YEAR = (1, 2, 4, 12, 26)


class ScheduleTermError(ValueError):
    """The terms cannot produce a schedule that ends on the maturity date."""


@dataclass
class ScheduleRow:
    period_number: int
    payment_date: datetime.date
    payment_amount: Decimal
    principal: Decimal
    interest: Decimal
    balance_after: Decimal


def add_months(date: datetime.date, months: int) -> datetime.date:
    """Add calendar months, clamping to the month's last day (31 Jan + 1 month = 28/29 Feb)."""
    month = date.month - 1 + months
    year = date.year + month // 12
    month = month % 12 + 1
    day = min(date.day, calendar.monthrange(year, month)[1])
    return date.replace(year=year, month=month, day=day)


def _q(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def payments_per_year_for(basic_info) -> int:
    """Sheet 1 frequency, else Sheet 1 instalments per year when supported, else monthly."""
    freq = getattr(basic_info, 'repayment_frequency', None) if basic_info else None
    if freq:
        return payments_per_year_from_repayment_frequency(freq)
    per_year = getattr(basic_info, 'instalments_per_year', None) if basic_info else None
    if per_year in SUPPORTED_PAYMENTS_PER_YEAR:
        return per_year
    return 12


def effective_grace_months(term_months: int, grace_months, payments_per_year: int) -> int:
    """Grace cannot swallow the whole tenor: leave at least one repayment period."""
    period_months = 1 if payments_per_year == 26 else 12 // payments_per_year
    return min(max(0, int(grace_months or 0)), max(0, int(term_months) - period_months))


FREQUENCY_LABELS = {1: 'Annual', 2: 'Semi-annual', 4: 'Quarterly', 12: 'Monthly', 26: 'Bi-weekly'}


# Interest-only must leave at least this many instalments that repay principal, so the
# whole principal is never left for one final payment.
MIN_PRINCIPAL_PAYMENTS = 2

TERM_FIELD = 'term'
GRACE_FIELD = 'grace'
INTEREST_ONLY_FIELD = 'interest_only'


def _period_count(months: int, payments_per_year: int) -> int:
    """Repayment periods in ``months`` (bi-weekly counts 14-day periods)."""
    if months <= 0:
        return 0
    per = Decimal(12) / Decimal(payments_per_year)
    return int((Decimal(months) / per).to_integral_value(ROUND_HALF_UP))


def term_problems(term_months, payments_per_year: int, grace_months=0, interest_only_months=0):
    """``(field, message)`` for the first rule these terms break, or ``None`` when they fit.

    ``field`` is ``'term'``, ``'grace'`` or ``'interest_only'`` so forms can show the message
    on the field the officer has to change.

    * Grace must be shorter than the term (every frequency). It is never shortened silently.
    * For quarterly, semi-annual and annual repayment the tenor after grace, and any
      interest-only stretch, must be whole repayment periods: 10 months repaid quarterly
      cannot end on its maturity date. Monthly and bi-weekly have no such limit.
    * Interest-only must leave at least ``MIN_PRINCIPAL_PAYMENTS`` principal instalments
      (none are needed when the loan has only one or two instalments and no interest-only).
    """
    term = int(term_months or 0)
    if term <= 0:
        return None
    ppy = payments_per_year if payments_per_year in SUPPORTED_PAYMENTS_PER_YEAR else 12
    grace = max(0, int(grace_months or 0))
    io = max(0, int(interest_only_months or 0))
    if grace >= term:
        return GRACE_FIELD, (
            f'Grace period must be shorter than the loan term '
            f'(grace {grace} months, term {term} months).'
        )
    label = FREQUENCY_LABELS[ppy]
    step = 12 // ppy if ppy != 26 else 1
    if step > 1 and (term - grace) % step:
        what = f'term less grace ({term} − {grace} = {term - grace} months)' if grace else f'term ({term} months)'
        field = GRACE_FIELD if grace else TERM_FIELD
        return field, (f'{label} repayment needs a {what} in multiples of {step} months, '
                       'so the last payment falls on the maturity date.')
    if not io:
        return None
    if step > 1 and io % step:
        return INTEREST_ONLY_FIELD, f'{label} repayment needs interest-only months in multiples of {step} months.'
    repay_months = term - grace
    if io >= repay_months:
        return INTEREST_ONLY_FIELD, (
            f'Interest-only months must be shorter than the repayment period '
            f'(interest-only {io} months, term less grace {repay_months} months).'
        )
    periods = _period_count(repay_months, ppy)
    io_periods = _period_count(io, ppy)
    if periods - io_periods < MIN_PRINCIPAL_PAYMENTS:
        most = max(0, periods - MIN_PRINCIPAL_PAYMENTS)
        most_months = most * step if ppy != 26 else int(Decimal(most) * Decimal(12) / Decimal(26))
        return INTEREST_ONLY_FIELD, (
            f'Interest-only months ({io}) leave the principal to fewer than '
            f'{MIN_PRINCIPAL_PAYMENTS} instalments. With this term and frequency allow at most '
            f'{most_months} interest-only months.'
        )
    return None


def term_problem(term_months, payments_per_year: int, grace_months=0, interest_only_months=0) -> str:
    """Why these terms cannot be scheduled as entered; '' when they fit (see ``term_problems``)."""
    found = term_problems(term_months, payments_per_year, grace_months, interest_only_months)
    return found[1] if found else ''


def term_problems_for(term_months, basic_info):
    return term_problems(
        term_months, payments_per_year_for(basic_info),
        getattr(basic_info, 'grace_period_months', None) if basic_info else 0,
        getattr(basic_info, 'interest_only_months', None) if basic_info else 0,
    )


def term_problem_for(term_months, basic_info) -> str:
    return term_problem(
        term_months, payments_per_year_for(basic_info),
        getattr(basic_info, 'grace_period_months', None) if basic_info else 0,
        getattr(basic_info, 'interest_only_months', None) if basic_info else 0,
    )


def _share(total: Decimal, k: int, n: int) -> Decimal:
    """k-th of n shares of total, rounded cumulatively: never negative, sums exactly to total."""
    return _q(total * k / n) - _q(total * (k - 1) / n)


def due_date(start: datetime.date, grace_months: int, period: int, payments_per_year: int) -> datetime.date:
    if payments_per_year == 26:
        return add_months(start, grace_months) + datetime.timedelta(days=14 * period)
    # One step from the start date, so the 31st stays the 31st where the month allows.
    return add_months(start, grace_months + period * (12 // payments_per_year))


def build_schedule(
    amount,
    term_months: int,
    annual_rate_pct,
    *,
    start_date: datetime.date,
    payments_per_year: int = 12,
    interest_basis: Optional[str] = None,
    grace_months: int = 0,
    interest_only_months: int = 0,
) -> List[ScheduleRow]:
    amount = Decimal(str(amount or 0))
    term_months = int(term_months or 0)
    if amount <= 0 or term_months <= 0:
        return []
    ppy = payments_per_year if payments_per_year in SUPPORTED_PAYMENTS_PER_YEAR else 12
    # Refuse terms that are not whole repayment periods before counting periods:
    # rounding them (5 months quarterly -> 2 payments) would move the maturity date.
    problem = term_problem(term_months, ppy, grace_months, interest_only_months)
    if problem:
        raise ScheduleTermError(problem)
    rate = Decimal(str(annual_rate_pct or 0)) / Decimal(100)
    flat = str(interest_basis or '').strip().lower() == 'flat'

    # term_problem has refused grace >= term and interest-only that leaves too few
    # principal instalments, so nothing is shortened here.
    grace = max(0, int(grace_months or 0))
    total = max(1, _period_count(term_months - grace, ppy))
    io_periods = _period_count(max(0, int(interest_only_months or 0)), ppy)
    amortizing = total - io_periods

    period_rate = rate / Decimal(ppy)
    grace_rate = rate * Decimal(grace) / Decimal(12)
    flat_interest_total = _q(amount * rate * Decimal(term_months) / Decimal(12)) if flat else None
    maturity = add_months(start_date, term_months)

    rows: List[ScheduleRow] = []
    balance = amount
    for period in range(1, total + 1):
        last = period == total
        if flat:
            # Cumulative rounding: each share is never negative and the shares sum exactly.
            interest = _share(flat_interest_total, period, total)
        else:
            interest = _q(balance * period_rate)
            if period == 1 and grace:
                interest += _q(amount * grace_rate)
        if period <= io_periods:
            principal = Decimal('0.00')
        elif last:
            principal = balance
        else:
            principal = _share(amount, period - io_periods, amortizing)
        balance = _q(balance - principal)
        rows.append(ScheduleRow(
            period_number=period,
            # The last payment is due on the maturity date (bi-weekly 14-day steps do not
            # land on it exactly; for other frequencies it is the same date).
            payment_date=maturity if last else due_date(start_date, grace, period, ppy),
            payment_amount=_q(principal + interest),
            principal=_q(principal),
            interest=_q(interest),
            balance_after=balance,
        ))
    return rows


def schedule_start_date(loan_request) -> datetime.date:
    """Disbursement date when the loan (or its first tranche) is disbursed, else today."""
    from django.utils import timezone

    first = None
    tranches = getattr(loan_request, 'disbursement_tranches', None)
    if tranches is not None:
        first = (
            tranches.filter(disbursed_at__isnull=False).order_by('disbursed_at')
            .values_list('disbursed_at', flat=True).first()
        )
    first = first or getattr(loan_request, 'disbursed_at', None)
    if first:
        return timezone.localtime(first).date() if timezone.is_aware(first) else first.date()
    return timezone.localdate()


def generate_schedule(appraisal, basic_info, loan_request) -> List:
    """Replace the appraisal's amortization rows with a schedule from the final terms."""
    from loans.disbursement import (
        final_annual_rate_pct, final_grace_months, final_interest_basis, final_interest_only_months,
        final_loan_amount, final_term_months,
    )
    from loans.models import AppraisalAmortizationEntry

    # Built first: if the terms are refused (ScheduleTermError), the old schedule stays.
    rows = build_schedule(
        final_loan_amount(loan_request, appraisal),
        final_term_months(loan_request, appraisal, basic_info),
        final_annual_rate_pct(loan_request, appraisal, basic_info),
        start_date=schedule_start_date(loan_request),
        payments_per_year=payments_per_year_for(basic_info),
        interest_basis=final_interest_basis(loan_request, appraisal, basic_info),
        grace_months=final_grace_months(loan_request, appraisal, basic_info),
        interest_only_months=final_interest_only_months(loan_request, appraisal, basic_info),
    )
    AppraisalAmortizationEntry.objects.filter(appraisal=appraisal).delete()
    return AppraisalAmortizationEntry.objects.bulk_create([
        AppraisalAmortizationEntry(appraisal=appraisal, **row.__dict__) for row in rows
    ])


def redate_schedule_from_disbursement(loan_request) -> int:
    """Move due dates so they count from the actual disbursement date; amounts are unchanged.

    The schedule is confirmed before disbursement, so only dates move and confirmation stands.
    """
    from loans.committee import get_appraisal_for_loan
    from loans.disbursement import final_grace_months, final_term_months
    from loans.models import AppraisalAmortizationEntry, LoanRequestBasicInfo

    appraisal = get_appraisal_for_loan(loan_request)
    if appraisal is None:
        return 0
    entries = list(appraisal.amortization_entries.order_by('period_number'))
    if not entries:
        return 0
    basic_info = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    ppy = payments_per_year_for(basic_info)
    grace = effective_grace_months(
        final_term_months(loan_request, appraisal, basic_info),
        final_grace_months(loan_request, appraisal, basic_info), ppy,
    )
    start = schedule_start_date(loan_request)
    maturity = add_months(start, final_term_months(loan_request, appraisal, basic_info))
    for entry in entries:
        entry.payment_date = due_date(start, grace, entry.period_number, ppy)
    entries[-1].payment_date = maturity
    AppraisalAmortizationEntry.objects.bulk_update(entries, ['payment_date'])
    return len(entries)
