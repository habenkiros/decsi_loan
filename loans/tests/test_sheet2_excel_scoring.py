"""Sheet 2 scores as in the Excel appraisal workbook (points, credit history, justification, > 75)."""

import importlib
from decimal import Decimal

from django.apps import apps as django_apps
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans.appraisal_scorecard import evaluate_analysis_gates
from loans.models import (
    CORPORATE_QUALITATIVE_FACTOR_KEYS,
    QUALITATIVE_FACTOR_KEYS,
    QUALITATIVE_RATING_CHOICES_BY_FACTOR,
    AppraisalCreditHistoryEntry as Entry,
    AppraisalQualitativeFactor,
)
from loans.qualitative_scoring import (
    EXCEL_FACTOR_POINTS,
    earned_for_rating,
    factor_max_points,
    qualitative_assessment,
    update_appraisal_qualitative_totals,
)
from loans.tests import test_appraisal_lock as lock_tests

# The ratings filled in on the Excel sample (tkus café): the sheet shows 87, passed.
EXCEL_SAMPLE = {
    'years_operation': '> 24 months',
    'management_competence': 'Competent/ well performing',
    'supplier_quality': 'Satisfactory/ Adequate supply chain',
    'sales_prospects': 'Very good/ High demand projection',
    'project_plan': 'Well planned',
    'savings_record': 'Some savings habit',
    'character': 'Cooperative/shared all relevant info/doc ',
    'asset_management': 'Basic record keeping',
    'third_party_opinion': 'Positive, Respected',
}


