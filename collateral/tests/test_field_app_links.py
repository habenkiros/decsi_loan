"""The collateral pages point field staff to the CreditNexa Field app; the old browser offline mode is gone."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from collateral.models import Building
from loans.models import Branch, CollateralType, District, LoanCategory, LoanRequest

User = get_user_model()


class FieldAppLinkTests(TestCase):
    def setUp(self):
        branch = Branch.objects.create(name='App Branch', district=District.objects.create(name='App District'))
        self.officer = User.objects.create_user(username='app_officer', password='pass',
                                                phone_number='0911000501', role='loan_officer')
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-APP-001', applicant_name='App Applicant', phone_number='0911000502',
            amount_requested=Decimal('100000'), reason='Test', category=LoanCategory.objects.create(name='App Cat'),
            branch=branch, collateral=CollateralType.objects.create(name='App Building'),
            operation_manager_approval=True, finance_approval=True, queue_approved=True,
            assigned_loan_officer=self.officer,
        )
        self.building = Building.objects.create(loan_request=self.loan, name='App House', construction_type='RC')
        self.client.force_login(self.officer)

    def test_dashboard_offers_the_app_download_and_pairing(self):
        res = self.client.get(reverse('collateral:dashboard'))
        self.assertContains(res, 'Download the app')
        self.assertContains(res, 'http://testserver/field/api/v1/setup/')
        self.assertContains(res, reverse('field_hub:devices'))
        self.assertNotContains(res, 'field-checklist')

    def test_dashboard_hides_the_app_from_roles_that_cannot_pair(self):
        viewer = User.objects.create_user(username='app_board', password='pass',
                                          phone_number='0911000503', role='board_member')
        self.client.force_login(viewer)
        res = self.client.get(reverse('collateral:dashboard'))
        self.assertNotContains(res, 'Download the app')

    def test_field_visit_keeps_the_live_estimate_without_offline_mode(self):
        for step in (1, 2):
            res = self.client.get(reverse('collateral:field_visit_step', args=[self.building.pk, step]))
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, 'collateral_estimate.js')
            self.assertContains(res, 'collateral-estimation-data')
            self.assertNotContains(res, 'collateral_offline')
            self.assertNotContains(res, 'Download for offline')

    def test_old_offline_urls_are_gone(self):
        for name in ('offline_sync', 'offline_shell', 'offline_setup', 'offline_manifest', 'field_checklist'):
            with self.assertRaises(NoReverseMatch):
                reverse(f'collateral:{name}')
        self.assertEqual(self.client.get('/collateral/offline/shell/').status_code, 404)

    def test_service_worker_now_retires_itself(self):
        res = self.client.get(reverse('collateral:offline_sw'))
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'registration.unregister()', res.content)
        self.assertIn(b'caches.delete', res.content)
        self.assertEqual(res['Service-Worker-Allowed'], '/collateral/')
