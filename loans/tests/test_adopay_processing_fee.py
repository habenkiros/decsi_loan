"""Ado Pay processing fee: adapter, fee rules, branch fee views, webhook."""

import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from loans import processing_fee
from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanCategory,
    LoanRequest,
    ProcessingFeePayment,
)
from loans.services import adopay

User = get_user_model()


class AdoPayAdapterTests(TestCase):
    def test_normalize_phone(self):
        self.assertEqual(adopay.normalize_phone('0911222333'), '251911222333')
        self.assertEqual(adopay.normalize_phone('+251 711 222 333'), '251711222333')
        self.assertEqual(adopay.normalize_phone('911222333'), '251911222333')
        self.assertEqual(adopay.normalize_phone('0111222333'), '')  # landline
        self.assertEqual(adopay.normalize_phone('12345'), '')

    def test_unknown_status_is_never_paid(self):
        self.assertEqual(adopay.normalize_status('SUCCESS'), adopay.STATUS_PAID)
        self.assertEqual(adopay.normalize_status('declined'), adopay.STATUS_FAILED)
        self.assertEqual(adopay.normalize_status('weird_new_state'), adopay.STATUS_PENDING)

    @override_settings(ADOPAY_BASE_URL='', ADOPAY_API_KEY='')
    def test_mock_when_not_configured(self):
        self.assertFalse(adopay.adopay_live_enabled())
        res = adopay.request_payment(phone='0911222333', amount=Decimal('50'), tx_ref='LR-X', description='t')
        self.assertTrue(res.ok)
        self.assertTrue(res.mock)
        self.assertEqual(res.status, adopay.STATUS_PENDING)

    @override_settings(
        ADOPAY_BASE_URL='https://ado.example', ADOPAY_API_KEY='k', ADOPAY_FORCE_MOCK=False,
        ADOPAY_REQUEST_PATH='/v1/payments/request',
    )
    @patch('loans.services.adopay.requests.post')
    def test_live_request_posts_normalized_phone(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=200, content=b'x',
            json=lambda: {'data': {'status': 'pending', 'transaction_id': 'ADO123'}},
        )
        res = adopay.request_payment(phone='0911222333', amount=Decimal('50'), tx_ref='LR-ABC', description='fee')
        self.assertTrue(res.ok)
        self.assertEqual(res.status, adopay.STATUS_PENDING)
        self.assertEqual(res.provider_reference, 'ADO123')
        url = mock_post.call_args.args[0]
        body = mock_post.call_args.kwargs['json']
        self.assertEqual(url, 'https://ado.example/v1/payments/request')
        self.assertEqual(body['phone_number'], '251911222333')
        self.assertEqual(body['amount'], '50.00')
        self.assertEqual(body['reference'], 'LR-ABC')

    @override_settings(ADOPAY_WEBHOOK_SECRET='s3cret')
    def test_webhook_signature(self):
        body = b'{"reference":"LR-1"}'
        sig = hmac.new(b's3cret', body, hashlib.sha256).hexdigest()
        self.assertTrue(adopay.verify_webhook_signature(body, sig))
        self.assertTrue(adopay.verify_webhook_signature(body, 'sha256=' + sig))
        self.assertFalse(adopay.verify_webhook_signature(body, 'bad'))