class Sheet2ExcelScoringTests(TestCase):
    setUp = lock_tests.AppraisalLockTests.setUp

    def _factors(self, ratings=None, notes='Seen at the field visit.', keys=QUALITATIVE_FACTOR_KEYS):
        ratings = EXCEL_SAMPLE if ratings is None else ratings
        for order, (key, name) in enumerate(keys):
            AppraisalQualitativeFactor.objects.create(
                appraisal=self.appraisal, factor_key=key, factor_name=name,
                rating=ratings.get(key, ''), notes=notes, display_order=order,
            )

    def _history(self, *statuses):
        for i, status in enumerate(statuses):
            Entry.objects.create(appraisal=self.appraisal, lender=f'Lender {i}', status=status, display_order=i)

    def test_points_tables_cover_every_option_and_sum_to_100(self):
        self.assertEqual([k for k, _ in QUALITATIVE_FACTOR_KEYS], list(EXCEL_FACTOR_POINTS))
        for key, opts in QUALITATIVE_RATING_CHOICES_BY_FACTOR.items():
            if key in EXCEL_FACTOR_POINTS:
                for opt in opts:
                    self.assertIsNotNone(earned_for_rating(key, opt), (key, opt))
        self.assertEqual(sum(factor_max_points(k) for k, _ in QUALITATIVE_FACTOR_KEYS), Decimal('90'))
        self.assertEqual(earned_for_rating('management_competence', 'Average/Adequate business skills'), Decimal('7.50'))
        self.assertEqual(earned_for_rating('years_operation', 'Startup (< 6months)'), Decimal('3.00'))
        # Trailing-space drift from the Excel still matches.
        self.assertEqual(earned_for_rating('character', 'Cooperative/shared all relevant info/doc'), Decimal('5.00'))

    def test_excel_sample_scores_87_and_passes(self):
        self._factors()
        self._history(Entry.STATUS_SETTLED_ON_TIME, Entry.STATUS_SETTLED_ON_TIME)
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.appraisal.refresh_from_db()
        self.assertEqual(total, Decimal('87.00'))
        self.assertTrue(passed)
        self.assertEqual(self.appraisal.credit_history_score, Decimal('10.00'))
        self.assertEqual(
            sorted(Entry.objects.values_list('score', flat=True)), [Decimal('5.00'), Decimal('5.00')],
        )
        weights = dict(self.appraisal.qualitative_factors.values_list('factor_key', 'weight'))
        self.assertEqual(weights['management_competence'], Decimal('15.00'))
        self.assertEqual(weights['third_party_opinion'], Decimal('5.00'))

    def test_credit_history_is_capped_at_10(self):
        self._factors()
        self._history(*[Entry.STATUS_SETTLED_ON_TIME] * 3)
        result = qualitative_assessment(self.appraisal)
        self.assertEqual(result['credit_history_score'], Decimal('10.00'))

    def test_missing_justification_makes_it_invalid(self):
        self._factors()
        self._history(Entry.STATUS_SETTLED_ON_TIME, Entry.STATUS_SETTLED_ON_TIME)
        self.appraisal.qualitative_factors.filter(factor_key='supplier_quality').update(notes='  ')
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertEqual(total, Decimal('87.00'))
        self.assertFalse(passed)
        result = qualitative_assessment(self.appraisal)
        self.assertTrue(result['invalid'])
        self.assertEqual(result['unjustified'], ['Supplier quality'])

    def test_defaulted_loan_stops_even_with_a_high_score(self):
        best = {k: max(t, key=t.get) for k, t in EXCEL_FACTOR_POINTS.items()}
        self._factors(best)
        self._history(Entry.STATUS_SETTLED_ON_TIME, Entry.STATUS_SETTLED_ON_TIME, Entry.STATUS_DEFAULTED,
                      Entry.STATUS_SETTLED_ON_TIME, Entry.STATUS_SETTLED_ON_TIME)
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertEqual(total, Decimal('95.00'))  # 90 + (20 - 15)
        self.assertFalse(passed)
        self.assertIn('Defaulted', ' '.join(qualitative_assessment(self.appraisal)['reasons']))

    def test_negative_history_stops(self):
        best = {k: max(t, key=t.get) for k, t in EXCEL_FACTOR_POINTS.items()}
        self._factors(best)
        self._history(Entry.STATUS_IRREGULAR)
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertEqual(total, Decimal('85.00'))
        self.assertFalse(passed)
        self.assertIn('negative', ' '.join(qualitative_assessment(self.appraisal)['reasons']))

    def test_exactly_75_does_not_pass(self):
        ratings = dict(EXCEL_SAMPLE)
        ratings['sales_prospects'] = 'Adequate demand projection'  # 15 -> 8
        self._factors(ratings)
        self._history(Entry.STATUS_SETTLED_ON_TIME, Entry.STATUS_REGULAR)  # 8
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertEqual(total, Decimal('78.00'))
        self.assertTrue(passed)
        Entry.objects.filter(status=Entry.STATUS_REGULAR).update(status=Entry.STATUS_NONE)  # 0
        Entry.objects.filter(status=Entry.STATUS_SETTLED_ON_TIME).update(status=Entry.STATUS_SETTLED_LATE)  # 0
        Entry.objects.create(appraisal=self.appraisal, status=Entry.STATUS_SETTLED_ON_TIME)  # 5 -> 70+5 = 75
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertEqual(total, Decimal('75.00'))
        self.assertFalse(passed)

    def test_unrated_factor_fails_with_reason(self):
        ratings = dict(EXCEL_SAMPLE)
        ratings.pop('project_plan')
        self._factors(ratings)
        _total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertFalse(passed)
        self.assertIn('Not rated: Project plan (preparation).', qualitative_assessment(self.appraisal)['reasons'])

    def test_corporate_keeps_equal_weights_and_75_or_more(self):
        self.appraisal.appraisal_mode = 'corporate'
        self.appraisal.save(update_fields=['appraisal_mode'])
        ratings = {k: QUALITATIVE_RATING_CHOICES_BY_FACTOR[k][0] for k, _ in CORPORATE_QUALITATIVE_FACTOR_KEYS}
        self._factors(ratings, notes='', keys=CORPORATE_QUALITATIVE_FACTOR_KEYS)
        self._history(Entry.STATUS_DEFAULTED)
        total, passed = update_appraisal_qualitative_totals(self.appraisal)
        self.assertEqual(total, Decimal('100.00'))
        self.assertTrue(passed)
        self.appraisal.refresh_from_db()
        self.assertIsNone(self.appraisal.credit_history_score)

    def test_gate_block_names_the_reason(self):
        self._factors(notes='')
        update_appraisal_qualitative_totals(self.appraisal)
        blocks, _warnings = evaluate_analysis_gates(self.appraisal)
        text = ' '.join(blocks)
        self.assertIn('not passed', text)
        self.assertIn('Justification missing', text)

    def test_migration_merges_record_keeping_into_asset_management(self):
        mig = importlib.import_module('loans.migrations.0091_sheet2_excel_scoring')
        AppraisalQualitativeFactor.objects.create(
            appraisal=self.appraisal, factor_key='asset_management', factor_name='x', rating='',
        )
        AppraisalQualitativeFactor.objects.create(
            appraisal=self.appraisal, factor_key='record_keeping', factor_name='Record keeping',
            rating='Basic record keeping', notes='Books seen.',
        )
        mig.merge_record_keeping(django_apps, None)
        rows = list(self.appraisal.qualitative_factors.values_list('factor_key', 'rating', 'notes'))
        self.assertEqual(rows, [('asset_management', 'Basic record keeping', 'Books seen.')])

    def _client(self):
        c = Client()
        c.force_login(self.officer)
        return c

    def test_sheet2_page_shows_excel_scoring(self):
        resp = self._client().get(reverse('loan_appraisal_step', args=[self.loan.id, 2]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '9 qualitative factors + credit history = 100')
        self.assertContains(resp, 'Justification (required)')
        self.assertContains(resp, 'id="credit-history-live"')
        self.assertNotContains(resp, 'credit_history_max_score')
        keys = set(self.appraisal.qualitative_factors.values_list('factor_key', flat=True))
        self.assertEqual(keys, {k for k, _ in QUALITATIVE_FACTOR_KEYS})

    def test_locked_appraisal_keeps_its_recorded_score(self):
        self._factors(notes='')
        self.appraisal.qualitative_total_score = Decimal('80')
        self.appraisal.qualitative_passed = True
        self.appraisal.save()
        self.loan.appraisal_completed_at = timezone.now()
        self.loan.save(update_fields=['appraisal_completed_at'])
        resp = self._client().get(reverse('loan_appraisal_step', args=[self.loan.id, 2]))
        self.assertEqual(resp.status_code, 200)
        self.appraisal.refresh_from_db()
        self.assertTrue(self.appraisal.qualitative_passed)
        self.assertEqual(self.appraisal.qualitative_total_score, Decimal('80'))
