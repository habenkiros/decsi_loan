"""Repeat loans for good payers: eligibility, tiers, suggested amount, carry-over, fast track, pages."""
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collateral.models import (
    Building, BuildingValuation, CollateralAftercare, CollateralPolicyConfig, MainWork, SubWork,
)
from collateral.policy import clear_policy_cache
from loans import cbs_import as ci
from loans import repeat_loans as rl
from loans.collateral_kind import KIND_BUILDING
from loans.committee import get_levels_for_loan
from loans.models import (
    AppraisalAmortizationEntry,
    AppraisalCreditHistoryEntry,
    ApprovalCommitteeLevel,
    Branch,
    CollateralType,
    District,
    LoanAppraisal,
    LoanCategory,
    LoanGuarantor,
    LoanRequest,
    LoanRequestBasicInfo,
    PromiseToPay,
    RepeatLoanEligibility,
)

User = get_user_model()
HEADER = 'account_number,as_of_date,total_outstanding,days_past_due,status\n'


class _Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp(prefix='repeat-test-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._media, APPLICANT_SMS_URL='')
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        clear_policy_cache()
        self.today = timezone.localdate()
        self.district = District.objects.create(name='RL Dist')
        self.branch = Branch.objects.create(name='RL Branch', district=self.district)
        self.category = LoanCategory.objects.create(name='RL Trade')
        self.coll = CollateralType.objects.create(name='RL Building', kind=KIND_BUILDING)
        mk = lambda name, role, **kw: User.objects.create_user(  # noqa: E731
            username=name, password='pass', phone_number=f'09{abs(hash(name)) % 10**8:08d}', role=role, **kw)
        self.officer = mk('rl_lo', 'loan_officer', branch=self.branch)
        self.bm = mk('rl_bm', 'branch_manager', branch=self.branch)
        self.finance = mk('rl_fin', 'finance_manager')
        self.admin = mk('rl_admin', 'admin')
        self.prev = self.booked('RL-1', '01LD100', Decimal('100000'))
        b = Building.objects.create(loan_request=self.prev, name='Shop', title_or_parcel_ref='T-1')
        sw = SubWork.objects.create(main_work=MainWork.objects.create(name='RL Civil'), name='Walls')
        BuildingValuation.objects.create(building=b, sub_work=sw, quantity=Decimal('100'),
                                         unit_price=Decimal('2000'))  # 200,000
        self.appraisal = LoanAppraisal.objects.create(loan_request=self.prev, created_by=self.officer,
                                                      amount_approved=Decimal('100000'),
                                                      cf_monthly_sales=Decimal('55000'))
        AppraisalCreditHistoryEntry.objects.create(appraisal=self.appraisal, lender='Other MFI',
                                                   loan_amount=Decimal('20000'))
        AppraisalAmortizationEntry.objects.create(appraisal=self.appraisal, period_number=12,
                                                  payment_date=self.today + timedelta(days=30))
        LoanRequestBasicInfo.objects.create(loan_request=self.prev)
        LoanGuarantor.objects.create(loan_request=self.prev, full_name='Guarantor One', phone_number='0911223344')

    def booked(self, code, account, amount, **kw):
        defaults = dict(
            loan_request_id=code, applicant_name='Selam Tesfay', phone_number='0914000111',
            customer_number='C-7788', category=self.category, collateral=self.coll, amount_requested=amount,
            reason='Stock', branch=self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=330), cbs_loan_account=account,
            collateral_submitted_at=timezone.now() - timedelta(days=340),
            collateral_engineering_status=LoanRequest.ENG_COLLATERAL_APPROVED)
        defaults.update(kw)
        return LoanRequest.objects.create(**defaults)

    def cbs(self, *lines, as_of=None):
        data = (HEADER + ''.join(line + '\n' for line in lines)).encode()
        batch = ci.create_batch(data, f'f{timezone.now().timestamp()}.csv', self.finance, as_of=as_of or self.today)
        self.assertEqual(batch.status, 'preview', batch.error)
        ci.apply_batch(batch, self.finance)

    def repaid(self, loan=None):
        loan = loan or self.prev
        CollateralAftercare.objects.update_or_create(loan_request=loan, defaults={
            'repaid_on': self.today - timedelta(days=2), 'repaid_cbs_reference': 'FT-1',
            'repaid_confirmed_at': timezone.now()})

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c


