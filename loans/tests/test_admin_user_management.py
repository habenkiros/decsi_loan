"""System Administrators manage users, but not Super Administrators (access review finding 9)."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from loans.models import SecurityAuditLog

User = get_user_model()
PW = 'CorrectHorse1!'


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[])
class AdminUserManagementTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser(username='um_root', password=PW, phone_number='0919200001')
        self.admin = User.objects.create_user(username='um_admin', password=PW, role='admin', phone_number='0919200002')
        self.officer = User.objects.create_user(username='um_lo', password=PW, role='loan_officer', phone_number='0919200003')
        self.client.force_login(self.admin)

    def edit_payload(self, target, **over):
        data = {
            'username': target.username, 'email': target.email or '', 'role': target.role,
            'phone_number': target.phone_number, 'department': '', 'district': '', 'branch': '',
        }
        data.update(over)
        return data

    def test_admin_lists_and_creates_users(self):
        resp = self.client.get(reverse('manage_users'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Only a Super Administrator can edit this account')  # no edit link on the superuser row
        resp = self.client.post(reverse('create_user'), {
            'username': 'um_new', 'password1': 'Zebra-Lamp-93!', 'password2': 'Zebra-Lamp-93!',
            'role': 'branch_manager', 'phone_number': '0919200004',
        })
        self.assertRedirects(resp, reverse('manage_users'), fetch_redirect_response=False)
        self.assertTrue(User.objects.filter(username='um_new', role='branch_manager', is_superuser=False).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(
            event_type=SecurityAuditLog.EVT_USER_CREATED, username='um_admin', detail__target_user='um_new',
        ).exists())

    def test_admin_cannot_create_superadmin(self):
        self.client.post(reverse('create_user'), {
            'username': 'um_evil', 'password1': 'Zebra-Lamp-93!', 'password2': 'Zebra-Lamp-93!',
            'role': 'superadmin', 'phone_number': '0919200005',
        })
        self.assertFalse(User.objects.filter(username='um_evil').exists())

    def test_admin_edits_ordinary_user_and_it_is_logged(self):
        resp = self.client.post(reverse('edit_user', args=[self.officer.pk]),
                                self.edit_payload(self.officer, role='accountant'))
        self.assertRedirects(resp, reverse('manage_users'), fetch_redirect_response=False)
        self.officer.refresh_from_db()
        self.assertEqual(self.officer.role, 'accountant')
        log = SecurityAuditLog.objects.get(event_type=SecurityAuditLog.EVT_USER_UPDATED, detail__target_user='um_lo')
        self.assertIn('role', log.detail['changed'])

    def test_admin_cannot_promote_anyone_to_superadmin(self):
        for target in (self.officer, self.admin):
            self.client.post(reverse('edit_user', args=[target.pk]), self.edit_payload(target, role='superadmin'))
            target.refresh_from_db()
            self.assertNotEqual(target.role, 'superadmin')
            self.assertFalse(target.is_superuser)

    def test_admin_cannot_touch_superadmin_account(self):
        self.assertRedirects(self.client.get(reverse('edit_user', args=[self.root.pk])),
                             reverse('manage_users'), fetch_redirect_response=False)
        self.client.post(reverse('edit_user', args=[self.root.pk]),
                         self.edit_payload(self.root, email='attacker@example.com'))
        self.root.refresh_from_db()
        self.assertNotEqual(self.root.email, 'attacker@example.com')
        self.root.mfa_enabled = True
        self.root.save(update_fields=['mfa_enabled'])
        self.client.post(reverse('reset_user_mfa', args=[self.root.pk]))
        self.root.refresh_from_db()
        self.assertTrue(self.root.mfa_enabled)

    def test_admin_resets_ordinary_users_mfa(self):
        self.officer.mfa_enabled = True
        self.officer.save(update_fields=['mfa_enabled'])
        self.client.post(reverse('reset_user_mfa', args=[self.officer.pk]))
        self.officer.refresh_from_db()
        self.assertFalse(self.officer.mfa_enabled)

    def test_superuser_still_manages_everyone(self):
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse('edit_user', args=[self.root.pk])).status_code, 200)
        resp = self.client.get(reverse('create_user'))
        self.assertContains(resp, 'value="superadmin"')

    def test_other_roles_and_settings_stay_out(self):
        self.client.force_login(self.officer)
        for name in ('manage_users', 'create_user'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)
        self.client.force_login(self.admin)
        for name in ('manage_branches', 'upload_users', 'manage_process_policy'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302, name)

    def test_admin_sees_users_menu(self):
        self.assertContains(self.client.get(reverse('manage_users')), f'href="{reverse("manage_users")}" class="nav-link"')
