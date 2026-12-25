"""Sheet 3 balance sheet, other sources, 12-month projection and Sheet 6 before / after-loan scoring."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from loans import cashflow_projection as cp
from loans import excel_decision as xd
from loans.models import LoanRequestBasicInfo
from loans.tests import test_appraisal_lock as lock_tests


class BalanceSheetTests(TestCase):
    def test_line_items_give_totals_and_equity_balances(self):
        buildup = {'active': True, 'credit_sales': Decimal('50000'), 'closing_stock': Decimal('1500'),
                   'credit_purchases': Decimal('36000')}
        bs = cp.balance_sheet({
            'bs_cash': Decimal('10000'), 'bs_bank': Decimal('5000'), 'bs_machines': Decimal('100000'),
            'bs_short_term_loans': Decimal('20000'),
        }, buildup)
        self.assertTrue(bs['itemised'])
        # Excel links for blank lines: receivables = credit sales, inventory = stock, payables = credit purchases.
        self.assertEqual(bs['suggested'], {
            'bs_receivables': Decimal('50000'), 'bs_inventory': Decimal('1500'), 'bs_payables': Decimal('36000'),
        })
        t = bs['totals']
        self.assertEqual(t['bs_current_assets'], Decimal('66500.00'))
        self.assertEqual(t['bs_total_assets'], Decimal('166500.00'))
        self.assertEqual(t['bs_current_liabilities'], Decimal('56000.00'))
        self.assertEqual(t['bs_equity'], Decimal('110500.00'))
        self.assertEqual(bs['cash'], Decimal('15000.00'))

    def test_totals_only_stay_as_typed(self):
        bs = cp.balance_sheet({'bs_current_assets': Decimal('900'), 'bs_inventory': Decimal('100')})
        self.assertFalse(bs['itemised'])
        self.assertEqual(bs['totals']['bs_current_assets'], Decimal('900'))

    def test_other_sources_split_into_income_and_expenses(self):
        o = cp.other_sources({'cf_other_sources': {'household': '-60000', 'other_business': '24000'}})
        self.assertTrue(o['filled'])
        self.assertEqual(o['total'], Decimal('-36000.00'))
        self.assertEqual(o['monthly_income'], Decimal('2000.00'))
        self.assertEqual(o['monthly_expenses'], Decimal('5000.00'))


class Sheet3ProjectionViewTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)  # loan of 100,000
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )

    def _post(self, **extra):
        data = {
            'cf_sales_period': 'month', 'cf_purchase_period': 'month', 'cf_sales_cash_pct': '100',
            'cf_purchase_cash_pct': '100', 'cf_tax_regime': 'tot', 'cf_tot_rate_pct': '10',
            'cf_monthly_salaries': '5000', 'proposed_monthly_installment': '9168',
            'sale-TOTAL_FORMS': '1', 'sale-INITIAL_FORMS': '0', 'sale-MIN_NUM_FORMS': '0', 'sale-MAX_NUM_FORMS': '1000',
            'sale-0-description': 'bread', 'sale-0-quantity': '1000', 'sale-0-unit_price': '33',
            'purchase-TOTAL_FORMS': '1', 'purchase-INITIAL_FORMS': '0', 'purchase-MIN_NUM_FORMS': '0',
            'purchase-MAX_NUM_FORMS': '1000',
            'purchase-0-description': 'flour', 'purchase-0-quantity': '100', 'purchase-0-unit_price': '150',
            'purchase-0-stock_units': '10',
            'bs_cash': '10000', 'bs_bank': '5000', 'bs_machines': '100000', 'bs_short_term_loans': '20000',
            'other_household': '-60000', 'season_1': '50',
        }
        data.update(extra)
        c = Client()
        c.force_login(self.officer)
        return c.post(reverse('loan_appraisal_step', args=[self.loan.id, 3]), data)

    def test_save_works_out_balance_sheet_sources_and_projection(self):
        self.assertEqual(self._post().status_code, 302)
        a = self.appraisal
        a.refresh_from_db()
        self.assertEqual(a.bs_inventory, Decimal('1500.00'))  # closing stock
        self.assertEqual(a.bs_current_assets, Decimal('16500.00'))  # 10,000 + 5,000 + 1,500 (all sales cash)
        self.assertEqual(a.bs_current_liabilities, Decimal('20000.00'))
        self.assertEqual(a.bs_equity, Decimal('96500.00'))
        self.assertEqual(a.other_monthly_expenses, Decimal('5000.00'))
        self.assertEqual(Decimal(a.cf_seasonality[0]), Decimal('50'))

        p = cp.build_projection(a, self.basic)
        proj = p['projection']
        # Operations per average month: 33,000 - 3,000 TOT - (178,500 + 60,000 + 36,450) / 12 = 7,087.50
        self.assertEqual(proj['months'][1]['operations'], Decimal('7087.50'))
        self.assertEqual(proj['months'][0]['operations'], Decimal('3543.75'))  # 50% season
        self.assertEqual(proj['negative_months'], 1)  # month 1: 3,543.75 - 5,000 household
        self.assertEqual(proj['opening_cash'], Decimal('15000.00'))

        due = p['total_due']
        self.assertGreater(due, Decimal('109000'))
        # Before: cash-basis profit 85,050 x 1 year / loan plus interest
        self.assertEqual(p['before']['dsr_operating'], (Decimal('85050') / due).quantize(Decimal('0.0001')))
        self.assertEqual(p['before']['acid_test'], Decimal('0.7500'))  # 15,000 / 20,000
        # After: the 12-month operating cash (one month at 50%) x 1 year / loan plus interest
        self.assertEqual(p['after']['dsr_operating'], (proj['operations_total'] / due).quantize(Decimal('0.0001')))
        self.assertEqual(p['after']['negative_months'], Decimal('1'))

    def test_sheet6_scores_the_average_of_before_and_after(self):
        self._post()
        self.appraisal.refresh_from_db()
        rows = {r['key']: r for r in xd.financial_assessment(self.appraisal, self.basic)['rows']}
        op = rows['dsr_operating']
        self.assertIsNotNone(op['before'])
        self.assertIsNotNone(op['after'])
        self.assertEqual(op['value'], ((op['before'] + op['after']) / 2).quantize(Decimal('0.0001')))
        self.assertEqual(rows['negative_months']['value'], Decimal('1.0000'))
        self.assertIsNone(rows['negative_months']['before'])

    def test_without_buildup_before_value_scores_alone(self):
        a = self.appraisal
        a.ratio_acid_test = Decimal('1.34')
        a.save()
        row = next(r for r in xd.financial_assessment(a, self.basic)['rows'] if r['key'] == 'acid_test')
        self.assertEqual(row['before'], Decimal('1.34'))
        self.assertIsNone(row['after'])
        self.assertEqual(row['value'], Decimal('1.3400'))

    def test_page_shows_projection_and_ratios(self):
        self._post()
        c = Client()
        c.force_login(self.officer)
        resp = c.get(reverse('loan_appraisal_step', args=[self.loan.id, 3]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '12-month projection (Excel Sheet 3)')
        self.assertContains(resp, '1 month with negative cash flow')
        self.assertContains(resp, 'Key ratios before and after the loan')
        self.assertContains(resp, 'name="other_household"')
        self.assertContains(resp, 'name="bs_receivables"')
        self.assertEqual(resp.content.decode().count('name="bs_inventory"'), 1)
