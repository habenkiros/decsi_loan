"""Fee payments are checked before they settle a fee; group cycles are stable and
submitted all-or-nothing; repayment terms must be whole periods."""

import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from group_lending import services as group_services
from group_lending.models import GroupLoanApplication
from group_lending.tests import test_group_lending as gl  # module import: its tests are not re-run here
from loans import processing_fee
from loans.forms import LoanRequestBasicInfoForm
from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanCategory,
    LoanRequest,
    ProcessingFeePayment,
)
from loans.repayment_schedule import ScheduleTermError, add_months, build_schedule, term_problem

User = get_user_model()
LIVE = dict(ADOPAY_BASE_URL='https://ado.example', ADOPAY_API_KEY='k', ADOPAY_FORCE_MOCK=False,
            ADOPAY_MERCHANT_CODE='DECSI-01', ADOPAY_CURRENCY='ETB')


def reply(**body):
    return MagicMock(status_code=200, content=b'x', json=lambda: {'data': body})


@override_settings(**LIVE)
class FeePaymentChecksTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Chk Dist')
        self.branch = Branch.objects.create(name='Chk Branch', district=district)
        self.category = LoanCategory.objects.create(name='Chk trade', processing_fee_etb=Decimal('150.00'))
        self.lo = User.objects.create_user(
            username='chk_lo', password='x', role='loan_officer',
            phone_number='0911000301', branch=self.branch, district=district,
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-CHK-1', applicant_name='Chk Customer', phone_number='0911222333',
            amount_requested=Decimal('20000'), reason='Stock', category=self.category,
            branch=self.branch, collateral=CollateralType.objects.create(name='Chk Coll'),
            assigned_loan_officer=self.lo,
        )

    def _push(self):
        with patch('loans.services.adopay.requests.post', return_value=reply(status='pending')):
            ok, _msg, payment = processing_fee.request_fee_payment(self.loan, phone='0911222333', user=self.lo)
        self.assertTrue(ok)
        return payment

    def _check(self, **body):
        with patch('loans.services.adopay.requests.get', return_value=reply(**body)):
            return processing_fee.check_fee(self.loan)

    def assertNotPaid(self, payment, text):
        payment.refresh_from_db()
        self.loan.refresh_from_db()
        self.assertEqual(payment.status, ProcessingFeePayment.STATUS_FAILED)
        self.assertIn(text, payment.message)
        self.assertFalse(self.loan.processing_fee_satisfied())

    # -- underpayment / missing amount / currency / merchant
    def test_push_underpaid_is_not_accepted(self):
        payment = self._push()
        paid, _ = self._check(status='completed', amount='100.00', currency='ETB', transaction_id='T1')
        self.assertFalse(paid)
        self.assertNotPaid(payment, 'the fee is 150')

    def test_push_without_amount_is_not_accepted(self):
        payment = self._push()
        paid, _ = self._check(status='completed', transaction_id='T2')
        self.assertFalse(paid)
        self.assertNotPaid(payment, 'did not report the amount')

    def test_push_wrong_currency_or_merchant_is_not_accepted(self):
        payment = self._push()
        self._check(status='completed', amount='150.00', currency='USD', transaction_id='T3')
        self.assertNotPaid(payment, 'USD')
        payment = self._push()
        self._check(status='completed', amount='150.00', merchant_code='OTHER-9', transaction_id='T4')
        self.assertNotPaid(payment, 'different merchant')

    def test_push_full_amount_is_accepted(self):
        self._push()
        paid, _ = self._check(status='completed', amount='150.00', currency='ETB',
                              merchant_code='DECSI-01', transaction_id='T5')
        self.assertTrue(paid)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PAID)

    def test_reference_without_amount_is_refused(self):
        with patch('loans.services.adopay.requests.get', return_value=reply(status='completed', transaction_id='R1')):
            ok, msg = processing_fee.verify_reference(self.loan, reference='R1', user=self.lo)
        self.assertFalse(ok)
        self.assertIn('did not report the amount', msg)
        self.loan.refresh_from_db()
        self.assertFalse(self.loan.processing_fee_satisfied())

    # -- duplicates
    def test_repeated_request_reuses_the_waiting_one(self):
        first = self._push()
        with patch('loans.services.adopay.requests.post') as post, \
                patch('loans.services.adopay.requests.get', return_value=reply(status='pending')):
            ok, msg, again = processing_fee.request_fee_payment(self.loan, phone='0911222333', user=self.lo)
        self.assertTrue(ok)
        post.assert_not_called()
        self.assertEqual(again.pk, first.pk)
        self.assertIn('still waiting', msg)
        self.assertEqual(self.loan.fee_payments.count(), 1)

    def test_second_approval_is_flagged_as_duplicate(self):
        first = self._push()
        ProcessingFeePayment.objects.filter(pk=first.pk).update(
            created_at=timezone.now() - datetime.timedelta(minutes=30),
        )
        with patch('loans.services.adopay.requests.get', return_value=reply(status='pending')):
            second = self._push()
        self.assertNotEqual(first.pk, second.pk)
        # The customer approves both prompts.
        paid, _ = self._check(status='completed', amount='150.00', transaction_id='D1')
        self.assertTrue(paid)
        with patch('loans.services.adopay.requests.get',
                   return_value=reply(status='completed', amount='150.00', transaction_id='D2')):
            processing_fee.handle_webhook(second.tx_ref)
        first.refresh_from_db()
        self.assertEqual(first.status, ProcessingFeePayment.STATUS_PAID)
        self.assertNotPaid_dup(second)

    def assertNotPaid_dup(self, payment):
        payment.refresh_from_db()
        self.assertEqual(payment.status, ProcessingFeePayment.STATUS_FAILED)
        self.assertIn('Refund', payment.message)
        self.assertEqual(self.loan.fee_payments.filter(status=ProcessingFeePayment.STATUS_PAID).count(), 1)


