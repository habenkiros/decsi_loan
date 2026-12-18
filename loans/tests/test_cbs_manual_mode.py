"""Production CBS mode for DECSI: live customer API, no ledger API (manual Temenos booking)."""

from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from loans import cbs_cutover as cc
from loans.disbursement import cbs_manual_booking, mark_disbursed
from loans.models import CbsBookingAttempt, LoanRequest
from loans.ops_status import collect_go_live_checks
from loans.portfolio_ledger import StubPortfolioLedgerAdapter, get_ledger_adapter, set_ledger_adapter
from loans.services import customer as cust
from loans.services.banking_transactions import fetch_account_transactions
from loans.services.cbs_client import book_disbursement, cbs_ledger_mode, fetch_customer_outstanding
from loans.tests.test_cbs_ledger import CbsLedgerTests
from loans.views import _generate_amortization_schedule

MANUAL = dict(
    DECSI_CBS_LEDGER_MODE='manual',
    DECSI_BASE_URL='https://cbs.decsi.example',
    DECSI_CBS_FORCE_MOCK=False,
    DECSI_CUSTOMER_FORCE_MOCK=False,
    DECSI_CUSTOMER_FALLBACK_MOCK=False,
    DECSI_CBS_USE_MOCK_LEDGER=False,
    DECSI_LEDGER_ADAPTER='auto',
    DECSI_CBS_BOOK_ON_DISBURSE=True,
)

PARTY_JSON = {
    'header': {'status': 'success'},
    'body': [{'customerId': '2000050041', 'name': 'Tekeste Jigar Meles', 'phoneNumber': '945517351',
              'gender': 'MALE', 'customerType': 'ACTIVE'}],
}


