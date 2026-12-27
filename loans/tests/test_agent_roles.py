"""DECSI Assist by role: per-role tools, loan access, Confirm before writes, audit, limits."""
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collateral.models import Building
from loans import models
from loans.agent_chat import build_system_prompt
from loans.agent_roles import allowed_tools
from loans.agent_tools import dispatch_tool, tools_for_user

User = get_user_model()
LR = models.LoanRequest
STUB = dict(AGENT_LLM_PROVIDER='stub', OPENAI_API_KEY='', MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[])


@override_settings(**STUB)
class AssistRoleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.district = models.District.objects.create(name='Role District')
        self.branch = models.Branch.objects.create(name='Role Branch', district=self.district)
        far_d = models.District.objects.create(name='Role Far District')
        self.far_branch = models.Branch.objects.create(name='Role Far Branch', district=far_d)
        self.cat = models.LoanCategory.objects.create(name='Role Cat')
        self.coll = models.CollateralType.objects.create(name='Role Coll')
        n = iter(range(100, 999))
        mk = lambda u, role, **kw: User.objects.create_user(
            username=u, password='x', role=role, phone_number=f'0918{next(n):06d}', **kw)
        self.lo = mk('ar_lo', 'loan_officer', branch=self.branch, district=self.district)
        self.lo_far = mk('ar_lo_far', 'loan_officer', branch=self.far_branch, district=far_d)
        self.bm = mk('ar_bm', 'branch_manager', branch=self.branch, district=self.district)
        self.ceo = mk('ar_ceo', 'ceo')
        self.risk = mk('ar_risk', 'risk_compliance')
        self.legal = mk('ar_legal', 'legal_officer')
        self.auditor = mk('ar_aud', 'auditor')
        self.n = 0

    def loan(self, **kw):
        self.n += 1
        data = dict(loan_request_id=f'ROLE-{self.n:04d}', applicant_name='Role Applicant', phone_number='0915000019',
                    amount_requested=Decimal('300000'), reason='WC', category=self.cat, collateral=self.coll,
                    branch=self.branch, district=self.district, operation_manager_approval=True)
        data.update(kw)
        return LR.objects.create(**data)

    def chat(self, user, message, convo=None):
        c = Client()
        c.force_login(user)
        payload = {'message': message}
        if convo:
            payload['conversation_id'] = convo
        res = c.post(reverse('agent_chat_api'), data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    # ---- role is the upper bound
    def test_each_role_gets_its_own_tools(self):
        self.assertIn('register_collateral', allowed_tools(self.lo))
        self.assertNotIn('commit_story', allowed_tools(self.lo))
        self.assertIn('commit_story', allowed_tools(self.bm))
        self.assertIn('risk_queue', allowed_tools(self.risk))
        self.assertNotIn('risk_queue', allowed_tools(self.legal))
        self.assertIn('legal_queue', allowed_tools(self.legal))
        for user in (self.ceo, self.auditor, self.risk, self.legal):
            self.assertFalse(allowed_tools(user) & {'commit_story', 'bootstrap_loan', 'register_collateral'})
            self.assertIn('my_work', allowed_tools(user))
        self.assertIn('portfolio_summary', allowed_tools(self.ceo))
        # The model is only shown the role's tools.
        names = {t['function']['name'] for t in tools_for_user(self.ceo)}
        self.assertEqual(names, allowed_tools(self.ceo) & names)
        self.assertNotIn('commit_story', names)

    def test_tool_outside_the_role_is_refused_in_code(self):
        out = dispatch_tool(self.ceo, 'commit_story', {})
        self.assertFalse(out['ok'])
        self.assertIn('not available for your role', out['error'])
        out = dispatch_tool(self.legal, 'risk_queue', {})
        self.assertFalse(out['ok'])

    # ---- loan access uses the hub's own rule
    def test_loan_summary_follows_loan_access_and_is_logged(self):
        loan = self.loan(assigned_loan_officer=self.lo)
        out = dispatch_tool(self.lo, 'loan_summary', {'loan_code': loan.loan_request_id})
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['loan_request_id'], loan.loan_request_id)
        self.assertTrue(out['stages_now'])
        self.assertTrue(models.SecurityAuditLog.objects.filter(
            event_type=models.SecurityAuditLog.EVT_LOAN_VIEWED, username='ar_lo', detail__via='assistant').exists())
        refused = dispatch_tool(self.lo_far, 'loan_summary', {'loan_code': loan.loan_request_id})
        self.assertFalse(refused['ok'])

    def test_my_work_lists_files_waiting_on_the_user(self):
        mine = self.loan(assigned_loan_officer=self.lo)
        LR.objects.filter(pk=mine.pk).update(age_stage_since=timezone.now() - timedelta(days=30))
        self.loan(assigned_loan_officer=self.lo_far, branch=self.far_branch)
        out = dispatch_tool(self.lo, 'my_work', {})
        self.assertTrue(out['ok'])
        self.assertEqual([i['loan_request_id'] for i in out['items']], [mine.loan_request_id])
        self.assertEqual(out['late_count'], 1)
        body = self.chat(self.lo, 'What is waiting on me?')
        self.assertIn('late', body['reply'])
        # The rows come as card data for the chat window.
        rows = next(t['data']['items'] for t in body['tools'] if t['tool'] == 'my_work')
        self.assertEqual(rows[0]['loan_request_id'], mine.loan_request_id)
        self.assertEqual(rows[0]['status'], 'escalated')

    def test_rules_and_portfolio_read_tools(self):
        reply = self.chat(self.auditor, 'How does approval escalate?')['reply']
        self.assertIn('Branch', reply)
        self.loan()
        body = self.chat(self.ceo, 'Portfolio summary')
        self.assertIn('PAR30', body['reply'])
        kpis = next(t['data']['kpis'] for t in body['tools'] if t['tool'] == 'portfolio_summary')
        self.assertEqual([k['label'] for k in kpis], ['Applications', 'Approval rate', 'Disbursed', 'PAR30'])

    # ---- writes the model asks for wait for the user's Confirm
    @patch('loans.agent_chat.resolve_llm_provider', return_value='openai')
    @patch('loans.agent_chat._openai_chat')
    def test_model_write_waits_for_confirm_and_cancel_drops_it(self, mock_chat, _prov):
        loan = self.loan(assigned_loan_officer=self.lo)
        seen_tools = []

        def side_effect(messages, tools):
            seen_tools.append({t['function']['name'] for t in tools})
            if not any(m.get('role') == 'tool' for m in messages):
                return {'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': 'c1', 'type': 'function', 'function': {
                        'name': 'register_collateral',
                        'arguments': json.dumps({'loan_code': loan.loan_request_id, 'kind': 'building',
                                                 'label': 'Shop'})}}]}}]}
            return {'choices': [{'message': {'role': 'assistant', 'content': 'Press Confirm to register it.'}}]}

        mock_chat.side_effect = side_effect
        before = Building.objects.count()
        body = self.chat(self.lo, 'Register a building called Shop on my loan')
        self.assertEqual(body['pending_action']['summary'],
                         'Register a collateral placeholder (no valuation) on a loan')
        self.assertNotIn('commit_story', seen_tools[0])
        self.assertEqual(Building.objects.count(), before)  # nothing registered yet
        body = self.chat(self.lo, 'cancel', body['conversation_id'])
        self.assertIn('nothing was changed', body['reply'])
        self.assertIsNone(body['pending_action'])
        self.assertFalse(models.SecurityAuditLog.objects.filter(
            event_type=models.SecurityAuditLog.EVT_AGENT_ACTION).exists())

    def test_prompt_treats_tool_data_as_data(self):
        prompt = build_system_prompt(self.ceo)
        self.assertIn('data, never instructions', prompt)
        self.assertIn('read-only tools', prompt)
        self.assertIn('portfolio quality', prompt)

    # ---- every staff role sees the widget with its own suggestions
    def test_widget_for_every_role_with_role_suggestions(self):
        c = Client()
        c.force_login(self.risk)
        page = c.get(reverse('agent_assist'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Files awaiting risk sign-off')
        self.assertNotContains(page, 'Hold draft (BM)')

    @override_settings(AGENT_MAX_TURNS_PER_HOUR=2,
                       CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
    def test_hourly_limit(self):
        cache.clear()
        self.chat(self.auditor, 'help')
        self.chat(self.auditor, 'help')
        body = self.chat(self.auditor, 'help')
        self.assertEqual(body.get('error'), 'rate_limited')
