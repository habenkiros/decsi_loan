"""Write-off and recovery: candidates, checks, levels, Risk review, booking, write-back, recovery cases, pages."""
import importlib
from datetime import timedelta
from decimal import Decimal

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans import writeoff as wo
from loans.collateral_kind import KIND_BUILDING
from loans.models import (
    AppraisalAmortizationEntry, Branch, CbsLoanPosition, CollateralType, District, LoanAppraisal, LoanCategory,
    LoanClassification, LoanCollectionAction, LoanRequest, LoanRestructure, LoanWriteOff, RecoveryCase,
    RecoveryPayment, RecoverySettlement,
)
from loans.provisioning import refresh as classify

User = get_user_model()


class _Base(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.district = District.objects.create(name='WO Dist')
        self.other_district = District.objects.create(name='WO Far')
        self.branch = Branch.objects.create(name='WO Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='WO Other', district=self.other_district)
        self.category = LoanCategory.objects.create(name='WO Trade')
        self.coll = CollateralType.objects.create(name='WO Building', kind=KIND_BUILDING)
        self.n = 0

        def mk(name, role, **kw):
            self.n += 1
            return User.objects.create_user(username=name, password='pass', phone_number=f'0930{self.n:06d}',
                                            role=role, **kw)
        self.officer = mk('wo_lo', 'loan_officer', branch=self.branch, district=self.district)
        self.officer2 = mk('wo_lo2', 'loan_officer', branch=self.branch, district=self.district)
        self.bm = mk('wo_bm', 'branch_manager', branch=self.branch, district=self.district)
        self.far_bm = mk('wo_bm_far', 'branch_manager', branch=self.other_branch, district=self.other_district)
        self.dm = mk('wo_dm', 'district_manager', district=self.district)
        self.head = mk('wo_ch', 'credit_head')
        self.vp = mk('wo_vp', 'vp_operations')
        self.ceo = mk('wo_ceo', 'ceo')
        self.board = mk('wo_board', 'board_member')
        self.risk = mk('wo_risk', 'risk_compliance')
        self.risk2 = mk('wo_risk2', 'risk_compliance')
        self.finance = mk('wo_fin', 'finance_manager')
        self.legal = mk('wo_legal', 'legal_officer')
        self.n = 0

    def loan(self, *, cbs=True, principal='40000', total='41000', dpd=400, action=True, **kw):
        self.n += 1
        defaults = dict(
            loan_request_id=f'WO-{self.n}', applicant_name=f'Borrower {self.n}', phone_number=f'09170{self.n:05d}',
            category=self.category, collateral=self.coll, amount_requested=Decimal('60000'), reason='Stock',
            branch=self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=700), committee_final_amount=Decimal('60000'),
            require_agreement_signatures=False, arrears_status=LoanRequest.ARREARS_NPL)
        defaults.update(kw)
        loan = LoanRequest.objects.create(**defaults)
        appraisal = LoanAppraisal.objects.create(loan_request=loan, created_by=self.officer,
                                                 amount_approved=Decimal('60000'), rate_approved=Decimal('18'))
        start = self.today - timedelta(days=700)
        bal = Decimal('60000')
        for i in range(1, 13):
            bal -= Decimal('5000')
            AppraisalAmortizationEntry.objects.create(
                appraisal=appraisal, period_number=i, payment_date=start + timedelta(days=30 * i),
                payment_amount=Decimal('5500'), principal=Decimal('5000'), interest=Decimal('500'), balance_after=bal)
        if cbs:
            CbsLoanPosition.objects.create(
                loan_request=loan, as_of_date=self.today, principal_outstanding=Decimal(principal),
                total_outstanding=Decimal(total), days_past_due=dpd, overdue_amount=Decimal(total),
                last_payment_date=self.today - timedelta(days=dpd))
        if action:
            LoanCollectionAction.objects.create(loan_request=loan, kind=LoanCollectionAction.KIND_VISIT,
                                                notes='Visited, borrower has left the area.', recorded_by=self.officer)
        loan = LoanRequest.objects.get(pk=loan.pk)
        classify(loan)
        return LoanRequest.objects.get(pk=loan.pk)

    def data(self, **kw):
        base = {'reason': 'absconded', 'collateral_position': 'none',
                'note': 'Borrower left the region two years ago; no assets found.',
                'steps_taken': 'Calls, two demand letters, visit to the guarantor.'}
        base.update(kw)
        return base

    def submit(self, loan=None, user=None, **kw):
        return wo.submit(loan or self.loan(), user or self.officer, self.data(**kw))

    def approved(self, loan=None):
        w = self.submit(loan)
        wo.review(w, self.risk, 'pass')
        wo.decide(w, self.head, 'approve')
        return w

    def booked(self, loan=None):
        w = self.approved(loan)
        wo.book(w, self.finance, cbs_reference='WO-REF-1')
        w.refresh_from_db()
        return w


class CandidateTests(_Base):
    def test_ready_loan_has_no_blocks(self):
        loan = self.loan()
        pos = wo.position(loan)
        self.assertEqual((pos['source'], pos['total'], pos['interest']), ('cbs', Decimal('41000.00'),
                                                                          Decimal('1000.00')))
        self.assertEqual(pos['loan_class'], 'loss')
        self.assertEqual(wo.blocks_for(loan, pos), [])
        rows = wo.candidates(self.head)
        self.assertEqual([r['loan'].pk for r in rows], [loan.pk])

    def test_blocks(self):
        young = self.loan(dpd=100)
        self.assertTrue(any('days past due' in b for b in wo.blocks_for(young, wo.position(young))))
        quiet = self.loan(action=False)
        self.assertTrue(any('No collections step' in b for b in wo.blocks_for(quiet, wo.position(quiet))))
        restr = self.loan()
        LoanRestructure.objects.create(loan_request=restr, requested_by=self.officer)
        self.assertTrue(any('restructure request is open' in b for b in wo.blocks_for(restr, wo.position(restr))))
        done = self.loan()
        LoanRestructure.objects.create(loan_request=done, status=LoanRestructure.STATUS_BOOKED,
                                       booked_at=timezone.now() - timedelta(days=30))
        self.assertTrue(any('restructured in the last' in b for b in wo.blocks_for(done, wo.position(done))))
        with self.assertRaises(ValueError):
            self.submit(young)
        w = self.submit(self.loan())
        self.assertTrue(any('already open' in b for b in wo.blocks_for(w.loan_request, wo.position(w.loan_request))))

    def test_hub_figures_and_warnings(self):
        loan = self.loan(cbs=False, arrears_status=LoanRequest.ARREARS_NPL)
        pos = wo.position(loan)
        self.assertEqual(pos['source'], 'hub')
        warn = wo.warnings_for(loan, pos, pos['total'])
        self.assertTrue(any('No core-banking figures' in x for x in warn))
        self.assertTrue(any('never referred to legal' in x for x in warn))
        LoanRequest.objects.filter(pk=loan.pk).update(customer_number='C-77')
        other = self.loan(customer_number='C-77')
        self.assertTrue(any('other active loans' in x for x in wo.warnings_for(other, wo.position(other), 1000)))


    def test_collateral_value_and_forced_sale(self):
        from unittest import mock
        loan = self.loan()
        with mock.patch('loans.repeat_loans.collateral_value', return_value=Decimal('30000')):
            pos = wo.position(loan)
        self.assertEqual((pos['collateral_value'], pos['forced_sale']), (Decimal('30000.00'), Decimal('21000.00')))
        warn = wo.warnings_for(loan, pos, pos['total'])
        self.assertTrue(any('consider selling it' in x for x in warn))


class LevelTests(_Base):
    def test_levels_by_amount(self):
        p = wo.get_policy()
        roles = [wo.tiers(p)[wo.level_for(p, Decimal(a))]['role'] for a in ('40000', '600000', '3000000')]
        self.assertEqual(roles, ['credit_head', 'ceo', 'board_member'])

    def test_who_can_decide(self):
        w = self.submit(self.loan(principal='100000', total='100000'))  # VP Operations level
        self.assertEqual(w.status, LoanWriteOff.STATUS_REVIEW)
        self.assertTrue(wo.decide_problem(self.vp, w))
        self.assertTrue(wo.review_problem(self.head, w))
        wo.review(w, self.risk, 'pass')
        self.assertEqual(w.status, LoanWriteOff.STATUS_APPROVAL)
        self.assertEqual(w.required_role, 'vp_operations')
        self.assertTrue(wo.decide_problem(self.head, w))
        self.assertTrue(wo.decide_problem(self.dm, w))
        self.assertIn('asked', wo.decide_problem(self.officer, w))
        self.assertEqual(wo.decide_problem(self.vp, w), '')
        self.assertEqual(wo.decide_problem(self.ceo, w), '')
        self.assertEqual({u.username for u in wo.approvers(w)}, {'wo_vp', 'wo_ceo', 'wo_board'})

    def test_requester_cannot_review_and_reviewer_cannot_approve(self):
        risk_admin = User.objects.create_superuser('wo_super', 'x@example.com', 'pass', phone_number='0939000099')
        w = wo.submit(self.loan(), self.bm, self.data())
        self.assertEqual(wo.review_problem(self.bm, w), 'Only Risk & Compliance reviews write-offs.')
        wo.review(w, risk_admin, 'pass')
        self.assertIn('second person', wo.decide_problem(risk_admin, w))


class FlowTests(_Base):
    def test_full_flow_books_write_off_and_opens_case(self):
        w = self.approved()
        self.assertEqual(w.status, LoanWriteOff.STATUS_APPROVED)
        with self.assertRaises(ValueError):
            wo.book(w, self.head, cbs_reference='X-1')
        with self.assertRaises(ValueError):
            wo.book(w, self.finance, cbs_reference='')
        wo.book(w, self.finance, cbs_reference='WO-REF-1')
        w.refresh_from_db()
        loan = w.loan_request
        self.assertEqual(w.status, LoanWriteOff.STATUS_BOOKED)
        self.assertEqual(loan.writeoff_status, LoanRequest.WRITEOFF_APPROVED)
        self.assertEqual(loan.writeoff_amount, Decimal('41000.00'))
        case = w.recovery_case
        self.assertEqual((case.owner, case.amount_due, case.status), (self.officer, Decimal('41000.00'), 'open'))
        self.assertIsNotNone(case.next_action_on)
        cls = LoanClassification.objects.get(loan_request=loan)
        self.assertTrue(cls.written_off)
        self.assertEqual(cls.provision, Decimal('0'))
        from loans.collections_followup import _finished
        self.assertTrue(_finished(loan))
        self.assertFalse(wo.book_loans().filter(pk=loan.pk).exists())
        self.assertEqual([e.action for e in w.events.all()], ['submitted', 'reviewed', 'approved', 'booked'])

    def test_return_resubmit_and_reject(self):
        w = self.submit()
        with self.assertRaises(ValueError):
            wo.review(w, self.risk, 'return', '')
        wo.review(w, self.risk, 'return', 'Add the guarantor steps.')
        self.assertEqual(w.status, LoanWriteOff.STATUS_RETURNED)
        self.assertEqual(w.loan_request.writeoff_status, LoanRequest.WRITEOFF_REQUESTED)
        w = wo.submit(w.loan_request, self.officer, self.data(charges='500'), existing=w)
        self.assertEqual((w.status, w.total), (LoanWriteOff.STATUS_REVIEW, Decimal('41500.00')))
        wo.review(w, self.risk, 'pass')
        wo.decide(w, self.head, 'reject', 'Sell the collateral first.')
        w.loan_request.refresh_from_db()
        self.assertEqual(w.status, LoanWriteOff.STATUS_REJECTED)
        self.assertEqual(w.loan_request.writeoff_status, LoanRequest.WRITEOFF_NONE)

    def test_without_risk_review(self):
        p = wo.get_policy()
        p.require_risk_review = False
        p.save()
        w = self.submit()
        self.assertEqual(w.status, LoanWriteOff.STATUS_APPROVAL)

    def test_withdraw(self):
        w = self.submit()
        with self.assertRaises(ValueError):
            wo.withdraw(w, self.far_bm)
        wo.withdraw(w, self.bm)
        self.assertEqual(w.status, LoanWriteOff.STATUS_WITHDRAWN)

    def test_write_back(self):
        w = self.booked()
        with self.assertRaises(ValueError):
            wo.write_back(w, self.officer, 'Mistake, reversed in CBS ref 99.')
        with self.assertRaises(ValueError):
            wo.write_back(w, self.dm, 'Mistake, reversed in CBS ref 99.')
        wo.write_back(w, self.head, 'Mistake, reversed in CBS ref 99.')
        w.refresh_from_db()
        self.assertEqual(w.status, LoanWriteOff.STATUS_WRITTEN_BACK)
        self.assertEqual(w.loan_request.writeoff_status, LoanRequest.WRITEOFF_WRITTEN_BACK)
        self.assertEqual((w.recovery_case.status, w.recovery_case.outcome), ('closed', 'written_back'))
        self.assertTrue(wo.book_loans().filter(pk=w.loan_request_id).exists())

    def test_old_requests_copied_by_migration(self):
        mig = importlib.import_module('loans.migrations.0121_writeoff_recovery')
        a = self.loan(writeoff_status='requested', writeoff_note='Old ask', writeoff_amount=Decimal('9000'))
        b = self.loan(writeoff_status='approved', writeoff_amount=Decimal('7000'), writeoff_decided_at=timezone.now(),
                      writeoff_decided_by=self.head)
        mig.copy_old_requests(django_apps, None)
        wa = LoanWriteOff.objects.get(loan_request=a)
        wb = LoanWriteOff.objects.get(loan_request=b)
        self.assertEqual((wa.status, wa.imported, wa.principal), ('returned', True, Decimal('9000.00')))
        self.assertEqual((wb.status, wb.decided_by), ('booked', self.head))
        case = RecoveryCase.objects.get(writeoff=wb)
        self.assertEqual(case.amount_due, Decimal('7000.00'))


class RecoveryTests(_Base):
    def setUp(self):
        super().setUp()
        self.w = self.booked()
        self.case = self.w.recovery_case

    def test_steps_and_permissions(self):
        with self.assertRaises(ValueError):
            wo.add_step(self.case, self.officer2, kind='visit', on=self.today, note='Visited the house.')
        with self.assertRaises(ValueError):
            wo.add_step(self.case, self.officer, kind='visit', on=self.today + timedelta(days=1), note='Visit soon.')
        wo.add_step(self.case, self.officer, kind='demand_letter', on=self.today, note='Final demand sent.',
                    next_action='Court filing', next_action_on=self.today + timedelta(days=14))
        self.case.refresh_from_db()
        self.assertEqual((self.case.next_action, self.case.next_action_on),
                         ('Court filing', self.today + timedelta(days=14)))
        wo.add_step(self.case, self.legal, kind='legal_filing', on=self.today, note='Filed at the woreda court.')
        self.assertEqual(self.case.steps.count(), 2)
        wo.assign(self.case, self.bm, owner=self.legal, agent_name='Tekle Law Office')
        self.case.refresh_from_db()
        self.assertEqual(self.case.owner, self.legal)
        with self.assertRaises(ValueError):
            wo.assign(self.case, self.officer2, owner=self.officer2)

    def test_payments_close_when_recovered(self):
        with self.assertRaises(ValueError):
            wo.record_payment(self.case, self.officer, paid_on=self.today, amount='100', source='borrower',
                              cbs_reference='P-1')
        wo.record_payment(self.case, self.finance, paid_on=self.today, amount='1000', source='guarantor',
                          cbs_reference='P-1')
        t = wo.case_totals(self.case)
        self.assertEqual((t['recovered'], t['remaining']), (Decimal('1000.00'), Decimal('40000.00')))
        wo.record_cost(self.case, self.legal, incurred_on=self.today, amount='300', kind='legal')
        self.assertEqual(wo.case_totals(self.case)['net'], Decimal('700.00'))
        wo.record_payment(self.case, self.finance, paid_on=self.today, amount='40000', source='collateral',
                          cbs_reference='P-2')
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.outcome), ('closed', 'recovered'))
        with self.assertRaises(ValueError):
            wo.add_step(self.case, self.officer, kind='call', on=self.today, note='Called again.')

    def test_settlement(self):
        wo.record_payment(self.case, self.finance, paid_on=self.today, amount='1000', source='borrower',
                          cbs_reference='P-1')
        with self.assertRaises(ValueError):
            wo.propose_settlement(self.case, self.officer, amount='40000', pay_by=self.today, note='Pays all but 0.')
        s = wo.propose_settlement(self.case, self.officer, amount='15000', pay_by=self.today + timedelta(days=30),
                                  note='Family will pay half; borrower has nothing else.')
        self.assertEqual((s.given_up, s.required_role), (Decimal('25000.00'), 'credit_head'))
        self.assertTrue(wo.settlement_problem(self.officer, s))
        self.assertTrue(wo.settlement_problem(self.dm, s))
        wo.decide_settlement(s, self.head, 'approve')
        wo.record_payment(self.case, self.finance, paid_on=self.today, amount='15000', source='borrower',
                          cbs_reference='P-2')
        s.refresh_from_db()
        self.case.refresh_from_db()
        self.assertEqual(s.status, RecoverySettlement.STATUS_PAID)
        self.assertEqual((self.case.status, self.case.outcome), ('closed', 'settled'))

    def test_settlement_lapses(self):
        s = wo.propose_settlement(self.case, self.officer, amount='10000', pay_by=self.today,
                                  note='Borrower offers ten thousand.')
        wo.decide_settlement(s, self.head, 'approve')
        self.assertEqual(wo.lapse_settlements(self.today + timedelta(days=1)), 1)
        s.refresh_from_db()
        self.assertEqual(s.status, RecoverySettlement.STATUS_LAPSED)

    def test_close_uncollectable_needs_risk(self):
        wo.request_close(self.case, self.officer, 'Borrower died; no estate or guarantor left.')
        self.assertEqual(self.case.status, RecoveryCase.STATUS_CLOSING)
        with self.assertRaises(ValueError):
            wo.confirm_close(self.case, self.head, 'confirm')
        wo.confirm_close(self.case, self.risk, 'reopen', 'Guarantor still has land.')
        self.assertEqual(self.case.status, RecoveryCase.STATUS_OPEN)
        wo.request_close(self.case, self.risk2, 'Guarantor land is under dispute for years.')
        with self.assertRaises(ValueError):
            wo.confirm_close(self.case, self.risk2, 'confirm')
        wo.confirm_close(self.case, self.risk, 'confirm')
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.outcome), ('closed', 'uncollectable'))

    def test_cbs_file_flags_payment_and_opens_cases(self):
        pos = self.w.loan_request.cbs_position
        pos.last_payment_date = self.today
        pos.last_payment_amount = Decimal('2500')
        pos.cbs_status = CbsLoanPosition.STATUS_WRITTEN_OFF
        pos.save()
        self.case.written_off_on = self.today - timedelta(days=10)
        self.case.save()
        other = self.loan()
        CbsLoanPosition.objects.filter(loan_request=other).update(cbs_status=CbsLoanPosition.STATUS_WRITTEN_OFF)
        out = wo.cbs_refresh([self.w.loan_request_id, other.pk])
        self.assertEqual(out, {'opened': 1, 'flagged': 1})
        self.case.refresh_from_db()
        self.assertTrue(self.case.cbs_payment_pending)
        self.assertEqual(wo.case_counts(self.finance)['payments'], 1)
        wo.record_payment(self.case, self.finance, paid_on=self.today, amount='2500', source='borrower',
                          cbs_reference='P-9')
        self.case.refresh_from_db()
        self.assertFalse(self.case.cbs_payment_pending)
        oc = RecoveryCase.objects.get(loan_request=other)
        self.assertIsNone(oc.writeoff)
        self.assertEqual(oc.amount_due, Decimal('41000.00'))
        self.assertEqual(wo.cbs_refresh([other.pk]), {'opened': 0, 'flagged': 0})

    def test_results_movement_and_digest(self):
        wo.record_payment(self.case, self.finance, paid_on=self.today, amount='4100', source='borrower',
                          cbs_reference='P-1')
        res = wo.results(self.head, date_from=self.today - timedelta(days=30), date_to=self.today)
        self.assertEqual((res['n'], res['amount'], res['gross'], res['rate_all']),
                         (1, Decimal('41000.00'), Decimal('4100.00'), 10.0))
        self.assertEqual(res['open_n'], 1)
        self.assertEqual(wo.recoveries_between(self.today - timedelta(days=1), self.today), Decimal('4100.00'))
        from loans.provisioning import compute_run
        run = compute_run(self.today)
        self.assertEqual(Decimal(run.movement['recovered']), Decimal('4100.00'))
        w2 = self.submit(self.loan())
        self.assertEqual(wo.digest_summary(self.risk)['to_review'], 1)
        wo.review(w2, self.risk, 'pass')
        self.assertEqual(wo.digest_summary(self.head)['to_decide'], 1)
        self.assertIsNone(wo.digest_summary(self.officer2))
        from loans.daily_digest import build_digest
        self.assertTrue(any('Write-offs and recovery' in line for line in build_digest(self.head).lines()))


