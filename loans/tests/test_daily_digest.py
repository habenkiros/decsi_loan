"""Daily digest: content per person, once a day at the set hour, email + in-app, My day, Settings."""
import datetime
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import models
from loans.daily_digest import build_digest, get_digest_policy, send_daily_digests, send_digest

User = get_user_model()
LR = models.LoanRequest
N = models.LoanNotification


def local(y, m, d, h):
    return datetime.datetime(y, m, d, h, 0, tzinfo=ZoneInfo(settings.TIME_ZONE))


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[],
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', SITE_URL='https://hub.example')
class DailyDigestTests(TestCase):
    def setUp(self):
        self.district = models.District.objects.create(name='Dig District')
        self.branch = models.Branch.objects.create(name='Dig Branch', district=self.district)
        far_d = models.District.objects.create(name='Dig Far District')
        self.far_branch = models.Branch.objects.create(name='Dig Far Branch', district=far_d)
        self.cat = models.LoanCategory.objects.create(name='Dig Cat')
        self.coll = models.CollateralType.objects.create(name='Dig Coll')
        n = iter(range(100, 999))
        mk = lambda u, role, **kw: User.objects.create_user(
            username=u, password='x', role=role, phone_number=f'0916{next(n):06d}', email=f'{u}@example.com', **kw)
        self.lo = mk('d_lo', 'loan_officer', branch=self.branch, district=self.district, first_name='Abeba')
        self.lo_idle = mk('d_lo_idle', 'loan_officer', branch=self.branch, district=self.district)
        self.lo_far = mk('d_lo_far', 'loan_officer', branch=self.far_branch, district=far_d)
        self.bm = mk('d_bm', 'branch_manager', branch=self.branch, district=self.district)
        self.root = User.objects.create_superuser(username='d_root', password='x', phone_number='0916000001')
        self.k = 0

    def loan(self, officer, days_in_stage=0, **kw):
        self.k += 1
        data = dict(loan_request_id=f'DIG-{self.k:04d}', applicant_name=f'Applicant {self.k}', phone_number='0915000039',
                    amount_requested=Decimal('300000'), reason='WC', category=self.cat, collateral=self.coll,
                    branch=officer.branch, district=officer.district, operation_manager_approval=True,
                    assigned_loan_officer=officer)
        data.update(kw)
        loan = LR.objects.create(**data)
        if days_in_stage:
            LR.objects.filter(pk=loan.pk).update(age_stage_since=timezone.now() - timedelta(days=days_in_stage))
        return loan

    def test_digest_lists_my_files_most_overdue_first_and_sends_once(self):
        fresh = self.loan(self.lo, 1)
        late = self.loan(self.lo, 20)  # appraisal limit 7: escalated at 14
        self.loan(self.lo_far, 20)
        d = build_digest(self.lo)
        self.assertEqual([r.loan for r in d.waiting], [late, fresh])
        self.assertEqual(d.headline, '2 files waiting on you, 1 late')
        self.assertFalse(d.has_area)  # loan officers get their own files only

        self.assertEqual(send_digest(self.lo), 'sent')
        note = N.objects.get(user=self.lo, kind=N.KIND_DAILY_DIGEST)
        self.assertEqual(note.url, reverse('my_day'))
        self.assertIn(late.loan_request_id, note.message)
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ['d_lo@example.com'])
        self.assertIn('2 files waiting on you', email.subject)
        html = email.alternatives[0][0]
        self.assertIn('Good morning Abeba', html)
        self.assertIn(f'https://hub.example/hub/loan_request_detail/{late.pk}/', html)
        self.assertIn('Escalated', html)
        self.assertIsNone(send_digest(self.lo))  # once a day
        self.assertEqual(len(mail.outbox), 1)

    def test_nothing_to_act_on_is_skipped_unless_turned_off(self):
        self.assertEqual(send_digest(self.lo_idle), 'empty')
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(N.objects.filter(user=self.lo_idle).exists())
        policy = get_digest_policy()
        policy.skip_empty = False
        policy.save()
        models.DailyDigestLog.objects.all().delete()
        self.assertEqual(send_digest(self.lo_idle), 'sent')
        self.assertIn('Nothing is waiting on you', mail.outbox[0].subject)

    def test_managers_get_their_area_only(self):
        self.loan(self.lo, 20)
        self.loan(self.lo_far, 20)
        d = build_digest(self.bm)
        self.assertTrue(d.has_area)
        self.assertEqual(d.area_open, 1)  # the far branch's loan is not in this branch manager's area
        self.assertEqual(d.area_escalated, 1)
        self.assertEqual(d.area_worst_stages[0][1], 1)

    def test_sent_from_the_hour_on_sending_days(self):
        self.loan(self.lo, 20)
        monday = datetime.date(2026, 12, 28)
        self.assertEqual(monday.weekday(), 0)
        self.assertEqual(send_daily_digests(now=local(2026, 12, 28, 6))['sent'], 0)  # before 07:00
        self.assertEqual(send_daily_digests(now=local(2026, 12, 27, 9))['sent'], 0)  # Sunday
        first = send_daily_digests(now=local(2026, 12, 28, 8))
        # The officer (own late file), the branch manager and the super admin (late file in their area).
        sent_to = set(models.DailyDigestLog.objects.filter(skipped=False).values_list('user__username', flat=True))
        self.assertEqual(sent_to, {'d_lo', 'd_bm', 'd_root'})
        self.assertEqual(first['sent'], 3)
        self.assertGreaterEqual(first['empty'], 1)  # idle officers get nothing
        again = send_daily_digests(now=local(2026, 12, 28, 9))
        self.assertEqual(again['sent'], 0)
        policy = get_digest_policy()
        policy.enabled = False
        policy.save()
        self.assertEqual(send_daily_digests(now=local(2026, 12, 29, 9))['sent'], 0)

    def test_my_day_page_and_settings(self):
        late = self.loan(self.lo, 20)
        c = Client()
        c.force_login(self.lo)
        page = c.get(reverse('my_day'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, late.loan_request_id)
        self.assertContains(page, 'Escalated')
        self.assertNotEqual(c.get(reverse('manage_daily_digest')).status_code, 200)

        c.force_login(self.root)
        settings_page = c.get(reverse('manage_daily_digest'))
        self.assertEqual(settings_page.status_code, 200)
        # The assistant window's classes must not clash with the Settings page's sections.
        self.assertContains(settings_page, 'class="da-panel"')
        self.assertContains(settings_page, 'dai-panel')
        self.assertNotContains(settings_page, 'class="da-launcher"')
        res = c.post(reverse('manage_daily_digest'), {
            'enabled': 'on', 'send_hour': '6', 'days': ['0', '1', '2', '3', '4', '5'], 'send_email': 'on',
        })
        self.assertEqual(res.status_code, 302)
        policy = get_digest_policy()
        self.assertEqual((policy.send_hour, policy.days, policy.skip_empty), (6, [0, 1, 2, 3, 4, 5], False))
        self.assertTrue(models.SecurityAuditLog.objects.filter(detail__setting='daily_digest').exists())
