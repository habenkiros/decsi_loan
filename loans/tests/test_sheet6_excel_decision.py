"""Sheet 6 Excel four-factor decision (qualitative, financial, E&S, collateral)."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from loans import excel_decision as xd
from loans.appraisal_scorecard import evaluate_analysis_gates
from loans.models import AppraisalESChecklistItem, LoanRequestBasicInfo
from loans.tests import test_appraisal_lock as lock_tests


class Sheet6ExcelDecisionTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('18'),
            repayment_frequency='Monthly', interest_basis='Declining',
        )
        a = self.appraisal
        # A passing appraisal; each test spoils one factor.
        a.qualitative_total_score = Decimal('87')
        a.qualitative_passed = True
        a.ratio_acid_test = Decimal('1.34')
        a.ratio_debt_equity = Decimal('0.5')
        a.dscr_annual = Decimal('5')
        a.monthly_business_income = Decimal('100000')
        a.monthly_business_expenses = Decimal('83000')
        a.net_monthly_cashflow = Decimal('17000')
        a.cf_annual_debt_service = Decimal('40000')
        a.collateral_total_value = Decimal('200000')
        a.save()

    def _es(self, answers):
        for i, (key, answer) in enumerate(answers.items()):
            AppraisalESChecklistItem.objects.create(
                appraisal=self.appraisal, section_key='s', section_label='S', item_key=key,
                question_text=key, response_yes_no=answer, display_order=i,
            )

    def _all_desired(self):
        answers = {k: 'yes' for k in xd.ES_DESIRED_YES}
        answers.update({k: 'no' for k in xd.ES_DESIRED_NO})
        return answers

    def _factor(self, result, key):
        return next(f for f in result['factors'] if f['key'] == key)

    def test_financial_score_matches_the_excel_sample(self):
        # Excel sample: acid 10, D/E 10, DSR 25, operating 35, months 15, margin 3.5 = 98.5 -> 0.93575
        fin = xd.financial_assessment(self.appraisal)
        earned = {r['key']: r['earned'] for r in fin['rows']}
        self.assertEqual(earned, {
            'acid_test': Decimal('10'), 'debt_equity': Decimal('10'), 'dsr_aggregate': Decimal('25'),
            'dsr_operating': Decimal('35'), 'negative_months': Decimal('15'), 'net_margin': Decimal('3.5'),
        })
        result = xd.build_excel_decision(self.appraisal, self.basic)
        self.assertEqual(self._factor(result, 'financial')['actual'], Decimal('0.9358'))
        self.assertTrue(self._factor(result, 'financial')['ok'])

    def test_bands(self):
        self.assertEqual(xd._band_dsr(Decimal('1.3')), Decimal('17.5'))
        self.assertEqual(xd._band_dsr(Decimal('1.21')), Decimal('10'))
        self.assertEqual(xd._band_dsr(Decimal('1.2')), Decimal('0'))
        self.assertEqual(xd._band_operating(Decimal('1.15')), Decimal('28'))
        self.assertEqual(xd._band_negative_months(3), Decimal('10.5'))
        self.assertEqual(xd._band_margin(Decimal('0.2')), Decimal('4'))
        self.assertEqual(xd._band_acid(Decimal('0.75')), Decimal('5'))
        self.assertEqual(xd._band_debt_equity(Decimal('2.1')), Decimal('0'))

    def test_negative_months_come_from_the_grid(self):
        self.appraisal.monthly_cashflow_grid = [
            {'month': m, 'net': '-10' if m <= 4 else '50'} for m in range(1, 13)
        ]
        self.appraisal.save()
        row = next(r for r in xd.financial_assessment(self.appraisal)['rows'] if r['key'] == 'negative_months')
        self.assertEqual(row['value'], Decimal('4'))
        self.assertEqual(row['earned'], Decimal('0'))

    def test_missing_sheet3_figures_score_zero_and_are_named(self):
        self.appraisal.ratio_acid_test = None
        self.appraisal.dscr_annual = None
        self.appraisal.save()
        result = xd.build_excel_decision(self.appraisal, self.basic)
        fin = self._factor(result, 'financial')
        self.assertEqual(fin['actual'], Decimal('0.6032'))  # 63.5 x 0.95 = 0.60325, half-even
        self.assertFalse(fin['ok'])
        self.assertIn('Acid test', fin['remark'])

    def test_all_pass_gives_accept(self):
        result = xd.build_excel_decision(self.appraisal, self.basic)
        self.assertEqual(result['decision'], xd.ACCEPT)
        es = self._factor(result, 'es')
        self.assertFalse(es['required'])  # 100,000 is not above 200,000
        self.assertTrue(es['ok'])

    def test_qualitative_needs_about_79_after_confidence(self):
        self.appraisal.qualitative_total_score = Decimal('78')
        self.appraisal.save()
        result = xd.build_excel_decision(self.appraisal, self.basic)
        qual = self._factor(result, 'qualitative')
        self.assertEqual(qual['actual'], Decimal('0.7410'))
        self.assertFalse(qual['ok'])
        self.assertEqual(result['decision'], xd.REJECT)
        self.assertIn('about 79', qual['remark'])

    def test_failed_sheet2_fails_qualitative_even_with_a_high_score(self):
        self.appraisal.qualitative_passed = False
        self.appraisal.save()
        qual = self._factor(xd.build_excel_decision(self.appraisal, self.basic), 'qualitative')
        self.assertFalse(qual['ok'])

    def test_es_required_above_200000(self):
        self.loan.amount_requested = Decimal('250000')
        self.loan.save(update_fields=['amount_requested'])
        self.appraisal.collateral_total_value = Decimal('500000')
        self.appraisal.save()
        self._es(self._all_desired())
        result = xd.build_excel_decision(self.appraisal, self.basic)
        es = self._factor(result, 'es')
        self.assertTrue(es['required'])
        self.assertEqual(es['actual'], Decimal('1.0000'))
        self.assertEqual(es['detail']['recommendation'], xd.ES_PASS)
        self.assertEqual(result['decision'], xd.ACCEPT)

        # Two of four desired-Yes questions answered No: 50% -> below the 0.6 norm.
        AppraisalESChecklistItem.objects.filter(item_key__in=xd.ES_DESIRED_YES[:2]).update(response_yes_no='no')
        es = self._factor(xd.build_excel_decision(self.appraisal, self.basic), 'es')
        self.assertEqual(es['actual'], Decimal('0.5000'))
        self.assertFalse(es['ok'])
        self.assertEqual(es['detail']['recommendation'], xd.ES_REJECT)

    def test_es_unanswered_or_officer_reject_fails(self):
        self.loan.amount_requested = Decimal('250000')
        self.loan.save(update_fields=['amount_requested'])
        es = self._factor(xd.build_excel_decision(self.appraisal, self.basic), 'es')
        self.assertFalse(es['ok'])
        self.assertIn('not answered', es['remark'])
        self._es(self._all_desired())
        self.appraisal.es_eligibility_decision = self.appraisal.ES_ELIGIBILITY_REJECT
        self.appraisal.save()
        es = self._factor(xd.build_excel_decision(self.appraisal, self.basic), 'es')
        self.assertFalse(es['ok'])

    def test_collateral_coverage_is_against_loan_plus_interest(self):
        self.appraisal.collateral_total_value = Decimal('85000')  # 85% of the loan alone
        self.appraisal.save()
        col = self._factor(xd.build_excel_decision(self.appraisal, self.basic), 'collateral')
        self.assertGreater(col['total_due'], Decimal('109000'))  # 100,000 + about 9,800 interest
        self.assertLess(col['actual'], Decimal('0.8'))
        self.assertFalse(col['ok'])

        self.appraisal.excel_collateral_consideration = xd.COLLATERAL_WITHOUT
        self.appraisal.save()
        col = self._factor(xd.build_excel_decision(self.appraisal, self.basic), 'collateral')
        self.assertTrue(col['ok'])
        self.assertFalse(col['required'])

    def test_snapshot_and_gate_warning(self):
        self.appraisal.collateral_total_value = Decimal('0')
        self.appraisal.save()
        xd.persist_excel_decision(self.appraisal, self.basic)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.excel_decision['decision'], xd.REJECT)
        self.assertIsInstance(self.appraisal.excel_decision['factors'][0]['actual'], float)
        _blocks, warnings = evaluate_analysis_gates(self.appraisal, self.basic)
        self.assertTrue(any('Excel decision (Sheet 6) is REJECT' in w and 'coverage' in w for w in warnings))

    def _client(self):
        c = Client()
        c.force_login(self.officer)
        return c

    def test_sheet6_shows_the_panel(self):
        resp = self._client().get(reverse('loan_appraisal_step', args=[self.loan.id, 6]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Proposed credit decision (Excel Sheet 6)')
        self.assertContains(resp, 'name="excel_collateral_consideration"')
        self.assertContains(resp, 'Key financial indicators')

    def test_corporate_has_no_excel_panel(self):
        self.appraisal.appraisal_mode = 'corporate'
        self.appraisal.save(update_fields=['appraisal_mode'])
        self.loan.category.appraisal_mode = 'corporate'
        self.loan.category.save(update_fields=['appraisal_mode'])
        resp = self._client().get(reverse('loan_appraisal_step', args=[self.loan.id, 6]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'Proposed credit decision (Excel Sheet 6)')
