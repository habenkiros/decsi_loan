"""Restructuring: proposal and schedule, checks, approval levels, addendum, booking, hooks, pages, results."""
import importlib
from datetime import timedelta
from decimal import Decimal

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans import restructuring as rs
from loans.collateral_kind import KIND_BUILDING
from loans.models import (
    AppraisalAmortizationEntry, Branch, CbsImportBatch, CbsLoanPosition, CbsLoanSnapshot, CollateralType, District,
    LoanAgreement, LoanAppraisal, LoanArrearsEvent, LoanCategory, LoanClassification, LoanCollectionAction,
    LoanNotification, LoanProcessPolicyConfig, LoanRequest, LoanRestructure, LoanRestructureEvent,
)

User = get_user_model()


class _Base(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.district = District.objects.create(name='RS Dist')
        self.other_district = District.objects.create(name='RS Far')
        self.branch = Branch.objects.create(name='RS Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='RS Other', district=self.other_district)
        self.category = LoanCategory.objects.create(name='RS Trade')
        self.coll = CollateralType.objects.create(name='RS Building', kind=KIND_BUILDING)
        self.n = 0

        def mk(name, role, **kw):
            self.n += 1
            return User.objects.create_user(username=name, password='pass', phone_number=f'0920{self.n:06d}',
                                            role=role, **kw)
        self.officer = mk('rs_lo', 'loan_officer', branch=self.branch, district=self.district)
        self.officer2 = mk('rs_lo2', 'loan_officer', branch=self.branch, district=self.district)
        self.bm = mk('rs_bm', 'branch_manager', branch=self.branch, district=self.district)
        self.far_bm = mk('rs_bm_far', 'branch_manager', branch=self.other_branch, district=self.other_district)
        self.dm = mk('rs_dm', 'district_manager', district=self.district)
        self.far_dm = mk('rs_dm_far', 'district_manager', district=self.other_district)
        self.head = mk('rs_ch', 'credit_head')
        self.finance = mk('rs_fin', 'finance_manager')
        self.n = 0
        self.batch = CbsImportBatch.objects.create(original_name='x.csv', status=CbsImportBatch.STATUS_APPLIED)

    def loan(self, *, cbs=True, principal='60000', total='62500', dpd=20, **kw):
        self.n += 1
        defaults = dict(
            loan_request_id=f'RS-{self.n}', applicant_name=f'Borrower {self.n}', phone_number=f'09160{self.n:05d}',
            category=self.category, collateral=self.coll, amount_requested=Decimal('120000'), reason='Stock',
            branch=self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=185), committee_final_amount=Decimal('120000'),
            require_agreement_signatures=False)
        defaults.update(kw)
        loan = LoanRequest.objects.create(**defaults)
        appraisal = LoanAppraisal.objects.create(loan_request=loan, created_by=self.officer,
                                                 amount_approved=Decimal('120000'), rate_approved=Decimal('18'))
        start = self.today - timedelta(days=185)
        bal = Decimal('120000')
        for i in range(1, 13):  # 12 monthly instalments, 6 already due
            bal -= Decimal('10000')
            AppraisalAmortizationEntry.objects.create(
                appraisal=appraisal, period_number=i, payment_date=start + timedelta(days=30 * i),
                payment_amount=Decimal('11000'), principal=Decimal('10000'), interest=Decimal('1000'),
                balance_after=bal)
        if cbs:
            CbsLoanPosition.objects.create(
                loan_request=loan, as_of_date=self.today, principal_outstanding=Decimal(principal),
                total_outstanding=Decimal(total), days_past_due=dpd, overdue_amount=Decimal('11000'))
        return LoanRequest.objects.get(pk=loan.pk)

    def opts(self, **kw):
        base = {'extend_months': 6, 'monthly_income': Decimal('30000'), 'monthly_expenses': Decimal('10000'),
                'effective_date': self.today}
        base.update(kw)
        return base

    def submit(self, loan=None, user=None, **kw):
        loan = loan or self.loan()
        return rs.submit(loan, user or self.officer, self.opts(**kw), reason='drought',
                         note='Rains failed this season; harvest is half of normal.')

    def signing_on(self):
        p = LoanProcessPolicyConfig.objects.first() or LoanProcessPolicyConfig.objects.create()
        p.require_agreement_signatures = True
        p.save()


class ProposalTests(_Base):
    def test_extension_builds_schedule_from_cbs_balance(self):
        loan = self.loan()
        prop = rs.build_proposal(loan, self.opts())
        self.assertTrue(prop['ok'], prop['blocks'])
        self.assertEqual(prop['position']['source'], 'cbs')
        self.assertEqual(prop['principal'], Decimal('60000.00'))
        remaining = prop['position']['future']
        self.assertEqual(len(remaining), 6)
        self.assertGreaterEqual(prop['term'], 12)  # ~6 months left + 6
        self.assertEqual(sum(r['principal'] for r in prop['rows']), Decimal('60000.00'))
        self.assertLess(prop['installment'], Decimal('11000'))
        self.assertGreater(prop['maturity'], prop['position']['maturity'])

    def test_unpaid_interest_carried_or_capitalised(self):
        loan = self.loan()
        carried = rs.build_proposal(loan, self.opts())
        self.assertEqual(carried['rows'][0]['carried_interest'], Decimal('2500.00'))
        self.assertEqual(carried['principal'], Decimal('60000.00'))
        cap = rs.build_proposal(loan, self.opts(capitalise_arrears=True))
        self.assertEqual(cap['principal'], Decimal('62500.00'))
        self.assertEqual(cap['rows'][0]['carried_interest'], Decimal('0'))

    def test_hub_figures_without_cbs(self):
        loan = self.loan(cbs=False)
        prop = rs.build_proposal(loan, self.opts())
        self.assertEqual(prop['position']['source'], 'hub')
        self.assertEqual(prop['principal'], Decimal('60000.00'))  # balance after the 6th instalment
        self.assertTrue(any('No core-banking figures' in w for w in prop['warnings']))

    def test_blocks(self):
        loan = self.loan()
        policy = rs.get_policy()
        cases = [
            (dict(extend_months=0), 'Choose at least one change'),
            (dict(extend_months=policy.max_extension_months + 1), 'extended by at most'),
            (dict(grace_months=policy.max_grace_months + 1), 'Grace can be at most'),
            (dict(monthly_income=None), 'monthly income'),
            (dict(monthly_income=Decimal('5000'), monthly_expenses=Decimal('6000')), 'does not cover'),
            (dict(monthly_income=Decimal('6000'), monthly_expenses=Decimal('0')), 'of net income'),
        ]
        for kw, text in cases:
            prop = rs.build_proposal(loan, self.opts(**kw))
            self.assertFalse(prop['ok'], kw)
            self.assertTrue(any(text in b for b in prop['blocks']), (kw, prop['blocks']))

    def test_not_on_book_or_written_off(self):
        for kw in (dict(disbursement_status=LoanRequest.DISBURSE_READY),
                   dict(writeoff_status=LoanRequest.WRITEOFF_APPROVED)):
            prop = rs.build_proposal(self.loan(**kw), self.opts())
            self.assertTrue(any('Only disbursed loans' in b for b in prop['blocks']))

    def test_one_open_request_and_limits(self):
        loan = self.loan()
        r = self.submit(loan)
        prop = rs.build_proposal(loan, self.opts())
        self.assertTrue(any('already open' in b for b in prop['blocks']))
        r.status = LoanRestructure.STATUS_BOOKED
        r.booked_at = timezone.now() - timedelta(days=30)
        r.save()
        prop = rs.build_proposal(loan, self.opts())
        self.assertTrue(any('another one is allowed from' in b for b in prop['blocks']))
        policy = rs.get_policy()
        policy.max_per_loan = 1
        policy.save()
        prop = rs.build_proposal(loan, self.opts())
        self.assertTrue(any('the policy allows 1' in b for b in prop['blocks']))

    def test_warnings_for_legal_referral(self):
        loan = self.loan()
        LoanCollectionAction.objects.create(loan_request=loan, kind=LoanCollectionAction.KIND_LEGAL,
                                            notes='Sent to legal', recorded_by=self.officer)
        prop = rs.build_proposal(loan, self.opts())
        self.assertIn('The loan has been referred to legal.', prop['warnings'])
        self.assertTrue(prop['ok'])


class LevelTests(_Base):
    def test_levels_by_balance_and_escalation(self):
        policy = rs.get_policy()
        self.assertEqual(rs.level_for(policy, Decimal('40000'), rate_change=False, capitalised=False,
                                      repeat=False), (0, []))
        self.assertEqual(rs.level_for(policy, Decimal('60000'), rate_change=False, capitalised=False,
                                      repeat=False)[0], 1)
        self.assertEqual(rs.level_for(policy, Decimal('900000'), rate_change=False, capitalised=False,
                                      repeat=False)[0], 2)
        idx, why = rs.level_for(policy, Decimal('40000'), rate_change=True, capitalised=False, repeat=True)
        self.assertEqual(idx, 1)
        self.assertEqual(len(why), 2)
        self.assertEqual(rs.level_for(policy, Decimal('900000'), rate_change=True, capitalised=False,
                                      repeat=False)[0], 2)  # capped at the top

    def test_who_can_decide(self):
        loan = self.loan(principal='40000', total='40000')
        r = self.submit(loan)
        self.assertEqual(r.required_role, 'branch_manager')
        self.assertIn('asked for this', rs.decide_problem(self.officer, r))
        r2 = self.submit(self.loan(principal='40000', total='40000'), user=self.bm)
        self.assertIn('loan officer on this loan', rs.decide_problem(self.officer, r2))
        self.assertIn('outside your branch', rs.decide_problem(self.far_bm, r))
        self.assertEqual(rs.decide_problem(self.bm, r), '')
        self.assertEqual(rs.decide_problem(self.far_dm, r), '')  # a higher level can approve anywhere it sees
        self.assertIn('or higher', rs.decide_problem(self.officer2, r))

    def test_district_level_needs_district_manager(self):
        r = self.submit(self.loan(principal='200000', total='200000'), monthly_income=Decimal('90000'))
        self.assertEqual(r.required_role, 'district_manager')
        self.assertIn('or higher', rs.decide_problem(self.bm, r))
        self.assertEqual(rs.decide_problem(self.dm, r), '')
        self.assertIn('outside your branch or district', rs.decide_problem(self.far_dm, r))
        self.assertEqual(rs.decide_problem(self.head, r), '')
        self.assertIn(self.dm, rs.approvers(r))
        self.assertNotIn(self.bm, rs.approvers(r))


class FlowTests(_Base):
    def test_submit_notifies_and_mirrors_old_fields(self):
        r = self.submit(self.loan(principal='40000', total='40000'))
        loan = r.loan_request
        loan.refresh_from_db()
        self.assertEqual(loan.workout_status, LoanRequest.WORKOUT_REQUESTED)
        self.assertEqual(loan.workout_proposed_term_months, r.new_term_months)
        self.assertTrue(LoanNotification.objects.filter(user=self.bm, title__contains='Restructure to decide')
                        .exists())
        self.assertEqual(r.events.first().action, LoanRestructureEvent.ACTION_SUBMITTED)

    def test_return_edit_resubmit_and_reject(self):
        r = self.submit(self.loan(principal='40000', total='40000'))
        with self.assertRaises(ValueError):
            rs.decide(r, self.bm, 'return', '')
        rs.decide(r, self.bm, 'return', 'Add a longer grace period.')
        self.assertEqual(r.status, LoanRestructure.STATUS_RETURNED)
        r = rs.submit(r.loan_request, self.officer, self.opts(grace_months=2), reason='drought',
                      note='Rains failed; two months grace until harvest.', existing=r)
        self.assertEqual(r.status, LoanRestructure.STATUS_SUBMITTED)
        self.assertEqual(r.grace_months, 2)
        rs.decide(r, self.bm, 'reject', 'Income does not support it.')
        r.loan_request.refresh_from_db()
        self.assertEqual(r.loan_request.workout_status, LoanRequest.WORKOUT_REJECTED)

    def test_approve_without_signing_goes_to_finance(self):
        r = self.submit(self.loan(principal='40000', total='40000'))
        rs.decide(r, self.bm, 'approve')
        self.assertIsNone(r.agreement_id)
        self.assertEqual(rs.book_problem(r), '')
        self.assertTrue(LoanNotification.objects.filter(user=self.finance, title__contains='to book').exists())

    def test_addendum_then_booking(self):
        self.signing_on()
        r = self.submit(self.loan(principal='40000', total='40000'))
        rs.decide(r, self.bm, 'approve')
        r.refresh_from_db()
        self.assertEqual(r.agreement.kind, LoanAgreement.KIND_RESTRUCTURE)
        self.assertIn('NEW REPAYMENT SCHEDULE', r.agreement.body_text)
        self.assertIn('not signed', rs.book_problem(r))
        with self.assertRaises(ValueError):
            rs.book(r, self.finance, cbs_reference='RS-REF-1')
        self.assertTrue(rs.can_sign_addendum(self.officer, r.agreement))
        self.assertFalse(rs.can_sign_addendum(self.far_bm, r.agreement))
        LoanAgreement.objects.filter(pk=r.agreement_id).update(status=LoanAgreement.STATUS_SIGNED)
        r.refresh_from_db()
        rs.addendum_signed_hook(r.agreement)
        self.assertTrue(LoanNotification.objects.filter(user=self.finance, title__contains='to book').exists())
        self.assertEqual(rs.book_problem(r), '')

    def test_addendum_does_not_count_as_loan_agreement(self):
        from loans.agreement_signing import agreements_satisfied

        self.signing_on()
        r = self.submit(self.loan(principal='40000', total='40000'))
        rs.decide(r, self.bm, 'approve')
        LoanAgreement.objects.filter(pk=r.agreement_id).update(status=LoanAgreement.STATUS_SIGNED)
        self.assertFalse(agreements_satisfied(r.loan_request))

    def test_booking_makes_it_live(self):
        r = self.submit(self.loan(principal='40000', total='40000', arrears_status='dpd_30'))
        rs.decide(r, self.bm, 'approve')
        with self.assertRaises(ValueError):
            rs.book(r, self.officer, cbs_reference='RS-REF-1')  # not Finance
        with self.assertRaises(ValueError):
            rs.book(r, self.finance, cbs_reference='')
        rs.book(r, self.finance, cbs_reference='RS-REF-1')
        loan = LoanRequest.objects.get(pk=r.loan_request_id)
        self.assertEqual(r.status, LoanRestructure.STATUS_BOOKED)
        self.assertEqual(loan.workout_status, LoanRequest.WORKOUT_APPROVED)
        self.assertIsNotNone(loan.workout_decided_at)
        self.assertEqual(loan.arrears_status, LoanRequest.ARREARS_CURRENT)
        self.assertTrue(LoanArrearsEvent.objects.filter(loan_request=loan, to_status='current').exists())
        entries = list(AppraisalAmortizationEntry.objects.filter(appraisal__loan_request=loan)
                       .order_by('period_number'))
        self.assertEqual(len(entries), len(r.new_schedule))
        self.assertEqual(entries[-1].payment_date, r.new_maturity)
        cls = LoanClassification.objects.get(loan_request=loan)
        self.assertIn('Rescheduled on', cls.reason)
        self.assertIn(cls.loan_class, ('substandard', 'doubtful', 'loss'))

    def test_open_request_after_booking_keeps_rescheduled_flag(self):
        loan = self.loan(principal='40000', total='40000')
        r = self.submit(loan)
        rs.decide(r, self.bm, 'approve')
        rs.book(r, self.finance, cbs_reference='RS-REF-1')
        r.booked_at = timezone.now() - timedelta(days=400)
        r.save()
        LoanRestructure.objects.create(loan_request=loan, status=LoanRestructure.STATUS_SUBMITTED, number=2,
                                       note='Second request')
        rs.sync_loan(loan)
        loan.refresh_from_db()
        self.assertEqual(loan.workout_status, LoanRequest.WORKOUT_APPROVED)

    def test_withdraw_voids_addendum(self):
        self.signing_on()
        r = self.submit(self.loan(principal='40000', total='40000'))
        rs.decide(r, self.bm, 'approve')
        with self.assertRaises(ValueError):
            rs.withdraw(r, self.far_bm)
        rs.withdraw(r, self.officer, 'Borrower paid the arrears.')
        r.refresh_from_db()
        self.assertEqual(r.status, LoanRestructure.STATUS_WITHDRAWN)
        self.assertEqual(r.agreement.status, LoanAgreement.STATUS_VOID)
        r.loan_request.refresh_from_db()
        self.assertEqual(r.loan_request.workout_status, LoanRequest.WORKOUT_NONE)

    def test_old_requests_copied_by_migration(self):
        mig = importlib.import_module('loans.migrations.0120_restructuring')
        a = self.loan(workout_status='requested', workout_note='Old ask', workout_proposed_term_months=8)
        b = self.loan(workout_status='approved', workout_decided_at=timezone.now(), workout_decided_by=self.head)
        LoanRestructure.objects.all().delete()
        mig.copy_old_requests(django_apps, None)
        ra = LoanRestructure.objects.get(loan_request=a)
        rb = LoanRestructure.objects.get(loan_request=b)
        self.assertEqual((ra.status, ra.imported, ra.new_term_months), ('returned', True, 8))
        self.assertEqual(rb.status, 'booked')
        self.assertEqual(rb.decided_by, self.head)


class ResultsDigestTests(_Base):
    def _booked(self, days_ago):
        r = self.submit(self.loan(principal='40000', total='40000'))
        rs.decide(r, self.bm, 'approve')
        rs.book(r, self.finance, cbs_reference='RS-REF')
        r.booked_at = timezone.now() - timedelta(days=days_ago)
        r.save()
        return r

    def test_results(self):
        good = self._booked(200)
        bad = self._booked(200)
        CbsLoanSnapshot.objects.create(batch=self.batch, loan_request=bad.loan_request, account_number='A',
                                       as_of_date=self.today - timedelta(days=150), days_past_due=40)
        res = rs.results(self.head, date_from=self.today - timedelta(days=365), date_to=self.today)
        self.assertEqual(res['n'], 2)
        self.assertEqual(res['behind'], 1)
        t3 = res['totals'][3]
        self.assertEqual((t3['reached'], t3['current']), (2, 1))
        self.assertIsNone(next(x for x in res['rows'] if x['r'] == good)['horizons'][12])

    def test_digest(self):
        r = self.submit(self.loan(principal='40000', total='40000'))
        self.assertEqual(rs.digest_summary(self.bm)['to_decide'], 1)
        self.assertIsNone(rs.digest_summary(self.officer2))
        rs.decide(r, self.bm, 'approve')
        self.assertEqual(rs.digest_summary(self.finance)['to_book'], 1)
        from loans.daily_digest import build_digest
        d = build_digest(self.finance)
        self.assertTrue(any('Restructuring' in line for line in d.lines()))


class PageTests(_Base):
    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def test_request_preview_submit_and_detail(self):
        loan = self.loan(principal='40000', total='40000')
        c = self.client_for(self.officer)
        self.assertContains(c.get(reverse('collections_loan', args=[loan.pk])), 'Propose a restructure')
        url = reverse('restructure_new', args=[loan.pk])
        self.assertEqual(c.get(url).status_code, 200)
        form = {'extend_months': '6', 'monthly_income': '30000', 'monthly_expenses': '10000',
                'effective_date': self.today.isoformat(), 'reason': 'drought',
                'note': 'Rains failed this season; harvest is half of normal.'}
        resp = c.post(url, {**form, 'action': 'preview'})
        self.assertContains(resp, 'New schedule')
        self.assertContains(resp, 'Branch Manager')
        self.assertEqual(LoanRestructure.objects.count(), 0)
        resp = c.post(url, {**form, 'action': 'submit'})
        r = LoanRestructure.objects.get()
        self.assertRedirects(resp, reverse('restructure_detail', args=[r.pk]), fetch_redirect_response=False)
        self.assertContains(c.get(reverse('restructure_detail', args=[r.pk])), 'someone else must decide')
        bm = self.client_for(self.bm)
        self.assertContains(bm.get(reverse('restructure_detail', args=[r.pk])), 'Approve')
        bm.post(reverse('restructure_decide', args=[r.pk]), {'action': 'approve'})
        r.refresh_from_db()
        self.assertEqual(r.status, LoanRestructure.STATUS_APPROVED)
        fin = self.client_for(self.finance)
        self.assertContains(fin.get(reverse('restructure_register') + '?status=to_book'), loan.loan_request_id)
        for fmt in ('xlsx', 'pdf'):
            self.assertEqual(fin.get(reverse('restructure_schedule', args=[r.pk, fmt])).status_code, 200)
        fin.post(reverse('restructure_book', args=[r.pk]), {'cbs_reference': 'CBS-77'})
        r.refresh_from_db()
        self.assertEqual(r.status, LoanRestructure.STATUS_BOOKED)

    def test_addendum_sign_page_after_disbursement(self):
        self.signing_on()
        r = self.submit(self.loan(principal='40000', total='40000'))
        rs.decide(r, self.bm, 'approve')
        r.refresh_from_db()
        url = reverse('post_approval_agreement_sign', args=[r.loan_request_id, r.agreement_id])
        resp = self.client_for(self.officer).get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'Restructure #{r.number}')
        self.assertEqual(self.client_for(self.far_bm).get(url).status_code, 302)

    def test_old_workout_form_redirects(self):
        loan = self.loan()
        c = self.client_for(self.officer)
        resp = c.post(reverse('collections_workout', args=[loan.pk]), {'action': 'request', 'workout_note': 'x' * 12})
        self.assertRedirects(resp, reverse('restructure_new', args=[loan.pk]), fetch_redirect_response=False)

    def test_register_results_policy_and_scope(self):
        r = self.submit(self.loan(principal='40000', total='40000'))
        head = self.client_for(self.head)
        self.assertContains(head.get(reverse('restructure_register')), r.loan_request.loan_request_id)
        self.assertEqual(head.get(reverse('restructure_register') + '?format=xlsx').status_code, 200)
        self.assertEqual(head.get(reverse('restructure_results')).status_code, 200)
        self.assertNotContains(self.client_for(self.far_bm).get(reverse('restructure_register')),
                               r.loan_request.loan_request_id)
        self.assertEqual(self.client_for(self.far_bm).get(reverse('restructure_detail', args=[r.pk])).status_code,
                         404)
        resp = head.post(reverse('restructure_policy'), {
            'enabled': '1', 'max_per_loan': '3', 'min_months_between': '4', 'max_extension_months': '18',
            'max_grace_months': '2', 'max_installment_percent': '60', 'outcome_days_past_due': '30',
            'tier_up_to_0': '100000', 'tier_role_0': 'branch_manager', 'tier_role_1': 'credit_head',
            'escalate_rate_change': '1'})
        self.assertRedirects(resp, reverse('restructure_policy'), fetch_redirect_response=False)
        policy = rs.get_policy()
        self.assertEqual(policy.max_extension_months, 18)
        self.assertEqual(policy.tiers, [{'up_to': 100000.0, 'role': 'branch_manager'},
                                        {'up_to': None, 'role': 'credit_head'}])
        self.assertFalse(policy.escalate_repeat)
        self.assertEqual(self.client_for(self.officer).get(reverse('restructure_policy')).status_code, 302)

    def test_nav_link(self):
        self.assertContains(self.client_for(self.bm).get(reverse('collections_desk')), 'Restructuring')
