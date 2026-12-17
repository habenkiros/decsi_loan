"""Gap plan Phase 5: approval time by level, document fulfillment rate, CBS cutover checks."""

import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import cbs_cutover as cc
from loans.dashboard_metrics import approval_tat_by_level, document_fulfillment_stats
from loans.models import (
    ApprovalCommitteeLevel, Branch, CollateralType, District, LoanApplicationDocumentType,
    LoanApprovalLevelProgress, LoanCategory, LoanCategoryDocumentRequirement, LoanCommitteeVote,
    LoanRequest, LoanRequestDocument,
)

User = get_user_model()
MEDIA = tempfile.mkdtemp(prefix='p5-media-')


@override_settings(MEDIA_ROOT=MEDIA)
class Phase5Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        district = District.objects.create(name='P5 Dist')
        self.branch = Branch.objects.create(name='P5 Branch', district=district)
        self.other = Branch.objects.create(name='P5 Other', district=district)
        self.category = LoanCategory.objects.create(name='P5 Trade')
        self.collateral = CollateralType.objects.create(name='Building')
        self.admin = User.objects.create_user(username='p5_admin', password='x', role='admin',
                                              phone_number='0911550001', is_superuser=True, is_staff=True)
        self.voter = User.objects.create_user(username='p5_voter', password='x', role='branch_manager',
                                              phone_number='0911550002', branch=self.branch)
        self.n = 0

    def _loan(self, branch=None, **extra):
        self.n += 1
        return LoanRequest.objects.create(
            loan_request_id=f'LR-P5-{self.n}', applicant_name=f'Applicant {self.n}', phone_number='0911550099',
            amount_requested=Decimal('50000'), reason='Trade', category=self.category,
            branch=branch or self.branch, collateral=self.collateral, **extra,
        )


class ApprovalTatTests(Phase5Base):
    def setUp(self):
        super().setUp()
        ApprovalCommitteeLevel.objects.all().update(is_active=False)
        self.branch_level, _ = ApprovalCommitteeLevel.objects.update_or_create(
            key='branch', defaults={'name': 'Branch committee', 'sequence_order': 1, 'is_active': True})
        self.district_level, _ = ApprovalCommitteeLevel.objects.update_or_create(
            key='district', defaults={'name': 'District committee', 'sequence_order': 2, 'is_active': True})

    def _progress(self, loan, level, status, start, end=None):
        return LoanApprovalLevelProgress.objects.create(
            loan_request=loan, level=level, status=status, started_at=start, completed_at=end)

    def test_median_average_and_pending_per_level(self):
        t0 = timezone.now() - timedelta(days=30)
        for hours in (2, 4, 30):
            loan = self._loan()
            self._progress(loan, self.branch_level, 'approved', t0, t0 + timedelta(hours=hours))
        waiting = self._loan()
        self._progress(waiting, self.branch_level, 'approved', t0, t0 + timedelta(hours=1))
        self._progress(waiting, self.district_level, 'pending', timezone.now() - timedelta(days=9))

        rows = {r['key']: r for r in approval_tat_by_level(LoanRequest.objects.all())['rows']}
        b = rows['branch']
        self.assertEqual(b['decided'], 4)
        self.assertEqual(b['median_hours'], 3.0)       # 1, 2, 4, 30
        self.assertEqual(b['avg_hours'], 9.25)
        self.assertEqual(b['median_label'], '3 h')
        d = rows['district']
        self.assertEqual((d['decided'], d['pending'], d['pending_over_week']), (0, 1, 1))
        self.assertEqual(d['oldest_pending_label'], '9 d')

    def test_falls_back_to_votes_and_previous_level(self):
        t0 = timezone.now() - timedelta(days=5)
        loan = self._loan(submitted_to_committee_at=t0)
        self._progress(loan, self.branch_level, 'approved', None, t0 + timedelta(hours=6))
        self._progress(loan, self.district_level, 'declined', None, None)
        v = LoanCommitteeVote.objects.create(loan_request=loan, approval_level=self.district_level,
                                             member=self.voter, vote='decline')
        LoanCommitteeVote.objects.filter(pk=v.pk).update(voted_at=t0 + timedelta(hours=16))
        rows = {r['key']: r for r in approval_tat_by_level(LoanRequest.objects.all())['rows']}
        self.assertEqual(rows['branch']['median_hours'], 6.0)     # from submission
        self.assertEqual(rows['district']['median_hours'], 10.0)  # branch finish → last vote
        self.assertEqual(rows['district']['declined'], 1)

    def test_scope_and_skipped(self):
        t0 = timezone.now() - timedelta(days=3)
        mine = self._loan()
        theirs = self._loan(branch=self.other)
        self._progress(mine, self.branch_level, 'approved', t0, t0 + timedelta(hours=5))
        self._progress(theirs, self.branch_level, 'approved', t0, t0 + timedelta(hours=50))
        self._progress(mine, self.district_level, 'skipped', t0, t0)
        rows = {r['key']: r for r in approval_tat_by_level(LoanRequest.objects.filter(branch=self.branch))['rows']}
        self.assertEqual((rows['branch']['decided'], rows['branch']['median_hours']), (1, 5.0))
        self.assertEqual(rows['district']['decided'], 0)