class EligibilityTests(_Base):
    def test_running_loan_past_term_share_is_eligible_excellent(self):
        self.cbs(f'01LD100,{self.today - timedelta(days=60)},40000,3,active',
                 as_of=self.today - timedelta(days=60))
        self.cbs(f'01LD100,{self.today},20000,0,active')
        row = rl.refresh(self.prev)
        self.assertTrue(row.eligible, row.rules)
        self.assertEqual((row.tier, row.basis, row.worst_days_past_due), ('excellent', 'running', 3))
        self.assertEqual(row.suggested_amount, Decimal('130000'))  # +30 %
        self.assertEqual(row.eligible_since, self.today)

    def test_good_tier_and_too_late(self):
        self.cbs(f'01LD100,{self.today - timedelta(days=40)},40000,20,active', as_of=self.today - timedelta(days=40))
        self.cbs(f'01LD100,{self.today},20000,0,active')
        row = rl.refresh(self.prev)
        self.assertEqual((row.eligible, row.tier, row.suggested_amount), (True, 'good', Decimal('115000')))
        self.cbs(f'01LD100,{self.today + timedelta(days=1)},20000,0,active', as_of=self.today + timedelta(days=1))
        from loans.models import CbsLoanSnapshot
        CbsLoanSnapshot.objects.filter(loan_request=self.prev).update(days_past_due=45)
        self.assertFalse(rl.refresh(self.prev).eligible)

    def test_not_far_enough_into_term(self):
        self.prev.disbursed_at = timezone.now() - timedelta(days=30)
        self.prev.save(update_fields=['disbursed_at'])
        row = rl.refresh(self.prev)
        self.assertFalse(row.eligible)
        self.assertIn('needs 75%', next(r for r in row.rules if not r['ok'])['detail'])

    def test_repaid_loan_and_running_off(self):
        policy = rl.get_policy()
        policy.allow_running_loans = False
        policy.save()
        self.assertFalse(rl.refresh(self.prev).eligible)
        self.repaid()
        row = rl.refresh(self.prev)
        self.assertEqual((row.eligible, row.basis), (True, 'repaid'))

    def test_blockers(self):
        self.repaid()
        PromiseToPay.objects.create(loan_request=self.prev, amount=Decimal('10'), promised_date=self.today,
                                    status=PromiseToPay.STATUS_BROKEN)
        self.assertFalse(rl.refresh(self.prev).eligible)
        PromiseToPay.objects.all().delete()
        self.prev.workout_status = LoanRequest.WORKOUT_APPROVED
        self.prev.save(update_fields=['workout_status'])
        self.assertFalse(rl.refresh(self.prev).eligible)
        self.prev.workout_status = ''
        self.prev.watchlist = True
        self.prev.save(update_fields=['workout_status', 'watchlist'])
        self.assertFalse(rl.refresh(self.prev).eligible)
        self.prev.watchlist = False
        self.prev.save(update_fields=['watchlist'])
        # Another open application of the same customer (matched by customer number).
        open_app = LoanRequest.objects.create(
            loan_request_id='RL-OPEN', applicant_name='S. Tesfay', phone_number='0900', customer_number='c-7788',
            category=self.category, collateral=self.coll, amount_requested=Decimal('5000'), reason='x',
            branch=self.branch)
        row = rl.refresh(self.prev)
        self.assertFalse(row.eligible)
        self.assertIn('RL-OPEN', next(r for r in row.rules if r['rule'] == 'No other open application')['detail'])
        open_app.status = 'Rejected'
        open_app.save(update_fields=['status'])
        row = rl.refresh(self.prev)
        self.assertTrue(row.eligible, row.rules)

    def test_customer_matching_fallbacks(self):
        self.prev.customer_number = ''
        self.prev.fayda_fin = '123456789012'
        self.prev.save(update_fields=['customer_number', 'fayda_fin'])
        other = self.booked('RL-X', '', Decimal('1000'), customer_number='', fayda_fin='123456789012',
                            phone_number='0999999999')
        self.assertIn(other, rl.customer_loans(self.prev))
        self.prev.fayda_fin = ''
        self.prev.save(update_fields=['fayda_fin'])
        same_phone = self.booked('RL-Y', '', Decimal('1000'), customer_number='', applicant_name='selam tesfay')
        self.assertIn(same_phone, rl.customer_loans(self.prev))
        self.assertNotIn(other, rl.customer_loans(self.prev))

    def test_caps_product_and_collateral(self):
        self.repaid()
        self.category.max_loan_amount = Decimal('110000')
        self.category.save()
        row = rl.refresh(self.prev)
        self.assertEqual((row.suggested_amount, row.caps['limited_by']), (Decimal('110000'), 'product'))
        self.category.max_loan_amount = None
        self.category.save()
        cfg, _ = CollateralPolicyConfig.objects.get_or_create()
        cfg.min_coverage_ratio = Decimal('2.0')  # 200,000 collateral → at most 100,000
        cfg.save()
        clear_policy_cache()
        row = rl.refresh(self.prev)
        self.assertEqual((row.suggested_amount, row.caps['limited_by']), (Decimal('100000'), 'collateral'))


