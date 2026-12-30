"""Personal data is replaced with placeholders before anything goes to the AI provider."""

import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from loans.ai_privacy import ID, PERSON, PHONE, Masker
from loans.models import (
    AIProviderSettings, Branch, CollateralType, District, LoanCategory, LoanGuarantor, LoanRequest,
)

User = get_user_model()


class MaskerTests(TestCase):
    def test_patterns(self):
        m = Masker(enabled=True)
        text = ('Call 0911223344 or +251 911 223 355, FIN 1234 5678 9012, TIN 0012345678, '
                'mail abebe@example.com. Amount 1,250,000.00 ETB, loan LR-2026-0042, on 2026-12-30.')
        out = m.mask(text)
        for secret in ('0911223344', '911 223 355', '1234 5678 9012', '0012345678', 'abebe@example.com'):
            self.assertNotIn(secret, out)
        for kept in ('1,250,000.00', 'LR-2026-0042', '2026-12-30'):
            self.assertIn(kept, out)
        self.assertEqual(m.unmask(out), text)
        self.assertEqual(m.summary(), {'email': 1, 'id': 2, 'phone': 2})

    def test_structured_values_and_free_text(self):
        m = Masker(enabled=True)
        data = {'applicant_name': 'Abeba Hailu Gebre', 'phone_number': '0914000001', 'customer_number': '7788',
                'amount_requested': '60000.00', 'branch': 'Mekelle',
                'notes': 'Abeba Hailu Gebre runs the shop; Hailu said 7788 is her customer number; paid 7788.50'}
        out = m.mask_obj(data)
        self.assertEqual(out['applicant_name'], '[PERSON_1]')
        self.assertEqual(out['phone_number'], '[PHONE_1]')
        self.assertEqual(out['customer_number'], '[ACCOUNT_1]')
        self.assertEqual((out['amount_requested'], out['branch']), ('60000.00', 'Mekelle'))
        self.assertNotIn('Abeba', out['notes'])
        self.assertNotIn('Hailu', out['notes'])          # one name part alone is hidden too
        self.assertIn('paid 7788.50', out['notes'])       # an amount that starts the same is not
        self.assertEqual(m.unmask_obj(out)['notes'].count('Abeba Hailu Gebre'), 2)

    def test_same_value_same_placeholder_and_shared_parts(self):
        m = Masker(enabled=True)
        a = m.add('Tsega Berhe', PERSON)
        b = m.add('tsega  berhe', PERSON)
        c = m.add('Hagos Berhe', PERSON)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        out = m.mask('Berhe signed. Tsega too.')
        self.assertIn('Berhe signed', out)  # shared by two people: not guessed
        self.assertIn(f'{a} too', out)

    def test_json_cut_short_is_still_learned(self):
        m = Masker(enabled=True)
        text = '{"loans": [{"applicant_name": "Kidan Tesfay", "phone_number": "0912345678"}, {"applicant_na'
        msgs = m.mask_messages([{'role': 'tool', 'content': text}])
        self.assertNotIn('Kidan', msgs[0]['content'])
        self.assertNotIn('0912345678', msgs[0]['content'])

    def test_names_typed_by_the_user(self):
        district = District.objects.create(name='AP D')
        LoanRequest.objects.create(
            loan_request_id='LR-AP-1', applicant_name='Mulu Gebremedhin', phone_number='0911000000',
            amount_requested=Decimal('1000'), reason='x', category=LoanCategory.objects.create(name='AP'),
            branch=Branch.objects.create(name='AP B', district=district),
            collateral=CollateralType.objects.create(name='AP C'))
        m = Masker(enabled=True)
        msgs = m.mask_messages([
            {'role': 'user', 'content': 'What is the status of Mulu Gebremedhin? Also open a loan for Selam Kahsu'}])
        self.assertNotIn('Mulu', msgs[0]['content'])
        self.assertNotIn('Selam Kahsu', msgs[0]['content'])

    def test_ethiopic_names(self):
        m = Masker(enabled=True)
        m.learn({'applicant_name': 'ሰላም ካሕሱ'})
        out = m.mask('ሰላም ካሕሱ ናይ ንግዲ ልቓሕ')
        self.assertTrue(out.startswith('[PERSON_1]'))

    def test_off_sends_as_is(self):
        m = Masker(enabled=False)
        self.assertEqual(m.mask('0911223344'), '0911223344')
        self.assertEqual(m.mask_obj({'applicant_name': 'X Y'}), {'applicant_name': 'X Y'})

    def test_setting_controls_default(self):
        self.assertTrue(Masker().enabled)
        AIProviderSettings.objects.create(mask_personal_data=False)
        self.assertFalse(Masker().enabled)