class GroupCycleTests(TestCase):
    setUp = gl.GroupLendingFlowTests.setUp
    _open = gl.GroupLendingFlowTests._open
    _complete = gl.GroupLendingFlowTests._complete

    def _appraised(self):
        app = self._open(self.solidarity)
        self._complete(app, recommended=Decimal('5000'))
        self.assertEqual(group_services.finish_appraisal(app, self.lo), [])
        LoanRequest.objects.filter(pk__in=[l.pk for l in app.loan_requests()]).update(
            risk_reviewed_at=timezone.now(),
        )
        return app

    @override_settings(ADOPAY_FORCE_MOCK=True)
    def test_past_cycle_keeps_member_who_left(self):
        app = self._appraised()
        self.assertEqual(group_services.submit_to_committee(app, self.lo), [])
        leaver = self.members[1]
        leaver.is_active = False
        leaver.save(update_fields=['is_active'])
        app = GroupLoanApplication.objects.get(pk=app.pk)
        self.assertEqual(len(app.participating()), 3)
        self.assertEqual(app.total_requested(), Decimal('18000.00'))
        self.assertEqual(len(app.loan_requests()), 3)

    @override_settings(ADOPAY_FORCE_MOCK=True)
    def test_submission_is_all_or_nothing(self):
        app = self._appraised()
        from loans import committee

        real = committee.start_approval_workflow
        calls = []

        def flaky(loan):
            calls.append(loan.pk)
            if len(calls) == 2:
                raise RuntimeError('database went away')
            return real(loan)

        with patch('loans.committee.start_approval_workflow', side_effect=flaky):
            with self.assertRaises(RuntimeError):
                group_services.submit_to_committee(app, self.lo)
        app.refresh_from_db()
        self.assertEqual(app.status, GroupLoanApplication.STATUS_APPRAISED)
        for loan in app.loan_requests():
            loan.refresh_from_db()
            self.assertIsNone(loan.submitted_to_committee_at)
        # Fixed and retried: every loan goes through.
        self.assertEqual(group_services.submit_to_committee(app, self.lo), [])
        self.assertEqual(
            LoanRequest.objects.filter(pk__in=[l.pk for l in app.loan_requests()],
                                       submitted_to_committee_at__isnull=False).count(), 3,
        )


