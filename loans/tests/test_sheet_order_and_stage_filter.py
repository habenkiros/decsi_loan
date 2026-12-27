"""Appraisal sheets go in order; loan lists filter intake apart from loan approval."""

from django.contrib.messages import get_messages
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans.loan_stage_filter import apply_stage_filter, normalize_stage
from loans.models import LoanAnalysisPolicyConfig, LoanRequest
from loans.sheet_requirements import furthest_open_sheet
from loans.tests import test_appraisal_lock as lock_tests


def _status(*done, form_only=()):
    out = {}
    for n in range(1, 8):
        out[n] = {'complete': n in done, 'form_complete': n in done or n in form_only, 'missing': [f'item {n}']}
    return out


class FurthestOpenSheetTests(TestCase):
    def test_first_unfinished_sheet_is_the_limit(self):
        self.assertEqual(furthest_open_sheet(_status()), 1)
        self.assertEqual(furthest_open_sheet(_status(1, 2)), 3)
        self.assertEqual(furthest_open_sheet(_status(1, 2, 3, 4, 5, 6)), 7)

    def test_a_later_sheet_done_early_does_not_skip_a_gap(self):
        self.assertEqual(furthest_open_sheet(_status(1, 3, 4)), 2)

    def test_engineer_estimate_does_not_hold_up_sheet_6(self):
        # Sheet 5's form is done; only the collateral BOQ is outstanding.
        self.assertEqual(furthest_open_sheet(_status(1, 2, 3, 4, form_only=(5,))), 6)

    def test_optional_schedule_never_blocks(self):
        self.assertEqual(furthest_open_sheet(_status(1, 2, 3, 4, 5, 6)), 7)


class SheetOrderViewTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)
        policy = LoanAnalysisPolicyConfig.objects.first()
        policy.require_sheets_in_order = True
        policy.save()
        self.client = Client()
        self.client.force_login(self.officer)

    def _url(self, step):
        return reverse('loan_appraisal_step', args=[self.loan.id, step])

    def test_jumping_ahead_goes_back_to_the_first_unfinished_sheet(self):
        resp = self.client.get(self._url(4))
        self.assertRedirects(resp, self._url(1), fetch_redirect_response=False)
        msgs = ' '.join(str(m) for m in get_messages(resp.wsgi_request))
        self.assertIn('Complete Sheet 1 first', msgs)
        self.assertIn('Still needed', msgs)

    def test_posting_to_a_later_sheet_is_refused_too(self):
        resp = self.client.post(self._url(5), {'save_draft': '1'})
        self.assertRedirects(resp, self._url(1), fetch_redirect_response=False)

    def test_later_sheets_show_locked_on_the_current_sheet(self):
        resp = self.client.get(self._url(1))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'step-blocked')
        self.assertContains(resp, 'Opens after Sheet 1 is complete')
        self.assertNotContains(resp, f'href="{self._url(4)}"')

    def test_json_save_gets_a_clear_error(self):
        resp = self.client.post(self._url(3), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['redirect_step'], 1)

    def test_locked_appraisal_can_be_browsed_in_any_order(self):
        self.loan.appraisal_completed_at = timezone.now()
        self.loan.save(update_fields=['appraisal_completed_at'])
        self.assertEqual(self.client.get(self._url(4)).status_code, 200)

    def test_policy_switch_turns_the_rule_off(self):
        LoanAnalysisPolicyConfig.objects.update(require_sheets_in_order=False)
        self.assertEqual(self.client.get(self._url(4)).status_code, 200)


class StageFilterTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)
        base = LoanRequest.objects.filter(pk=self.loan.pk).values()[0]
        self.loans = {}
        for i, (name, status, committee, disb) in enumerate((
            ('pending', 'Pending', '', ''),
            ('intake_ok', 'Approved', '', ''),
            ('rejected', 'Rejected', '', ''),
            ('committee', 'Approved', 'pending_committee', ''),
            ('approved', 'Approved', 'committee_approved', 'ready_for_disbursement'),
            ('disbursed', 'Approved', 'committee_approved', 'disbursed'),
            ('declined', 'Approved', 'committee_declined', ''),
        )):
            data = {k: v for k, v in base.items() if k not in ('id', 'loan_request_id')}
            data.update(applicant_name=f'Stage {name}', loan_request_id=f'STG-{i:04d}')
            lr = LoanRequest.objects.create(**data)
            # save() derives some status fields; set the stage directly.
            LoanRequest.objects.filter(pk=lr.pk).update(
                status=status, committee_status=committee, disbursement_status=disb,
            )
            self.loans[name] = lr
        self.qs = LoanRequest.objects.filter(pk__in=[lr.pk for lr in self.loans.values()])

    def _names(self, stage):
        return sorted(lr.applicant_name.split()[1] for lr in apply_stage_filter(self.qs, stage))

    def test_intake_accepted_is_not_loan_approved(self):
        self.assertEqual(self._names('loan_approved'), ['approved', 'disbursed'])
        self.assertEqual(self._names('intake_ok'), ['approved', 'committee', 'declined', 'disbursed', 'intake_ok'])
        self.assertEqual(self._names('in_appraisal'), ['intake_ok'])

    def test_after_approval_and_committee_stages(self):
        self.assertEqual(self._names('awaiting_disbursement'), ['approved'])
        self.assertEqual(self._names('disbursed'), ['disbursed'])
        self.assertEqual(self._names('committee'), ['committee'])
        self.assertEqual(self._names('declined'), ['declined'])

    def test_old_status_links_still_work(self):
        self.assertEqual(normalize_stage('Approved'), 'intake_ok')
        self.assertEqual(normalize_stage('pending'), 'intake_pending')
        self.assertEqual(self._names('rejected'), ['rejected'])
        self.assertEqual(normalize_stage('nonsense'), '')
        self.assertEqual(apply_stage_filter(self.qs, 'nonsense').count(), self.qs.count())

    def test_loan_list_shows_the_stage_dropdown(self):
        c = Client()
        c.force_login(self.officer)
        resp = c.get(reverse('view_loan_requests'), {'status': 'loan_approved'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Loan approved (committee)')
        self.assertContains(resp, 'Intake accepted (not yet a loan approval)')
        self.assertContains(resp, '<option value="loan_approved" selected>')
