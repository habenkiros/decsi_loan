"""Sheet 5 collateral worksheet as in the Excel (lending %, guarantor capacity, coverage)."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from loans import collateral_worksheet as cw
from loans import excel_decision as xd
from loans.forms import LoanCategoryForm
from loans.models import LoanGuarantor, LoanRequestBasicInfo
from loans.tests import test_appraisal_lock as lock_tests


class Sheet5CollateralWorksheetTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )
        self.category = self.loan.category

    def _client(self):
        c = Client()
        c.force_login(self.officer)
        return c

    def _url(self):
        return reverse('loan_appraisal_step', args=[self.loan.id, 5])

    def _guarantor(self, name, income):
        return LoanGuarantor.objects.create(
            loan_request=self.loan, full_name=name, phone_number='0911000000', monthly_income_etb=income,
        )

    def test_other_products_count_half_the_value(self):
        self.assertEqual(self.category.collateral_lending_pct, Decimal('50'))
        self.appraisal.collateral_immovable_value = Decimal('200000')
        self.appraisal.collateral_moveable_value = Decimal('40000')
        self.appraisal.save()
        ws = cw.build_collateral_worksheet(self.appraisal, self.basic)
        self.assertEqual(ws['gross_total'], Decimal('240000'))
        self.assertEqual(ws['lending_total'], Decimal('120000.00'))
        self.assertGreater(ws['total_due'], Decimal('109000'))  # loan + about 9,800 interest
        self.assertEqual(ws['coverage'], (Decimal('120000') / ws['total_due']).quantize(Decimal('0.0001')))
        self.assertTrue(ws['ok'])

    def test_wedp_counts_full_value(self):
        self.category.collateral_lending_pct = Decimal('100')
        self.category.save()
        self.loan.refresh_from_db()
        self.appraisal.collateral_immovable_value = Decimal('100000')
        self.appraisal.save()
        ws = cw.build_collateral_worksheet(self.appraisal, self.basic)
        self.assertEqual(ws['lending_total'], Decimal('100000.00'))

    def test_guarantor_capacity_is_salary_33_percent_times_term(self):
        self._guarantor('A', Decimal('10000'))
        self._guarantor('B', Decimal('5000'))
        self._guarantor('C', None)
        ws = cw.build_collateral_worksheet(self.appraisal, self.basic)
        g = ws['guarantors']
        self.assertEqual(g['monthly_deductible'], Decimal('4950.00'))  # 3,300 + 1,650
        self.assertEqual(g['capacity'], Decimal('59400.00'))  # x 12 months
        # Guarantor capacity is not cut by the lending %.
        self.assertEqual(ws['lending_total'], Decimal('59400.00'))

    def test_only_a_total_counts_at_the_lending_pct(self):
        self.appraisal.collateral_total_value = Decimal('200000')
        self.appraisal.save()
        ws = cw.build_collateral_worksheet(self.appraisal, self.basic)
        self.assertEqual(ws['lending_total'], Decimal('100000.00'))

    def test_save_works_out_totals_and_coverage(self):
        self._guarantor('A', Decimal('10000'))
        resp = self._client().post(self._url(), {
            'collateral_immovable_value': '150000', 'collateral_moveable_value': '',
            'collateral_intangible_value': '10000', 'collateral_guarantors_value': '999',
            'collateral_total_value': '1', 'collateral_coverage_ratio': '9',
        })
        self.assertEqual(resp.status_code, 302)
        self.appraisal.refresh_from_db()
        a = self.appraisal
        self.assertEqual(a.collateral_guarantors_value, Decimal('39600.00'))  # 3,300 x 12, not the typed 999
        self.assertEqual(a.collateral_total_value, Decimal('199600.00'))
        self.assertEqual(a.collateral_coverage_ratio, Decimal('2.00'))  # gross / loan amount
        self.assertEqual(a.collateral_lending_value, Decimal('119600.00'))  # 80,000 at 50% + 39,600
        self.assertIsNotNone(a.collateral_excel_coverage)
        msgs = [str(m) for m in resp.wsgi_request._messages]
        self.assertTrue(any('meets the 0.80 norm' in m for m in msgs))

    def test_sheet6_collateral_uses_the_lending_value(self):
        self.appraisal.collateral_immovable_value = Decimal('180000')
        self.appraisal.save()
        col = next(f for f in xd.build_excel_decision(self.appraisal, self.basic)['factors'] if f['key'] == 'collateral')
        self.assertEqual(col['collateral_value'], Decimal('90000.00'))
        self.assertGreater(col['actual'], Decimal('0.8'))
        self.assertIn('50% of value', col['remark'])

        self.appraisal.collateral_immovable_value = Decimal('150000')  # 75,000 / ~110,000
        self.appraisal.save()
        col = next(f for f in xd.build_excel_decision(self.appraisal, self.basic)['factors'] if f['key'] == 'collateral')
        self.assertFalse(col['ok'])

    def test_page_shows_the_worksheet(self):
        self._guarantor('Abeba', Decimal('8000'))
        resp = self._client().get(self._url())
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Collateral worksheet (Excel Sheet 5)')
        self.assertContains(resp, 'Guarantor capacity (1)')
        self.assertContains(resp, '50%')

    def test_product_lending_pct_is_validated(self):
        base = {'name': 'WEDP test', 'appraisal_mode': self.category.appraisal_mode,
                'lending_model': self.category.lending_model, 'guarantors_required': 0,
                'processing_fee_etb': '0'}
        self.assertFalse(LoanCategoryForm({**base, 'collateral_lending_pct': '120'}).is_valid())
        self.assertTrue(LoanCategoryForm({**base, 'collateral_lending_pct': '100'}).is_valid())