class StartTests(_Base):
    def setUp(self):
        super().setUp()
        self.repaid()
        self.cbs(f'01LD100,{self.today},0,0,closed')

    def test_carry_over(self):
        new = rl.start_repeat_loan(self.prev, self.officer)
        self.assertEqual((new.repeat_of, new.repeat_cycle, new.repeat_tier, new.repeat_fast_track),
                         (self.prev, 2, 'excellent', True))
        self.assertEqual(new.amount_requested, Decimal('130000'))
        self.assertEqual((new.customer_number, new.applicant_name, new.branch, new.customer_history),
                         ('C-7788', 'Selam Tesfay', self.branch, 'existing'))
        self.assertNotEqual(new.loan_request_id, self.prev.loan_request_id)
        self.assertEqual(LoanGuarantor.objects.filter(loan_request=new).count(), 1)
        self.assertTrue(LoanRequestBasicInfo.objects.filter(loan_request=new).exists())
        b = Building.objects.get(loan_request=new)
        self.assertEqual(BuildingValuation.objects.filter(building=b).count(), 1)
        app = LoanAppraisal.objects.get(loan_request=new)
        self.assertEqual(app.cf_monthly_sales, Decimal('55000'))
        self.assertIsNone(app.amount_approved)
        lenders = list(AppraisalCreditHistoryEntry.objects.filter(appraisal=app).values_list('lender', flat=True))
        self.assertIn('Other MFI', lenders)
        self.assertIn('DECSI (loan RL-1)', lenders)
        self.assertFalse(AppraisalAmortizationEntry.objects.filter(appraisal=app).exists())
        # Collateral still pledged: engineering review carried over, release blocked.
        self.assertEqual(new.collateral_engineering_status, LoanRequest.ENG_COLLATERAL_APPROVED)
        from collateral.aftercare import release_blockers
        self.assertTrue(any('repeat loan' in b for b in release_blockers(self.prev)))
        self.assertTrue(RepeatLoanEligibility.objects.get(loan_request=self.prev).contacted_at)
        with self.assertRaises(ValueError):
            rl.start_repeat_loan(self.prev, self.officer)

    def test_released_collateral_runs_again(self):
        CollateralAftercare.objects.filter(loan_request=self.prev).update(status='released')
        self.prev = LoanRequest.objects.get(pk=self.prev.pk)
        new = rl.start_repeat_loan(self.prev, self.officer)
        self.assertEqual(new.collateral_engineering_status, '')
        self.assertIsNone(new.collateral_submitted_at)
        self.assertFalse(new.repeat_checklist['carried']['pledged'])

    def test_more_than_suggested_leaves_fast_track(self):
        new = rl.start_repeat_loan(self.prev, self.officer, amount=Decimal('140000'))
        self.assertFalse(new.repeat_fast_track)

    def test_not_eligible_refused(self):
        self.prev.watchlist = True
        self.prev.save(update_fields=['watchlist'])
        with self.assertRaises(ValueError):
            rl.start_repeat_loan(self.prev, self.officer)


class FastTrackTests(_Base):
    def setUp(self):
        super().setUp()
        ApprovalCommitteeLevel.objects.update(is_active=False)
        self.branch_level = ApprovalCommitteeLevel.objects.create(
            key='rl-branch', name='Branch committee', voter_scope=ApprovalCommitteeLevel.SCOPE_BRANCH,
            sequence_order=1, min_loan_amount=Decimal('0'))
        self.district_level = ApprovalCommitteeLevel.objects.create(
            key='rl-district', name='District committee', voter_scope=ApprovalCommitteeLevel.SCOPE_DISTRICT,
            sequence_order=2, min_loan_amount=Decimal('50000'))
        self.repaid()

    def test_fast_track_skips_higher_levels(self):
        new = rl.start_repeat_loan(self.prev, self.officer)
        self.assertEqual(get_levels_for_loan(new), [self.branch_level])
        from loans.committee import get_approval_routing_summary
        reasons = [s['reason'] for s in get_approval_routing_summary(new)['skipped_levels']]
        self.assertTrue(any('fast track' in r for r in reasons))

    def test_raised_amount_goes_normal_path(self):
        new = rl.start_repeat_loan(self.prev, self.officer)
        new.amount_requested = Decimal('200000')
        new.save(update_fields=['amount_requested'])
        self.assertEqual(get_levels_for_loan(new), [self.branch_level, self.district_level])

    def test_good_tier_limit(self):
        policy = rl.get_policy()
        policy.fast_track_limit_excellent = Decimal('100000')
        policy.save()
        new = rl.start_repeat_loan(self.prev, self.officer)  # suggested 130,000 > limit
        self.assertFalse(new.repeat_fast_track)
        self.assertEqual(len(get_levels_for_loan(new)), 2)