@override_settings(AGENT_LLM_PROVIDER='openai', OPENAI_API_KEY='test-key', MFA_REQUIRED=False)
class AssistMaskingTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='AM Dist')
        self.branch = Branch.objects.create(name='AM Branch', district=district)
        self.bm = User.objects.create_user(username='am_bm', password='pass', phone_number='0911600001',
                                           role='branch_manager', branch=self.branch, district=district)
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-AM-1', applicant_name='Abeba Hailu', phone_number='0914999888',
            amount_requested=Decimal('60000'), reason='Shop', category=LoanCategory.objects.create(name='AM'),
            branch=self.branch, district=district, collateral=CollateralType.objects.create(name='AM C'))
        LoanGuarantor.objects.create(loan_request=self.loan, full_name='Tsega Berhe', phone_number='0914000001')
        self.sent = []

    def _fake(self, messages, tools=None, **kw):
        self.sent.append(json.loads(json.dumps(messages)))
        if not any(m.get('role') == 'tool' for m in messages):
            user_msg = messages[-1]['content']
            token = user_msg.split('status of ')[1].split('?')[0]
            return {'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [{
                'id': 'c1', 'type': 'function',
                'function': {'name': 'find_loans', 'arguments': json.dumps({'query': token})}}]}}]}
        return {'choices': [{'message': {'role': 'assistant',
                                         'content': 'Found [PERSON_1] (LR-AM-1).'}}]}

    def test_model_never_sees_names_but_user_gets_them(self):
        c = Client()
        c.force_login(self.bm)
        with patch('loans.agent_chat._openai_chat', side_effect=self._fake):
            res = c.post(reverse('agent_chat_api'), data=json.dumps({'message': 'What is the status of Abeba Hailu?'}),
                         content_type='application/json')
        body = res.json()
        self.assertTrue(body.get('ok'), body)
        everything_sent = json.dumps(self.sent)
        for secret in ('Abeba', 'Hailu', '0914999888'):
            self.assertNotIn(secret, everything_sent)
        self.assertIn('LR-AM-1', everything_sent)
        # The tool ran with the real name (it found the loan) and the answer has the real values back.
        find = next(t for t in body['tools'] if t['tool'] == 'find_loans')
        self.assertTrue(find['ok'], find)
        self.assertIn('Abeba Hailu', body['reply'])
        self.assertTrue(body['privacy']['masked'])
        self.assertGreater(sum(body['privacy']['hidden'].values()), 0)

    def test_setting_off_sends_real_values(self):
        AIProviderSettings.objects.create(mask_personal_data=False)
        c = Client()
        c.force_login(self.bm)

        def fake(messages, tools=None, **kw):
            self.sent.append(json.loads(json.dumps(messages)))
            return {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]}

        with patch('loans.agent_chat._openai_chat', side_effect=fake):
            c.post(reverse('agent_chat_api'), data=json.dumps({'message': 'Status of Abeba Hailu?'}),
                   content_type='application/json')
        self.assertIn('Abeba Hailu', json.dumps(self.sent))


@override_settings(AGENT_LLM_PROVIDER='openai', OPENAI_API_KEY='test-key')
class MemoMaskingTests(TestCase):
    def test_memo_facts_are_masked(self):
        from loans import committee_memo

        sent = []

        def fake(messages, **kw):
            sent.append(messages)
            return {'choices': [{'message': {'content': json.dumps(
                {'summary': 'The applicant, [PERSON_1], asks for a shop loan.', 'questions': []})}}]}

        facts = {'loan_request_id': 'LR-M-1', 'applicant_name': 'Dropped Name',
                 'guarantors': [{'full_name': 'Tsega Berhe', 'phone_number': '0914000001'}],
                 'officer_comment': 'Tsega Berhe also guarantees another loan; call 0914000001.'}
        with patch('loans.agent_chat._openai_chat', side_effect=fake):
            out = committee_memo._ai_draft(facts)
        payload = json.dumps(sent)
        for secret in ('Tsega', 'Berhe', '0914000001', 'Dropped Name'):
            self.assertNotIn(secret, payload)
        self.assertIn('Tsega Berhe', out['summary'])


class SettingsPageTests(TestCase):
    def test_superuser_turns_masking_off_and_on(self):
        admin = User.objects.create_user(username='ap_su', password='pass', phone_number='0911600009',
                                         role='superadmin', is_superuser=True, is_staff=True)
        c = Client()
        c.force_login(admin)
        page = c.get(reverse('manage_ai_settings'))
        self.assertContains(page, 'mask_personal_data')
        c.post(reverse('manage_ai_settings'), {'enabled': 'on', 'model': ''})
        self.assertFalse(AIProviderSettings.objects.get().mask_personal_data)
        c.post(reverse('manage_ai_settings'), {'enabled': 'on', 'model': '', 'mask_personal_data': 'on'})
        self.assertTrue(AIProviderSettings.objects.get().mask_personal_data)
