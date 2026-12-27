"""Committee memo: drafted from the file (rules or AI), editable, flagged when stale, in Assist."""
import json
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import models
from loans.agent_tools import dispatch_tool
from loans.committee_memo import draft_memo, gather_facts, rule_questions

User = get_user_model()
NO_AI = dict(AGENT_LLM_PROVIDER='stub', OPENAI_API_KEY='', MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[])


@override_settings(**NO_AI)
class CommitteeMemoTests(TestCase):
    def setUp(self):
        district = models.District.objects.create(name='Memo District')
        self.branch = models.Branch.objects.create(name='Memo Branch', district=district)
        other = models.Branch.objects.create(name='Memo Other Branch', district=district)
        models.ApprovalCommitteeLevel.objects.all().delete()
        self.level = models.ApprovalCommitteeLevel.objects.create(
            key='branch', name='Branch committee', sequence_order=1, is_active=True,
            min_loan_amount=Decimal('0'), max_loan_amount=Decimal('5000000'),
            min_approvals_required=2, min_declines_required=2,
            voter_scope=models.ApprovalCommitteeLevel.SCOPE_BRANCH,
        )
        models.ApprovalCommitteeMemberRule.objects.create(
            level=self.level, participant_type=models.ApprovalCommitteeMemberRule.PARTICIPANT_ROLE,
            role='branch_manager', is_active=True,
        )
        self.officer = User.objects.create_user(username='memo_lo', password='x', phone_number='0917000001',
                                                role='loan_officer', branch=self.branch, first_name='Selam')
        self.bm = User.objects.create_user(username='memo_bm', password='x', phone_number='0917000002',
                                           role='branch_manager', branch=self.branch, district=district)
        self.bm_other = User.objects.create_user(username='memo_bm2', password='x', phone_number='0917000003',
                                                 role='branch_manager', branch=other, district=district)
        self.loan = models.LoanRequest.objects.create(
            loan_request_id='MEMO-0001', applicant_name='Hiwet Tesfay', phone_number='0915000040',
            amount_requested=Decimal('500000'), reason='Shop stock',
            category=models.LoanCategory.objects.create(name='Memo Cat'),
            collateral=models.CollateralType.objects.create(name='Memo Coll'),
            branch=self.branch, district=district, assigned_loan_officer=self.officer,
            queue_approved=True, appraisal_completed_at=timezone.now(), submitted_to_committee_at=timezone.now(),
            committee_status=models.LoanRequest.COMMITTEE_PENDING, current_approval_level=self.level,
        )
        self.appraisal = models.LoanAppraisal.objects.create(
            loan_request=self.loan, created_by=self.officer, recommendation='approve',
            amount_approved=Decimal('400000'), dscr_annual=Decimal('1.10'), stressed_dscr=Decimal('0.85'),
            collateral_coverage_ratio=Decimal('0.90'), net_monthly_cashflow=Decimal('30000'),
            strengths='Ten years in trade', weaknesses='Seasonal sales',
        )
        models.AppraisalCondition.objects.create(appraisal=self.appraisal, description='Insure the stock',
                                                 required_before_disbursement=True)

    def test_rules_draft_names_the_weak_points(self):
        f = gather_facts(self.loan)
        self.assertEqual((f['dscr'], f['coverage'], f['current_level']), (1.1, 0.9, 'Branch committee'))
        qs = ' '.join(rule_questions(f))
        for bit in ('Repayment margin is thin', 'stress test', 'Collateral does not cover',
                    'ETB 400,000', 'Risk & Compliance has not signed off', 'before disbursement'):
            self.assertIn(bit, qs)
        memo = draft_memo(self.loan, self.bm)
        self.assertEqual(memo.source, models.CommitteeMemo.SOURCE_RULES)
        self.assertIn('Hiwet Tesfay asks for ETB 500,000', memo.summary)
        self.assertIn('just covers', memo.summary)
        self.assertIn('falls short', memo.summary)

    def test_page_access_edit_redraft_and_stale_warning(self):
        url = reverse('committee_memo', args=[self.loan.pk])
        c = Client()
        c.force_login(self.bm_other)
        self.assertEqual(c.get(url).status_code, 302)
        self.assertFalse(models.CommitteeMemo.objects.exists())

        c.force_login(self.bm)
        page = c.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Credit committee memo')
        self.assertContains(page, 'Collateral does not cover')
        self.assertNotContains(page, 'The file has changed')
        self.assertEqual(models.CommitteeMemo.objects.count(), 1)
        c.get(url)
        self.assertEqual(models.CommitteeMemo.objects.count(), 1)  # opening again does not redraft

        c.post(url, {'action': 'save', 'summary': 'Edited by the chair.', 'questions': '- Visit the shop\n\nCheck the lease'})
        memo = models.CommitteeMemo.objects.get()
        self.assertEqual((memo.summary, memo.questions, memo.edited_by), ('Edited by the chair.', ['Visit the shop', 'Check the lease'], self.bm))

        self.appraisal.collateral_coverage_ratio = Decimal('1.60')
        self.appraisal.save()
        self.assertContains(c.get(url), 'The file has changed since this memo was drafted:</strong> Collateral cover')
        c.post(url, {'action': 'redraft'})
        self.assertEqual(models.CommitteeMemo.objects.count(), 2)
        self.assertNotContains(c.get(url), 'The file has changed')

        # The memo is linked from the evidence panel members vote from.
        self.assertContains(c.get(reverse('loan_request_detail_manager', args=[self.loan.pk])), url)

    @override_settings(AGENT_LLM_PROVIDER='openai', OPENAI_API_KEY='sk-test')
    def test_ai_draft_sends_no_names_and_falls_back_on_failure(self):
        reply = {'choices': [{'message': {'content': json.dumps({
            'summary': 'The applicant asks for ETB 500,000.', 'questions': ['Is the shop insured?']})}}]}
        ok = mock.Mock(status_code=200)
        ok.json.return_value = reply
        with mock.patch('loans.agent_chat.requests.post', return_value=ok) as post:
            memo = draft_memo(self.loan, self.bm)
        sent = json.dumps(post.call_args.kwargs['json'])
        self.assertNotIn('Hiwet', sent)
        self.assertNotIn('Selam', sent)
        self.assertEqual(post.call_args.kwargs['json']['response_format'], {'type': 'json_object'})
        self.assertNotIn('tools', post.call_args.kwargs['json'])
        self.assertEqual((memo.source, memo.summary, memo.questions),
                         (models.CommitteeMemo.SOURCE_AI, 'The applicant asks for ETB 500,000.', ['Is the shop insured?']))

        with mock.patch('loans.agent_chat.requests.post', return_value=mock.Mock(status_code=429, text='no credit')):
            memo = draft_memo(self.loan, self.bm)
        self.assertEqual(memo.source, models.CommitteeMemo.SOURCE_RULES)
        self.assertIn('Hiwet Tesfay asks for', memo.summary)

    def test_assist_tool(self):
        out = dispatch_tool(self.bm, 'committee_memo', {'loan_code': 'MEMO-0001'})
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['memo_url'], reverse('committee_memo', args=[self.loan.pk]))
        self.assertTrue(out['redrafted_now'])
        self.assertIn('Repayment margin is thin', ' '.join(out['points_to_check']))
        again = dispatch_tool(self.bm, 'committee_memo', {'loan_code': 'MEMO-0001'})
        self.assertFalse(again['redrafted_now'])  # nothing changed: same draft
        self.assertFalse(dispatch_tool(self.officer, 'committee_memo', {'loan_code': 'MEMO-0001'})['ok'])

    def test_assist_chat_without_ai_key(self):
        c = Client()
        c.force_login(self.bm)
        res = c.post(reverse('agent_chat_api'), data=json.dumps({'message': 'Committee memo for MEMO-0001'}),
                     content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        text = json.dumps(body)
        self.assertIn('Committee memo', text)
        self.assertIn('Points to check', text)
        self.assertIn(reverse('committee_memo', args=[self.loan.pk]), text)  # card links to the memo page