class PageTests(_Base):
    def setUp(self):
        super().setUp()
        self.repaid()
        rl.refresh_all()

    def test_list_panel_start_and_checklist(self):
        c = self.client_for(self.officer)
        r = c.get(reverse('repeat_eligible'))
        self.assertContains(r, 'RL-1')
        page = c.get(reverse('monitoring_loan', args=[self.prev.pk]))
        self.assertContains(page, 'Eligible — Excellent')
        self.assertContains(page, '130,000')
        r = c.post(reverse('repeat_start', args=[self.prev.pk]), {'amount': '120000', 'reason': 'More stock'})
        new = LoanRequest.objects.get(repeat_of=self.prev)
        self.assertRedirects(r, reverse('repeat_loan_detail', args=[new.pk]))
        detail = c.get(reverse('repeat_loan_detail', args=[new.pk]))
        self.assertContains(detail, 'still pledged')
        self.assertContains(detail, 'Fast track')
        c.post(reverse('repeat_loan_detail', args=[new.pk]), {'changed': ['phone'], 'note': 'New number'})
        new.refresh_from_db()
        self.assertEqual(new.repeat_checklist['confirmed']['phone'], True)
        self.assertEqual(new.repeat_checklist['confirmed']['address'], False)
        self.assertContains(c.get(reverse('loan_request_detail', args=[new.pk])), 'Repeat loan · cycle 2')
        self.assertNotContains(c.get(reverse('repeat_eligible')), 'RL-1')

    def test_contacted_and_report(self):
        c = self.client_for(self.bm)
        c.post(reverse('repeat_contacted', args=[self.prev.pk]), {'note': 'Called', 'next': 'https://evil.example/'})
        row = RepeatLoanEligibility.objects.get(loan_request=self.prev)
        self.assertEqual((row.contact_note, row.contacted_by), ('Called', self.bm))
        r = c.get(reverse('repeat_report'))
        self.assertEqual(r.status_code, 200)
        rep = rl.report(self.bm)
        self.assertEqual((rep['eligible'], rep['not_contacted']), (1, 0))

    def test_policy_page(self):
        self.assertEqual(self.client_for(self.officer).get(reverse('repeat_policy')).status_code, 302)
        c = self.client_for(self.admin)
        self.assertEqual(c.get(reverse('repeat_policy')).status_code, 200)
        c.post(reverse('repeat_policy'), {
            'enabled': '1', 'allow_running_loans': '1', 'running_min_term_percent': '80', 'max_days_past_due': '20',
            'excellent_max_days_past_due': '5', 'max_broken_promises': '1', 'growth_excellent_percent': '25',
            'growth_good_percent': '10', 'round_to': '500', 'fast_track_limit_excellent': '120000',
            'fast_track_limit_good': '60000', f'max_{self.category.pk}': '300000'})
        p = rl.get_policy()
        self.assertEqual((p.running_min_term_percent, p.growth_excellent_percent, p.round_to), (80, 25, 500))
        self.category.refresh_from_db()
        self.assertEqual(self.category.max_loan_amount, Decimal('300000'))

    def test_invitation_sms_once(self):
        from loans.models import CollectionSms

        policy = rl.get_policy()
        policy.invitations_enabled = True
        policy.save()
        row = RepeatLoanEligibility.objects.get(loan_request=self.prev)
        noon = timezone.make_aware(timezone.datetime.combine(self.today, timezone.datetime.min.time())) \
            + timedelta(hours=11)
        self.assertIsNone(rl.invite(self.prev, row, now=noon))
        self.assertIsNone(rl.invite(self.prev, row, now=noon))
        sms = CollectionSms.objects.get(kind='repeat_invite')
        self.assertIn('130,000.00', sms.body)
