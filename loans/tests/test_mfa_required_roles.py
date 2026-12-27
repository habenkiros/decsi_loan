"""MFA required by role (access review finding 3)."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from loans import security

User = get_user_model()
PW = 'CorrectHorse1!'


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=['superadmin', 'admin'])
class MfaRequiredRolesTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='mfa_admin', password=PW, role='admin', phone_number='0917000001')
        self.officer = User.objects.create_user(username='mfa_lo', password=PW, role='loan_officer', phone_number='0917000002')
        self.root = User.objects.create_superuser(username='mfa_root', password=PW, phone_number='0917000003')

    def test_required_for_listed_roles_only(self):
        self.assertTrue(security.mfa_required_for(self.admin))
        self.assertTrue(security.mfa_required_for(self.root))  # superuser counts as superadmin
        self.assertFalse(security.mfa_required_for(self.officer))

    def test_admin_login_goes_to_enrolment(self):
        resp = self.client.post(reverse('login'), {'username': 'mfa_admin', 'password': PW})
        self.assertRedirects(resp, reverse('mfa_setup'), fetch_redirect_response=False)

    def test_officer_login_not_forced(self):
        resp = self.client.post(reverse('login'), {'username': 'mfa_lo', 'password': PW})
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp.url, reverse('mfa_setup'))

    def test_signed_in_admin_without_mfa_sent_to_setup(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('branch_report_dashboard'))
        self.assertRedirects(resp, reverse('mfa_setup'), fetch_redirect_response=False)
        self.client.force_login(self.officer)
        self.assertNotEqual(self.client.get(reverse('manage_delegations')).status_code, 302)

    @override_settings(MFA_REQUIRED_ROLES=[])
    def test_blank_turns_rule_off(self):
        self.assertFalse(security.mfa_required_for(self.admin))

    @override_settings(MFA_REQUIRED=True, MFA_REQUIRED_ROLES=[])
    def test_global_switch_still_covers_everyone(self):
        self.assertTrue(security.mfa_required_for(self.officer))

    @override_settings(MFA_REQUIRED_ROLES='ceo, vp ,admin')
    def test_comma_string_accepted(self):
        self.assertEqual(security.mfa_required_roles(), {'ceo', 'vp', 'admin'})