class DocFulfillmentTests(Phase5Base):
    def setUp(self):
        super().setUp()
        self.id_doc = LoanApplicationDocumentType.objects.create(name='National ID', order=1)
        self.biz_doc = LoanApplicationDocumentType.objects.create(name='Business licence', order=2)
        self.opt_doc = LoanApplicationDocumentType.objects.create(name='Photo', order=3)
        for dt, req in ((self.id_doc, True), (self.biz_doc, True), (self.opt_doc, False)):
            LoanCategoryDocumentRequirement.objects.create(category=self.category, document_type=dt, is_required=req)

    def _doc(self, loan, dt, status=LoanRequestDocument.AUTH_PENDING):
        return LoanRequestDocument.objects.create(
            loan_request=loan, document_type=dt, auth_status=status,
            file=SimpleUploadedFile('d.pdf', b'%PDF-1.4 test'))

    def test_rate_counts_required_only_and_ignores_rejected(self):
        full = self._loan()
        self._doc(full, self.id_doc, LoanRequestDocument.AUTH_VERIFIED)
        self._doc(full, self.biz_doc, LoanRequestDocument.AUTH_AUTO_PASSED)
        half = self._loan()
        self._doc(half, self.id_doc)
        self._doc(half, self.opt_doc)
        rejected = self._loan(branch=self.other)
        self._doc(rejected, self.id_doc)
        self._doc(rejected, self.biz_doc, LoanRequestDocument.AUTH_REJECTED)
        self._loan()  # nothing uploaded

        s = document_fulfillment_stats(LoanRequest.objects.all())
        self.assertEqual((s['applications'], s['complete'], s['verified']), (4, 1, 1))
        self.assertEqual(s['complete_pct'], 25.0)
        self.assertEqual(s['top_missing'][0], {'name': 'Business licence', 'count': 3})
        by_branch = {b['name']: b for b in s['by_branch']}
        self.assertEqual(by_branch['P5 Other']['pct'], 0.0)
        self.assertEqual(by_branch['P5 Branch']['complete'], 1)

    def test_verified_needs_officer_check_when_required(self):
        self.biz_doc.require_officer_verification = True
        self.biz_doc.save()
        loan = self._loan()
        self._doc(loan, self.id_doc, LoanRequestDocument.AUTH_AUTO_PASSED)
        self._doc(loan, self.biz_doc, LoanRequestDocument.AUTH_AUTO_PASSED)
        s = document_fulfillment_stats(LoanRequest.objects.filter(pk=loan.pk))
        self.assertEqual((s['complete'], s['verified']), (1, 0))

    def test_dashboard_shows_both_metrics(self):
        loan = self._loan()
        self._doc(loan, self.id_doc)
        self.client.login(username='p5_admin', password='x')
        res = self.client.get(reverse('branch_report_dashboard'))
        self.assertContains(res, 'Approval time by level')
        self.assertContains(res, 'Document fulfillment')
        self.assertContains(res, 'Documents complete')