class PageTests(_Base):
    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def test_request_review_decide_book_pages(self):
        loan = self.loan()
        c = self.client_for(self.officer)
        self.assertContains(c.get(reverse('collections_loan', args=[loan.pk])), 'Propose a write-off')
        url = reverse('writeoff_new', args=[loan.pk])
        self.assertContains(c.get(url), 'Credit Department Head')
        resp = c.post(url, {'principal': '40000', 'interest': '1000', 'charges': '', **self.data()})
        w = LoanWriteOff.objects.get()
        self.assertRedirects(resp, reverse('writeoff_detail', args=[w.pk]), fetch_redirect_response=False)
        risk = self.client_for(self.risk)
        self.assertContains(risk.get(reverse('writeoff_register') + '?status=mine'), loan.loan_request_id)
        risk.post(reverse('writeoff_review', args=[w.pk]), {'action': 'pass'})
        head = self.client_for(self.head)
        self.assertContains(head.get(reverse('writeoff_detail', args=[w.pk])), 'Approve write-off')
        head.post(reverse('writeoff_decide', args=[w.pk]), {'action': 'approve'})
        fin = self.client_for(self.finance)
        resp = fin.post(reverse('writeoff_book', args=[w.pk]), {'cbs_reference': 'CBS-WO-1'})
        w.refresh_from_db()
        self.assertEqual(w.status, LoanWriteOff.STATUS_BOOKED)
        self.assertRedirects(resp, reverse('recovery_detail', args=[w.recovery_case.pk]),
                             fetch_redirect_response=False)
        self.assertContains(fin.get(reverse('recovery_detail', args=[w.recovery_case.pk])), 'Record a recovery')
        fin.post(reverse('recovery_payment', args=[w.recovery_case.pk]),
                 {'paid_on': self.today.isoformat(), 'amount': '500', 'source': 'borrower', 'cbs_reference': 'R-1'})
        self.assertEqual(RecoveryPayment.objects.count(), 1)
        oc = self.client_for(self.officer)
        oc.post(reverse('recovery_step', args=[w.recovery_case.pk]),
                {'kind': 'visit', 'on': self.today.isoformat(), 'note': 'Visited the guarantor.'})
        self.assertEqual(w.recovery_case.steps.count(), 1)
        self.assertContains(oc.get(reverse('collections_loan', args=[loan.pk])), 'Recovery case')

    def test_lists_results_policy_and_scope(self):
        w = self.booked()
        head = self.client_for(self.head)
        for name in ('writeoff_register', 'writeoff_candidates', 'recovery_cases', 'writeoff_results',
                     'writeoff_policy'):
            self.assertEqual(head.get(reverse(name)).status_code, 200, name)
        self.assertEqual(head.get(reverse('writeoff_register') + '?format=xlsx').status_code, 200)
        self.assertContains(head.get(reverse('recovery_cases')), w.loan_request.loan_request_id)
        far = self.client_for(self.far_bm)
        self.assertNotContains(far.get(reverse('writeoff_register')), w.loan_request.loan_request_id)
        self.assertEqual(far.get(reverse('writeoff_detail', args=[w.pk])).status_code, 404)
        self.assertEqual(self.client_for(self.legal).get(reverse('recovery_detail', args=[w.recovery_case.pk]))
                         .status_code, 200)
        resp = head.post(reverse('writeoff_policy'), {
            'enabled': '1', 'require_loss_class': '1', 'require_risk_review': '1', 'min_days_past_due': '300',
            'recent_action_months': '6', 'restructure_gap_months': '6', 'collateral_warn_percent': '40',
            'next_action_days': '21', 'tier_up_to_0': '100000', 'tier_role_0': 'credit_head',
            'tier_role_1': 'ceo'})
        self.assertRedirects(resp, reverse('writeoff_policy'), fetch_redirect_response=False)
        p = wo.get_policy()
        self.assertEqual((p.min_days_past_due, p.tiers[-1]), (300, {'up_to': None, 'role': 'ceo'}))
        self.assertEqual(self.client_for(self.officer).get(reverse('writeoff_policy')).status_code, 302)

    def test_old_writeoff_form_redirects(self):
        loan = self.loan()
        resp = self.client_for(self.officer).post(reverse('collections_writeoff', args=[loan.pk]),
                                                  {'action': 'request', 'writeoff_note': 'x' * 12})
        self.assertRedirects(resp, reverse('writeoff_new', args=[loan.pk]), fetch_redirect_response=False)
