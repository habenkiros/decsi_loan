"""Third review round: grace and interest-only validation, uncapped CBS portfolio totals,
disbursement totals for loans without a final amount, uncapped turnaround averages."""

import datetime
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from loans.forms import LoanRequestBasicInfoForm
from loans.models import Branch, CollateralType, District, LoanAppraisal, LoanCategory, LoanRequest
from loans.portfolio_ledger import DecsiCbsLedgerAdapter
from loans.reporting import branch_dashboard_stats
from loans.repayment_schedule import ScheduleTermError, build_schedule, term_problem, term_problems

User = get_user_model()
START = datetime.date(2027, 1, 15)
GRACE_MSG = 'Grace period must be shorter than the loan term'


class GraceValidationTests(SimpleTestCase):
    def test_grace_equal_or_longer_than_term_refused_for_every_frequency(self):
        for ppy in (12, 26, 4, 2, 1):
            for term, grace in ((2, 5), (2, 2), (12, 12)):
                self.assertEqual(term_problems(term, ppy, grace)[0], 'grace', (ppy, term, grace))
                self.assertIn(GRACE_MSG, term_problem(term, ppy, grace))
                with self.assertRaisesMessage(ScheduleTermError, GRACE_MSG):
                    build_schedule(1000, term, 12, start_date=START, payments_per_year=ppy, grace_months=grace)

    def test_monthly_grace_is_kept_as_entered(self):
        rows = build_schedule(1200, 6, 12, start_date=START, grace_months=2)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0].payment_date, datetime.date(2027, 4, 15))


class InterestOnlyValidationTests(SimpleTestCase):
    def test_interest_only_must_leave_two_principal_payments(self):
        self.assertEqual(term_problems(12, 12, 0, 12)[0], 'interest_only')
        self.assertEqual(term_problems(12, 12, 0, 11)[0], 'interest_only')  # balloon: 1 principal payment
        self.assertEqual(term_problems(12, 12, 3, 9)[0], 'interest_only')
        self.assertEqual(term_problems(12, 2, 0, 6)[0], 'interest_only')  # 2 semi-annual periods
        self.assertIn('at most 10 interest-only months', term_problem(12, 12, 0, 11))
        self.assertIsNone(term_problems(12, 12, 0, 10))
        self.assertIsNone(term_problems(12, 4, 3, 3))
        with self.assertRaises(ScheduleTermError):
            build_schedule(1200, 12, 12, start_date=START, interest_only_months=11)

    def test_allowed_interest_only_spreads_principal(self):
        rows = build_schedule(1200, 12, 12, start_date=START, interest_only_months=10)
        self.assertEqual([r.principal for r in rows[-2:]], [Decimal('600.00'), Decimal('600.00')])
        self.assertEqual(sum(r.principal for r in rows), Decimal('1200.00'))


class BasicInfoFormFieldTests(SimpleTestCase):
    def _errors(self, **data):
        form = LoanRequestBasicInfoForm()
        form.cleaned_data = {'term_months': 2, 'repayment_frequency': '', 'instalments_per_year': None,
                             'grace_period_months': 0, 'interest_only_months': 0, **data}
        form._errors = {}
        form.clean()
        return form._errors

    def test_grace_error_shown_on_grace_field(self):
        errors = self._errors(grace_period_months=5)
        self.assertIn(GRACE_MSG, str(errors['grace_period_months']))
        self.assertNotIn('term_months', errors)

    def test_interest_only_error_shown_on_interest_only_field(self):
        errors = self._errors(term_months=12, interest_only_months=12)
        self.assertIn('interest_only_months', errors)


def _setup():
    district = District.objects.create(name='R3 Dist')
    branch = Branch.objects.create(name='R3 Branch', district=district)
    return branch, LoanCategory.objects.create(name='R3 cat'), CollateralType.objects.create(name='R3 coll')


def _loan(branch, cat, coll, i, **fields):
    return LoanRequest.objects.create(
        loan_request_id=f'R3-{i:05d}', applicant_name=f'Customer {i}', phone_number='0911000000',
        amount_requested=fields.pop('amount_requested', Decimal('10000')), reason='x',
        category=cat, branch=branch, collateral=coll, **fields,
    )


