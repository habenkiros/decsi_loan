"""Administrators set a new password for another user from the Edit user page."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from loans.models import SecurityAuditLog

User = get_user_model()
PW = 'CorrectHorse1!'
NEW_PW = 'BatteryStaple9#'


@override_settings(MFA_REQUIRED=False)
class SetUserPasswordTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='sa', password=PW, email='', phone_number='0911910001')
        self.user = User.objects.create_user(username='lo', password=PW, phone_number='0911910002',
                                             role='loan_officer')

    def test_edit_user_page_has_no_broken_admin_password_link(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse('edit_user', args=[self.user.pk])).content.decode()
        self.assertNotIn('../password/', html)
        self.assertIn(reverse('set_user_password', args=[self.user.pk]), html)

    def test_admin_sets_password(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('set_user_password', args=[self.user.pk])).status_code, 200)
        resp = self.client.post(reverse('set_user_password', args=[self.user.pk]),
                                {'new_password1': NEW_PW, 'new_password2': NEW_PW})
        self.assertRedirects(resp, reverse('edit_user', args=[self.user.pk]), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PW))
        self.assertTrue(SecurityAuditLog.objects.filter(
            event_type=SecurityAuditLog.EVT_PASSWORD_CHANGED, username='lo', detail__set_by='sa').exists())

    def test_mismatched_passwords_are_rejected(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse('set_user_password', args=[self.user.pk]),
                                {'new_password1': NEW_PW, 'new_password2': 'nope'})
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PW))

    def test_non_admin_cannot_set_password(self):
        bm = User.objects.create_user(username='bm', password=PW, phone_number='0911910003', role='branch_manager')
        self.client.force_login(bm)
        self.client.post(reverse('set_user_password', args=[self.user.pk]),
                         {'new_password1': NEW_PW, 'new_password2': NEW_PW})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PW))
