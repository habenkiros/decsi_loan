"""Settings → Two-factor sign-in: roll MFA out by role from the hub (access review finding 3)."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from loans import security
from loans.models import SecurityAuditLog, StaffMfaPolicy

User = get_user_model()
PW = 'CorrectHorse1!'


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=['superadmin', 'admin'])
class MfaPolicyPageTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser(username='mp_root', password=PW, phone_number='0919300001')
        self.ceo = User.objects.create_user(username='mp_ceo', password=PW, role='ceo', phone_number='0919300002')
        self.officer = User.objects.create_user(username='mp_lo', password=PW, role='loan_officer', phone_number='0919300003')
        self.admin = User.objects.create_user(username='mp_admin', password=PW, role='admin', phone_number='0919300004')
        # Super Administrators must already be enrolled to reach the settings page.
        self.root.mfa_enabled = True
        self.root.save(update_fields=['mfa_enabled'])

    def test_nothing_extra_without_a_policy(self):
        self.assertFalse(StaffMfaPolicy.objects.exists())
        self.assertFalse(security.mfa_required_for(self.ceo))
        self.assertEqual(security.mfa_required_roles(), {'superadmin', 'admin'})
        self.assertFalse(StaffMfaPolicy.objects.exists())  # lookup doesn't write

    def test_role_added_in_hub_is_enforced(self):
        StaffMfaPolicy.objects.create(required_roles=['ceo'])
        self.assertTrue(security.mfa_required_for(self.ceo))
        self.assertFalse(security.mfa_required_for(self.officer))
        resp = self.client.post(reverse('login'), {'username': 'mp_ceo', 'password': PW})
        self.assertRedirects(resp, reverse('mfa_setup'), fetch_redirect_response=False)

    def test_everyone_switch(self):
        StaffMfaPolicy.objects.create(require_everyone=True)
        self.assertTrue(security.mfa_required_for(self.officer))
        self.client.force_login(self.officer)
        self.assertRedirects(self.client.get(reverse('manage_delegations')), reverse('mfa_setup'),
                             fetch_redirect_response=False)

    def test_page_saves_logs_and_cannot_lift_server_roles(self):
        self.client.force_login(self.root)
        resp = self.client.get(reverse('manage_mfa_policy'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Server setting')
        # Untick everything, tick CEO only.
        resp = self.client.post(reverse('manage_mfa_policy'), {'required_roles': ['ceo']})
        self.assertRedirects(resp, reverse('manage_mfa_policy'), fetch_redirect_response=False)
        policy = StaffMfaPolicy.objects.get()
        self.assertEqual(policy.required_roles, ['ceo'])
        self.assertEqual(policy.updated_by, self.root)
        self.assertTrue(security.mfa_required_for(self.admin))  # still required by the server setting
        self.assertTrue(SecurityAuditLog.objects.filter(detail__setting='mfa_policy').exists())

    def test_page_superuser_only(self):
        self.client.force_login(self.officer)
        self.assertEqual(self.client.get(reverse('manage_mfa_policy')).status_code, 302)