@override_settings(ADOPAY_FORCE_MOCK=True)
class BranchProcessingFeeTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name='Fee Dist')
        self.branch = Branch.objects.create(name='Fee Branch', district=self.district)
        self.category = LoanCategory.objects.create(name='Agri', processing_fee_etb=Decimal('150.00'))
        self.free_category = LoanCategory.objects.create(name='Staff loan')
        self.collateral = CollateralType.objects.create(name='Fee Coll')
        self.lo = User.objects.create_user(
            username='fee_lo', password='x', role='loan_officer',
            phone_number='0911000101', branch=self.branch, district=self.district,
        )
        self.bm = User.objects.create_user(
            username='fee_bm', password='x', role='branch_manager',
            phone_number='0911000102', branch=self.branch, district=self.district,
        )
        self.loan = self._loan('LR-FEE-1', self.category)

    def _loan(self, ref, category):
        return LoanRequest.objects.create(
            loan_request_id=ref,
            applicant_name='Fee Customer',
            phone_number='0911222333',
            amount_requested=Decimal('20000'),
            reason='Seeds',
            category=category,
            branch=self.branch,
            collateral=self.collateral,
            assigned_loan_officer=self.lo,
        )

    def test_new_loan_takes_fee_from_loan_type(self):
        self.assertEqual(self.loan.processing_fee_amount, Decimal('150.00'))
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_UNPAID)
        self.assertFalse(self.loan.processing_fee_satisfied())
        free = self._loan('LR-FEE-2', self.free_category)
        self.assertEqual(free.processing_fee_status, LoanRequest.FEE_NOT_REQUIRED)
        self.assertTrue(free.processing_fee_satisfied())

    def test_push_then_check_marks_paid(self):
        ok, _msg, payment = processing_fee.request_fee_payment(self.loan, phone='0911222333', user=self.lo)
        self.assertTrue(ok)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PENDING)
        self.assertEqual(payment.phone_number, '251911222333')
        paid, _ = processing_fee.check_fee(self.loan)
        self.assertTrue(paid)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PAID)
        self.assertTrue(self.loan.processing_fee_reference)

    def test_invalid_phone_rejected(self):
        ok, msg, _ = processing_fee.request_fee_payment(self.loan, phone='12', user=self.lo)
        self.assertFalse(ok)
        self.assertIn('mobile number', msg)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_UNPAID)

    def test_reference_cannot_pay_two_fees(self):
        ok, _ = processing_fee.verify_reference(self.loan, reference='ADO-REF-777', user=self.lo)
        self.assertTrue(ok)
        other = self._loan('LR-FEE-3', self.category)
        ok2, msg = processing_fee.verify_reference(other, reference='ado-ref-777', user=self.lo)
        self.assertFalse(ok2)
        self.assertIn('already used', msg)
        other.refresh_from_db()
        self.assertEqual(other.processing_fee_status, LoanRequest.FEE_UNPAID)

    def test_failed_reference_is_recorded_not_paid(self):
        ok, _ = processing_fee.verify_reference(self.loan, reference='FAIL-123', user=self.lo)
        self.assertFalse(ok)
        self.assertTrue(self.loan.fee_payments.filter(status=ProcessingFeePayment.STATUS_FAILED).exists())
        self.loan.refresh_from_db()
        self.assertFalse(self.loan.processing_fee_satisfied())

    @override_settings(ADOPAY_BASE_URL='https://ado.example', ADOPAY_API_KEY='k', ADOPAY_FORCE_MOCK=False)
    @patch('loans.services.adopay.requests.get')
    def test_underpaid_reference_rejected(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200, content=b'x',
            json=lambda: {'data': {'status': 'completed', 'amount': '100.00', 'transaction_id': 'ADO9'}},
        )
        ok, msg = processing_fee.verify_reference(self.loan, reference='ADO9', user=self.lo)
        self.assertFalse(ok)
        self.assertIn('150', msg)

    def test_fee_blocks_proceed_to_collateral(self):
        self.client.login(username='fee_lo', password='x')
        resp = self.client.post(reverse('proceed_to_collateral', args=[self.loan.id]), follow=True)
        self.assertContains(resp, 'processing fee')
        self.loan.refresh_from_db()
        self.assertIsNone(self.loan.documents_reviewed_at)

    def test_fee_view_request_and_check(self):
        self.client.login(username='fee_lo', password='x')
        url = reverse('loan_processing_fee', args=[self.loan.id])
        self.client.post(url, {'action': 'request', 'phone': '0911222333'})
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PENDING)
        self.client.post(url, {'action': 'check'})
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PAID)

    def test_only_branch_manager_waives(self):
        url = reverse('loan_processing_fee', args=[self.loan.id])
        self.client.login(username='fee_lo', password='x')
        self.client.post(url, {'action': 'waive', 'reason': 'Promo'})
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_UNPAID)
        self.client.logout()
        self.client.login(username='fee_bm', password='x')
        self.client.post(url, {'action': 'waive', 'reason': 'Women entrepreneur promotion'})
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_WAIVED)
        self.assertEqual(self.loan.processing_fee_waived_by, self.bm)

    def test_detail_page_shows_fee_panel(self):
        self.client.login(username='fee_bm', password='x')
        resp = self.client.get(reverse('loan_request_detail', args=[self.loan.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'via Ado Pay')
        self.assertContains(resp, 'Waive the fee')


class AdoPayWebhookTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='WH Dist')
        branch = Branch.objects.create(name='WH Branch', district=district)
        category = LoanCategory.objects.create(name='WH Cat', processing_fee_etb=Decimal('80'))
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-WH-1', applicant_name='Hook', phone_number='0911222333',
            amount_requested=Decimal('5000'), reason='x', category=category, branch=branch,
            collateral=CollateralType.objects.create(name='WH Coll'),
        )

    @override_settings(ADOPAY_FORCE_MOCK=True, ADOPAY_WEBHOOK_SECRET='')
    def test_webhook_rechecks_and_marks_paid(self):
        _ok, _m, payment = processing_fee.request_fee_payment(self.loan, phone='0911222333')
        resp = self.client.post(
            reverse('applicant_portal:adopay_webhook'),
            data=json.dumps({'reference': payment.tx_ref, 'status': 'success'}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PAID)

    @override_settings(ADOPAY_FORCE_MOCK=True, ADOPAY_WEBHOOK_SECRET='s3cret')
    def test_webhook_rejects_bad_signature(self):
        _ok, _m, payment = processing_fee.request_fee_payment(self.loan, phone='0911222333')
        resp = self.client.post(
            reverse('applicant_portal:adopay_webhook'),
            data=json.dumps({'reference': payment.tx_ref}),
            content_type='application/json',
            HTTP_X_ADOPAY_SIGNATURE='nope',
        )
        self.assertEqual(resp.status_code, 403)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.processing_fee_status, LoanRequest.FEE_PENDING)

    def test_webhook_unknown_reference(self):
        resp = self.client.post(
            reverse('applicant_portal:adopay_webhook'),
            data=json.dumps({'reference': 'NOPE'}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 404)