class _FakeCbs(DecsiCbsLedgerAdapter):
    def __init__(self, missing=()):
        self.calls = 0
        self.missing = set(missing)

    def customer_outstanding(self, cid):
        self.calls += 1
        if cid in self.missing:
            return None
        return SimpleNamespace(total_outstanding=Decimal('100'), npl_amount=Decimal('10'), active_loans=1)


@override_settings(DECSI_PORTFOLIO_CACHE_SECONDS=0, DECSI_PORTFOLIO_WORKERS=4)
class PortfolioTotalsTests(TestCase):
    def test_every_customer_counted(self):
        branch, cat, coll = _setup()
        LoanRequest.objects.bulk_create([
            LoanRequest(loan_request_id=f'R3P-{i:04d}', applicant_name='c', phone_number='0911000000',
                        amount_requested=Decimal('1'), reason='x', category=cat, branch=branch,
                        collateral=coll, customer_number=str(5000 + i))
            for i in range(260)
        ])
        admin = User.objects.create_superuser(username='r3_admin', password='x', email='',
                                              phone_number='0911800001')
        adapter = _FakeCbs(missing={'5000', '5001'})
        snap = adapter.portfolio_snapshot(admin)
        self.assertEqual(snap['customers'], 260)  # used to stop at 200
        self.assertEqual(snap['unanswered'], 2)
        self.assertEqual(snap['total_outstanding'], Decimal('25800'))
        self.assertEqual(snap['active_borrowers'], 258)
        self.assertEqual(adapter.npl_ratio(admin), 0.1)

    @override_settings(DECSI_PORTFOLIO_CACHE_SECONDS=60)
    def test_three_totals_share_one_lookup(self):
        branch, cat, coll = _setup()
        _loan(branch, cat, coll, 1, customer_number='7001')
        admin = User.objects.create_superuser(username='r3_admin2', password='x', email='',
                                              phone_number='0911800002')
        adapter = _FakeCbs()
        adapter.total_outstanding(admin)
        adapter.npl_ratio(admin)
        adapter.active_borrowers(admin)
        self.assertEqual(adapter.calls, 1)


class DisbursementAndTurnaroundTests(TestCase):
    def test_disbursed_total_uses_each_loans_best_amount(self):
        branch, cat, coll = _setup()
        _loan(branch, cat, coll, 1, disbursement_status='disbursed', committee_status='committee_approved',
              committee_final_amount=Decimal('9000'))
        _loan(branch, cat, coll, 2, disbursement_status='disbursed', committee_status='committee_approved',
              amount_requested=Decimal('5000'))  # no final amount: requested amount
        third = _loan(branch, cat, coll, 3, disbursement_status='disbursed', committee_status='committee_approved')
        officer = User.objects.create_user(username='r3_lo', password='x', phone_number='0911800003')
        LoanAppraisal.objects.create(loan_request=third, created_by=officer, amount_approved=Decimal('7000'))
        stats = branch_dashboard_stats(LoanRequest.objects.filter(branch=branch))
        # Old code: 9000 only (the two loans without a final amount were dropped).
        self.assertEqual(stats['amount_disbursed'], Decimal('21000'))
        self.assertEqual(stats['final_approved_amount'], Decimal('21000'))
        self.assertEqual(stats['disbursed_amount_estimated'], 2)

    def test_turnaround_averages_every_loan(self):
        branch, cat, coll = _setup()
        now = timezone.now()
        LoanRequest.objects.bulk_create([
            LoanRequest(loan_request_id=f'R3T-{i:05d}', applicant_name='c', phone_number='0911000000',
                        amount_requested=Decimal('1'), reason='x', category=cat, branch=branch, collateral=coll,
                        date_requested=now - datetime.timedelta(days=10),
                        appraisal_completed_at=now - datetime.timedelta(days=10 if i < 4000 else 0))
            for i in range(4100)
        ])
        stats = branch_dashboard_stats(LoanRequest.objects.filter(branch=branch))
        # 4000 loans at 0 days and 100 at 10 days: the old 4,000-row cap reported 0.
        self.assertEqual(stats['tat_appraisal_days'], round(100 * 10 / 4100, 1))
