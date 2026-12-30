"""Loan classification and provisioning: bands, restructure watch, write-off, downgrade, offset,
month-end movement, approval lock, exports, pages, digest and repeat-loan rule."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans import provisioning as pv
from loans.collateral_kind import KIND_BUILDING
from loans.models import (
    Branch, CbsLoanPosition, CollateralType, District, LoanCategory, LoanClassEvent, LoanClassification,
    LoanRequest, ProvisionDailyTotal, ProvisionPolicy, ProvisionRun,
)

User = get_user_model()


class _Base(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.district = District.objects.create(name='PV Dist')
        self.branch = Branch.objects.create(name='PV Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='PV Other', district=self.district)
        self.category = LoanCategory.objects.create(name='PV Trade')
        self.coll = CollateralType.objects.create(name='PV Building', kind=KIND_BUILDING)
        mk = lambda name, role, **kw: User.objects.create_user(  # noqa: E731
            username=name, password='pass', phone_number=f'09{abs(hash(name)) % 10**8:08d}', role=role, **kw)
        self.officer = mk('pv_lo', 'loan_officer', branch=self.branch)
        self.bm = mk('pv_bm', 'branch_manager', branch=self.branch)
        self.finance = mk('pv_fin', 'finance_manager')
        self.risk = mk('pv_risk', 'risk_compliance')
        self.n = 0

    def loan(self, days=None, balance=Decimal('100000'), branch=None, **kw):
        self.n += 1
        defaults = dict(
            loan_request_id=f'PV-{self.n}', applicant_name=f'Customer {self.n}', phone_number=f'09140{self.n:05d}',
            category=self.category, collateral=self.coll, amount_requested=Decimal('100000'), reason='Stock',
            branch=branch or self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=200))
        defaults.update(kw)
        loan = LoanRequest.objects.create(**defaults)
        if days is not None:
            CbsLoanPosition.objects.create(loan_request=loan, as_of_date=self.today, total_outstanding=balance,
                                           principal_outstanding=balance - Decimal('5000'), days_past_due=days)
        return LoanRequest.objects.get(pk=loan.pk)

    def fresh(self, loan):
        return LoanRequest.objects.get(pk=loan.pk)

    def set_days(self, loan, days):
        CbsLoanPosition.objects.filter(loan_request=loan).update(days_past_due=days)


class BandTests(_Base):
    def test_band_boundaries(self):
        policy = pv.get_policy()
        cases = [(0, 'pass'), (29, 'pass'), (30, 'special_mention'), (89, 'special_mention'), (90, 'substandard'),
                 (179, 'substandard'), (180, 'doubtful'), (359, 'doubtful'), (360, 'loss'), (900, 'loss')]
        for days, cls in cases:
            self.assertEqual(policy.class_for_days(days), cls, days)

    def test_provision_from_rate_and_balance(self):
        loan = self.loan(days=95, balance=Decimal('80000'))
        row = pv.refresh(loan)
        self.assertEqual(row.loan_class, 'substandard')
        self.assertEqual(row.source, 'cbs')
        self.assertEqual(row.provision, Decimal('16000.00'))  # 20%
        self.assertIn('95 days past due', row.reason)

    def test_principal_basis(self):
        policy = pv.get_policy()
        policy.balance_basis = ProvisionPolicy.BALANCE_PRINCIPAL
        policy.save()
        row = pv.refresh(self.loan(days=0, balance=Decimal('100000')))
        self.assertEqual(row.balance, Decimal('95000.00'))
        self.assertEqual(row.provision, Decimal('950.00'))

    def test_hub_fallback_without_cbs(self):
        loan = self.loan(arrears_status='npl')
        row = pv.refresh(loan)
        self.assertEqual(row.source, 'hub')
        self.assertEqual(row.loan_class, 'substandard')  # 91+ days
        self.assertEqual(row.balance, Decimal('100000.00'))  # approved amount

    def test_class_change_recorded_and_worst_kept(self):
        loan = self.loan(days=0)
        pv.refresh(loan)
        self.set_days(loan, 120)
        pv.refresh(self.fresh(loan))
        self.set_days(loan, 0)
        row = pv.refresh(self.fresh(loan))
        self.assertEqual(row.loan_class, 'pass')
        self.assertEqual(row.worst_class, 'substandard')
        moves = list(LoanClassEvent.objects.filter(loan_request=loan).order_by('id')
                     .values_list('from_class', 'to_class'))
        self.assertEqual(moves, [('', 'pass'), ('pass', 'substandard'), ('substandard', 'pass')])

    def test_repaid_loans_leave_the_book(self):
        loan = self.loan(days=0)
        CbsLoanPosition.objects.filter(loan_request=loan).update(cbs_status='closed')
        pv.refresh_all()
        self.assertFalse(LoanClassification.objects.filter(loan_request=loan).exists())


class RestructureTests(_Base):
    def test_watch_period(self):
        decided = timezone.now() - timedelta(days=30)
        loan = self.loan(days=0, workout_status=LoanRequest.WORKOUT_APPROVED, workout_decided_at=decided)
        row = pv.refresh(loan, today=self.today)
        self.assertEqual(row.days_class, 'pass')
        self.assertEqual(row.loan_class, 'substandard')
        self.assertIn('Rescheduled', row.reason)
        until = row.watch_until
        self.assertIsNotNone(until)
        # Current for 6 months from the later of decision and current_since → back to Pass.
        row = pv.refresh(self.fresh(loan), today=until)
        self.assertEqual(row.loan_class, 'pass')
        self.assertEqual(row.watch_cleared_on, until)
        # Falling behind later does not bring back the floor.
        self.set_days(loan, 10)
        row = pv.refresh(self.fresh(loan), today=until + timedelta(days=5))
        self.assertEqual(row.loan_class, 'pass')

    def test_watch_restarts_when_behind(self):
        loan = self.loan(days=0, workout_status=LoanRequest.WORKOUT_APPROVED,
                         workout_decided_at=timezone.now() - timedelta(days=10))
        first = pv.refresh(loan).watch_until
        self.set_days(loan, 5)
        row = pv.refresh(self.fresh(loan), today=self.today + timedelta(days=20))
        self.assertEqual(row.loan_class, 'substandard')
        self.assertIsNone(row.current_since)
        self.set_days(loan, 0)
        row = pv.refresh(self.fresh(loan), today=self.today + timedelta(days=40))
        self.assertGreater(row.watch_until, first)

    def test_worse_days_beat_the_floor(self):
        loan = self.loan(days=200, workout_status=LoanRequest.WORKOUT_APPROVED,
                         workout_decided_at=timezone.now() - timedelta(days=10))
        self.assertEqual(pv.refresh(loan).loan_class, 'doubtful')


class WriteOffAndManualTests(_Base):
    def test_written_off_is_loss_outside_the_book(self):
        loan = self.loan(days=400, writeoff_status=LoanRequest.WRITEOFF_APPROVED)
        row = pv.refresh(loan)
        self.assertEqual(row.loan_class, 'loss')
        self.assertTrue(row.written_off)
        self.assertEqual(row.provision, Decimal('0'))
        table = pv.class_table(LoanRequest.objects.all())
        self.assertEqual(table['count'], 0)
        self.assertEqual(table['written_off_count'], 1)

    def test_downgrade_only_to_worse(self):
        loan = self.loan(days=40)  # Special Mention
        pv.refresh(loan)
        with self.assertRaises(ValueError):
            pv.set_manual(loan, self.risk, 'pass', 'better')
        with self.assertRaises(ValueError):
            pv.set_manual(loan, self.risk, 'special_mention', 'same')
        with self.assertRaises(ValueError):
            pv.set_manual(loan, self.risk, 'doubtful', '')
        row = pv.set_manual(loan, self.risk, 'doubtful', 'Business closed', self.today + timedelta(days=30))
        self.assertEqual(row.loan_class, 'doubtful')
        self.assertEqual(row.provision, Decimal('50000.00'))
        ev = LoanClassEvent.objects.filter(loan_request=loan).first()
        self.assertEqual(ev.by, self.risk)
        self.assertIn('Business closed', ev.reason)
        # Days past due get worse than the manual class → days win.
        self.set_days(loan, 400)
        self.assertEqual(pv.refresh(self.fresh(loan)).loan_class, 'loss')
        self.set_days(loan, 40)
        self.assertEqual(pv.refresh(self.fresh(loan)).loan_class, 'doubtful')
        row = pv.clear_manual(self.fresh(loan), self.risk)
        self.assertEqual(row.loan_class, 'special_mention')

    def test_collateral_offset(self):
        policy = pv.get_policy()
        policy.collateral_offset_enabled = True
        policy.collateral_offset_percent = 50
        policy.save()
        loan = self.loan(days=100, balance=Decimal('100000'))
        with mock.patch('loans.repeat_loans.collateral_value', return_value=Decimal('60000')):
            row = pv.refresh(loan)
            self.assertEqual(row.collateral_offset, Decimal('30000.00'))
            self.assertEqual(row.provision, Decimal('14000.00'))  # (100k − 30k) × 20%
            self.set_days(loan, 400)
            row = pv.refresh(self.fresh(loan))
            self.assertEqual(row.collateral_offset, Decimal('0'))  # never for Loss
            self.assertEqual(row.provision, Decimal('100000.00'))


class RunTests(_Base):
    def setUp(self):
        super().setUp()
        self.a = self.loan(days=0, balance=Decimal('100000'))          # Pass 1,000
        self.b = self.loan(days=100, balance=Decimal('50000'))         # Substandard 10,000
        self.c = self.loan(days=10, balance=Decimal('20000'), branch=self.other_branch)  # Pass 200
        self.jan = pv.month_end(self.today.replace(day=1) - timedelta(days=40))
        self.feb = pv.month_end(self.jan + timedelta(days=1))

    def test_first_run_and_lock(self):
        run = pv.compute_run(self.jan, self.finance)
        self.assertEqual(run.lines.count(), 3)
        self.assertEqual(Decimal(run.totals['provision']), Decimal('11200.00'))
        self.assertEqual(Decimal(run.movement['new']), Decimal('11200.00'))
        with self.assertRaises(ValueError):
            pv.approve_run(run, self.finance)  # preparer cannot approve
        pv.approve_run(run, self.risk)
        self.assertTrue(run.is_locked)
        with self.assertRaises(ValueError):
            pv.compute_run(self.jan, self.finance)
        with self.assertRaises(ValueError):
            pv.delete_run(run)

    def test_movement_against_previous_month(self):
        jan = pv.compute_run(self.jan, self.finance)
        pv.approve_run(jan, self.risk)
        self.set_days(self.a, 200)                 # 1,000 → 50,000 (+49,000)
        self.set_days(self.b, 0)                   # 10,000 → 500 (−9,500)
        CbsLoanPosition.objects.filter(loan_request=self.c).update(cbs_status='closed')  # 200 released
        d = self.loan(days=0, balance=Decimal('30000'))   # new 300
        e_loan = self.b  # noqa: F841
        feb = pv.compute_run(self.feb, self.finance)
        m = feb.movement
        self.assertEqual(Decimal(m['opening']), Decimal('11200.00'))
        self.assertEqual(Decimal(m['new']), Decimal('300.00'))
        self.assertEqual(Decimal(m['increase']), Decimal('49000.00'))
        self.assertEqual(Decimal(m['release']), Decimal('9500.00'))
        self.assertEqual(Decimal(m['repaid']), Decimal('200.00'))
        self.assertEqual(Decimal(m['closing']), Decimal('50800.00'))
        self.assertEqual(Decimal(m['charge']), Decimal('39600.00'))
        self.assertEqual(Decimal(m['opening']) + Decimal(m['charge']) - Decimal(m['used']), Decimal(m['closing']))
        self.assertEqual(m['matrix'], {'pass': {'doubtful': 1}, 'substandard': {'pass': 1}})
        self.assertEqual(feb.previous, jan)
        self.assertTrue(d.pk)

    def test_write_off_uses_provision(self):
        jan = pv.compute_run(self.jan, self.finance)
        pv.approve_run(jan, self.risk)
        LoanRequest.objects.filter(pk=self.b.pk).update(writeoff_status=LoanRequest.WRITEOFF_APPROVED)
        feb = pv.compute_run(self.feb, self.finance)
        self.assertEqual(Decimal(feb.movement['used']), Decimal('10000.00'))
        self.assertEqual(feb.movement['counts']['written_off'], 1)
        self.assertEqual(feb.totals['written_off_count'], 1)

    def test_approval_order(self):
        jan = pv.compute_run(self.jan, self.finance)
        feb = pv.compute_run(self.feb, self.finance)
        with self.assertRaises(ValueError):
            pv.approve_run(feb, self.risk)   # earlier draft first
        pv.approve_run(jan, self.risk)
        with self.assertRaises(ValueError):
            pv.approve_run(feb, self.risk)   # prepared before January was approved
        feb = pv.compute_run(self.feb, self.finance)
        pv.approve_run(feb, self.risk)
        self.assertEqual(feb.previous, jan)

    def test_auto_month_end(self):
        self.assertIsNone(pv.auto_month_end(today=self.jan - timedelta(days=1)))
        run = pv.auto_month_end(today=self.jan)
        self.assertEqual(run.period_end, self.jan)
        self.assertIsNone(run.created_by)
        self.assertIsNone(pv.auto_month_end(today=self.jan))  # once
        pv.approve_run(run, self.finance)  # anyone with the right may approve a scheduled run

    def test_exports(self):
        run = pv.compute_run(self.jan, self.finance)
        from openpyxl import load_workbook
        wb = load_workbook(pv.workbook(run))
        self.assertEqual(wb.sheetnames, ['Summary', 'By branch', 'By product', 'Loans', 'Movement'])
        self.assertEqual(wb['Loans'].max_row, 4)
        self.assertTrue(pv.summary_pdf(run).startswith(b'%PDF'))

    def test_daily_total_and_digest(self):
        ProvisionDailyTotal.objects.create(on_date=self.today - timedelta(days=2), total=Decimal('1000'),
                                           by_branch={str(self.branch.pk): '800', str(self.other_branch.pk): '200'})
        pv.refresh_all(today=self.today - timedelta(days=1))
        LoanClassEvent.objects.create(loan_request=self.a, on_date=self.today - timedelta(days=1),
                                      from_class='special_mention', to_class='substandard', days_past_due=95)
        got = pv.digest_summary(self.bm, today=self.today)
        self.assertEqual(got['moved_count'], 1)
        self.assertEqual(got['moved'][0]['loan'], self.a.loan_request_id)
        self.assertEqual(got['change'], Decimal('11000.00') - Decimal('800'))  # own branch only
        self.assertIsNone(pv.digest_summary(self.officer, today=self.today))
        org = pv.digest_summary(self.finance, today=self.today)
        self.assertEqual(org['change'], Decimal('11200.00') - Decimal('1000'))


class PageTests(_Base):
    def setUp(self):
        super().setUp()
        self.l1 = self.loan(days=120)
        self.l2 = self.loan(days=0, branch=self.other_branch)
        pv.refresh_all()

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def test_book_scoped_to_branch(self):
        r = self.client_for(self.bm).get(reverse('provisioning_book'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, self.l1.loan_request_id)
        self.assertNotContains(r, self.l2.loan_request_id)
        r = self.client_for(self.finance).get(reverse('provisioning_book') + '?cls=npl')
        self.assertContains(r, self.l1.loan_request_id)
        self.assertNotContains(r, self.l2.loan_request_id)
        r = self.client_for(self.finance).get(reverse('provisioning_book') + '?export=xlsx')
        self.assertEqual(r['Content-Type'][:30], 'application/vnd.openxmlformats')

    def test_access(self):
        self.assertEqual(self.client_for(self.officer).get(reverse('provisioning_book')).status_code, 302)
        self.assertEqual(self.client_for(self.bm).get(reverse('provisioning_runs')).status_code, 302)
        self.assertEqual(self.client_for(self.bm).get(reverse('provisioning_policy')).status_code, 302)
        self.assertEqual(self.client_for(self.finance).get(reverse('provisioning_policy')).status_code, 302)
        self.assertEqual(self.client_for(self.risk).get(reverse('provisioning_policy')).status_code, 200)

    def test_run_flow_pages(self):
        end = pv.month_end(self.today)
        c = self.client_for(self.finance)
        r = c.post(reverse('provisioning_run_compute'), {'period_end': end.isoformat()})
        run = ProvisionRun.objects.get(period_end=end)
        self.assertRedirects(r, reverse('provisioning_run', args=[run.pk]))
        page = c.get(reverse('provisioning_run', args=[run.pk]))
        self.assertContains(page, 'a second person approves it')
        c.post(reverse('provisioning_run_action', args=[run.pk]), {'action': 'approve'})
        run.refresh_from_db()
        self.assertFalse(run.is_locked)
        rc = self.client_for(self.risk)
        rc.post(reverse('provisioning_run_action', args=[run.pk]), {'action': 'approve', 'note': 'Checked'})
        run.refresh_from_db()
        self.assertTrue(run.is_locked)
        self.assertEqual(rc.get(reverse('provisioning_run', args=[run.pk]) + '?export=pdf')['Content-Type'],
                         'application/pdf')
        bad = c.post(reverse('provisioning_run_compute'), {'period_end': '2026-01-15'})
        self.assertEqual(bad.status_code, 302)
        self.assertEqual(ProvisionRun.objects.count(), 1)

    def test_downgrade_from_loan_page(self):
        url = reverse('provisioning_loan_class', args=[self.l1.pk])
        self.client_for(self.bm).post(url, {'loan_class': 'loss', 'reason': 'x'})
        self.assertEqual(LoanClassification.objects.get(loan_request=self.l1).loan_class, 'substandard')
        self.client_for(self.risk).post(url, {'loan_class': 'loss', 'reason': 'Customer left the area'})
        self.assertEqual(LoanClassification.objects.get(loan_request=self.l1).loan_class, 'loss')
        page = self.client_for(self.risk).get(reverse('monitoring_loan', args=[self.l1.pk]))
        self.assertContains(page, 'Customer left the area')
        self.assertContains(page, 'Remove the manual class')

    def test_policy_validation(self):
        c = self.client_for(self.risk)
        data = {'special_from_days': 30, 'substandard_from_days': 20, 'doubtful_from_days': 180,
                'loss_from_days': 360, 'pass_rate': 1, 'special_rate': 3, 'substandard_rate': 20,
                'doubtful_rate': 50, 'loss_rate': 100, 'restructured_watch_months': 6,
                'collateral_offset_percent': 50, 'restructured_floor': 'substandard', 'balance_basis': 'total'}
        c.post(reverse('provisioning_policy'), data)
        self.assertEqual(pv.get_policy().substandard_from_days, 90)
        data['substandard_from_days'] = 60
        data['substandard_rate'] = 25
        c.post(reverse('provisioning_policy'), data)
        p = pv.get_policy()
        self.assertEqual((p.substandard_from_days, p.substandard_rate), (60, Decimal('25')))

    def test_management_report_has_classes(self):
        r = self.client_for(self.finance).get(reverse('management_report'))
        self.assertContains(r, 'Classification and provision')

    def test_repeat_loan_rule(self):
        from loans import repeat_loans as rl
        result = rl.evaluate(self.fresh(self.l1))
        rule = [x for x in result['rules'] if x['rule'] == 'Never classified Substandard or worse'][0]
        self.assertFalse(rule['ok'])
        result = rl.evaluate(self.fresh(self.l2))
        rule = [x for x in result['rules'] if x['rule'] == 'Never classified Substandard or worse'][0]
        self.assertTrue(rule['ok'])
