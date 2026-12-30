"""Early warning: each signal, bands, refresh hooks, action deadlines, scoping, results, digest, pages."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans import early_warning as ew
from loans.collateral_kind import KIND_BUILDING
from loans.models import (
    AppraisalAmortizationEntry, AppraisalCondition, Branch, CbsImportBatch, CbsLoanPosition, CbsLoanSnapshot,
    CollateralType, District, EarlyWarning, EarlyWarningEvent, LoanAppraisal, LoanArrearsEvent, LoanCategory,
    LoanClassEvent, LoanCollectionAction, LoanGuarantor, LoanMonitoringVisit, LoanNotification, LoanRequest,
    LoanRequestBasicInfo, PromiseToPay,
)

User = get_user_model()


class _Base(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.district = District.objects.create(name='EW Dist')
        self.branch = Branch.objects.create(name='EW Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='EW Other', district=self.district)
        self.category = LoanCategory.objects.create(name='EW Trade')
        self.coll = CollateralType.objects.create(name='EW Building', kind=KIND_BUILDING)
        mk = lambda name, role, **kw: User.objects.create_user(  # noqa: E731
            username=name, password='pass', phone_number=f'09{abs(hash(name)) % 10**8:08d}', role=role, **kw)
        self.officer = mk('ew_lo', 'loan_officer', branch=self.branch)
        self.officer2 = mk('ew_lo2', 'loan_officer', branch=self.branch)
        self.bm = mk('ew_bm', 'branch_manager', branch=self.branch)
        self.risk = mk('ew_risk', 'risk_compliance')
        self.batch = CbsImportBatch.objects.create(original_name='x.csv', status=CbsImportBatch.STATUS_APPLIED)
        self.n = 0
        policy = ew.get_policy()
        policy.points = {**policy.points, 'visit_overdue': 0}  # most tests ignore visits
        policy.save()

    def loan(self, *, days=0, last_paid=None, last_amount=None, schedule=True, cbs=True, **kw):
        self.n += 1
        defaults = dict(
            loan_request_id=f'EW-{self.n}', applicant_name=f'Customer {self.n}', phone_number=f'09150{self.n:05d}',
            category=self.category, collateral=self.coll, amount_requested=Decimal('120000'), reason='Stock',
            branch=self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=120))
        defaults.update(kw)
        loan = LoanRequest.objects.create(**defaults)
        appraisal = LoanAppraisal.objects.create(loan_request=loan, created_by=self.officer,
                                                 amount_approved=Decimal('120000'))
        if schedule:
            for i in range(1, 13):
                AppraisalAmortizationEntry.objects.create(
                    appraisal=appraisal, period_number=i, payment_amount=Decimal('11000'),
                    payment_date=self.today - timedelta(days=90) + timedelta(days=30 * (i - 1)))
        if cbs:
            CbsLoanPosition.objects.create(
                loan_request=loan, as_of_date=self.today, total_outstanding=Decimal('90000'), days_past_due=days,
                last_payment_date=self.today - timedelta(days=1) if last_paid is None else last_paid,
                last_payment_amount=Decimal('11000') if last_amount is None else last_amount)
        return LoanRequest.objects.get(pk=loan.pk)

    def codes(self, loan, **kw):
        return {s['code'] for s in ew.evaluate(LoanRequest.objects.get(pk=loan.pk), **kw)['signals']}

    def snap(self, loan, on, *, dpd=0, paid=None):
        CbsLoanSnapshot.objects.create(batch=self.batch, loan_request=loan, account_number='A', as_of_date=on,
                                       days_past_due=dpd, last_payment_date=paid)


class SignalTests(_Base):
    def test_clean_loan_has_no_signals(self):
        self.assertEqual(self.codes(self.loan()), set())

    def test_short_payment(self):
        self.assertIn('short_payment', self.codes(self.loan(last_amount=Decimal('8000'))))
        self.assertNotIn('short_payment', self.codes(self.loan(last_amount=Decimal('9000'))))

    def test_no_payment_since_due(self):
        loan = self.loan(last_paid=self.today - timedelta(days=45))
        self.assertIn('no_payment_since_due', self.codes(loan))

    def test_later_payments(self):
        loan = self.loan()
        first_due = self.today - timedelta(days=90)
        for i, late in enumerate((1, 4, 9)):
            paid = first_due + timedelta(days=30 * i + late)
            self.snap(loan, paid, paid=paid)
        self.assertIn('later_payments', self.codes(loan))
        loan2 = self.loan()
        for i, late in enumerate((5, 2, 3)):
            paid = first_due + timedelta(days=30 * i + late)
            self.snap(loan2, paid, paid=paid)
        self.assertNotIn('later_payments', self.codes(loan2))

    def test_recent_late(self):
        loan = self.loan()
        self.snap(loan, self.today - timedelta(days=20), dpd=12)
        self.assertIn('recent_late', self.codes(loan))
        loan2 = self.loan()
        self.snap(loan2, self.today - timedelta(days=200), dpd=12)
        self.assertNotIn('recent_late', self.codes(loan2))

    def test_hub_record_without_cbs(self):
        loan = self.loan(cbs=False, arrears_status='dpd_30')
        result = ew.evaluate(loan)
        self.assertIn('recent_late', {s['code'] for s in result['signals']})
        self.assertIn('short_payment', {s['code'] for s in result['skipped']})

    def test_visits(self):
        policy = ew.get_policy()
        policy.points = {**policy.points, 'visit_overdue': 10}
        policy.save()
        loan = self.loan()
        self.assertIn('visit_overdue', self.codes(loan))  # none since disbursement 120 days ago
        LoanMonitoringVisit.objects.create(loan_request=loan, visited_at=self.today - timedelta(days=5),
                                           notes='Shop open', recorded_by=self.officer)
        self.assertNotIn('visit_overdue', self.codes(loan))
        LoanMonitoringVisit.objects.create(loan_request=loan, visited_at=self.today, notes='Closed',
                                           problems_found=True, problem_note='Shop closed', recorded_by=self.officer)
        result = ew.evaluate(loan)
        problem = [s for s in result['signals'] if s['code'] == 'visit_problems'][0]
        self.assertIn('Shop closed', problem['detail'])

    def test_covenant(self):
        loan = self.loan()
        AppraisalCondition.objects.create(appraisal=loan.appraisal, condition_type=AppraisalCondition.TYPE_COVENANT,
                                          description='Quarterly sales report', due_date=self.today - timedelta(days=3))
        self.assertIn('covenant_overdue', self.codes(loan))
        AppraisalCondition.objects.filter(appraisal=loan.appraisal).update(fulfilled=True)
        self.assertNotIn('covenant_overdue', self.codes(loan))

    def test_collateral_down(self):
        from collateral.aftercare import Asset
        loan = self.loan()
        assets = [Asset(asset_type='building', asset_id=1, label='Shop', original_value=Decimal('200000'),
                        current_value=Decimal('150000'), valued_on=self.today)]
        with mock.patch('collateral.aftercare.current_assets', return_value=assets):
            self.assertIn('collateral_down', self.codes(loan))
        assets[0].current_value = Decimal('180000')
        with mock.patch('collateral.aftercare.current_assets', return_value=assets):
            self.assertNotIn('collateral_down', self.codes(loan))

    def test_broken_promise(self):
        loan = self.loan()
        PromiseToPay.objects.create(loan_request=loan, amount=Decimal('5000'), status=PromiseToPay.STATUS_BROKEN,
                                    promised_date=self.today - timedelta(days=30))
        self.assertIn('broken_promise', self.codes(loan))

    def test_related_and_guarantor_overdue(self):
        loan = self.loan(customer_number='C-1')
        self.loan(customer_number='C-1', days=45)
        self.assertIn('related_overdue', self.codes(loan))
        loan2 = self.loan(customer_number='C-2')
        LoanGuarantor.objects.create(loan_request=loan2, full_name='Guarantor G', phone_number='0911000000',
                                     customer_number='C-9')
        self.assertNotIn('related_overdue', self.codes(loan2))
        self.loan(customer_number='C-9', days=60)
        result = ew.evaluate(LoanRequest.objects.get(pk=loan2.pk))
        detail = [s for s in result['signals'] if s['code'] == 'related_overdue'][0]['detail']
        self.assertIn('Guarantor G', detail)

    def test_peer_deterioration(self):
        loans = [self.loan() for _ in range(5)]
        for loan in loans:
            LoanRequestBasicInfo.objects.create(loan_request=loan, economic_sector='Trade')
        LoanClassEvent.objects.create(loan_request=loans[1], on_date=self.today - timedelta(days=10),
                                      from_class='pass', to_class='substandard', days_past_due=95)
        self.assertIn('peer_deterioration', self.codes(loans[0]))
        policy = ew.get_policy()
        policy.peer_share_percent = 30
        policy.save()
        self.assertNotIn('peer_deterioration', self.codes(loans[0]))


class BandTests(_Base):
    def test_band_edges(self):
        p = ew.get_policy()
        self.assertEqual([p.band_for(s) for s in (0, 19, 20, 39, 40, 59, 60, 200)],
                         ['', '', 'watch', 'watch', 'concern', 'concern', 'high', 'high'])

    def test_band_history_and_action_deadline(self):
        loan = self.loan(last_amount=Decimal('5000'))           # short payment 25 → Watch
        row = ew.refresh(loan)
        self.assertEqual(row.band, 'watch')
        self.assertEqual(row.action_due, self.today + timedelta(days=7))
        PromiseToPay.objects.create(loan_request=loan, amount=Decimal('1'), status=PromiseToPay.STATUS_BROKEN,
                                    promised_date=self.today)  # +20 → 45 Concern
        row = ew.refresh(self.fresh(loan))
        self.assertEqual(row.band, 'concern')
        self.assertEqual(row.action_due, self.today + timedelta(days=5))
        ew.record_action(self.fresh(loan), self.officer, kind='visit', notes='Visited, stock low')
        row = EarlyWarning.objects.get(loan_request=loan)
        self.assertIsNone(row.action_due)
        self.assertEqual(list(EarlyWarningEvent.objects.filter(loan_request=loan).order_by('id')
                              .values_list('from_band', 'to_band')), [('', 'watch'), ('watch', 'concern')])
        with self.assertRaises(ValueError):
            ew.record_action(self.fresh(loan), self.officer, kind='legal_referral', notes='nope nope')

    def test_overdue_action(self):
        loan = self.loan(last_amount=Decimal('5000'))
        ew.refresh(loan, today=self.today - timedelta(days=10))
        row = ew.refresh(self.fresh(loan))
        self.assertTrue(row.action_overdue)

    def test_leaves_when_30_days_overdue(self):
        loan = self.loan(last_amount=Decimal('5000'))
        ew.refresh(loan)
        CbsLoanPosition.objects.filter(loan_request=loan).update(days_past_due=35)
        ew.refresh_all()
        self.assertFalse(EarlyWarning.objects.filter(loan_request=loan).exists())
        self.assertEqual(EarlyWarningEvent.objects.filter(loan_request=loan).first().to_band, '')

    def test_refresh_after_cbs_file_and_visit(self):
        from loans import cbs_import as ci
        loan = self.loan(cbs_loan_account='01LD9')
        CbsLoanPosition.objects.filter(loan_request=loan).delete()
        text = ('account_number,as_of_date,total_outstanding,days_past_due,last_payment_date,last_payment_amount,'
                f'status\n01LD9,{self.today},90000,0,{self.today - timedelta(days=1)},4000,active\n')
        batch = ci.create_batch(text.encode(), 'c.csv', self.risk, as_of=self.today)
        ci.apply_batch(batch, self.risk)
        self.assertEqual(EarlyWarning.objects.get(loan_request=loan).band, 'watch')
        c = Client()
        c.force_login(self.officer)
        c.post(reverse('monitoring_add_visit', args=[loan.pk]),
               {'notes': 'Business slow', 'problems_found': '1', 'problem_note': 'Stock low'})
        self.assertIn('visit_problems', {s['code'] for s in EarlyWarning.objects.get(loan_request=loan).signals})

    def fresh(self, loan):
        return LoanRequest.objects.get(pk=loan.pk)


class ResultsAndDigestTests(_Base):
    def test_results(self):
        start = self.today - timedelta(days=200)
        bad = self.loan(disbursed_at=timezone.now() - timedelta(days=400))
        good = self.loan(disbursed_at=timezone.now() - timedelta(days=400))
        never = self.loan(disbursed_at=timezone.now() - timedelta(days=400))
        EarlyWarningEvent.objects.create(loan_request=bad, on_date=start, from_band='', to_band='high', score=70,
                                         signals=['short_payment', 'broken_promise'])
        EarlyWarningEvent.objects.create(loan_request=good, on_date=start, from_band='', to_band='watch', score=25,
                                         signals=['short_payment'])
        self.snap(bad, start + timedelta(days=40), dpd=35)
        LoanArrearsEvent.objects.create(loan_request=never, from_status='current', to_status='npl',
                                        changed_at=timezone.now() - timedelta(days=190))
        act = LoanCollectionAction.objects.create(loan_request=good, kind='call', notes='Called')
        LoanCollectionAction.objects.filter(pk=act.pk).update(
            created_at=timezone.now() - timedelta(days=199))
        r = ew.results(self.risk, date_from=start - timedelta(days=1), date_to=start + timedelta(days=1))
        self.assertEqual((r['flagged'], r['flagged_bad']), (2, 1))
        self.assertEqual(r['flagged_rate'], 50.0)
        bands = {b['band']: b for b in r['bands']}
        self.assertEqual((bands['high']['loans'], bands['high']['bad']), (1, 1))
        self.assertEqual((bands['watch']['loans'], bands['watch']['bad']), (1, 0))
        sig = {s['code']: s for s in r['signals']}
        self.assertEqual((sig['short_payment']['loans'], sig['short_payment']['bad']), (2, 1))
        self.assertEqual(r['unflagged_bad'], 1)
        self.assertEqual(r['responded'], 1)
        self.assertTrue(r['complete'])
        from openpyxl import load_workbook
        self.assertEqual(load_workbook(ew.results_workbook(r, 'All')).sheetnames, ['Summary', 'By signal'])

    def test_digest(self):
        loan = self.loan()
        EarlyWarning.objects.create(loan_request=loan, score=70, band='high', action_due=self.today - timedelta(days=1))
        EarlyWarningEvent.objects.create(loan_request=loan, on_date=self.today - timedelta(days=1), from_band='concern',
                                         to_band='high', score=70)
        got = ew.digest_summary(self.officer, today=self.today)
        self.assertEqual(got['new_high'][0]['loan'], loan.loan_request_id)
        self.assertEqual(got['overdue'], 1)
        self.assertIsNone(ew.digest_summary(self.officer2, today=self.today))  # not their loan
        self.assertEqual(ew.digest_summary(self.risk, today=self.today), {'area_high': 1})
        from loans.daily_digest import build_digest
        d = build_digest(self.bm, today=self.today)
        self.assertTrue(any('Early warning' in line for line in d.lines()))


class PageTests(_Base):
    def setUp(self):
        super().setUp()
        self.mine = self.loan(last_amount=Decimal('1000'))                     # Watch
        self.other = self.loan(last_amount=Decimal('1000'), assigned_loan_officer=self.officer2)
        self.far = self.loan(last_amount=Decimal('1000'), branch=self.other_branch)
        for loan in (self.mine, self.other, self.far):
            PromiseToPay.objects.create(loan_request=loan, amount=Decimal('1'), status=PromiseToPay.STATUS_BROKEN,
                                        promised_date=self.today)
            LoanMonitoringVisit.objects.create(loan_request=loan, visited_at=self.today, notes='Closed',
                                               problems_found=True, recorded_by=self.officer)  # 25+20+25 = High
        ew.refresh_all()

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def test_scoping(self):
        r = self.client_for(self.officer).get(reverse('early_warning_list'))
        self.assertContains(r, self.mine.loan_request_id)
        self.assertNotContains(r, self.other.loan_request_id)
        r = self.client_for(self.bm).get(reverse('early_warning_list') + '?band=high')
        self.assertContains(r, self.mine.loan_request_id)
        self.assertContains(r, self.other.loan_request_id)
        self.assertNotContains(r, self.far.loan_request_id)
        r = self.client_for(self.risk).get(reverse('early_warning_list') + '?signal=visit_problems')
        self.assertContains(r, self.far.loan_request_id)

    def test_actions_from_pages(self):
        c = self.client_for(self.officer)
        r = c.post(reverse('early_warning_record', args=[self.mine.pk]),
                   {'kind': 'call', 'result': 'reached', 'notes': 'Customer says sales slow', 'next': 'list'})
        self.assertRedirects(r, reverse('early_warning_list'))
        self.assertEqual(LoanCollectionAction.objects.filter(loan_request=self.mine).count(), 1)
        c.post(reverse('early_warning_record', args=[self.other.pk]), {'kind': 'call', 'notes': 'not my loan'})
        self.assertEqual(LoanCollectionAction.objects.filter(loan_request=self.other).count(), 0)
        c.post(reverse('early_warning_watchlist', args=[self.mine.pk]))
        self.assertTrue(LoanRequest.objects.get(pk=self.mine.pk).watchlist)
        c.post(reverse('early_warning_ask_downgrade', args=[self.mine.pk]), {'note': 'Shop closed for weeks'})
        self.assertTrue(LoanNotification.objects.filter(user=self.risk, loan_request=self.mine).exists())
        page = c.get(reverse('monitoring_loan', args=[self.mine.pk]))
        self.assertContains(page, 'Early warning')
        self.assertContains(page, 'Ask Risk for a downgrade')

    def test_results_and_policy_pages(self):
        self.assertEqual(self.client_for(self.bm).get(reverse('early_warning_results')).status_code, 200)
        self.assertEqual(self.client_for(self.bm).get(reverse('early_warning_policy')).status_code, 302)
        c = self.client_for(self.risk)
        data = {name: getattr(ew.get_policy(), name) for name in (
            'watch_from', 'concern_from', 'high_from', 'short_payment_percent', 'recent_late_days', 'visit_every_days',
            'collateral_drop_percent', 'promise_months', 'related_days_past_due', 'peer_share_percent', 'peer_days',
            'peer_min_loans', 'action_days_watch', 'action_days_concern', 'action_days_high', 'outcome_days',
            'outcome_days_past_due')}
        data.update({f'points_{code}': 10 for code, _ in ew.SIGNALS})
        data.update({'enabled': '1', 'concern_from': 10})
        c.post(reverse('early_warning_policy'), data)
        self.assertEqual(ew.get_policy().concern_from, 40)  # rejected: Watch < Concern < High
        data['concern_from'] = 45
        data['points_short_payment'] = 30
        c.post(reverse('early_warning_policy'), data)
        p = ew.get_policy()
        self.assertEqual((p.concern_from, p.points_for('short_payment')), (45, 30))