LIVE = dict(
    DECSI_BASE_URL='https://cbs-uat.decsi.example', DECSI_CBS_API_KEY='k', DECSI_CBS_ENABLED=True,
    DECSI_CBS_USE_MOCK_LEDGER=False, DECSI_CBS_FORCE_MOCK=False, DECSI_CUSTOMER_FORCE_MOCK=False,
    DECSI_CUSTOMER_FALLBACK_MOCK=False, DECSI_CBS_BOOK_ON_DISBURSE=True, DECSI_LEDGER_ADAPTER='auto',
    DECSI_CBS_TIMEOUT=8,
)
MOCK = dict(DECSI_BASE_URL='', DECSI_CBS_USE_MOCK_LEDGER=True, DECSI_CBS_FORCE_MOCK=False,
            DECSI_CUSTOMER_FORCE_MOCK=False, DECSI_CBS_ENABLED=True, DECSI_LEDGER_ADAPTER='auto')


class CbsCutoverTests(TestCase):
    @override_settings(**LIVE)
    def test_live_settings_ready(self):
        self.assertEqual(cc.detect_target(), cc.TARGET_LIVE)
        s = cc.summary(cc.config_checks())
        self.assertTrue(s['ok'], s['failed'])
        self.assertTrue(cc.host_looks_like_test())

    @override_settings(**{**LIVE, 'DECSI_CBS_USE_MOCK_LEDGER': True, 'DECSI_CUSTOMER_FALLBACK_MOCK': True,
                          'DECSI_BASE_URL': 'http://cbs.decsi.example'})
    def test_live_blockers(self):
        s = cc.summary(cc.config_checks(cc.TARGET_LIVE))
        self.assertFalse(s['ok'])
        self.assertEqual({c['id'] for c in s['blockers']}, {'https', 'mock_ledger_off', 'fallback_off'})
        self.assertFalse(cc.host_looks_like_test())

    @override_settings(**MOCK)
    def test_mock_target_still_works(self):
        self.assertEqual(cc.detect_target(), cc.TARGET_MOCK)
        out = StringIO()
        call_command('cbs_cutover_check', '--customer', '1001234', '--book-test', stdout=out)
        text = out.getvalue()
        self.assertIn('target: mock', text)
        self.assertIn('Ready:', text)
        self.assertIn('MOCK-DISB-', text)

    @override_settings(**{**LIVE, 'DECSI_BASE_URL': 'https://cbs.decsi.example'})
    def test_book_test_refused_on_production_host(self):
        with mock.patch.object(cc, 'probe_customer', return_value=[]):
            with self.assertRaises(CommandError):
                call_command('cbs_cutover_check', '--target', 'live', '--customer', '1', '--book-test',
                             stdout=StringIO())

    @override_settings(**LIVE)
    def test_live_probe_flags_mock_answers(self):
        profile = {'provider': 'mock_fallback', 'name': 'X'}
        with mock.patch('loans.services.customer.fetch_customer_by_number', return_value=profile), \
                mock.patch('loans.services.cbs_client.fetch_customer_outstanding', return_value=None):
            rows = cc.probe_customer('1', cc.TARGET_LIVE)
        self.assertFalse(any(r['ok'] for r in rows))
        with self.assertRaises(SystemExit):
            with mock.patch('loans.services.customer.fetch_customer_by_number', return_value=profile), \
                    mock.patch('loans.services.cbs_client.fetch_customer_outstanding', return_value=None):
                call_command('cbs_cutover_check', '--target', 'live', '--customer', '1', stdout=StringIO())

    @override_settings(**MOCK)
    def test_go_live_page_shows_cbs_section(self):
        User.objects.create_user(username='p5_it', password='x', role='vp_it', phone_number='0911550010')
        self.client.login(username='p5_it', password='x')
        res = self.client.get(reverse('ops_go_live'))
        self.assertContains(res, 'CBS (Temenos) cutover')
        self.assertContains(res, 'mock ledger (local / demo)')
