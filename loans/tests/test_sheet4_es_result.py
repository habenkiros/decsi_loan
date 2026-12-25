"""Sheet 4 E&S checklist result as in the Excel (PASS / PASS WITH ACTION POINTS / REJECT)."""

from django.test import Client, TestCase
from django.urls import reverse

from loans import excel_decision as xd
from loans.appraisal_scorecard import evaluate_analysis_gates
from loans.models import AppraisalESChecklistItem
from loans.tests import test_appraisal_lock as lock_tests


class Sheet4EsResultTests(TestCase):
    setUp = lock_tests.AppraisalLockTests.setUp

    def _client(self):
        c = Client()
        c.force_login(self.officer)
        return c

    def _url(self):
        return reverse('loan_appraisal_step', args=[self.loan.id, 4])

    def _seed(self):
        self._client().get(self._url())  # the view seeds the checklist rows
        return list(self.appraisal.es_checklist_items.order_by('display_order', 'id'))

    def _set(self, answers):
        for key, value in answers.items():
            AppraisalESChecklistItem.objects.filter(appraisal=self.appraisal, item_key=key).update(response_yes_no=value)

    def _all_desired(self):
        return xd.es_desired_answers()

    def _post(self, answers, **summary):
        items = self._seed()
        data = {
            'es-TOTAL_FORMS': str(len(items)), 'es-INITIAL_FORMS': str(len(items)),
            'es-MIN_NUM_FORMS': '0', 'es-MAX_NUM_FORMS': str(len(items)),
            'es_risk_category': '', 'es_eligibility_decision': '', 'es_screened_by': '',
            'es_checked_by': '', 'es_approved_by': '', 'es_assessment_date': '', 'es_notes': '',
        }
        data.update(summary)
        for i, item in enumerate(items):
            p = f'es-{i}-'
            data.update({
                p + 'id': str(item.id), p + 'appraisal': str(self.appraisal.id),
                p + 'section_key': item.section_key, p + 'section_label': item.section_label,
                p + 'item_key': item.item_key, p + 'question_text': item.question_text,
                p + 'display_order': str(item.display_order),
                p + 'response_yes_no': answers.get(item.item_key, ''),
                p + 'description': '', p + 'mitigation': '',
            })
        return self._client().post(self._url(), data)

    def test_all_desired_answers_pass_with_low_risk(self):
        self._seed()
        self._set(self._all_desired())
        r = xd.es_answer_shares(self.appraisal)
        self.assertEqual(r['recommendation'], xd.ES_PASS)
        self.assertEqual((r['yes_hits'], r['yes_rated'], r['no_hits'], r['no_rated']), (4, 4, 11, 11))
        self.assertEqual(r['eligibility'], 'pass')
        self.assertEqual(r['risk_category'], 'low')

    def test_action_points_between_60_and_80_percent(self):
        self._seed()
        answers = self._all_desired()
        answers['sanitation'] = 'no'  # 3 of 4 desired Yes = 75%
        self._set(answers)
        r = xd.es_answer_shares(self.appraisal)
        self.assertEqual(r['recommendation'], xd.ES_PASS_ACTION)
        self.assertEqual(r['risk_category'], 'medium')

    def test_below_60_percent_rejects(self):
        self._seed()
        answers = self._all_desired()
        for key in xd.ES_DESIRED_NO[1:6]:
            answers[key] = 'yes'  # 6 of 11 desired No = 55%
        self._set(answers)
        r = xd.es_answer_shares(self.appraisal)
        self.assertEqual(r['recommendation'], xd.ES_REJECT)
        self.assertEqual(r['risk_category'], 'high')

    def test_excluded_activity_rejects_even_when_shares_are_high(self):
        self._seed()
        answers = self._all_desired()
        answers['excluded_activities'] = 'yes'  # 10 of 11 = 91%
        self._set(answers)
        r = xd.es_answer_shares(self.appraisal)
        self.assertTrue(r['excluded'])
        self.assertEqual(r['recommendation'], xd.ES_REJECT)

    def test_na_is_left_out(self):
        self._seed()
        answers = self._all_desired()
        answers['owner_of_premises'] = 'na'
        self._set(answers)
        r = xd.es_answer_shares(self.appraisal)
        self.assertEqual((r['yes_hits'], r['yes_rated']), (3, 3))
        self.assertEqual(r['recommendation'], xd.ES_PASS)

    def test_save_sets_eligibility_and_risk_when_blank(self):
        resp = self._post(self._all_desired())
        self.assertEqual(resp.status_code, 302)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.es_eligibility_decision, 'pass')
        self.assertEqual(self.appraisal.es_risk_category, 'low')

    def test_officer_choice_is_kept_and_lenient_override_warns(self):
        answers = self._all_desired()
        answers['excluded_activities'] = 'yes'
        resp = self._post(answers, es_eligibility_decision='pass', es_risk_category='low')
        self.assertEqual(resp.status_code, 302)
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.es_eligibility_decision, 'pass')
        msgs = [str(m) for m in resp.wsgi_request._messages]
        self.assertTrue(any('more lenient than the checklist result (REJECT)' in m for m in msgs))
        _blocks, warnings = evaluate_analysis_gates(self.appraisal)
        self.assertTrue(any('more lenient' in w for w in warnings))

    def test_stricter_officer_choice_does_not_warn(self):
        self._seed()
        self._set(self._all_desired())
        self.appraisal.es_eligibility_decision = 'pass_action'
        self.appraisal.save()
        self.assertIsNone(xd.es_override_warning(self.appraisal))

    def test_excluded_activity_fails_the_sheet6_es_factor(self):
        self.loan.amount_requested = 250000
        self.loan.save(update_fields=['amount_requested'])
        self._seed()
        answers = self._all_desired()
        answers['excluded_activities'] = 'yes'
        self._set(answers)
        es = next(f for f in xd.build_excel_decision(self.appraisal)['factors'] if f['key'] == 'es')
        self.assertFalse(es['ok'])
        self.assertIn('Excluded activity', es['remark'])

    def test_page_shows_result_and_desired_badges(self):
        resp = self._client().get(self._url())
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Checklist result (Excel Sheet 4)')
        self.assertContains(resp, 'Desired: Yes', count=len(xd.ES_DESIRED_YES))
        self.assertContains(resp, 'Desired: No', count=len(xd.ES_DESIRED_NO))
        self.assertContains(resp, 'id="es-override-msg"')
