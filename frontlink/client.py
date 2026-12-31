"""
Core: signed HTTP client for the front. Every connection starts here.

Settings:
  FRONTLINK_URL         https://apply.example.et  (the front's base address)
  FRONTLINK_SECRET      shared secret, at least 32 characters (same on both servers)
  FRONTLINK_KEY_ID      optional key name (default "core")
  FRONTLINK_VERIFY_TLS  "true" (default), "false", or a CA bundle path
Outbound proxies: the standard HTTPS_PROXY environment variable is honoured.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlencode, urlsplit

from django.conf import settings

from frontlink import signing


class LinkError(Exception):
    """The front could not be reached, or refused the request."""


def base_url() -> str:
    return (getattr(settings, 'FRONTLINK_URL', '') or '').strip().rstrip('/')


def configured() -> bool:
    return bool(base_url()) and signing.configured()


def _verify():
    raw = getattr(settings, 'FRONTLINK_VERIFY_TLS', True)
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip()
    if text.lower() in ('', '1', 'true', 'yes', 'on'):
        return True
    if text.lower() in ('0', 'false', 'no', 'off'):
        return False
    return text


# transport(method, url, headers, body, timeout) -> (status, headers, content)
Transport = Callable[[str, str, Dict[str, str], bytes, float], tuple]


def requests_transport(method, url, headers, body, timeout):
    import requests

    try:
        resp = requests.request(method, url, headers=headers, data=body or None,
                                timeout=timeout, verify=_verify())
    except requests.RequestException as exc:
        raise LinkError(f'Front not reachable: {exc}') from exc
    return resp.status_code, dict(resp.headers), resp.content


class FrontClient:
    def __init__(self, transport: Optional[Transport] = None, base: Optional[str] = None):
        self.transport = transport or requests_transport
        self.base = (base if base is not None else base_url()).rstrip('/')

    def _request(self, method: str, path: str, *, data: Any = None, query: Optional[dict] = None,
                 timeout: float = 30.0) -> tuple:
        if query:
            path = f'{path}?{urlencode(query)}'
        body = b'' if data is None else json.dumps(data).encode('utf-8')
        prefix = urlsplit(self.base).path.rstrip('/')
        headers = signing.sign(method, prefix + path, body)
        headers['Content-Type'] = 'application/json'
        status, resp_headers, content = self.transport(method, self.base + path, headers, body, timeout)
        if status >= 400:
            try:
                reason = json.loads(content.decode('utf-8')).get('error') or ''
            except Exception:
                reason = (content or b'')[:200].decode('utf-8', 'replace')
            raise LinkError(f'Front answered {status}: {reason}')
        return status, resp_headers, content

    def _json(self, method, path, **kw) -> Dict[str, Any]:
        _status, _h, content = self._request(method, path, **kw)
        try:
            return json.loads(content.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError) as exc:
            raise LinkError('Front sent an unreadable answer.') from exc

    def pull(self, *, wait: int = 25, limit: int = 10):
        return self._json('POST', '/frontlink/pull/', data={'wait': wait, 'limit': limit},
                          timeout=wait + 20).get('items') or []

    def ack(self, results):
        return self._json('POST', '/frontlink/ack/', data={'results': results})

    def push(self, messages):
        return self._json('POST', '/frontlink/push/', data={'messages': messages}, timeout=120)

    def fetch_file(self, item_id: str, key: str) -> bytes:
        _s, _h, content = self._request('GET', '/frontlink/file/', query={'item': item_id, 'key': key},
                                        timeout=120)
        return content

    def health(self):
        return self._json('GET', '/frontlink/health/', timeout=15)
