"""Risk desk: strong files waiting for sign-off must be reachable by Risk."""

from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans.models import LoanAppraisal
from loans.risk_desk import risk_desk_counts
from loans.tests import test_risk_coop_products as rc


class RiskDeskQueueTests(TestCase):
    setUp = rc.RiskAndCooperativeProductTests.setUp

    def _finish(self, loan, score=Decimal('97'), band='strong'):
        LoanAppraisal.objects.update_or_create(
            loan_request=loan,
            defaults={'credit_score_total': score, 'credit_score_band': band, 'dscr_annual': Decimal('4.78'),
                      'collateral_coverage_ratio': Decimal('2.88')},
        )
        loan.appraisal_completed_at = timezone.now()
        loan.save(update_fields=['appraisal_completed_at'])

    def _client(self):
        c = Client()
        c.force_login(self.risk)
        return c

    def test_strong_finished_file_is_awaiting_sign_off_and_is_the_default_tab(self):
        self._finish(self.loan)
        counts = risk_desk_counts(self.risk)
        self.assertEqual(counts['awaiting'], 1)
        self.assertEqual(counts['unreviewed'], 0)  # not flagged, so the old queues missed it
        resp = self._client().get(reverse('risk_desk'))
        self.assertContains(resp, self.loan.loan_request_id)
        self.assertContains(resp, reverse('loan_request_detail', args=[self.loan.id]))

    def test_cleared_declined_and_unfinished_files_leave_the_queue(self):
        self._finish(self.loan)
        self.loan.risk_reviewed_at = timezone.now()
        self.loan.save(update_fields=['risk_reviewed_at'])
        self.assertEqual(risk_desk_counts(self.risk)['awaiting'], 0)
        self.loan.risk_reviewed_at = None
        self.loan.committee_status = 'committee_declined'
        self.loan.save(update_fields=['risk_reviewed_at', 'committee_status'])
        self.assertEqual(risk_desk_counts(self.risk)['awaiting'], 0)
        self.loan.committee_status = ''
        self.loan.appraisal_completed_at = None
        self.loan.save(update_fields=['committee_status', 'appraisal_completed_at'])
        self.assertEqual(risk_desk_counts(self.risk)['awaiting'], 0)
        self.assertEqual(risk_desk_counts(self.risk)['all'], 1)

    def test_all_loans_search(self):
        self._finish(self.loan)
        c = self._client()
        hit = c.get(reverse('risk_desk'), {'queue': 'all', 'q': 'Risk Appl'})
        self.assertContains(hit, self.loan.loan_request_id)
        miss = c.get(reverse('risk_desk'), {'queue': 'all', 'q': 'nobody-like-this'})
        self.assertContains(miss, 'No loans in this queue')

    def test_loan_page_opens_the_risk_note_for_risk_until_cleared(self):
        self._finish(self.loan)
        c = self._client()
        url = reverse('loan_request_detail', args=[self.loan.id])
        resp = c.get(url)
        self.assertContains(resp, 'Clear for committee')
        self.assertContains(resp, 'id="risk-review" open')
        c.post(reverse('save_risk_review', args=[self.loan.id]), {'risk_review_note': 'Checked', 'next': url})
        self.assertNotContains(c.get(url), 'id="risk-review" open')
        self.assertEqual(risk_desk_counts(self.risk)['awaiting'], 0)

    def test_back_link_goes_to_the_risk_desk(self):
        resp = self._client().get(reverse('loan_request_detail', args=[self.loan.id]))
        self.assertContains(resp, '← Risk desk')
