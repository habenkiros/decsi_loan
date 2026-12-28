"""Settings → AI assistant: OpenAI key saved in the hub, encrypted, write-only."""
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from loans.agent_chat import resolve_llm_provider
from loans.ai_settings import openai_api_key, openai_model
from loans.models import AIProviderSettings

KEY = 'sk-test-' + 'a1b2c3d4e5f6g7h8i9j0' + 'WXYZ'


@override_settings(AGENT_LLM_PROVIDER='auto', OPENAI_API_KEY='', OPENAI_MODEL='gpt-4o-mini',
                   MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[])
class AISettingsTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser('ai_admin', 'a@x.test', 'x', role='superadmin', mfa_enabled=True)
        self.officer = User.objects.create_user('ai_lo', 'l@x.test', 'x', role='loan_officer')
        self.url = reverse('manage_ai_settings')

    def save(self, **data):
        self.client.force_login(self.admin)
        payload = {'action': 'save', 'enabled': 'on', 'model': '', 'api_key': ''}
        payload.update(data)
        return self.client.post(self.url, payload)

    def test_only_superusers_open_the_page(self):
        self.client.force_login(self.officer)
        self.assertNotEqual(self.client.get(self.url).status_code, 200)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_no_key_means_offline(self):
        self.assertEqual(openai_api_key(), '')
        self.assertEqual(resolve_llm_provider(), 'stub')

    def test_saved_key_is_used_encrypted_and_never_shown(self):
        self.assertEqual(self.save(api_key=KEY, model='gpt-4.1-mini').status_code, 302)
        row = AIProviderSettings.objects.get()
        self.assertNotIn(KEY, row.api_key_encrypted)
        self.assertEqual(row.api_key_last4, 'WXYZ')
        self.assertEqual(openai_api_key(), KEY)
        self.assertEqual(openai_model(), 'gpt-4.1-mini')
        self.assertEqual(resolve_llm_provider(), 'openai')
        page = self.client.get(self.url).content.decode()
        self.assertNotIn(KEY, page)
        self.assertIn('sk-…WXYZ', page)

    def test_blank_key_keeps_the_saved_one_and_remove_clears_it(self):
        self.save(api_key=KEY)
        self.save()
        self.assertEqual(openai_api_key(), KEY)
        self.save(remove_key='on')
        self.assertEqual(openai_api_key(), '')

    def test_turning_off_forces_offline_even_with_a_key(self):
        self.save(api_key=KEY)
        self.client.post(self.url, {'action': 'save', 'model': '', 'api_key': ''})  # enabled unticked
        self.assertEqual(openai_api_key(), '')
        self.assertEqual(resolve_llm_provider(), 'stub')

    @override_settings(OPENAI_API_KEY='sk-server-key-0000000000000000')
    def test_server_key_still_works_and_hub_key_wins(self):
        self.assertEqual(openai_api_key(), 'sk-server-key-0000000000000000')
        self.save(api_key=KEY)
        self.assertEqual(openai_api_key(), KEY)

    def test_bad_key_is_refused(self):
        self.save(api_key='not a key')
        self.assertFalse(AIProviderSettings.objects.exists())

    def test_test_button_does_not_save(self):
        self.client.force_login(self.admin)
        with patch('requests.get', return_value=MagicMock(status_code=200)) as get:
            resp = self.client.post(self.url, {'action': 'test', 'api_key': KEY, 'enabled': 'on', 'model': ''})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(get.called)
        self.assertFalse(AIProviderSettings.objects.exists())
        self.assertNotIn(KEY, resp.content.decode())
