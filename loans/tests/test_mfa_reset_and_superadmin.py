"""Two-factor reset (lost or removed authenticator) and Super Administrator rights."""

from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from loans.forms import CustomUserChangeForm, CustomUserCreationForm
from loans.models import SecurityAuditLog
from loans.security import encrypt_mfa_secret, generate_mfa_secret

User = get_user_model()
PW = 'CorrectHorse1!'


def _with_mfa(user):
    user.mfa_secret_encrypted = encrypt_mfa_secret(generate_mfa_secret())
    user.mfa_enabled = True
    user.save(update_fields=['mfa_secret_encrypted', 'mfa_enabled'])
    return user


@override_settings(MFA_REQUIRED=False)
class MfaResetTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='sa', password=PW, email='', phone_number='0911900001')
        self.user = _with_mfa(User.objects.create_user(username='lo', password=PW, phone_number='0911900002',
                                                       role='loan_officer'))

    def test_admin_reset_lets_user_sign_in_without_code(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse('reset_user_mfa', args=[self.user.pk]))
        self.assertRedirects(resp, reverse('edit_user', args=[self.user.pk]), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertFalse(self.user.mfa_enabled)
        self.assertEqual(self.user.mfa_secret_encrypted, '')
        self.assertTrue(SecurityAuditLog.objects.filter(
            event_type=SecurityAuditLog.EVT_MFA_DISABLED, username='lo', detail__reset_by='sa').exists())

        self.client.logout()
        resp = self.client.post(reverse('login'), {'username': 'lo', 'password': PW})
        self.assertNotIn('mfa', resp['Location'])

    def test_reset_needs_super_administrator(self):
        other = User.objects.create_user(username='bm', password=PW, phone_number='0911900003', role='branch_manager')
        self.client.force_login(other)
        self.client.post(reverse('reset_user_mfa', args=[self.user.pk]))
        self.user.refresh_from_db()
        self.assertTrue(self.user.mfa_enabled)

    def test_code_page_stops_asking_once_mfa_is_off(self):
        resp = self.client.post(reverse('login'), {'username': 'lo', 'password': PW})
        self.assertEqual(resp['Location'], reverse('mfa_verify'))
        User.objects.filter(pk=self.user.pk).update(mfa_enabled=False, mfa_secret_encrypted='')
        resp = self.client.get(reverse('mfa_verify'))
        self.assertRedirects(resp, reverse('login'), fetch_redirect_response=False)
        resp = self.client.post(reverse('login'), {'username': 'lo', 'password': PW})
        self.assertNotIn('mfa', resp['Location'])

    def test_edit_page_offers_reset(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('edit_user', args=[self.user.pk]))
        self.assertContains(resp, 'Reset two-factor sign-in')

    def test_reset_command(self):
        out = StringIO()
        call_command('reset_mfa', 'LO', stdout=out)
        self.user.refresh_from_db()
        self.assertFalse(self.user.mfa_enabled)
        self.assertIn('reset', out.getvalue())


class SuperAdministratorRightsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='sa1', password=PW, email='', phone_number='0911900011')

    def test_created_super_administrator_gets_full_rights(self):
        form = CustomUserCreationForm(data={
            'username': 'sa2', 'password1': PW, 'password2': PW, 'role': 'superadmin',
            'phone_number': '0911900012',
        }, editor=self.admin)
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        user.refresh_from_db()
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)

        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('manage_users')).status_code, 200)

    def test_role_changed_to_super_administrator_gets_full_rights(self):
        user = User.objects.create_user(username='lo2', password=PW, phone_number='0911900013', role='loan_officer')
        self.assertFalse(user.is_superuser)
        form = CustomUserChangeForm(data={'username': 'lo2', 'role': 'superadmin', 'phone_number': '0911900013'},
                                    instance=user, editor=self.admin)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        user.refresh_from_db()
        self.assertTrue(user.is_superuser and user.is_staff)

    def test_moving_off_super_administrator_removes_rights(self):
        other = User.objects.create_user(username='sa3', password=PW, phone_number='0911900014', role='superadmin')
        self.assertTrue(other.is_superuser)
        form = CustomUserChangeForm(data={'username': 'sa3', 'role': 'auditor', 'phone_number': '0911900014'},
                                    instance=other, editor=self.admin)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        other.refresh_from_db()
        self.assertFalse(other.is_superuser or other.is_staff)

    def test_cannot_remove_own_or_last_super_administrator(self):
        form = CustomUserChangeForm(data={'username': 'sa1', 'role': 'auditor', 'phone_number': '0911900011'},
                                    instance=self.admin, editor=self.admin)
        self.assertFalse(form.is_valid())
        self.assertIn('own Super Administrator', str(form.errors['role']))
        helper = User.objects.create_user(username='it', password=PW, phone_number='0911900015', role='admin',
                                          is_superuser=True)
        form = CustomUserChangeForm(data={'username': 'sa1', 'role': 'auditor', 'phone_number': '0911900011'},
                                    instance=self.admin, editor=helper)
        self.assertFalse(form.is_valid())
        self.assertIn('last active Super Administrator', str(form.errors['role']))


@override_settings(MFA_REQUIRED=False)
class MfaSetupPageTests(TestCase):
    """After enrolment the page must not offer a fresh QR code: scanning it put a key on
    the phone that was never saved, so every sign-in code was refused."""

    def setUp(self):
        self.user = User.objects.create_user(username='mf', password=PW, phone_number='0911900021',
                                             role='loan_officer')
        self.client.force_login(self.user)

    def test_enrolment_then_status_without_new_qr(self):
        import pyotp

        from loans.security import SESSION_MFA_SETUP_SECRET, user_mfa_secret

        resp = self.client.get(reverse('mfa_setup'))
        self.assertContains(resp, 'MFA QR code')
        secret = self.client.session[SESSION_MFA_SETUP_SECRET]
        resp = self.client.post(reverse('mfa_setup'), {'otp_code': pyotp.TOTP(secret).now()}, follow=True)
        self.assertContains(resp, 'Two-factor authentication is now on')
        self.assertContains(resp, 'Two-factor sign-in is on')
        self.assertNotContains(resp, 'MFA QR code')
        self.user.refresh_from_db()
        self.assertEqual(user_mfa_secret(self.user), secret)

        # Asking for a new phone shows a new QR, and the saved key stays until it is confirmed.
        resp = self.client.get(reverse('mfa_setup') + '?new=1')
        self.assertContains(resp, 'MFA QR code')
        self.assertContains(resp, 'Confirm new phone')
        self.user.refresh_from_db()
        self.assertEqual(user_mfa_secret(self.user), secret)
