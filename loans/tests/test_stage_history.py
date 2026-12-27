"""Loan stage history: recorded on every stage change, backfilled for older loans, turnaround report."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import models
from loans.agent_tools import dispatch_tool
from loans.current_user import _current_user
from loans.stage_history import backfill_missing, rebuild_from_dates
from loans.views_loan_age import turnaround_data

User = get_user_model()
LR = models.LoanRequest
E = models.LoanStageEvent


@override_settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[], AGENT_LLM_PROVIDER='stub', OPENAI_API_KEY='')
class StageHistoryTests(TestCase):
    def setUp(self):
        self.district = models.District.objects.create(name='Hist District')
        self.branch = models.Branch.objects.create(name='Hist Branch', district=self.district)
        far_d = models.District.objects.create(name='Hist Far District')
        self.far_branch = models.Branch.objects.create(name='Hist Far Branch', district=far_d)
        self.cat = models.LoanCategory.objects.create(name='Hist Cat')
        self.coll = models.CollateralType.objects.create(name='Hist Coll')
        n = iter(range(100, 999))
        mk = lambda u, role, **kw: User.objects.create_user(
            username=u, password='x', role=role, phone_number=f'0917{next(n):06d}', **kw)
        self.lo = mk('h_lo', 'loan_officer', branch=self.branch, district=self.district)
        self.bm = mk('h_bm', 'branch_manager', branch=self.branch, district=self.district)
        self.far_bm = mk('h_far_bm', 'branch_manager', branch=self.far_branch, district=far_d)
        self.ceo = mk('h_ceo', 'ceo')
        self.legal = mk('h_legal', 'legal_officer')
        self.root = User.objects.create_superuser(username='h_root', password='x', phone_number='0917000001')
        self.k = 0

    def loan(self, **kw):
        self.k += 1
        data = dict(loan_request_id=f'HIST-{self.k:04d}', applicant_name='Hist Applicant', phone_number='0915000029',
                    amount_requested=Decimal('300000'), reason='WC', category=self.cat, collateral=self.coll,
                    branch=self.branch, district=self.district, operation_manager_approval=True)
        data.update(kw)
        return LR.objects.create(**data)

    def shift(self, loan, days):
        """Pretend the loan's open stay started ``days`` ago."""
        E.objects.filter(loan_request=loan, ended_at__isnull=True).update(
            started_at=timezone.now() - timedelta(days=days))

    # ---- live history
    def test_each_stage_change_closes_one_stay_and_opens_the_next(self):
        loan = self.loan(operation_manager_approval=False)
        self.assertEqual(list(E.objects.filter(loan_request=loan).values_list('stage', flat=True)), ['intake'])
        self.shift(loan, 5)  # intake limit is 3 days
        token = _current_user.set(self.bm)
        try:
            loan.operation_manager_approval = True
            loan.save()
        finally:
            _current_user.reset(token)
        intake = E.objects.get(loan_request=loan, stage='intake')
        self.assertIsNotNone(intake.ended_at)
        self.assertGreaterEqual(intake.days, Decimal('4.9'))
        self.assertFalse(intake.within_limit)
        self.assertEqual(intake.ended_by, self.bm)
        self.assertEqual(intake.branch, self.branch)
        loan.assigned_loan_officer = self.lo
        loan.save(update_fields=['assigned_loan_officer'])
        stays = list(E.objects.filter(loan_request=loan).order_by('started_at', 'id').values_list('stage', 'ended_at'))
        self.assertEqual([s for s, _ in stays], ['intake', 'assign', 'appraisal'])
        self.assertIsNotNone(stays[1][1])
        self.assertIsNone(stays[2][1])
        self.assertTrue(E.objects.get(loan_request=loan, stage='assign').within_limit)
        self.assertEqual(E.objects.get(loan_request=loan, stage='appraisal').loan_officer, self.lo)

    def test_valuation_runs_alongside_and_closing_a_loan_ends_its_stay(self):
        loan = self.loan(assigned_loan_officer=self.lo)
        sent = timezone.now() - timedelta(days=2)
        loan.sent_to_engineering_at = sent
        loan.save()
        eng = E.objects.get(loan_request=loan, stage='engineering')
        self.assertIsNone(eng.ended_at)
        loan.collateral_engineering_reviewed_at = timezone.now()
        loan.save()
        eng.refresh_from_db()
        self.assertIsNotNone(eng.ended_at)
        self.assertEqual(E.objects.filter(loan_request=loan, stage='appraisal', ended_at__isnull=True).count(), 1)
        loan.committee_status = LR.COMMITTEE_DECLINED
        loan.save()
        self.assertFalse(E.objects.filter(loan_request=loan, ended_at__isnull=True).exists())

    # ---- older loans
    def test_backfill_rebuilds_estimated_history_from_loan_dates(self):
        now = timezone.now()
        loan = self.loan(assigned_loan_officer=self.lo)
        E.objects.filter(loan_request=loan).delete()  # as if it moved before history existed
        LR.objects.filter(pk=loan.pk).update(
            date_requested=now - timedelta(days=30), date_reviewed=now - timedelta(days=28),
            appraisal_completed_at=now - timedelta(days=20), risk_reviewed_at=now - timedelta(days=18),
            age_stage='risk', age_stage_since=now - timedelta(days=20),
        )
        loan.refresh_from_db()
        self.assertGreater(backfill_missing()['rows'], 0)
        rows = list(E.objects.filter(loan_request=loan).order_by('started_at').values_list('stage', 'estimated', 'ended_at'))
        self.assertEqual([r[0] for r in rows], ['intake', 'appraisal', 'risk'])
        self.assertTrue(all(r[1] for r in rows))
        self.assertIsNone(rows[-1][2])  # the current stage stays open
        self.assertEqual(rebuild_from_dates(loan), 0)  # runs once
        self.assertEqual(E.objects.get(loan_request=loan, stage='intake').days, Decimal('2.00'))

    def test_backfill_only_fills_time_before_live_history(self):
        now = timezone.now()
        loan = self.loan(assigned_loan_officer=self.lo)  # live: an open appraisal stay starting now
        LR.objects.filter(pk=loan.pk).update(date_requested=now - timedelta(days=10), date_reviewed=now - timedelta(days=9))
        loan.refresh_from_db()
        rebuild_from_dates(loan)
        stays = list(E.objects.filter(loan_request=loan).order_by('started_at').values_list('stage', 'estimated'))
        self.assertEqual(stays, [('intake', True), ('appraisal', False)])

    # ---- report
    def _finished(self, branch, days, stage='appraisal'):
        loan = self.loan(branch=branch, district=branch.district, assigned_loan_officer=self.lo)
        E.objects.filter(loan_request=loan).delete()
        start = timezone.now() - timedelta(days=days + 1)
        E.objects.create(loan_request=loan, stage=stage, stage_label='Appraisal', started_at=start,
                         ended_at=start + timedelta(days=days), days=Decimal(days), limit_days=7,
                         within_limit=days <= 7, branch=branch, district=branch.district)
        return loan

    def test_turnaround_figures_and_scope(self):
        self._finished(self.branch, 4)
        self._finished(self.branch, 10)
        self._finished(self.far_branch, 20)
        mine = turnaround_data(self.bm, {})
        appraisal = next(s for s in mine['stats'] if s.stage == 'appraisal')
        self.assertEqual(appraisal.count, 2)  # the other branch's loan is not in a branch manager's scope
        self.assertEqual(appraisal.median, 7.0)
        self.assertEqual(appraisal.within_rate, 50.0)
        everyone = turnaround_data(self.ceo, {'group': 'branch'})
        appraisal = next(s for s in everyone['stats'] if s.stage == 'appraisal')
        self.assertEqual(appraisal.count, 3)
        far = next(r for r in everyone['group_rows'] if r['label'] == 'Hist Far Branch')
        self.assertTrue(far['cells'][[s.stage for s in everyone['stats']].index('appraisal')]['late'])

    def test_turnaround_page_excel_and_loan_timeline(self):
        loan = self._finished(self.branch, 4)
        c = Client()
        c.force_login(self.root)
        page = c.get(reverse('turnaround_report'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Application → disbursement')
        self.assertContains(page, 'Appraisal')
        xlsx = c.get(reverse('turnaround_xlsx'))
        self.assertEqual(xlsx.status_code, 200)
        self.assertIn('spreadsheetml', xlsx['Content-Type'])
        detail = c.get(reverse('loan_request_detail', args=[loan.pk]))
        self.assertContains(detail, 'Stage timeline')
        c.force_login(self.legal)  # no report access
        self.assertNotEqual(c.get(reverse('turnaround_report')).status_code, 200)

    def test_assistant_answers_turnaround_questions(self):
        self._finished(self.far_branch, 20)
        out = dispatch_tool(self.ceo, 'turnaround', {'group': 'branch'})
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['slowest_stage'], 'Appraisal')
        self.assertEqual(out['slow_branchs'][0]['group'], 'Hist Far Branch')
        self.assertFalse(dispatch_tool(self.legal, 'turnaround', {})['ok'])
        c = Client()
        c.force_login(self.ceo)
        body = c.post(reverse('agent_chat_api'), data='{"message": "Where do loans slow down?"}',
                      content_type='application/json').json()
        self.assertIn('Appraisal', body['reply'])
        card = next(t['data'] for t in body['tools'] if t['tool'] == 'turnaround')
        self.assertEqual(card['stages'][0]['stage'], 'Appraisal')
