"""Collections follow-up: stages, deadlines, promises against CBS figures, SMS limits, lists, scoreboard."""
import shutil
import tempfile
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import cbs_import as ci
from loans import collections_followup as cf
from loans.models import (
    AppraisalAmortizationEntry,
    Branch,
    CbsLoanPosition,
    CollateralType,
    CollectionSms,
    CollectionsPolicy,
    District,
    LoanAppraisal,
    LoanCategory,
    LoanCollectionAction,
    LoanCollectionCase,
    LoanNotification,
    LoanRequest,
    PromiseToPay,
)

User = get_user_model()
HEADER = ('account_number,as_of_date,total_outstanding,days_past_due,overdue_amount,'
          'last_payment_date,last_payment_amount,status\n')


class _Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp(prefix='collections-test-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._media, APPLICANT_SMS_URL='')
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.today = timezone.localdate()
        self.district = District.objects.create(name='CF Dist')
        self.branch = Branch.objects.create(name='CF Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='CF Other', district=self.district)
        self.category = LoanCategory.objects.create(name='CF Cat')
        self.coll = CollateralType.objects.create(name='CF Coll')
        mk = lambda name, role, **kw: User.objects.create_user(  # noqa: E731
            username=name, password='pass', phone_number=f'09{abs(hash(name)) % 10**8:08d}', role=role, **kw)
        self.officer = mk('cf_lo', 'loan_officer', branch=self.branch)
        self.officer2 = mk('cf_lo2', 'loan_officer', branch=self.branch)
        self.bm = mk('cf_bm', 'branch_manager', branch=self.branch)
        self.finance = mk('cf_fin', 'finance_manager')
        self.admin = mk('cf_admin', 'admin')
        self.a = self.loan('CF-A', '01LD001', self.officer)
        self.b = self.loan('CF-B', '01LD002', self.officer2)
        self.policy = cf.get_policy()

    def loan(self, code, account, officer, branch=None):
        return LoanRequest.objects.create(
            loan_request_id=code, applicant_name=f'Abeba {code}', phone_number=f'0911{abs(hash(code)) % 10**6:06d}',
            category=self.category, collateral=self.coll, amount_requested=Decimal('50000'), reason='x',
            branch=branch or self.branch, district=self.district, assigned_loan_officer=officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=90), cbs_loan_account=account)

    def cbs(self, *lines, as_of=None):
        data = (HEADER + ''.join(line + '\n' for line in lines)).encode()
        batch = ci.create_batch(data, f'f{timezone.now().timestamp()}.csv', self.finance, as_of=as_of or self.today)
        self.assertEqual(batch.status, 'preview', batch.error)
        return ci.apply_batch(batch, self.finance)

    def at(self, hour, day=None):
        return timezone.make_aware(datetime.combine(day or self.today, time(hour, 0)))

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c


class StageTests(_Base):
    def test_thresholds(self):
        f = lambda d: cf.stage_for(d, self.policy)  # noqa: E731
        self.assertEqual([f(d) for d in (0, 1, 30, 31, 60, 61, 90, 91)],
                         ['current', 'reminder', 'reminder', 'demand', 'demand', 'escalated', 'escalated', 'recovery'])

    def test_cbs_file_creates_case_and_deadline(self):
        self.cbs(f'01LD001,{self.today},40000,45,6000,,,active')
        case = LoanCollectionCase.objects.get(loan_request=self.a)
        self.assertEqual((case.stage, case.days_past_due, case.worse_on), ('demand', 45, self.today))
        self.assertEqual(case.action_due_by, self.today + timedelta(days=7))
        self.assertFalse(case.action_late)

    def test_manual_arrears_without_cbs_figures(self):
        self.a.arrears_status = 'dpd_30'
        self.a.save(update_fields=['arrears_status'])
        self.assertEqual(cf.refresh_case(self.a).stage, 'reminder')

    def test_late_action_alerts_once(self):
        self.cbs(f'01LD001,{self.today},40000,10,1000,,,active')
        later = self.today + timedelta(days=4)
        case = cf.refresh_case(self.a, today=later)
        self.assertTrue(case.action_late)
        cf.refresh_case(self.a, today=later)
        n = LoanNotification.objects.filter(kind=LoanNotification.KIND_COLLECTIONS, title__startswith='Collections action late')
        self.assertEqual(set(n.values_list('user__username', flat=True)), {'cf_lo', 'cf_bm'})
        self.assertEqual(n.count(), 2)

    def test_reminder_done_by_call(self):
        self.cbs(f'01LD001,{self.today},40000,10,1000,,,active')
        cf.record_action(self.a, self.officer, kind='call', result='reached', notes='Called, will pay Friday')
        case = cf.refresh_case(self.a, today=self.today + timedelta(days=5))
        self.assertTrue(case.action_done)
        self.assertFalse(case.action_late)

    def test_demand_needs_notice_and_visit(self):
        self.cbs(f'01LD001,{self.today},40000,40,6000,,,active')
        cf.record_action(self.a, self.officer, kind='demand', notes='Notice handed over')
        case = LoanCollectionCase.objects.get(loan_request=self.a)
        self.assertEqual(cf.missing_actions(self.a, case), ['a visit'])
        cf.record_action(self.a, self.officer, kind='visit', notes='Visited the shop', lat=Decimal('13.5'),
                         lon=Decimal('39.47'), accuracy=Decimal('12'))
        case.refresh_from_db()
        self.assertTrue(case.action_done)
        self.assertEqual(LoanCollectionAction.objects.filter(loan_request=self.a, kind='visit').get().stage, 'demand')

    def test_escalated_needs_branch_manager(self):
        self.cbs(f'01LD001,{self.today},40000,70,9000,,,active')
        cf.record_action(self.a, self.officer, kind='visit', notes='Officer visit only')
        self.assertFalse(LoanCollectionCase.objects.get(loan_request=self.a).action_done)
        with self.assertRaises(ValueError):
            cf.record_action(self.a, self.officer, kind='bm_review', notes='Not allowed')
        cf.record_action(self.a, self.bm, kind='bm_review', notes='Reviewed with the officer')
        self.assertTrue(LoanCollectionCase.objects.get(loan_request=self.a).action_done)

    def test_recovery_needs_decision(self):
        self.cbs(f'01LD001,{self.today},40000,120,20000,,,active')
        self.assertFalse(LoanCollectionCase.objects.get(loan_request=self.a).action_done)
        self.a.workout_status = LoanRequest.WORKOUT_REQUESTED
        self.a.save(update_fields=['workout_status'])
        self.assertTrue(cf.refresh_case(self.a).action_done)

    def test_cured_loan_goes_current(self):
        self.cbs(f'01LD001,{self.today - timedelta(days=1)},40000,20,1000,,,active')
        self.cbs(f'01LD001,{self.today},38000,0,0,{self.today},2000,active')
        case = LoanCollectionCase.objects.get(loan_request=self.a)
        self.assertEqual(case.stage, 'current')
        self.assertIsNone(case.action_due_by)


class PromiseTests(_Base):
    def setUp(self):
        super().setUp()
        self.cbs(f'01LD001,{self.today},40000,20,3000,,,active')

    def test_validation(self):
        with self.assertRaises(ValueError):
            cf.make_promise(self.a, self.officer, amount=Decimal('3000'), promised_date=self.today - timedelta(days=1),
                            channel='call')
        with self.assertRaises(ValueError):
            cf.make_promise(self.a, self.officer, amount=Decimal('0'), promised_date=self.today, channel='call')
        cf.make_promise(self.a, self.officer, amount=Decimal('3000'), promised_date=self.today + timedelta(days=3),
                        channel='call')
        with self.assertRaises(ValueError):
            cf.make_promise(self.a, self.officer, amount=Decimal('1000'), promised_date=self.today + timedelta(days=4),
                            channel='visit')

    def test_open_promise_pauses_deadline(self):
        cf.make_promise(self.a, self.officer, amount=Decimal('3000'), promised_date=self.today + timedelta(days=6),
                        channel='call')
        case = cf.refresh_case(self.a, today=self.today + timedelta(days=5))
        self.assertTrue(case.paused_by_promise)
        self.assertFalse(case.action_late)

    def test_kept_with_tolerance(self):
        p = cf.make_promise(self.a, self.officer, amount=Decimal('3000'),
                            promised_date=self.today + timedelta(days=2), channel='call')
        self.cbs(f'01LD001,{self.today + timedelta(days=1)},37300,0,0,{self.today},2750,active',
                 as_of=self.today + timedelta(days=1))
        p.refresh_from_db()
        self.assertEqual(p.status, 'kept')  # 2,750 ≥ 3,000 − 10 %
        self.assertIn('2,750.00', p.check_note)

    def test_broken_after_date_then_flagged(self):
        for i in range(2):
            day = self.today + timedelta(days=i * 3)
            p = PromiseToPay.objects.create(loan_request=self.a, amount=Decimal('3000'), promised_date=day,
                                            made_on=day, made_by=self.officer)
            later = day + timedelta(days=1)
            self.cbs(f'01LD001,{later},40000,{21 + i * 3},3000,{self.today - timedelta(days=30)},500,active',
                     as_of=later)
            p.refresh_from_db()
            self.assertEqual(p.status, 'broken')
        case = LoanCollectionCase.objects.get(loan_request=self.a)
        self.assertEqual(case.broken_promises, 2)
        self.assertTrue(case.flagged)
        self.assertTrue(LoanNotification.objects.filter(title__startswith='Promise broken', user=self.bm).exists())

    def test_not_broken_before_the_date(self):
        p = cf.make_promise(self.a, self.officer, amount=Decimal('3000'),
                            promised_date=self.today + timedelta(days=5), channel='call')
        self.cbs(f'01LD001,{self.today + timedelta(days=1)},40000,21,3000,,,active', as_of=self.today + timedelta(days=1))
        p.refresh_from_db()
        self.assertEqual(p.status, 'open')

    def test_cancel(self):
        p = cf.make_promise(self.a, self.officer, amount=Decimal('3000'),
                            promised_date=self.today + timedelta(days=5), channel='call')
        cf.cancel_promise(p, self.officer, 'Customer travelled')
        p.refresh_from_db()
        self.assertEqual(p.status, 'cancelled')
        self.assertIsNone(cf.open_promise(self.a))


class SmsTests(_Base):
    def test_quiet_hours_one_per_day_and_dedupe(self):
        self.assertEqual(cf.send_sms(self.a, 'overdue', 'k1', amount=100, days=5, now=self.at(6)), 'quiet hours')
        self.assertEqual(cf.send_sms(self.a, 'overdue', 'k1', amount=100, days=5, now=self.at(19)), 'quiet hours')
        self.assertIsNone(cf.send_sms(self.a, 'overdue', 'k1', amount=100, days=5, now=self.at(10)))
        self.assertEqual(cf.send_sms(self.a, 'overdue', 'k1', now=self.at(11)), 'already sent')
        self.assertEqual(cf.send_sms(self.a, 'due_soon', 'k2', now=self.at(11)), 'one per day')
        tomorrow = self.today + timedelta(days=1)
        self.assertIsNone(cf.send_sms(self.a, 'due_soon', 'k2', amount=500, on=tomorrow, now=self.at(9, tomorrow)))
        sms = CollectionSms.objects.get(key='k1')
        self.assertFalse(sms.sent)  # no gateway: logged only
        self.assertEqual(sms.language, 'ti')
        self.assertIn('CF Branch', sms.body)

    def test_english_and_switch_off(self):
        self.policy.sms_default_language = 'en'
        self.policy.save()
        cf.set_sms_off(self.a, self.officer, off=True, reason='Customer asked')
        self.assertEqual(cf.send_sms(self.a, 'overdue', 'k3', now=self.at(10)), 'off for this loan')
        cf.set_sms_off(self.a, self.officer, off=False)
        cf.send_sms(self.a, 'overdue', 'k3', amount=Decimal('1200'), days=12, now=self.at(10))
        self.assertIn('12 days overdue. ETB 1,200.00', CollectionSms.objects.get(key='k3').body)

    def test_policy_off(self):
        self.policy.sms_enabled = False
        self.policy.save()
        self.assertEqual(cf.send_sms(self.a, 'overdue', 'k4', now=self.at(10)), 'off')

    def test_hourly_due_soon_and_overdue(self):
        appraisal = LoanAppraisal.objects.create(loan_request=self.b, created_by=self.officer2,
                                                 amount_approved=Decimal('50000'))
        AppraisalAmortizationEntry.objects.create(appraisal=appraisal, period_number=3,
                                                  payment_date=self.today + timedelta(days=2),
                                                  payment_amount=Decimal('4500'))
        self.cbs(f'01LD001,{self.today},40000,5,1000,,,active')
        got = cf.send_due_sms(now=self.at(10))
        self.assertEqual(got['sent'], 2)
        self.assertEqual(set(CollectionSms.objects.values_list('kind', flat=True)), {'overdue', 'due_soon'})
        self.assertEqual(cf.send_due_sms(now=self.at(11))['sent'], 0)
        # A reminder SMS counts as the reminder-stage action.
        self.assertTrue(cf.refresh_case(self.a, today=self.today + timedelta(days=5)).action_done)

    def test_promise_reminder_day_before(self):
        p = PromiseToPay.objects.create(loan_request=self.a, amount=Decimal('2000'),
                                        promised_date=self.today + timedelta(days=1),
                                        made_on=self.today - timedelta(days=5), made_by=self.officer)
        cf.send_due_sms(now=self.at(10))
        self.assertTrue(CollectionSms.objects.filter(key=f'promise_reminder:{p.pk}').exists())


class PageTests(_Base):
    def setUp(self):
        super().setUp()
        self.cbs(f'01LD001,{self.today},40000,45,6000,,,active', f'01LD002,{self.today},20000,12,800,,,active')

    def test_officer_sees_only_own(self):
        r = self.client_for(self.officer).get(reverse('my_collections'))
        self.assertContains(r, 'CF-A')
        self.assertNotContains(r, 'CF-B')
        r = self.client_for(self.bm).get(reverse('my_collections'))
        self.assertContains(r, 'CF-A')
        self.assertContains(r, 'CF-B')
        r = self.client_for(self.bm).get(reverse('my_collections') + f'?officer={self.officer2.pk}')
        self.assertNotContains(r, 'CF-A')
        self.assertContains(r, 'CF-B')

    def test_loan_page_promise_and_demand_notice(self):
        c = self.client_for(self.officer)
        page = c.get(reverse('collections_loan', args=[self.a.pk]))
        self.assertContains(page, 'Follow-up stage')
        self.assertContains(page, 'Issue a demand notice and visit the borrower')
        c.post(reverse('collections_promise_add', args=[self.a.pk]),
               {'amount': '6000', 'promised_date': (self.today + timedelta(days=4)).isoformat(), 'channel': 'visit'})
        self.assertEqual(PromiseToPay.objects.get(loan_request=self.a).amount, Decimal('6000'))
        r = c.post(reverse('collections_demand_notice', args=[self.a.pk]))
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertTrue(LoanCollectionAction.objects.filter(loan_request=self.a, kind='demand').exists())

    def test_add_action_with_result_and_gps(self):
        c = self.client_for(self.officer)
        c.post(reverse('collections_add_action', args=[self.a.pk]),
               {'kind': 'visit', 'result': 'promised', 'notes': 'Met at the shop', 'gps_lat': '13.4967',
                'gps_lon': '39.4753', 'gps_accuracy': '9'})
        act = LoanCollectionAction.objects.get(loan_request=self.a)
        self.assertEqual((act.result, act.gps_accuracy_m), ('promised', Decimal('9')))

    def test_scoreboard(self):
        PromiseToPay.objects.create(loan_request=self.a, amount=Decimal('100'), promised_date=self.today,
                                    made_on=self.today, made_by=self.officer)
        r = self.client_for(self.bm).get(reverse('collections_scoreboard'))
        self.assertContains(r, 'CF Branch')
        s = cf.scoreboard(self.bm)
        row = s['rows'][0]
        self.assertEqual((row['this']['new_overdue'], row['this']['promises'], row['open']), (2, 1, 2))
        self.assertEqual(row['overdue_amount'], Decimal('6800'))
        by_officer = cf.scoreboard(self.bm, by='officer')
        self.assertEqual(len(by_officer['rows']), 2)

    def test_policy_permission_and_validation(self):
        self.assertEqual(self.client_for(self.officer).get(reverse('collections_policy')).status_code, 302)
        c = self.client_for(self.admin)
        self.assertEqual(c.get(reverse('collections_policy')).status_code, 200)
        c.post(reverse('collections_policy'), {'reminder_max_days': '40', 'demand_max_days': '30'})
        self.assertEqual(CollectionsPolicy.objects.get().reminder_max_days, 30)
        c.post(reverse('collections_policy'), {'reminder_max_days': '15', 'sms_enabled': '1',
                                               'sms_overdue_en': 'Hi {name}, pay {amount}'})
        p = CollectionsPolicy.objects.get()
        self.assertEqual(p.reminder_max_days, 15)
        self.assertEqual(p.sms_templates['overdue']['en'], 'Hi {name}, pay {amount}')

    def test_digest_line(self):
        from loans.daily_digest import build_digest

        d = build_digest(self.officer)
        self.assertEqual(d.collections['all'], 1)
        self.assertTrue(any('Collections:' in line for line in d.lines()))