def _resp(status=200, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data
    return r


class LedgerModeTests(TestCase):
    def test_mode_resolution(self):
        with override_settings(DECSI_CBS_LEDGER_MODE='', DECSI_BASE_URL='', DECSI_CBS_FORCE_MOCK=False):
            self.assertEqual(cbs_ledger_mode(), 'mock')
        with override_settings(DECSI_CBS_LEDGER_MODE='', DECSI_BASE_URL='https://x', DECSI_CBS_FORCE_MOCK=False,
                               DECSI_CUSTOMER_FORCE_MOCK=False):
            self.assertEqual(cbs_ledger_mode(), 'live')
        with override_settings(DECSI_CBS_LEDGER_MODE='Manual'):
            self.assertEqual(cbs_ledger_mode(), 'manual')

    @override_settings(**MANUAL)
    def test_manual_makes_no_ledger_calls_and_no_demo_data(self):
        with patch('loans.services.cbs_client.requests') as rq, \
                patch('loans.services.banking_transactions.requests') as rq2:
            self.assertIsNone(fetch_customer_outstanding('2000050041'))
            res = book_disbursement({'customer_number': '2000050041'})
            self.assertFalse(res.ok)
            self.assertEqual(res.status, 'manual')
            self.assertEqual(fetch_account_transactions('2000050041'), ([], 'empty'))
            rq.get.assert_not_called()
            rq.post.assert_not_called()
            rq2.get.assert_not_called()
        set_ledger_adapter(None)
        try:
            self.assertIsInstance(get_ledger_adapter(), StubPortfolioLedgerAdapter)
        finally:
            set_ledger_adapter(None)

    @override_settings(**MANUAL)
    def test_customer_lookup_stays_live(self):
        with patch('loans.services.customer.requests.get', return_value=_resp(200, PARTY_JSON)) as get:
            profile = cust.fetch_customer_by_number('2000050041')
        self.assertEqual(profile['provider'], 'decsi_party')
        self.assertEqual(profile['phone_number'], '0945517351')
        self.assertTrue(get.call_args[0][0].startswith(
            'https://cbs.decsi.example/getCusByCusNo/api/v1.0.0/party/custid/2000050041/custdets'))

    @override_settings(**MANUAL)
    def test_customer_api_down_fails_closed(self):
        import requests

        with patch('loans.services.customer.requests.get', side_effect=requests.ConnectionError('down')):
            self.assertIsNone(cust.fetch_customer_by_number('2000050041'))

    @override_settings(**MANUAL)
    def test_customer_number_cannot_change_api_path(self):
        with patch('loans.services.customer.requests.get') as get:
            self.assertIsNone(cust.live_fetch_customer_by_number('../../admin'))
            self.assertIsNone(cust.live_fetch_customer_by_number('20000?x=1'))
            get.assert_not_called()

    @override_settings(**MANUAL)
    def test_cutover_manual_target(self):
        self.assertEqual(cc.detect_target(), cc.TARGET_MANUAL)
        result = cc.summary(cc.config_checks())
        self.assertTrue(result['ok'], result['failed'])
        with patch('loans.services.customer.requests.get', return_value=_resp(200, PARTY_JSON)):
            rows = cc.probe_customer('2000050041', cc.TARGET_MANUAL)
        self.assertTrue(all(r['ok'] for r in rows), rows)
        with patch('loans.services.customer.requests.get', return_value=_resp(404, {})):
            rows = cc.probe_customer('2000050041', cc.TARGET_MANUAL)
        self.assertFalse(rows[0]['ok'])

    @override_settings(**{**MANUAL, 'DECSI_CUSTOMER_FALLBACK_MOCK': True})
    def test_cutover_manual_blocks_demo_fallback(self):
        result = cc.summary(cc.config_checks(cc.TARGET_MANUAL))
        self.assertIn('fallback_off', [r['id'] for r in result['blockers']])

    @override_settings(**MANUAL)
    def test_go_live_ledger_check_accepts_manual(self):
        row = next(c for c in collect_go_live_checks() if c['id'] == 'cbs_ledger')
        self.assertTrue(row['ok'])
        out = StringIO()
        try:
            call_command('go_live_check', stdout=out)
        except SystemExit:
            pass
        self.assertIn('CBS ledger', out.getvalue())


@override_settings(**MANUAL)
class ManualDisbursementTests(CbsLedgerTests):
    """Same ready-to-disburse loan as the CBS ledger tests, in manual mode."""

    # Parent tests assume the mock ledger; only run the ones below.
    test_mock_outstanding = test_adapter_connected_and_overview = test_book_on_mark_disbursed = None
    test_assistant_uses_ledger_when_connected = test_stub_blocks_book_when_required = None

    def test_requires_temenos_account(self):
        self.assertTrue(cbs_manual_booking())
        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)
        ok, err = mark_disbursed(self.loan, self.officer)
        self.assertFalse(ok)
        self.assertIn('Temenos loan account', err[0])
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_READY)

    def test_records_manual_booking(self):
        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)
        with patch('loans.services.cbs_client.requests') as rq:
            ok, err = mark_disbursed(self.loan, self.officer, cbs_loan_account='AA2412345678',
                                     cbs_reference='FT24123ABC')
            rq.post.assert_not_called()
        self.assertTrue(ok, err)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_DISBURSED)
        self.assertEqual(self.loan.cbs_booking_status, LoanRequest.CBS_BOOK_MANUAL)
        self.assertEqual(self.loan.cbs_loan_account, 'AA2412345678')
        self.assertEqual(self.loan.cbs_booking_ref, 'FT24123ABC')
        self.assertIsNone(self.loan.cbs_outstanding_at_booking)
        attempt = CbsBookingAttempt.objects.get(loan_request=self.loan)
        self.assertEqual((attempt.provider, attempt.loan_account), ('manual', 'AA2412345678'))

    def test_account_used_twice_refused(self):
        other = LoanRequest.objects.get(pk=self.loan.pk)
        other.pk = None
        other.loan_request_id = 'LR-CBS-2'
        other.cbs_loan_account = 'AA2412345678'
        other.save()
        ok, err = mark_disbursed(self.loan, self.officer, cbs_loan_account='aa2412345678')
        self.assertFalse(ok)
        self.assertIn('already recorded', err[0])

    def test_finance_approval_still_required(self):
        self.loan.finance_disbursement_approval = False
        self.loan.save(update_fields=['finance_disbursement_approval'])
        ok, err = mark_disbursed(self.loan, self.officer, cbs_loan_account='AA2412345678')
        self.assertFalse(ok)
        self.assertIn('Finance', err[0])

    def test_page_and_view_take_temenos_account(self):
        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)
        self.client.login(username='cbs_officer', password='pass')
        page = self.client.get(reverse('post_approval_detail', args=[self.loan.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="cbs_loan_account"')
        self.client.post(reverse('post_approval_mark_disbursed', args=[self.loan.pk]),
                         {'cbs_loan_account': 'AA2499999999'})
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.cbs_loan_account, 'AA2499999999')
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_DISBURSED)
