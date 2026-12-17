"""Gap plan Phase 6: qualified e-sign hook, arrears history, credit scoring study, core-banking-only disbursement."""

import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import scoring_study as ss
from loans.agreement_signing import generate_loan_agreement
from loans.esign import qualified_status
from loans.models import (
    LoanAgreement, LoanAgreementSignature, LoanAppraisal, LoanArrearsEvent, LoanRequest,
)
from loans.ops_status import collect_go_live_checks
from loans.tests import test_agreement_signing as agr_tests

MEDIA = tempfile.mkdtemp(prefix='p6-media-')


class AgreementFixture(TestCase):
    """Post-approval loan with appraisal and schedule, from the agreement signing tests (setup only)."""

    def setUp(self):
        agr_tests.AgreementSigningGateTests.setUp(self)


@override_settings(MEDIA_ROOT=MEDIA)
class QualifiedEsignTests(AgreementFixture):

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.agr = generate_loan_agreement(self.loan, self.officer)
        self.client.login(username='agr_lo', password='x')
        self.sign_url = reverse('post_approval_agreement_sign', args=[self.loan.pk, self.agr.pk])
        self.start_url = reverse('post_approval_agreement_qualified_start', args=[self.loan.pk, self.agr.pk])

    @override_settings(ESIGN_QUALIFIED_PROVIDER='')
    def test_off_by_default_keeps_pad_and_otp(self):
        self.assertFalse(qualified_status()['enabled'])
        res = self.client.get(self.sign_url)
        self.assertContains(res, 'Not set up yet')
        self.assertContains(res, 'Send OTP + sign link')
        self.client.post(self.start_url, {'role': 'borrower', 'signer_name': 'Abebe Kebede'})
        self.assertFalse(self.agr.signatures.exists())

    @override_settings(ESIGN_QUALIFIED_PROVIDER='mock')
    def test_mock_provider_round_trip(self):
        res = self.client.post(self.start_url, {'role': 'borrower', 'signer_name': 'Abebe Kebede',
                                                'signer_id_number': 'ET-123'})
        self.assertEqual(res.status_code, 302)
        callback = res['Location']
        self.assertIn('/qualified/callback/', callback)
        res = self.client.get(callback)
        self.assertRedirects(res, self.sign_url, fetch_redirect_response=False)
        sig = self.agr.signatures.get(role='borrower', is_valid=True)
        self.assertEqual(sig.signature_method, LoanAgreementSignature.METHOD_PKI_QUALIFIED)
        self.assertTrue(sig.pki_certificate_serial.startswith('MOCK-'))
        self.assertEqual(sig.pki_provider, 'mock')
        self.assertEqual(sig.content_hash_at_sign, self.agr.content_hash)
        self.assertEqual(sig.signer_id_number, 'ET-123')
        # Replaying the same callback does not add a second signature.
        self.client.get(callback)
        self.assertEqual(self.agr.signatures.filter(role='borrower').count(), 1)
        self.assertContains(self.client.get(self.sign_url), 'Qualified e-signature · cert MOCK-')

    @override_settings(ESIGN_QUALIFIED_PROVIDER='mock')
    def test_tampered_answer_and_changed_agreement_refused(self):
        res = self.client.post(self.start_url, {'role': 'borrower', 'signer_name': 'Abebe Kebede'})
        url = urlparse(res['Location'])
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.client.get(url.path, {**q, 'sig': '0' * 64})
        self.assertFalse(self.agr.signatures.exists())
        LoanAgreement.objects.filter(pk=self.agr.pk).update(body_text=self.agr.body_text + ' changed')
        self.client.get(url.path, q)
        self.assertFalse(self.agr.signatures.exists())

    @override_settings(ESIGN_QUALIFIED_PROVIDER='mock', DEBUG=False)
    def test_go_live_blocks_test_provider(self):
        check = next(c for c in collect_go_live_checks() if c['id'] == 'esign')
        self.assertFalse(check['ok'])
        self.assertEqual(check['severity'], 'blocker')

    @override_settings(ESIGN_QUALIFIED_PROVIDER='')
    def test_go_live_ok_with_pad_and_otp(self):
        check = next(c for c in collect_go_live_checks() if c['id'] == 'esign')
        self.assertTrue(check['ok'])


class DisbursementRuleTests(AgreementFixture):
    def test_mark_disbursed_needs_finance_approval(self):
        from loans.disbursement import can_mark_disbursed, mark_disbursed

        self.loan.disbursement_status = LoanRequest.DISBURSE_READY
        self.loan.finance_disbursement_approval = False
        self.loan.save()
        self.assertFalse(can_mark_disbursed(self.officer, self.loan))
        ok, errors = mark_disbursed(self.loan, self.officer)
        self.assertFalse(ok)
        self.assertIn('Finance', errors[0])

    @override_settings(DECSI_BASE_URL='https://cbs-uat.decsi.example', DECSI_CBS_BOOK_ON_DISBURSE=False)
    def test_cutover_blocks_when_cbs_booking_off(self):
        from loans.cbs_cutover import config_checks

        row = next(c for c in config_checks('live') if c['id'] == 'book_on_disburse')
        self.assertEqual((row['ok'], row['severity']), (False, 'blocker'))


class ScoringStudyTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        from loans.models import Branch, CollateralType, District, LoanCategory

        district = District.objects.create(name='SS Dist')
        self.branch = Branch.objects.create(name='SS Branch', district=district)
        self.cat = LoanCategory.objects.create(name='SS Cat')
        self.ct = CollateralType.objects.create(name='Building')
        self.user = get_user_model().objects.create_user(
            username='ss_book', password='x', role='branch_manager', phone_number='0911660009', branch=self.branch)
        self.n = 0

    def _loan(self, score, *, arrears='current', months=12, workout=''):
        self.n += 1
        loan = LoanRequest.objects.create(
            loan_request_id=f'LR-SS-{self.n}', applicant_name=f'Person {self.n}', phone_number='0911660001',
            amount_requested=Decimal('20000'), reason='x', category=self.cat, branch=self.branch,
            collateral=self.ct, disbursed_at=timezone.now() - timedelta(days=int(months * 30.5)),
            arrears_status=arrears, workout_status=workout,
        )
        LoanAppraisal.objects.create(
            loan_request=loan, recommendation='approve', amount_approved=Decimal('20000'),
            credit_score_total=Decimal(score), credit_score_band='acceptable' if score >= 60 else 'weak',
            scorecard_detail={'pillars': [{'key': 'financial', 'earned': float(score) / 4}]},
        )
        return loan

    def test_auc(self):
        self.assertEqual(ss.auc([1, 2, 3, 4], [False, False, True, True]), 1.0)
        self.assertEqual(ss.auc([1, 1], [False, True]), 0.5)
        self.assertIsNone(ss.auc([1, 2], [False, False]))

    def test_dataset_labels_and_deidentifies(self):
        good = self._loan(85)
        self._loan(35, arrears='npl')
        self._loan(70, workout=LoanRequest.WORKOUT_APPROVED)
        self._loan(50, months=2)                     # too recent: no outcome
        cured = self._loan(65)                       # was 61–90 days late, now current
        LoanArrearsEvent.objects.create(loan_request=cured, from_status='dpd_60', to_status='dpd_90')
        data = ss.build_study_dataset()
        rows = {r['id']: r for r in data['rows']}
        self.assertEqual(len(rows), 5)
        self.assertNotIn('Person', str(data['rows']))
        self.assertNotIn('LR-SS', str(data['rows']))
        self.assertFalse(rows[ss.pseudonym(good.pk)]['bad'])
        self.assertTrue(rows[ss.pseudonym(cured.pk)]['bad'])
        self.assertEqual(rows[ss.pseudonym(cured.pk)]['worst_arrears'], 'dpd_90')
        card = ss.evaluate_scorecard(data['rows'])
        self.assertEqual((card['labelled_loans'], card['bad_loans']), (4, 3))
        self.assertTrue(data['has_arrears_history'])

    def test_small_data_keeps_scorecard(self):
        self._loan(85)
        self._loan(30, arrears='npl')
        result = ss.run_study()
        self.assertEqual(result['verdict'], 'keep_scorecard_insufficient_data')
        self.assertFalse(result['challenger']['ran'])
        self.assertEqual(result['scorecard']['auc'], 1.0)

    def test_challenger_runs_with_enough_data(self):
        import random

        rng = random.Random(3)
        old_loans, old_bads = ss.MIN_LOANS_FOR_MODEL, ss.MIN_BADS_FOR_MODEL
        ss.MIN_LOANS_FOR_MODEL, ss.MIN_BADS_FOR_MODEL = 40, 8
        try:
            for _ in range(60):
                score = rng.randint(30, 95)
                bad = rng.random() < (0.7 if score < 55 else 0.1)
                self._loan(score, arrears='npl' if bad else 'current')
            result = ss.run_study()
        finally:
            ss.MIN_LOANS_FOR_MODEL, ss.MIN_BADS_FOR_MODEL = old_loans, old_bads
        self.assertTrue(result['challenger']['ran'])
        self.assertGreater(result['scorecard']['auc'], 0.6)
        self.assertIsNotNone(result['challenger']['challenger_auc'])
        self.assertIn(result['verdict'], ('keep_scorecard', 'challenger_worth_pilot'))

    def test_command_writes_outputs(self):
        self._loan(80)
        out_dir = Path(tempfile.mkdtemp(prefix='p6-study-'))
        try:
            out = StringIO()
            call_command('credit_scoring_study', '--out', str(out_dir), stdout=out)
            self.assertIn('Verdict: keep_scorecard_insufficient_data', out.getvalue())
            self.assertTrue((out_dir / 'study_dataset.csv').exists())
            self.assertIn('Credit scoring study', (out_dir / 'study_results.md').read_text())
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    def test_collections_logs_arrears_change(self):
        loan = self._loan(70)
        loan.disbursement_status = LoanRequest.DISBURSE_DISBURSED
        loan.save()
        self.client.login(username='ss_book', password='x')
        self.client.post(reverse('collections_set_arrears', args=[loan.pk]), {'arrears_status': 'dpd_30'})
        self.client.post(reverse('collections_set_arrears', args=[loan.pk]), {'arrears_status': 'dpd_30'})
        events = list(LoanArrearsEvent.objects.filter(loan_request=loan))
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].from_status, events[0].to_status), ('current', 'dpd_30'))