class RepaymentTermTests(TestCase):
    def test_terms_must_be_whole_periods(self):
        self.assertIn('multiples of 3', term_problem(10, 4))
        self.assertIn('multiples of 6', term_problem(7, 2))
        self.assertIn('multiples of 12', term_problem(18, 1))
        self.assertIn('12 − 2 = 10', term_problem(12, 4, grace_months=2))
        self.assertIn('interest-only', term_problem(12, 4, interest_only_months=2))
        self.assertIn('Grace period must be shorter than the loan term', term_problem(6, 4, grace_months=6))
        for ok in ((12, 4), (12, 2), (24, 1), (11, 12), (5, 26), (12, 4, 3, 3)):
            self.assertEqual(term_problem(*ok), '', ok)

    def test_valid_terms_end_on_the_maturity_date(self):
        start = datetime.date(2027, 1, 15)
        for term, ppy, grace in ((12, 4, 0), (12, 2, 0), (24, 1, 0), (15, 4, 3), (7, 12, 0)):
            rows = build_schedule(10000, term, 18, start_date=start, payments_per_year=ppy, grace_months=grace)
            self.assertEqual(rows[-1].payment_date, add_months(start, term), (term, ppy, grace))
            self.assertEqual(sum(r.principal for r in rows), Decimal('10000.00'))

    def test_generator_refuses_terms_that_move_maturity(self):
        # 5 months quarterly from 1 January must end 1 June; rounding would give 1 July.
        with self.assertRaisesMessage(ScheduleTermError, 'multiples of 3'):
            build_schedule(10000, 5, 18, start_date=datetime.date(2027, 1, 1), payments_per_year=4)
        jan1 = datetime.date(2027, 1, 1)
        for term, kwargs in ((7, {'payments_per_year': 2}),
                             (12, {'payments_per_year': 4, 'grace_months': 1}),
                             (12, {'payments_per_year': 4, 'interest_only_months': 2})):
            with self.assertRaises(ScheduleTermError, msg=(term, kwargs)):
                build_schedule(10000, term, 18, start_date=jan1, **kwargs)
        # Whole periods still build, ending on the maturity date (1 June for 5 monthly payments).
        rows = build_schedule(10000, 5, 18, start_date=jan1, payments_per_year=12)
        self.assertEqual(rows[-1].payment_date, datetime.date(2027, 6, 1))

    def test_refused_terms_keep_the_existing_schedule(self):
        from loans.repayment_schedule import generate_schedule

        appraisal = MagicMock()
        with patch('loans.disbursement.final_loan_amount', return_value=Decimal('10000')), \
                patch('loans.disbursement.final_term_months', return_value=5), \
                patch('loans.disbursement.final_annual_rate_pct', return_value=Decimal('18')), \
                patch('loans.repayment_schedule.schedule_start_date', return_value=datetime.date(2027, 1, 1)), \
                patch('loans.models.AppraisalAmortizationEntry.objects') as entries:
            basic_info = MagicMock(repayment_frequency='Quarterly', grace_period_months=0,
                                   interest_only_months=0, interest_basis='declining')
            with self.assertRaises(ScheduleTermError):
                generate_schedule(appraisal, basic_info, MagicMock())
        entries.filter.assert_not_called()  # nothing deleted

    def test_sheet1_refuses_a_term_that_moves_maturity(self):
        form = LoanRequestBasicInfoForm(data={
            'term_months': '10', 'repayment_frequency': 'Quarterly', 'interest_rate': '18',
        })
        form.is_valid()
        self.assertIn('term_months', form.errors)
        self.assertIn('multiples of 3', form.errors['term_months'][0])
        form = LoanRequestBasicInfoForm(data={
            'term_months': '12', 'repayment_frequency': 'Quarterly', 'interest_rate': '18',
        })
        form.is_valid()
        self.assertNotIn('term_months', form.errors)
