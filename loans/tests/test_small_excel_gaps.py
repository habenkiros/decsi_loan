"""Remaining small workbook gaps: Sheet 6 repayment capacity and approved terms, Sheet 3 lease,
Sheet 2 credit 'date received', Sheet 4 risk justification."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from loans import excel_decision as xd
from loans.appraisal_scorecard import evaluate_analysis_gates
from loans.cashflow_projection import build_projection
from loans.forms import AppraisalCreditHistoryEntryForm, AppraisalESForm, AppraisalSummaryForm
from loans.models import LoanRequestBasicInfo
from loans.repayment_schedule import generate_schedule
from loans.tests import test_appraisal_lock as lock_tests
from loans.tests.test_sheet3_projection import Sheet3ProjectionViewTests


class RepaymentCapacityTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)  # loan of 100,000
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )

    def test_without_buildup_uses_annual_net_cash_flow(self):
        self.appraisal.cf_annual_net_cashflow = Decimal('200000')
        self.appraisal.save()
        c = xd.repayment_capacity(self.appraisal, self.basic)
        # 200,000 x 0.95 x 12 / 12 x 70%
        self.assertEqual(c['capacity'], Decimal('133000.00'))
        self.assertEqual(c['other'], Decimal('0.00'))
        self.assertTrue(c['ok'])
        self.assertEqual(c['flag'], 3)
        self.assertEqual(c['principal'], Decimal('100000.00'))
        self.assertEqual(c['interest'], c['total_due'] - Decimal('100000'))

    def test_short_capacity_fails_and_warns(self):
        self.appraisal.cf_annual_net_cashflow = Decimal('120000')  # capacity 79,800
        self.appraisal.save()
        c = xd.repayment_capacity(self.appraisal, self.basic)
        self.assertFalse(c['ok'])
        self.assertEqual(c['flag'], 1)
        _, warnings = evaluate_analysis_gates(self.appraisal, self.basic)
        self.assertTrue(any('max loan capacity 79,800.00' in w for w in warnings), warnings)

    def test_missing_cash_flow_is_incomplete(self):
        c = xd.repayment_capacity(self.appraisal, self.basic)
        self.assertIsNone(c['capacity'])
        self.assertIsNone(c['ok'])

    def test_in_excel_decision(self):
        self.appraisal.cf_annual_net_cashflow = Decimal('200000')
        self.appraisal.save()
        self.assertEqual(xd.build_excel_decision(self.appraisal, self.basic)['capacity']['flag'], 3)


class CapacityFromProjectionTests(TestCase):
    """Reuses the Sheet 3 sample: bakery items, household outflow of 60,000 a year, 50% in month 1."""

    setUp = Sheet3ProjectionViewTests.setUp
    _post = Sheet3ProjectionViewTests._post

    def test_capacity_uses_projection_and_lower_of_operating_and_all_sources(self):
        self.assertEqual(self._post(bs_lease_value='40000', bs_lease_term_years='3', bs_lease_rate_pct='12').status_code, 302)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.bs_lease_value, Decimal('40000.00'))
        self.assertEqual(self.appraisal.bs_lease_term_years, Decimal('3.0'))
        p = build_projection(self.appraisal, self.basic)
        ops = p['projection']['operations_total'] * Decimal('0.95')
        every = ops + Decimal('-60000') * Decimal('0.95')
        c = xd.repayment_capacity(self.appraisal, self.basic)
        self.assertEqual(c['source'], 'the 12-month projection')
        self.assertEqual(c['all_sources'], every.quantize(Decimal('0.01')))
        # Household outflow makes all sources the lower figure.
        self.assertEqual(c['capacity'], (every * Decimal('0.70')).quantize(Decimal('0.01')))

    def test_sheet6_shows_capacity_and_sheet3_the_lease(self):
        self._post()
        c = Client()
        c.force_login(self.officer)
        r6 = c.get(reverse('loan_appraisal_step', args=[self.loan.id, 6]))
        self.assertContains(r6, 'id="sheet6-capacity"')
        self.assertContains(r6, 'Max loan capacity')
        r3 = c.get(reverse('loan_appraisal_step', args=[self.loan.id, 3]))
        self.assertContains(r3, 'name="bs_lease_value"')


class ApprovedTermsTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )

    def _form(self, **extra):
        data = {'recommendation': 'approve', 'amount_approved': '100000', 'excel_collateral_consideration': 'with'}
        data.update(extra)
        return AppraisalSummaryForm(data=data, instance=self.appraisal)

    def test_saves_basis_grace_and_interest_only(self):
        form = self._form(interest_basis_approved='Flat', grace_approved_months='2', interest_only_approved_months='1')
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.interest_basis_approved, 'Flat')
        self.assertEqual(self.appraisal.grace_approved_months, 2)
        self.assertEqual(self.appraisal.interest_only_approved_months, 1)

    def test_blank_keeps_request(self):
        form = self._form()
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.interest_basis_approved, '')
        self.assertIsNone(self.appraisal.grace_approved_months)

    def test_grace_as_long_as_term_is_refused(self):
        form = self._form(grace_approved_months='12')
        self.assertFalse(form.is_valid())
        self.assertIn('grace_approved_months', form.errors)

    def test_schedule_uses_recommended_terms(self):
        self.appraisal.grace_approved_months = 2
        self.appraisal.interest_basis_approved = 'Flat'
        self.appraisal.save()
        rows = generate_schedule(self.appraisal, self.basic, self.loan)
        self.assertEqual(len(rows), 10)  # 12 months less 2 grace
        # Flat: 100,000 x 18% x 1 year, spread evenly.
        self.assertEqual(sum(r.interest for r in rows), Decimal('18000.00'))


class SmallFieldTests(TestCase):
    def test_credit_history_has_date_received(self):
        self.assertIn('date_received', AppraisalCreditHistoryEntryForm().fields)

    def test_es_form_has_risk_justification(self):
        self.assertIn('es_risk_justification', AppraisalESForm().fields)
