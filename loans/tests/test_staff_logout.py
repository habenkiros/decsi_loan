"""Staff logout is POST-only (Django 5 removed GET logout from LogoutView)."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from loans.models import Branch, District, SecurityAuditLog

User = get_user_model()


class StaffLogoutTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Logout Dist')
        self.user = User.objects.create_user(
            username='logout_user', password='pass-For-Test-1', phone_number='0911555001',
            role='loan_officer', branch=Branch.objects.create(name='Logout Br', district=district),
            district=district,
        )
        self.client.force_login(self.user)

    def _logout_events(self):
        return SecurityAuditLog.objects.filter(event_type=SecurityAuditLog.EVT_LOGOUT).count()

    def test_get_is_refused_and_not_audited(self):
        resp = self.client.get(reverse('logout'))
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(self._logout_events(), 0)
        self.assertIn('_auth_user_id', self.client.session)

    def test_post_logs_out_and_audits(self):
        resp = self.client.post(reverse('logout'))
        self.assertRedirects(resp, '/hub/login/', fetch_redirect_response=False)
        self.assertEqual(self._logout_events(), 1)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_header_has_post_logout_form(self):
        resp = self.client.get(reverse('home'), follow=True)
        self.assertContains(resp, f'<form method="post" action="{reverse("logout")}"')


class RoleRedirectLoopTests(TestCase):
    """Role-restricted pages must not bounce a signed-in user between the page and login."""

    def setUp(self):
        district = District.objects.create(name='Loop Dist')
        self.user = User.objects.create_user(
            username='loop_user', password='pass-For-Test-1', phone_number='0911555002',
            role='loan_officer', branch=Branch.objects.create(name='Loop Br', district=district),
            district=district,
        )
        self.page = reverse('collateral:collateral_policy_config')  # superadmin only

    def test_signed_in_without_role_gets_403_page(self):
        self.client.force_login(self.user)
        resp = self.client.get(self.page, follow=True)
        self.assertEqual(resp.status_code, 403)
        self.assertLessEqual(len(resp.redirect_chain), 1)
        self.assertContains(resp, "You don't have access to this page", status_code=403)

    def test_anonymous_still_sent_to_login(self):
        resp = self.client.get(self.page)
        self.assertRedirects(resp, f"{reverse('login')}?next={self.page}", fetch_redirect_response=False)
        self.assertEqual(self.client.get(resp.url).status_code, 200)

    def test_signed_in_plain_login_url_goes_home(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse('login'))
        self.assertEqual(resp.status_code, 302)
