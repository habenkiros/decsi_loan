"""Sheet 1 checks as in the Excel (purpose split, project cost, residual cash, women and staff)."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from loans import sheet1_checks as s1
from loans.appraisal_scorecard import evaluate_analysis_gates
from loans.forms import LoanRequestBasicInfoForm
from loans.models import AppraisalPurposeLine as Line
from loans.models import LoanRequestBasicInfo
from loans.tests import test_appraisal_lock as lock_tests


class Sheet1ChecksTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)  # loan of 100,000
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining', cash_contribution=Decimal('20000'),
        )

    def _line(self, kind, qty, price, desc='item'):
        return Line.objects.create(basic_info=self.basic, line_type=kind, description=desc, quantity=qty, unit_price=price)

    def _split(self, wc, inv):
        self.basic.purpose_working_capital = Decimal(wc)
        self.basic.purpose_investment = Decimal(inv)
        self.basic.save()

    def test_balanced_project_passes(self):
        self._split('50000', '70000')
        self._line(Line.TYPE_WORKING_CAPITAL, 2, 20000)
        self._line(Line.TYPE_INVESTMENT, 1, 70000)
        c = s1.build_sheet1_checks(self.basic)
        self.assertEqual(c['total'], Decimal('120000'))
        self.assertEqual(c['contribution_pct'], Decimal('0.2000'))
        self.assertTrue(c['split_ok'])
        self.assertTrue(c['inv_ok'])
        self.assertTrue(c['wc_ok'])  # 40,000 items + 10,000 cash = 50,000
        self.assertEqual(c['cash'], Decimal('10000'))
        self.assertFalse(c['excess_cash'])
        self.assertEqual(c['warnings'], [])

    def test_split_that_does_not_add_up(self):
        self._split('50000', '60000')
        c = s1.build_sheet1_checks(self.basic)
        self.assertFalse(c['split_ok'])
        self.assertIn('does not equal', c['warnings'][0])

    def test_excess_and_negative_cash(self):
        self._line(Line.TYPE_INVESTMENT, 1, 60000)  # 60,000 of 120,000 left as cash = 50%
        c = s1.build_sheet1_checks(self.basic)
        self.assertTrue(c['excess_cash'])
        self.assertTrue(any('Excess cash' in w for w in c['warnings']))

        self._line(Line.TYPE_WORKING_CAPITAL, 1, 70000)  # 130,000 of items
        c = s1.build_sheet1_checks(self.basic)
        self.assertTrue(c['negative_cash'])
        self.assertEqual(c['cash'], Decimal('-10000'))

    def test_investment_items_must_match_the_purpose(self):
        self._split('50000', '70000')
        self._line(Line.TYPE_INVESTMENT, 1, 65000)
        self._line(Line.TYPE_WORKING_CAPITAL, 1, 45000)
        c = s1.build_sheet1_checks(self.basic)
        self.assertFalse(c['inv_ok'])
        self.assertTrue(any('Investment items' in w for w in c['warnings']))

    def test_ft_equivalent_and_women_validation(self):
        self.assertEqual(s1.ft_equivalent(Decimal('485.33')), Decimal('2.00'))
        form = LoanRequestBasicInfoForm({
            'term_months': '12', 'repayment_frequency': 'Monthly', 'interest_rate': '18',
            'interest_basis': 'Declining', 'number_business_owners': '2', 'women_owners': '3',
            'employees_full_time': '4', 'employees_full_time_women': '5',
            'part_time_hours_per_month': '242.67',
        }, instance=self.basic)
        self.assertFalse(form.is_valid())
        self.assertIn('women_owners', form.errors)
        self.assertIn('employees_full_time_women', form.errors)
        self.assertEqual(form.cleaned_data['employees_ft_equivalent'], Decimal('1.00'))

    def test_women_owners_pct(self):
        self.basic.number_business_owners = 4
        self.basic.women_owners = 1
        self.basic.save()
        self.assertEqual(s1.build_sheet1_checks(self.basic)['women_owners_pct'], Decimal('0.2500'))

    def test_warnings_reach_the_analysis_gates(self):
        self._line(Line.TYPE_WORKING_CAPITAL, 1, 130000)
        _blocks, warnings = evaluate_analysis_gates(self.appraisal, self.basic)
        self.assertTrue(any(w.startswith('Sheet 1: Negative cash') for w in warnings))

    def test_page_shows_the_checks(self):
        c = Client()
        c.force_login(self.officer)
        self._line(Line.TYPE_INVESTMENT, 1, 60000)
        resp = c.get(reverse('loan_appraisal_step', args=[self.loan.id, 1]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Project cost check (Excel Sheet 1)')
        self.assertContains(resp, 'EXCESS CASH')
        self.assertContains(resp, 'name="purpose-0-line_type"')
        self.assertContains(resp, 'name="employees_full_time_planned"')
