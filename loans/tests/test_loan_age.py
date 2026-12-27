"""Loan age alerts: stage clock, overdue alerts, escalation, settings and the ageing list."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import loan_age, models

User = get_user_model()
LR = models.LoanRequest
N = models.LoanNotification


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[],
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class LoanAgeTests(TestCase):
    def setUp(self):
        self.district = models.District.objects.create(name='Age District')
        self.branch = models.Branch.objects.create(name='Age Branch', district=self.district)
        other_d = models.District.objects.create(name='Far District')
        self.far_branch = models.Branch.objects.create(name='Far Branch', district=other_d)
        self.cat = models.LoanCategory.objects.create(name='Age Cat')
        self.coll = models.CollateralType.objects.create(name='Age Coll')
        mk = lambda u, role, **kw: User.objects.create_user(username=u, password='x', role=role,
                                                             phone_number=f'0919{abs(hash(u)) % 10**6:06d}', **kw)
        self.lo = mk('age_lo', 'loan_officer', branch=self.branch, district=self.district)
        self.bm = mk('age_bm', 'branch_manager', branch=self.branch, district=self.district)
        self.far_bm = mk('age_far_bm', 'branch_manager', branch=self.far_branch, district=other_d)
        self.dm = mk('age_dm', 'district_manager', district=self.district)
        self.fin = mk('age_fin', 'finance_manager')
        self.root = User.objects.create_superuser(username='age_root', password='x', phone_number='0919555000')
        self.n = 0

    def loan(self, **kw):
        self.n += 1
        data = dict(loan_request_id=f'AGE-{self.n}', applicant_name='Age Applicant', phone_number='0915000009',
                    amount_requested=Decimal('300000'), reason='WC', category=self.cat, collateral=self.coll,
                    branch=self.branch, district=self.district, operation_manager_approval=True)
        data.update(kw)
        return LR.objects.create(**data)

    def age(self, loan, days):
        LR.objects.filter(pk=loan.pk).update(age_stage_since=timezone.now() - timedelta(days=days))
        loan.refresh_from_db()

    # ---- stage clock
    def test_stage_follows_the_workflow_and_clock_restarts(self):
        loan = self.loan(operation_manager_approval=False)  # waiting on Branch Cooperative intake
        self.assertEqual(loan.age_stage, 'intake')
        first_since = loan.age_stage_since
        loan.operation_manager_approval = True  # save() turns this into status Approved
        loan.save()
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'assign')
        self.assertGreaterEqual(loan.age_stage_since, first_since)
        loan.assigned_loan_officer = self.lo
        loan.save(update_fields=['assigned_loan_officer'])  # update_fields still moves the clock
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'appraisal')

        level_b = models.ApprovalCommitteeLevel.objects.get(key='branch')
        level_d = models.ApprovalCommitteeLevel.objects.get(key='district')
        loan.committee_status, loan.current_approval_level = LR.COMMITTEE_PENDING, level_b
        loan.save()
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'committee:branch')
        self.age(loan, 4)
        loan.current_approval_level = level_d
        loan.save()
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'committee:district')
        self.assertLess(timezone.now() - loan.age_stage_since, timedelta(minutes=1))  # new level, new clock

        policy = models.LoanProcessPolicyConfig.objects.first() or models.LoanProcessPolicyConfig.objects.create()
        policy.require_legal_clearance = True
        policy.save()
        loan.committee_status = LR.COMMITTEE_APPROVED
        loan.save()
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'legal')
        loan.legal_cleared_at = timezone.now()
        loan.save()
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'post_approval')
        loan.ready_for_disbursement_at = timezone.now()
        loan.save()
        loan.refresh_from_db()
        self.assertEqual(loan.age_stage, 'disbursement')
        loan.disbursement_status = LR.DISBURSE_DISBURSED
        loan.save()
        loan.refresh_from_db()
        self.assertEqual((loan.age_stage, loan.age_stage_since), ('', None))

    # ---- alerts
    def test_overdue_alerts_officer_once_then_escalates_to_branch_manager(self):
        loan = self.loan(assigned_loan_officer=self.lo)
        self.assertEqual(loan.age_stage, 'appraisal')
        self.age(loan, 8)  # appraisal limit 7
        counts = loan_age.tick_loan_age_alerts()
        self.assertEqual(counts['overdue'], 1)
        self.assertTrue(N.objects.filter(user=self.lo, loan_request=loan, kind=N.KIND_STAGE_OVERDUE).exists())
        self.assertFalse(N.objects.filter(kind=N.KIND_STAGE_ESCALATED).exists())
        self.assertEqual(loan_age.tick_loan_age_alerts()['overdue'], 0)  # once a day

        self.age(loan, 14)  # double the limit
        loan_age.tick_loan_age_alerts()
        self.assertTrue(N.objects.filter(user=self.bm, loan_request=loan, kind=N.KIND_STAGE_ESCALATED).exists())
        self.assertFalse(N.objects.filter(user=self.far_bm).exists())  # other branch's manager not told

    def test_on_time_loans_are_quiet(self):
        loan = self.loan(assigned_loan_officer=self.lo)
        self.age(loan, 3)
        self.assertEqual(loan_age.tick_loan_age_alerts(), {'clocks_updated': 0, 'overdue': 0, 'escalated': 0})

    def test_unassigned_loan_alerts_branch_manager_and_escalates_to_district(self):
        loan = self.loan()
        self.assertEqual(loan.age_stage, 'assign')
        self.age(loan, 5)  # limit 2 → escalated
        loan_age.tick_loan_age_alerts()
        self.assertTrue(N.objects.filter(user=self.bm, kind=N.KIND_STAGE_OVERDUE).exists())
        self.assertTrue(N.objects.filter(user=self.dm, kind=N.KIND_STAGE_ESCALATED).exists())

    def test_disbursement_waits_on_finance(self):
        loan = self.loan(assigned_loan_officer=self.lo, committee_status=LR.COMMITTEE_APPROVED,
                         ready_for_disbursement_at=timezone.now())
        self.age(loan, 3)
        loan_age.tick_loan_age_alerts()
        self.assertTrue(N.objects.filter(user=self.fin, loan_request=loan, kind=N.KIND_STAGE_OVERDUE).exists())

    def test_engineering_runs_alongside_appraisal(self):
        loan = self.loan(assigned_loan_officer=self.lo, sent_to_engineering_at=timezone.now() - timedelta(days=6))
        stages = {r.stage for r in loan_age.ageing_rows(LR.objects.filter(pk=loan.pk))}
        self.assertEqual(stages, {'appraisal', 'engineering'})

    def test_first_tick_guesses_start_for_loans_without_a_clock(self):
        loan = self.loan(assigned_loan_officer=self.lo)
        LR.objects.filter(pk=loan.pk).update(age_stage='', age_stage_since=None,
                                             date_requested=timezone.now() - timedelta(days=9))
        counts = loan_age.tick_loan_age_alerts()
        self.assertEqual(counts['clocks_updated'], 1)
        loan.refresh_from_db()
        self.assertGreater(timezone.now() - loan.age_stage_since, timedelta(days=8))

    def test_policy_overrides_and_switch_off(self):
        policy = models.LoanAgePolicy.objects.create(limits={'appraisal': {'days': 20, 'escalate': []}})
        loan = self.loan(assigned_loan_officer=self.lo)
        self.age(loan, 10)
        self.assertEqual(loan_age.tick_loan_age_alerts()['overdue'], 0)
        policy.limits = {}
        policy.enabled = False
        policy.save()
        self.assertEqual(loan_age.tick_loan_age_alerts()['overdue'], 0)

    def test_committee_alerts_only_members_who_have_not_voted(self):
        level = models.ApprovalCommitteeLevel.objects.get(key='branch')
        loan = self.loan(assigned_loan_officer=self.lo, committee_status=LR.COMMITTEE_PENDING,
                         current_approval_level=level)
        voters = loan_age.waiting_on_users(loan, 'committee:branch')
        self.assertIn(self.bm, voters)
        models.LoanCommitteeVote.objects.create(loan_request=loan, approval_level=level, member=self.bm,
                                                vote='approve')
        self.assertNotIn(self.bm, loan_age.waiting_on_users(loan, 'committee:branch'))

    # ---- pages
    def test_ageing_list_is_scoped(self):
        mine = self.loan(assigned_loan_officer=self.lo)
        far = self.loan(branch=self.far_branch, district=self.far_branch.district)
        self.client.force_login(self.bm)
        resp = self.client.get(reverse('loan_ageing'))
        self.assertContains(resp, mine.loan_request_id)
        self.assertNotContains(resp, far.loan_request_id)
        self.client.force_login(self.root)
        resp = self.client.get(reverse('loan_ageing'), {'stage': 'assign'})
        self.assertContains(resp, far.loan_request_id)
        self.assertNotContains(resp, f'>{mine.loan_request_id}<')

    def test_settings_page(self):
        self.client.force_login(self.bm)
        self.assertEqual(self.client.get(reverse('manage_loan_age_policy')).status_code, 302)
        self.client.force_login(self.root)
        self.assertEqual(self.client.get(reverse('manage_loan_age_policy')).status_code, 200)
        data = {'enabled': 'on', 'escalate_after_multiple': '3'}
        for key, rule in loan_age.stage_rules().items():
            data[f'days__{key}'] = str(rule.days)
        data['days__appraisal'] = '10'
        data['escalate__appraisal'] = ['branch_manager', 'district_manager', 'not_a_role']
        resp = self.client.post(reverse('manage_loan_age_policy'), data)
        self.assertRedirects(resp, reverse('manage_loan_age_policy'), fetch_redirect_response=False)
        rule = loan_age.stage_rules()['appraisal']
        self.assertEqual((rule.days, rule.escalate), (10, ['branch_manager', 'district_manager']))
        self.assertEqual(models.LoanAgePolicy.objects.get().escalate_after_multiple, Decimal('3'))
        data['days__appraisal'] = '0'
        self.client.post(reverse('manage_loan_age_policy'), data)
        self.assertEqual(loan_age.stage_rules()['appraisal'].days, 10)  # invalid input not saved
