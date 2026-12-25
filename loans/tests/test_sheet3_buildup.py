"""Sheet 3 build-up as in the Excel (items, COGS, VAT/TOT, profit tax, growth)."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from loans import cashflow_buildup as cb
from loans.models import AppraisalTradeItem, LoanRequestBasicInfo
from loans.tests import test_appraisal_lock as lock_tests

# The Excel workbook's own sample (café): sales per day, purchases per week, 95% cash purchases.
EXCEL_SALES = [('kurs', 120, 45), ('msa erat', 230, 140), ('metet', 330, 30), ('tkus neger', 200, 18)]
EXCEL_PURCHASES = [('bulk purchase teff', 30, 6000, 20), ('suger', 27, 3000, None)]


def _excel_values(**extra):
    values = {
        'cf_sales_period': 'day', 'cf_purchase_period': 'week',
        'cf_sales_cash_pct': Decimal('100'), 'cf_purchase_cash_pct': Decimal('95'),
        'cf_tax_regime': 'auto', 'cf_tot_rate_pct': Decimal('10'),
    }
    values.update(extra)
    return values


def _excel_items():
    sales = [{'description': n, 'quantity': Decimal(q), 'unit_price': Decimal(p)} for n, q, p in EXCEL_SALES]
    purchases = [
        {'description': n, 'quantity': Decimal(q), 'unit_price': Decimal(p),
         'stock_units': Decimal(st) if st else None}
        for n, q, p, st in EXCEL_PURCHASES
    ]
    return sales, purchases


class CashflowBuildupTests(TestCase):
    def test_matches_the_excel_sample(self):
        b = cb.build_cashflow_buildup(_excel_values(), *_excel_items())
        self.assertEqual(b['sales'], Decimal('18396000.00'))  # E15
        self.assertEqual(b['purchases'], Decimal('13572000.00'))  # E26
        self.assertEqual(b['cash_purchases'], Decimal('12893400.00'))  # F26
        self.assertEqual(b['closing_stock'], Decimal('120000.00'))  # J26
        a = b['accrual']
        self.assertEqual(a['vat'], Decimal('629217.39'))  # C40
        self.assertEqual(a['cogs'], Decimal('13452000.00'))  # C44
        self.assertEqual(a['profit_tax'], Decimal('1294434.78'))  # C56
        self.assertEqual(a['net_profit'], Decimal('3020347.83'))  # C58
        c = b['cash']
        self.assertEqual(c['vat'], Decimal('717730.43'))  # F40
        self.assertEqual(c['cogs'], Decimal('12773400.00'))  # F44
        self.assertEqual(c['net_profit'], Decimal('3433408.70'))  # F58
        self.assertEqual(b['monthly']['cf_monthly_sales'], Decimal('1533000.00'))
        self.assertEqual(b['monthly']['cf_monthly_cogs'], Decimal('1064450.00'))

    def test_tot_below_500000_and_no_negative_taxes(self):
        sales = [{'quantity': Decimal('1000'), 'unit_price': Decimal('30')}]  # 360,000 a year
        b = cb.build_cashflow_buildup(_excel_values(cf_sales_period='month'), sales, [])
        self.assertEqual(b['sales'], Decimal('360000.00'))
        self.assertEqual(b['accrual']['vat_label'], 'TOT 10%')
        self.assertEqual(b['accrual']['vat'], Decimal('32727.27'))  # 360,000 / 1.1 x 10%

        # Purchases above sales: no VAT refund, no tax on the loss.
        purchases = [{'quantity': Decimal('1000'), 'unit_price': Decimal('50')}]
        b = cb.build_cashflow_buildup(
            _excel_values(cf_sales_period='month', cf_purchase_period='month', cf_tax_regime='vat'),
            sales, purchases,
        )
        self.assertEqual(b['accrual']['vat'], Decimal('0.00'))
        self.assertLess(b['accrual']['pbt'], 0)
        self.assertEqual(b['accrual']['profit_tax'], Decimal('0.00'))

    def test_growth_gives_the_projected_year(self):
        values = _excel_values(
            cf_monthly_salaries=Decimal('10000'),
            cf_growth={'sales': {'pct': '10', 'why': 'new branch'}, 'salaries': {'pct': '5', 'why': 'raise'}},
        )
        b = cb.build_cashflow_buildup(values, *_excel_items())
        p = b['accrual_projected']
        self.assertEqual(p['sales'], Decimal('20235600.00'))
        self.assertEqual(p['expenses']['salaries'], Decimal('126000.00'))
        self.assertEqual(p['cogs'], b['accrual']['cogs'])  # no inventory growth


class Sheet3BuildupViewTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)
        LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )

    def _client(self):
        c = Client()
        c.force_login(self.officer)
        return c

    def _url(self):
        return reverse('loan_appraisal_step', args=[self.loan.id, 3])

    def _post(self, **extra):
        data = {
            'cf_sales_period': 'month', 'cf_purchase_period': 'month', 'cf_sales_cash_pct': '100',
            'cf_purchase_cash_pct': '100', 'cf_tax_regime': 'tot', 'cf_tot_rate_pct': '10',
            'cf_monthly_salaries': '5000', 'cf_monthly_sales': '1', 'proposed_monthly_installment': '9000',
            'sale-TOTAL_FORMS': '1', 'sale-INITIAL_FORMS': '0', 'sale-MIN_NUM_FORMS': '0', 'sale-MAX_NUM_FORMS': '1000',
            'sale-0-description': 'bread', 'sale-0-quantity': '1000', 'sale-0-unit_price': '33',
            'purchase-TOTAL_FORMS': '1', 'purchase-INITIAL_FORMS': '0', 'purchase-MIN_NUM_FORMS': '0',
            'purchase-MAX_NUM_FORMS': '1000',
            'purchase-0-description': 'flour', 'purchase-0-quantity': '100', 'purchase-0-unit_price': '150',
            'purchase-0-stock_units': '10',
        }
        data.update(extra)
        return self._client().post(self._url(), data)

    def test_save_feeds_the_monthly_figures(self):
        resp = self._post()
        self.assertEqual(resp.status_code, 302)
        a = self.appraisal
        a.refresh_from_db()
        self.assertEqual(a.trade_items.filter(kind=AppraisalTradeItem.KIND_SALE).count(), 1)
        self.assertEqual(a.cf_monthly_sales, Decimal('33000.00'))  # typed 1 replaced
        self.assertEqual(a.monthly_business_income, Decimal('33000.00'))
        # COGS: 0 opening + 180,000 purchases - 1,500 stock = 178,500 a year
        self.assertEqual(a.cf_monthly_cogs, Decimal('14875.00'))
        self.assertEqual(a.bs_inventory, Decimal('1500.00'))
        # TOT 396,000 / 1.1 x 10% = 36,000; PBT 396,000 - 36,000 - 178,500 - 60,000 = 121,500; tax 36,450
        self.assertEqual(a.cf_monthly_taxes, Decimal('6037.50'))  # (36,000 + 36,450) / 12
        self.assertEqual(a.net_monthly_cashflow, Decimal('33000.00') - Decimal('14875.00') - Decimal('5000') - Decimal('6037.50'))

    def test_growth_needs_a_justification(self):
        resp = self._post(growth_sales_pct='10')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Give the basis for this growth rate.')
        resp = self._post(growth_sales_pct='10', growth_sales_why='second shop')
        self.assertEqual(resp.status_code, 302)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.cf_growth['sales'], {'pct': '10', 'why': 'second shop'})

    def test_save_without_item_tables_keeps_items(self):
        self._post()
        resp = self._client().post(self._url(), {'cf_monthly_salaries': '5000', 'proposed_monthly_installment': '9000'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.appraisal.trade_items.count(), 2)

    def test_page_shows_the_buildup(self):
        self._post()
        resp = self._client().get(self._url())
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Sales &amp; purchases build-up (Excel Sheet 3)')
        self.assertContains(resp, 'Net profit after tax')
        self.assertContains(resp, '396,000.00')
        self.assertContains(resp, 'name="growth_sales_why"')
