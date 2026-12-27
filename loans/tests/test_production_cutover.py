"""Health, protected media, go-live page, SLA notifications."""
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanCategory,
    LoanNotification,
    LoanRequest,
)
from loans.loan_age import tick_loan_age_alerts


User = get_user_model()


class HealthzTests(TestCase):
    def test_healthz_ok(self):
        resp = self.client.get('/healthz/')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['ok'])
        self.assertEqual(resp.json()['db'], 'ok')


@override_settings(MFA_REQUIRED=False)
class ProtectedMediaTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.media_root = Path(self.tmp.name)
        self.user = User.objects.create_user(
            username='media_lo', password='pass', phone_number='0911999001',
            role='loan_officer',
        )
        self.admin = User.objects.create_user(
            username='media_admin', password='pass', phone_number='0911999002',
            role='admin',
        )

    def _check_scoped(self, url):
        # Signed out → login; signed in but no access to the owning loan → 404;
        # admin → file (see loans/tests/test_media_scope.py for loan-scoped cases).
        anon = self.client.get(url)
        self.assertEqual(anon.status_code, 302)
        self.assertIn('/hub/login', anon.url)
        self.client.login(username='media_lo', password='pass')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)

    def _write(self, relative: str, body: bytes = b'secret-kyc') -> Path:
        path = self.media_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return path

    def test_kyc_requires_login(self):
        self._write('loan_application_docs/x.pdf')
        with override_settings(MEDIA_ROOT=self.media_root):
            self._check_scoped('/media/loan_application_docs/x.pdf')

    def test_signature_drawings_require_login(self):
        self._write('agreement_signatures/2026/09/pad.png', b'png')
        with override_settings(MEDIA_ROOT=self.media_root):
            self._check_scoped('/media/agreement_signatures/2026/09/pad.png')

    def test_path_traversal_rejected(self):
        with override_settings(MEDIA_ROOT=self.media_root):
            resp = self.client.get('/media/../settings.py')
            self.assertIn(resp.status_code, (404, 400))


@override_settings(MFA_REQUIRED=False)
class OpsGoLiveTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='ops_admin', password='pass', phone_number='0911999002',
            role='admin', is_staff=True,
        )
        self.lo = User.objects.create_user(
            username='ops_lo', password='pass', phone_number='0911999003',
            role='loan_officer',
        )

    def test_admin_can_open(self):
        self.client.login(username='ops_admin', password='pass')
        resp = self.client.get(reverse('ops_go_live'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Go-live status')
        self.assertContains(resp, 'MFA_REQUIRED')

    def test_officer_forbidden(self):
        self.client.login(username='ops_lo', password='pass')
        resp = self.client.get(reverse('ops_go_live'))
        self.assertEqual(resp.status_code, 403)


class SlaNotifyTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='SLA Dist')
        self.branch = Branch.objects.create(name='SLA Branch', district=district)
        category = LoanCategory.objects.create(name='SLA Cat')
        collateral = CollateralType.objects.create(name='SLA Coll')
        self.lo = User.objects.create_user(
            username='sla_lo', password='pass', phone_number='0911999004',
            role='loan_officer', email='sla_lo@example.com',
            branch=self.branch, district=district,
        )
        old = timezone.now() - timedelta(days=10)
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-SLA-1',
            applicant_name='SLA Applicant',
            phone_number='0911999010',
            amount_requested=Decimal('50000'),
            reason='WC',
            category=category,
            collateral=collateral,
            branch=self.branch,
            district=district,
            status='Pending',
            assigned_loan_officer=self.lo,
        )
        # Past intake, in appraisal, and no stage clock yet (as on first deploy).
        LoanRequest.objects.filter(pk=self.loan.pk).update(
            date_requested=old, status='Approved', age_stage='', age_stage_since=None,
        )
        self.loan.refresh_from_db()

    @override_settings(CI_AGING_APPRAISAL_DAYS=7, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_tick_notifies_officer_once(self):
        first = tick_loan_age_alerts()
        self.assertGreaterEqual(first['overdue'], 1)
        self.assertTrue(
            LoanNotification.objects.filter(
                user=self.lo, loan_request=self.loan, kind=LoanNotification.KIND_STAGE_OVERDUE,
            ).exists()
        )
        second = tick_loan_age_alerts()
        self.assertEqual(second['overdue'], 0)


@override_settings(MFA_REQUIRED=False)
class StaffMarketHubTests(TestCase):
    def test_staff_market_on_hub(self):
        lo = User.objects.create_user(
            username='mkt_lo', password='pass', phone_number='0911999005',
            role='loan_officer',
        )
        client = Client()
        client.login(username='mkt_lo', password='pass')
        resp = client.get('/hub/partners/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Market')
