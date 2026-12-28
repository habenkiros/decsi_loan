"""OpenAI key and model: Settings → AI assistant first, then the server environment.

Every AI caller (DECSI Assist, committee memo, document checks) reads the key
through here, so a key saved in the hub works everywhere without a restart.
"""
from __future__ import annotations

from django.conf import settings
from django.utils.translation import gettext as _
from django.db.utils import DatabaseError


def get_ai_settings():
    """The settings row, or None when nothing was saved (or the table isn't there yet)."""
    from loans.models import AIProviderSettings

    try:
        return AIProviderSettings.objects.order_by('pk').first()
    except DatabaseError:
        return None


def ai_enabled() -> bool:
    row = get_ai_settings()
    return True if row is None else bool(row.enabled)


def saved_api_key() -> str:
    from loans.security import decrypt_mfa_secret

    row = get_ai_settings()
    if row is None or not row.api_key_encrypted:
        return ''
    return (decrypt_mfa_secret(row.api_key_encrypted) or '').strip()


def openai_api_key() -> str:
    """Key to use now: the one saved in the hub, else OPENAI_API_KEY; '' when AI is off."""
    if not ai_enabled():
        return ''
    return saved_api_key() or (getattr(settings, 'OPENAI_API_KEY', None) or '').strip()


def key_source() -> str:
    """'hub', 'server' or '' — where the key in use comes from."""
    if saved_api_key():
        return 'hub'
    if (getattr(settings, 'OPENAI_API_KEY', None) or '').strip():
        return 'server'
    return ''


def openai_model() -> str:
    row = get_ai_settings()
    if row is not None and (row.model or '').strip():
        return row.model.strip()
    return getattr(settings, 'OPENAI_MODEL', None) or 'gpt-4o-mini'


def openai_base_url() -> str:
    return (getattr(settings, 'OPENAI_BASE_URL', None) or 'https://api.openai.com/v1').rstrip('/')


def test_openai_key(api_key: str) -> tuple[bool, str]:
    """Ask OpenAI whether the key works (lists models). Returns (ok, short reason)."""
    import requests

    if not api_key:
        return False, _('no key')
    headers = {'Authorization': f'Bearer {api_key}'}
    if (getattr(settings, 'OPENAI_API_VERSION', None) or '').strip():
        headers['api-key'] = api_key
    try:
        resp = requests.get(f'{openai_base_url()}/models', headers=headers, timeout=15)
    except requests.RequestException as exc:
        return False, _('could not reach the server (%(err)s)') % {'err': exc.__class__.__name__}
    if resp.status_code == 200:
        return True, 'ok'
    if resp.status_code in (401, 403):
        return False, _('the key was refused')
    return False, f'HTTP {resp.status_code}'
