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


class IdleTimeoutSignOutTests(TestCase):
    """When the idle timer runs out the user is signed out, not shown the no-access page."""

    def setUp(self):
        district = District.objects.create(name='Idle Dist')
        self.user = User.objects.create_user(
            username='idle_user', password='pass-For-Test-1', phone_number='0911555003',
            role='loan_officer', branch=Branch.objects.create(name='Idle Br', district=district),
            district=district,
        )
        self.client.force_login(self.user)
        self.page = reverse('home')

    def _timeouts(self):
        return SecurityAuditLog.objects.filter(event_type=SecurityAuditLog.EVT_SESSION_TIMEOUT).count()

    def test_browser_idle_logout_ends_session(self):
        resp = self.client.post(reverse('session_idle_logout'))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['signed_out'])
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self._timeouts(), 1)
        login = self.client.get(f"{reverse('login')}?next={self.page}")
        self.assertEqual(login.status_code, 200)
        self.assertContains(login, 'Your session ended due to inactivity')

    def test_idle_logout_get_refused(self):
        self.assertEqual(self.client.get(reverse('session_idle_logout')).status_code, 405)
        self.assertIn('_auth_user_id', self.client.session)

    def test_idle_logout_when_already_signed_out(self):
        self.client.logout()
        resp = self.client.post(reverse('session_idle_logout'))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()['signed_out'])

    def test_login_page_with_expired_session_signs_out(self):
        import time
        from loans.middleware import SESSION_LAST_ACTIVITY, idle_timeout_seconds
        session = self.client.session
        session[SESSION_LAST_ACTIVITY] = int(time.time()) - idle_timeout_seconds() - 5
        session.save()
        resp = self.client.get(f"{reverse('login')}?next={self.page}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self._timeouts(), 1)

    def test_login_page_with_fresh_session_still_refuses(self):
        import time
        from loans.middleware import SESSION_LAST_ACTIVITY
        session = self.client.session
        session[SESSION_LAST_ACTIVITY] = int(time.time())
        session.save()
        resp = self.client.get(f"{reverse('login')}?next={self.page}")
        self.assertEqual(resp.status_code, 403)
