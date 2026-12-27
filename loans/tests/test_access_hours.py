"""Optional staff sign-in hours (access review finding 8)."""
import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import access_hours
from loans.models import SecurityAuditLog, StaffAccessHoursPolicy

User = get_user_model()
PW = 'CorrectHorse1!'


def local(y, mo, d, h, mi=0):
    return timezone.make_aware(datetime.datetime(y, mo, d, h, mi))


# 28 Dec 2026 is a Monday; 3 Jan 2027 is a Sunday.
MON_10 = local(2026, 12, 28, 10)
MON_21 = local(2026, 12, 28, 21)
SUN_10 = local(2027, 1, 3, 10)


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[])
class AccessHoursTests(TestCase):
    def setUp(self):
        self.officer = User.objects.create_user(username='hrs_lo', password=PW, role='loan_officer', phone_number='0919100001')
        self.admin = User.objects.create_user(username='hrs_admin', password=PW, role='admin', phone_number='0919100002')
        self.root = User.objects.create_superuser(username='hrs_root', password=PW, phone_number='0919100003')
        self.policy = StaffAccessHoursPolicy.objects.create(
            enabled=True, start_time=datetime.time(7), end_time=datetime.time(19),
            working_days=[0, 1, 2, 3, 4, 5], exempt_roles=['admin'],
        )

    def at(self, when):
        return mock.patch('loans.access_hours.timezone.now', return_value=when)

    def test_window(self):
        self.assertFalse(access_hours.outside_hours_for(self.officer, at=MON_10))
        self.assertTrue(access_hours.outside_hours_for(self.officer, at=MON_21))
        self.assertTrue(access_hours.outside_hours_for(self.officer, at=SUN_10))
        self.assertTrue(access_hours.outside_hours_for(self.officer, at=local(2026, 12, 28, 19, 0)))  # closes at 19:00

    def test_overnight_window(self):
        self.policy.start_time, self.policy.end_time = datetime.time(22), datetime.time(6)
        self.policy.working_days = [0]  # Monday night shift
        self.policy.save()
        self.assertFalse(access_hours.outside_hours_for(self.officer, at=local(2026, 12, 28, 23)))
        self.assertFalse(access_hours.outside_hours_for(self.officer, at=local(2026, 12, 29, 5)))  # Tue 05:00, Monday's shift
        self.assertTrue(access_hours.outside_hours_for(self.officer, at=local(2026, 12, 29, 23)))  # Tue night not a shift
        self.assertTrue(access_hours.outside_hours_for(self.officer, at=MON_10))

    def test_exempt_and_off(self):
        self.assertFalse(access_hours.outside_hours_for(self.admin, at=SUN_10))
        self.assertFalse(access_hours.outside_hours_for(self.root, at=SUN_10))  # superuser always
        self.policy.enabled = False
        self.policy.save()
        self.assertFalse(access_hours.outside_hours_for(self.officer, at=SUN_10))

    def test_off_by_default_without_a_row(self):
        StaffAccessHoursPolicy.objects.all().delete()
        self.assertFalse(access_hours.outside_hours_for(self.officer, at=SUN_10))
        self.assertFalse(StaffAccessHoursPolicy.objects.exists())  # lookup does not write

    def test_sign_in_refused_and_logged(self):
        with self.at(SUN_10):
            resp = self.client.post(reverse('login'), {'username': 'hrs_lo', 'password': PW})
        self.assertRedirects(resp, reverse('login'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertTrue(SecurityAuditLog.objects.filter(
            event_type=SecurityAuditLog.EVT_OUTSIDE_HOURS, username='hrs_lo',
            detail__reason='login_outside_hours',
        ).exists())

    def test_sign_in_allowed_in_hours(self):
        with self.at(MON_10):
            self.client.post(reverse('login'), {'username': 'hrs_lo', 'password': PW})
        self.assertIn('_auth_user_id', self.client.session)

    def test_active_session_signed_out_after_hours(self):
        self.client.force_login(self.officer)
        with self.at(MON_10):
            self.assertEqual(self.client.get(reverse('manage_delegations')).status_code, 200)
        with self.at(MON_21):
            resp = self.client.get(reverse('manage_delegations'))
        self.assertRedirects(resp, reverse('login'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertTrue(SecurityAuditLog.objects.filter(
            event_type=SecurityAuditLog.EVT_OUTSIDE_HOURS, detail__reason='session_outside_hours',
        ).exists())

    def test_message_describes_window(self):
        self.assertIn('Mon–Sat, 07:00–19:00', access_hours.outside_hours_message())

    def test_settings_page(self):
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse('manage_access_hours')).status_code, 200)
        resp = self.client.post(reverse('manage_access_hours'), {
            'enabled': 'on', 'start_time': '08:00', 'end_time': '17:30',
            'working_days': ['0', '1', '2', '3', '4'], 'exempt_roles': ['admin', 'ceo'],
        })
        self.assertRedirects(resp, reverse('manage_access_hours'), fetch_redirect_response=False)
        p = StaffAccessHoursPolicy.objects.get()
        self.assertEqual((p.start_time, p.end_time), (datetime.time(8), datetime.time(17, 30)))
        self.assertEqual(p.working_days, [0, 1, 2, 3, 4])
        self.assertEqual(sorted(p.exempt_roles), ['admin', 'ceo'])
        self.assertEqual(p.updated_by, self.root)

    def test_settings_page_rejects_no_days_when_on(self):
        self.client.force_login(self.root)
        resp = self.client.post(reverse('manage_access_hours'), {
            'enabled': 'on', 'start_time': '08:00', 'end_time': '17:00',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Pick at least one working day')

    def test_settings_page_superuser_only(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('manage_access_hours')).status_code, 302)
