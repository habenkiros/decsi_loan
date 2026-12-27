"""/license/ stays open but shows licence details to system admins only (access review finding 6)."""
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from loans import licensing
from loans.tests import test_licensing

User = get_user_model()

ORG = 'Licensee Org For Test'


@override_settings(LICENSE_ENFORCE='true', DEBUG=False)
class LicensePageAccessTests(TestCase):
    def setUp(self):
        priv, pub = test_licensing._ephemeral_keypair()
        key = licensing.issue_license(
            org=ORG, org_code='LTST',
            expires_on=date.today() + timedelta(days=90),
            private_key_pem=priv,
        )
        self.override = override_settings(LICENSE_PUBLIC_KEY_PEM=pub, LICENSE_KEY=key)
        self.override.enable()
        licensing.clear_license_cache()
        self.officer = User.objects.create_user(
            username='lic_lo', password='x', role='loan_officer', phone_number='0913000001',
        )
        self.admin = User.objects.create_user(
            username='lic_admin', password='x', role='admin', phone_number='0913000002',
        )

    def tearDown(self):
        self.override.disable()
        licensing.clear_license_cache()

    def _get(self, user=None):
        c = Client()
        if user:
            c.force_login(user)
        r = c.get('/license/')
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def test_anonymous_sees_status_only(self):
        html = self._get()
        self.assertIn('The product license is active.', html)
        self.assertNotIn(ORG, html)
        self.assertNotIn('license.key', html)
        self.assertNotIn('Expires', html)

    def test_other_staff_see_status_only(self):
        html = self._get(self.officer)
        self.assertNotIn(ORG, html)
        self.assertNotIn('license.key', html)

    def test_admin_sees_details(self):
        html = self._get(self.admin)
        self.assertIn(ORG, html)
        self.assertIn('license.key', html)

    def test_blocked_page_hides_details_from_anonymous(self):
        with override_settings(LICENSE_KEY='SEQLA1.notavalid.license'):
            licensing.clear_license_cache()
            r = Client().get('/hub/login/')
            self.assertEqual(r.status_code, 403)
            html = r.content.decode()
            self.assertIn('contact DECSI IT', html)
            self.assertNotIn('LICENSE_KEY', html)
            licensing.clear_license_cache()
