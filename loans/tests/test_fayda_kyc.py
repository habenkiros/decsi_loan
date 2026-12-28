"""Fayda National ID eKYC — mock lookup, OTP, Sheet 1 apply, staff AJAX."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanApplicationDocumentType,
    LoanCategory,
    LoanRequest,
    LoanRequestBasicInfo,
)
from loans.services.appraisal_prefill import lookup_and_apply_fayda
from loans.services.document_auth import _loan_identity_match
from loans.services.fayda import (
    SAMPLE_FIN,
    compare_fayda_to_cbs,
    fetch_kyc,
    mock_fetch_kyc,
    send_otp,
    validate_fin,
    verify_otp,
)
from loans.services.mock_customers import SAMPLE_CUSTOMER_ID
from loans.services.mock_fayda import MOCK_OTP, SAMRAWIT_FIN


User = get_user_model()


class FaydaServiceTests(TestCase):
    def test_validate_fin(self):
        self.assertEqual(validate_fin('2143 6587 0041'), SAMPLE_FIN)
        with self.assertRaises(ValueError):
            validate_fin('12345')

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_ENABLED=True)
    def test_mock_tekeste(self):
        profile = fetch_kyc(SAMPLE_FIN)
        self.assertIsNotNone(profile)
        self.assertEqual(profile['fin'], SAMPLE_FIN)
        self.assertEqual(profile['name'], 'Tekeste Jigar Meles')
        self.assertEqual(profile['father_name'], 'Jigar')
        self.assertEqual(profile['phone_number'], '0945517351')
        self.assertEqual(profile['provider'], 'mock')
        self.assertIn('MEKELE', profile['home_address'])

    def test_missing_fin(self):
        self.assertIsNone(mock_fetch_kyc('000000000000'))

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_MOCK_OTP='123456')
    def test_otp_send_and_verify(self):
        ok, msg, extra = send_otp(SAMPLE_FIN)
        self.assertTrue(ok)
        self.assertTrue(extra.get('challenge_id'))
        self.assertEqual(extra.get('demo_otp'), MOCK_OTP)
        profile, vmsg = verify_otp(SAMPLE_FIN, MOCK_OTP, challenge_id=extra['challenge_id'])
        self.assertIsNotNone(profile)
        self.assertEqual(profile['name'], 'Tekeste Jigar Meles')
        self.assertTrue(profile.get('verified'))

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True)
    def test_otp_wrong_code(self):
        ok, _msg, extra = send_otp(SAMPLE_FIN)
        self.assertTrue(ok)
        profile, msg = verify_otp(SAMPLE_FIN, '000000', challenge_id=extra['challenge_id'])
        self.assertIsNone(profile)
        self.assertIn('OTP', msg)

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, DECSI_BASE_URL='', DECSI_CUSTOMER_FORCE_MOCK=True)
    def test_compare_matches_cbs(self):
        from loans.services.customer import fetch_customer_by_number
        fayda = fetch_kyc(SAMPLE_FIN)
        cbs = fetch_customer_by_number(SAMPLE_CUSTOMER_ID)
        cmp = compare_fayda_to_cbs(fayda, cbs)
        self.assertTrue(cmp['compared'])
        self.assertTrue(cmp['match'])


class FaydaIntakeTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Fayda Dist')
        self.branch = Branch.objects.create(name='Fayda Branch', district=district)
        self.collateral = CollateralType.objects.create(name='Fayda Coll')
        self.category = LoanCategory.objects.create(name='Fayda MSME')
        self.officer = User.objects.create_user(
            username='fayda_lo', password='pass', phone_number='0911222001', role='loan_officer',
        )
        self.bm = User.objects.create_user(
            username='fayda_bm', password='pass', phone_number='0911222002',
            role='branch_manager', branch=self.branch, district=district,
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-FAYDA-001',
            applicant_name='Old Name',
            phone_number='0911000000',
            customer_number=SAMPLE_CUSTOMER_ID,
            amount_requested=Decimal('40000'),
            reason='Working capital',
            category=self.category,
            branch=self.branch,
            collateral=self.collateral,
            assigned_loan_officer=self.officer,
            operation_manager_approval=True,
            queue_approved=True,
        )
        LoanRequestBasicInfo.objects.create(loan_request=self.loan)

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_REQUIRE_OTP=False)
    def test_apply_fills_sheet1(self):
        result = lookup_and_apply_fayda(self.loan, fin=SAMPLE_FIN, only_empty=True)
        self.assertIsNone(result.get('error'))
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.fayda_fin, SAMPLE_FIN)
        self.assertIn(self.loan.fayda_status, (LoanRequest.FAYDA_VERIFIED, LoanRequest.FAYDA_MISMATCH))
        bi = self.loan.basic_info
        bi.refresh_from_db()
        self.assertEqual(bi.gender, 'Male')
        self.assertEqual(bi.father_name, 'Jigar')
        self.assertTrue(result['applied'])
        # Existing registration name is kept (conflict); officer can accept Fayda overwrite.
        self.assertEqual(self.loan.applicant_name, 'Old Name')
        self.assertTrue(any(c['field'] == 'applicant_name' for c in result.get('conflicts') or []))

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_REQUIRE_OTP=False)
    def test_identity_match_fayda_fin(self):
        lookup_and_apply_fayda(self.loan, fin=SAMPLE_FIN, only_empty=True)
        text = f'FEDERAL DEMOCRATIC REPUBLIC OF ETHIOPIA IDENTITY CARD FIN {SAMPLE_FIN} Tekeste Jigar Meles'
        identity = _loan_identity_match(self.loan, text, ['fayda_fin'])
        self.assertTrue(identity['passed'])
        self.assertTrue(identity['checks']['fayda_fin']['matched'])

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_REQUIRE_OTP=False)
    def test_staff_ajax_lookup(self):
        client = Client()
        client.force_login(self.bm)
        res = client.get(reverse('ajax_staff_fayda_lookup'), {'fin': SAMPLE_FIN})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['profile']['name'], 'Tekeste Jigar Meles')

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_REQUIRE_OTP=False)
    def test_create_loan_stores_fayda(self):
        client = Client()
        client.force_login(self.bm)
        res = client.get(reverse('create_loan_request'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Fayda National ID')
        self.assertContains(res, 'staff-fayda-lookup-btn')
        res = client.post(reverse('create_loan_request'), {
            'applicant_name': 'Tekeste Jigar Meles',
            'phone_number': '0945517351',
            'customer_number': SAMPLE_CUSTOMER_ID,
            'fayda_fin': SAMPLE_FIN,
            'category': self.category.id,
            'collateral': self.collateral.id,
            'amount_requested': '50000',
            'reason': 'Working capital',
            'customer_history': 'existing',
        })
        self.assertEqual(res.status_code, 302)
        loan = LoanRequest.objects.get(applicant_name='Tekeste Jigar Meles', amount_requested=Decimal('50000'))
        self.assertEqual(loan.fayda_fin, SAMPLE_FIN)
        self.assertEqual(loan.fayda_status, LoanRequest.FAYDA_VERIFIED)

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_REQUIRE_OTP=False)
    def test_sheet1_verify_fill(self):
        client = Client()
        client.force_login(self.officer)
        url = reverse('loan_appraisal_step', args=[self.loan.id, 1])
        res = client.post(url, {
            'fayda_lookup': '1',
            'fayda_fin': SAMRAWIT_FIN,
        })
        self.assertEqual(res.status_code, 200)
        self.loan.refresh_from_db()
        self.loan.basic_info.refresh_from_db()
        self.assertEqual(self.loan.fayda_fin, SAMRAWIT_FIN)
        self.assertEqual(self.loan.basic_info.father_name, 'Berhe')


class FaydaPortalTests(TestCase):
    def setUp(self):
        from applicant_portal.models import ApplicantPortalSettings
        ApplicantPortalSettings.objects.update_or_create(
            pk=1,
            defaults={'enabled': True, 'require_fayda_kyc': False, 'register_rate_limit_per_hour': 50},
        )

    @override_settings(FAYDA_BASE_URL='', FAYDA_FORCE_MOCK=True, FAYDA_REQUIRE_OTP=False)
    def test_portal_lookup_and_register_page(self):
        client = Client()
        client.cookies['decsi_lang'] = 'en'
        res = client.get(reverse('applicant_portal:register'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Fayda National ID')
        res = client.get(reverse('applicant_portal:ajax_fayda_lookup'), {'fin': SAMPLE_FIN})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])
        self.assertEqual(res.json()['profile']['name'], 'Tekeste Jigar Meles')
