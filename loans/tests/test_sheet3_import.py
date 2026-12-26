"""Sheet 3 Excel template download and import."""

from decimal import Decimal
from io import BytesIO

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from loans.models import AppraisalTradeItem, LoanCategory, LoanRequestBasicInfo
from loans.sheet3_import import build_sheet3_template
from loans.tests import test_appraisal_lock as lock_tests

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def set_value(wb, sheet, code, value, reason=None):
    ws = wb[sheet]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == code:
            row[2].value = value
            if reason is not None:
                row[3].value = reason
            return
    raise KeyError(code)


def add_items(wb, sheet, rows):
    ws = wb[sheet]
    ws.delete_rows(2, ws.max_row)
    for r in rows:
        ws.append(list(r))


class Sheet3ImportTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)  # loan of 100,000
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )
        self.client = Client()
        self.client.force_login(self.officer)

    def _sample_workbook(self):
        """The Sheet 3 projection test's bakery, filled in the template."""
        wb = load_workbook(build_sheet3_template(self.appraisal, self.basic))
        for code, value in (
            ('cf_sales_period', 'month'), ('cf_purchase_period', 'month'), ('cf_sales_cash_pct', 100),
            ('cf_purchase_cash_pct', 100), ('cf_tax_regime', 'tot'), ('cf_tot_rate_pct', 10),
        ):
            set_value(wb, 'Settings', code, value)
        set_value(wb, 'Monthly expenses', 'cf_monthly_salaries', 5000)
        for code, value in (('bs_cash', 10000), ('bs_bank', 5000), ('bs_machines', 100000), ('bs_short_term_loans', 20000)):
            set_value(wb, 'Balance sheet', code, value)
        set_value(wb, 'Balance sheet', 'bs_record_type', 'audited')
        set_value(wb, 'Other sources', 'other_household', -60000)
        set_value(wb, 'Seasonality', 'season_1', 50)
        add_items(wb, 'Sales items', [('bread', 1000, 33, None)])
        add_items(wb, 'Purchase items', [('flour', 100, 150, 10)])
        return wb

    def _upload(self, wb=None, raw=None, name='sheet3.xlsx'):
        if raw is None:
            bio = BytesIO()
            wb.save(bio)
            raw = bio.getvalue()
        return self.client.post(
            reverse('sheet3_import_upload', args=[self.loan.id]),
            {'sheet3_file': SimpleUploadedFile(name, raw, content_type=XLSX)},
        )

    def _messages(self, resp):
        return [str(m) for m in get_messages(resp.wsgi_request)]

    def test_template_download_has_every_sheet_and_current_values(self):
        self.appraisal.bs_cash = Decimal('1234')
        self.appraisal.save()
        resp = self.client.get(reverse('sheet3_template_download', args=[self.loan.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], XLSX)
        wb = load_workbook(BytesIO(resp.content))
        for title in ('Instructions', 'Sales items', 'Purchase items', 'Settings', 'Monthly expenses',
                      'Growth', 'Other sources', 'Seasonality', 'Balance sheet'):
            self.assertIn(title, wb.sheetnames)
        self.assertTrue(wb['Balance sheet'].column_dimensions['A'].hidden)
        cash = next(r for r in wb['Balance sheet'].iter_rows(min_row=2, values_only=True) if r[0] == 'bs_cash')
        self.assertEqual(Decimal(str(cash[2])), Decimal('1234'))

    def test_import_saves_through_sheet3_and_works_everything_out(self):
        resp = self._upload(self._sample_workbook())
        self.assertRedirects(resp, reverse('loan_appraisal_step', args=[self.loan.id, 3]), fetch_redirect_response=False)
        self.assertIn('1 sales items, 1 purchase items', ' '.join(self._messages(resp)))
        a = self.appraisal
        a.refresh_from_db()
        # Same results as the Sheet 3 page save of the same figures.
        self.assertEqual(a.bs_inventory, Decimal('1500.00'))
        self.assertEqual(a.bs_current_assets, Decimal('16500.00'))
        self.assertEqual(a.bs_equity, Decimal('96500.00'))
        self.assertEqual(a.other_monthly_expenses, Decimal('5000.00'))
        self.assertEqual(Decimal(a.cf_seasonality[0]), Decimal('50'))
        self.assertEqual(a.bs_record_type, 'audited')
        self.assertEqual(a.cf_monthly_sales, Decimal('33000.00'))
        self.assertEqual(list(a.trade_items.filter(kind='sale').values_list('description', flat=True)), ['bread'])

    def test_rows_replace_items_and_empty_sheet_keeps_them(self):
        self._upload(self._sample_workbook())
        wb = self._sample_workbook()
        add_items(wb, 'Sales items', [('cake', 200, 80, None), ('buns', 500, 10, None)])
        add_items(wb, 'Purchase items', [])
        self._upload(wb)
        sales = list(self.appraisal.trade_items.filter(kind='sale').values_list('description', flat=True))
        self.assertEqual(sorted(sales), ['buns', 'cake'])
        self.assertEqual(
            list(self.appraisal.trade_items.filter(kind='purchase').values_list('description', flat=True)), ['flour'],
        )

    def test_blank_cells_keep_current_values(self):
        self._upload(self._sample_workbook())
        wb = load_workbook(build_sheet3_template())  # empty template
        set_value(wb, 'Monthly expenses', 'cf_monthly_rent', 2000)
        self._upload(wb)
        a = self.appraisal
        a.refresh_from_db()
        self.assertEqual(a.cf_monthly_rent, Decimal('2000.00'))
        self.assertEqual(a.cf_monthly_salaries, Decimal('5000.00'))
        self.assertEqual(a.bs_cash, Decimal('10000.00'))
        self.assertEqual(a.trade_items.count(), 2)

    def test_bad_number_imports_nothing(self):
        wb = self._sample_workbook()
        set_value(wb, 'Balance sheet', 'bs_cash', 'ten thousand')
        resp = self._upload(wb)
        self.assertIn('Nothing was imported', ' '.join(self._messages(resp)))
        self.assertIn('Balance sheet row', ' '.join(self._messages(resp)))
        self.appraisal.refresh_from_db()
        self.assertIsNone(self.appraisal.bs_cash)
        self.assertEqual(self.appraisal.trade_items.count(), 0)

    def test_growth_without_reason_is_refused_by_the_form(self):
        wb = self._sample_workbook()
        set_value(wb, 'Growth', 'growth_sales_pct', 10)
        resp = self._upload(wb)
        self.assertIn('Give the basis for this growth rate', ' '.join(self._messages(resp)))
        self.assertEqual(self.appraisal.trade_items.count(), 0)
        wb = self._sample_workbook()
        set_value(wb, 'Growth', 'growth_sales_pct', 10, reason='New outlet opening')
        self._upload(wb)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.cf_growth['sales']['why'], 'New outlet opening')

    def test_unknown_choice_and_non_excel_file(self):
        wb = self._sample_workbook()
        set_value(wb, 'Settings', 'cf_tax_regime', 'maybe')
        self.assertIn('is not one of', ' '.join(self._messages(self._upload(wb))))
        resp = self._upload(raw=b'not a spreadsheet', name='x.xlsx')
        self.assertIn('not an Excel', ' '.join(self._messages(resp)))

    def test_locked_corporate_and_other_officer_are_refused(self):
        self.loan.appraisal_completed_at = timezone.now()
        self.loan.save(update_fields=['appraisal_completed_at'])
        resp = self._upload(self._sample_workbook())
        self.assertEqual(self.appraisal.trade_items.count(), 0)
        self.assertTrue(any('locked' in m.lower() or 'finished' in m.lower() for m in self._messages(resp)))
        self.loan.appraisal_completed_at = None
        self.loan.save(update_fields=['appraisal_completed_at'])

        other = type(self.officer).objects.create_user(
            username='other_lo', password='pass', phone_number='0911222000', role='loan_officer',
        )
        c = Client()
        c.force_login(other)
        self.assertEqual(c.get(reverse('sheet3_template_download', args=[self.loan.id])).status_code, 404)

        self.loan.category = LoanCategory.objects.create(name='Corp', appraisal_mode='corporate')
        self.loan.save()
        self.appraisal.appraisal_mode = 'corporate'
        self.appraisal.save()
        resp = self.client.get(reverse('sheet3_template_download', args=[self.loan.id]))
        self.assertEqual(resp.status_code, 302)

    def test_sheet3_page_shows_the_panel(self):
        resp = self.client.get(reverse('loan_appraisal_step', args=[self.loan.id, 3]))
        self.assertContains(resp, 'id="s3-import"')
        self.assertContains(resp, reverse('sheet3_template_download', args=[self.loan.id]))
        self.assertContains(resp, 'name="sheet3_file"')
