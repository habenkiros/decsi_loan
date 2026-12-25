"""Sheet 2/3 fixes: Yes/No dropdowns, in-place banking refresh, save draft, live ratios."""

from decimal import Decimal
from unittest import mock

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans.forms import AppraisalSheet2Form
from loans.tests import test_appraisal_lock as lock_tests


class AppraisalSheetDraftTests(TestCase):
    setUp = lock_tests.AppraisalLockTests.setUp

    def _client(self):
        c = Client()
        c.force_login(self.officer)
        return c

    def _url(self, step):
        return reverse('loan_appraisal_step', args=[self.loan.id, step])

    def test_nbe_dropdown_shows_yes(self):
        self.appraisal.nbe_credit_report_obtained = True
        self.appraisal.save()
        form = AppraisalSheet2Form(instance=self.appraisal)
        html = str(form['nbe_credit_report_obtained'])
        self.assertIn('class="form-control"', html)
        self.assertIn('value="true" selected', html)
        self.assertNotIn('form-check-input', str(form['qualitative_passed']))

    def test_sheet2_renders_nbe_as_labelled_select(self):
        resp = self._client().get(self._url(2))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '<label for="id_nbe_credit_report_obtained">NBE Credit Report obtained</label>')
        self.assertContains(resp, 'id="btn-refresh-banking"')
        self.assertContains(resp, 'name="save_draft"')

    def test_banking_refresh_returns_only_the_section(self):
        self.loan.customer_number = 'C-100'
        self.loan.save(update_fields=['customer_number'])

        def fake_refresh(appraisal, loan):
            appraisal.banking_behavior = {'provider': 'mock', 'tx_count': 42, 'avg_monthly_credit': '1500'}
            appraisal.banking_refreshed_at = timezone.now()
            appraisal.save()
            return appraisal.banking_behavior

        with mock.patch('loans.services.banking_transactions.refresh_appraisal_banking', side_effect=fake_refresh):
            resp = self._client().post(
                self._url(2), {'refresh_banking': '1'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertIn('42', data['html'])
        self.assertIn('mock', data['message'])
        self.assertNotIn('<form', data['html'])

    def test_banking_refresh_without_customer_number(self):
        resp = self._client().post(self._url(2), {'refresh_banking': '1'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        data = resp.json()
        self.assertFalse(data['ok'])
        self.assertIn('customer number', data['message'])

    def test_banking_refresh_failure_is_reported(self):
        self.loan.customer_number = 'C-100'
        self.loan.save(update_fields=['customer_number'])
        with mock.patch('loans.services.banking_transactions.refresh_appraisal_banking', side_effect=RuntimeError('down')):
            resp = self._client().post(self._url(2), {'refresh_banking': '1'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertFalse(resp.json()['ok'])

    def test_locked_refresh_gets_json(self):
        self.loan.appraisal_completed_at = timezone.now()
        self.loan.save(update_fields=['appraisal_completed_at'])
        resp = self._client().post(self._url(2), {'refresh_banking': '1'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.json()['ok'])

    def _sheet3_post(self, **extra):
        data = {
            'monthly_business_income': '20000', 'monthly_business_expenses': '8000',
            'proposed_monthly_installment': '3000',
            'bs_current_assets': '50000', 'bs_current_liabilities': '20000', 'bs_inventory': '10000',
            'bs_total_liabilities': '30000', 'bs_equity': '60000',
        }
        data.update(extra)
        return self._client().post(self._url(3), data)

    def test_save_draft_stays_on_sheet_and_shows_ratios(self):
        resp = self._sheet3_post(save_draft='1')
        self.assertRedirects(resp, self._url(3), fetch_redirect_response=False)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.ratio_current, Decimal('2.50'))
        self.assertEqual(self.appraisal.ratio_acid_test, Decimal('2.00'))
        self.assertEqual(self.appraisal.ratio_debt_equity, Decimal('0.50'))
        page = self._client().get(self._url(3))
        self.assertContains(page, 'id="bs-ratio-current"')
        self.assertContains(page, '2.50')

    def test_normal_save_moves_on(self):
        resp = self._sheet3_post()
        self.assertRedirects(resp, self._url(4), fetch_redirect_response=False)
