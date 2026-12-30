"""Hide personal data from the AI model.

Before anything is sent to the AI provider, names, phone numbers, ID numbers
(Fayda FIN, TIN, kebele ID, passport), customer and account numbers, emails,
addresses and business names are replaced with placeholders such as [PERSON_1]
or [PHONE_2]. The same value always gets the same placeholder within one
request, so the model can still reason ("[PERSON_1] guarantees two loans").

What the model sends back (its answer and the arguments of the tools it calls)
is put back to the real values before a tool runs or the user sees the answer.
Loan IDs, amounts, dates, branches, statuses and staff roles are not personal and
are sent as they are.

Where values come from:
* fields with a personal-data name in tool results, the loan draft and the
  committee memo facts (applicant_name, phone_number, fayda_fin, …);
* patterns: Ethiopian mobile numbers, 10–16 digit ID / account numbers, emails;
* names the user types that match an applicant or guarantor on file, or that
  follow "for", "applicant", "client", "borrower" or "guarantor".

Settings → AI assistant can turn this off (for testing only); it is on by default.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger('decsi.ai_privacy')

PERSON, PHONE, ID, ACCOUNT, EMAIL, ADDRESS, ORG = 'PERSON', 'PHONE', 'ID', 'ACCOUNT', 'EMAIL', 'ADDRESS', 'ORG'

KEY_KINDS: Dict[str, str] = {}
for _k in ('applicant_name', 'applicant_name_en', 'applicant_name_display', 'full_name', 'full_name_en',
           'full_name_display', 'signer_name', 'typed_name', 'spouse_name', 'owner_name',
           'guarantor_name', 'customer_name', 'fayda_name', 'cbs_name', 'borrower_name', 'borrower',
           'member_name', 'grantor_name', 'contact_name', 'contact_person', 'next_of_kin', 'father_name',
           'mother_name', 'witness_name'):
    KEY_KINDS[_k] = PERSON
for _k in ('phone_number', 'phone', 'mobile', 'signer_phone', 'alt_phone', 'contact_phone', 'spouse_phone'):
    KEY_KINDS[_k] = PHONE
for _k in ('id_number', 'signer_id_number', 'fayda_fin', 'fin', 'fan', 'tin', 'tin_number', 'national_id',
           'kebele_id', 'passport_number', 'date_of_birth', 'birth_date', 'dob'):
    KEY_KINDS[_k] = ID
for _k in ('customer_number', 'cbs_customer_number', 'cbs_loan_account', 'account_number', 'bank_account',
           'savings_account', 'account_no'):
    KEY_KINDS[_k] = ACCOUNT
for _k in ('email', 'email_address'):
    KEY_KINDS[_k] = EMAIL
for _k in ('declared_address', 'address', 'home_address', 'house_number', 'residence', 'kebele_or_site'):
    KEY_KINDS[_k] = ADDRESS
for _k in ('business_name', 'employer_or_business', 'employer'):
    KEY_KINDS[_k] = ORG

_EMPTY = {'', '-', '—', 'none', 'null', 'n/a', 'na', 'unknown', 'true', 'false'}
_WORD = r'0-9A-Za-zሀ-፿'
_PHONE_RE = re.compile(r'(?<![\d+])(?:\+?251[ -]?|0)[79]\d(?:[ -]?\d){7}(?![\d])')
_EMAIL_RE = re.compile(r'(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
# 10–16 digits, optionally grouped by 4 (Fayda FIN 12, FAN 16, TIN 10, bank accounts 10–16).
_NUM_BEFORE = r'(?<!\d)(?<!\d[.,])'
_NUM_AFTER = r'(?!\d|[.,]\d)'
_LONG_NUMBER_RE = re.compile(_NUM_BEFORE + r'(?:(?:\d{4}[ -]){2,3}\d{4}|\d{10,16})' + _NUM_AFTER)
_TOKEN_RE = re.compile(r'\[(PERSON|PHONE|ID|ACCOUNT|EMAIL|ADDRESS|ORG)_(\d+)\]')
_NAME_LEAD_RE = re.compile(
    r'\b(?:for|applicant|client|borrower|guarantor|customer|named|called)\s*[:\-]?\s+'
    r'((?:[A-Z][A-Za-z\'.-]+|[ሀ-፿]+)(?:\s+(?:[A-Z][A-Za-z\'.-]+|[ሀ-፿]+)){0,3})')


def masking_enabled() -> bool:
    from loans.ai_settings import get_ai_settings

    row = get_ai_settings()
    return True if row is None else bool(getattr(row, 'mask_personal_data', True))


def _key_value_re(keys: Iterable[str]) -> re.Pattern:
    names = '|'.join(sorted((re.escape(k) for k in keys), key=len, reverse=True))
    # "key": "value"  — also works on JSON cut short at the size limit.
    return re.compile(r'"(' + names + r')"\s*:\s*"((?:[^"\\]|\\.){1,200})"')


_KV_RE = _key_value_re(KEY_KINDS)


class Masker:
    """One masking session: learn values, mask what goes out, unmask what comes back."""

    def __init__(self, enabled: Optional[bool] = None):
        self.enabled = masking_enabled() if enabled is None else enabled
        self._token_for: Dict[Tuple[str, str], str] = {}
        self._value_for: Dict[str, str] = {}
        self._next: Counter = Counter()
        self._parts: Dict[str, Optional[str]] = {}  # single name word → token (None if shared)
        self.counts: Counter = Counter()

    # ---------------------------------------------------------------- learning
    def _norm(self, value: str) -> str:
        return ' '.join(str(value).split()).casefold()

    def add(self, value: Any, kind: str) -> Optional[str]:
        """Register one personal value. Returns its placeholder."""
        if not self.enabled or value is None or isinstance(value, bool):
            return None
        text = ' '.join(str(value).split())
        if text.casefold() in _EMPTY or len(text) < (3 if kind == PERSON else 4) or _TOKEN_RE.fullmatch(text):
            return None
        if kind == PERSON and not re.search(r'[A-Za-zሀ-፿]', text):
            return None
        key = (kind, self._norm(text))
        token = self._token_for.get(key)
        if token is None:
            self._next[kind] += 1
            token = f'[{kind}_{self._next[kind]}]'
            self._token_for[key] = token
            self._value_for[token] = text
            if kind == PERSON:
                for part in text.split():
                    if len(part) >= 3 and part.casefold() not in _EMPTY:
                        p = part.casefold()
                        self._parts[p] = token if self._parts.get(p, token) == token else None
        return token

    def learn(self, data: Any, kind_hint: str = '') -> None:
        """Walk a dict / list from a tool or the story and register values under personal-data keys."""
        if not self.enabled:
            return
        if isinstance(data, dict):
            for k, v in data.items():
                kind = KEY_KINDS.get(str(k).lower())
                if kind and isinstance(v, (str, int)) and not isinstance(v, bool):
                    self.add(v, kind)
                else:
                    self.learn(v)
        elif isinstance(data, (list, tuple)):
            for v in data:
                self.learn(v)

    def learn_text(self, text: str) -> None:
        """Register "key": "value" pairs inside JSON text (also when cut short)."""
        if not self.enabled or not text:
            return
        for m in _KV_RE.finditer(text):
            try:
                value = json.loads(f'"{m.group(2)}"')
            except ValueError:
                value = m.group(2)
            self.add(value, KEY_KINDS[m.group(1)])

    def learn_typed_names(self, text: str) -> None:
        """Names the user typed: ones that follow 'for/applicant/…', and ones that match people on file."""
        if not self.enabled or not text:
            return
        for m in _NAME_LEAD_RE.finditer(text):
            self.add(m.group(1), PERSON)
        for name in _names_on_file(text):
            self.add(name, PERSON)

    # ---------------------------------------------------------------- masking
    def _sub_values(self, text: str) -> str:
        items = sorted(self._token_for.items(), key=lambda kv: len(kv[0][1]), reverse=True)
        for (kind, norm), token in items:
            value = self._value_for[token]
            pattern = r'\s+'.join(re.escape(w) for w in value.split())
            if re.fullmatch(r'[\d\s+-]+', value):
                # Numbers: never cut into an amount such as 12345.50 or 1,234
                rx = rf'(?<![\d.,]){pattern}(?![\d]|[.,]\d)'
            else:
                rx = rf'(?<![{_WORD}]){pattern}(?![{_WORD}])'
            text, n = re.subn(rx, token, text, flags=re.IGNORECASE)
            self.counts[kind] += n
        for part, token in self._parts.items():
            if token is None:
                continue
            text, n = re.subn(rf'(?<![{_WORD}\[_]){re.escape(part)}(?![{_WORD}\]])', token, text, flags=re.IGNORECASE)
            self.counts[PERSON] += n
        return text

    def _sub_patterns(self, text: str) -> str:
        def repl(kind):
            def inner(m):
                return self.add(m.group(0), kind) or m.group(0)
            return inner

        for regex, kind in ((_EMAIL_RE, EMAIL), (_PHONE_RE, PHONE), (_LONG_NUMBER_RE, ID)):
            text, n = regex.subn(repl(kind), text)
            self.counts[kind] += n
        return text

    def mask(self, text: Any) -> Any:
        if not self.enabled or not isinstance(text, str) or not text:
            return text
        return self._sub_patterns(self._sub_values(text))

    def mask_obj(self, data: Any) -> Any:
        """Mask a JSON-able structure: personal keys become placeholders, free text is scanned."""
        if not self.enabled:
            return data
        self.learn(data)
        if isinstance(data, dict):
            out = {}
            for k, v in data.items():
                kind = KEY_KINDS.get(str(k).lower())
                if kind and isinstance(v, (str, int)) and not isinstance(v, bool):
                    token = self.add(v, kind)
                    if token:
                        self.counts[kind] += 1
                    out[k] = token or v
                else:
                    out[k] = self.mask_obj(v)
            return out
        if isinstance(data, list):
            return [self.mask_obj(v) for v in data]
        if isinstance(data, str):
            return self.mask(data)
        return data

    def mask_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Chat messages for the provider: learn from all of them first, then mask each one."""
        if not self.enabled:
            return messages
        for m in messages:
            content = m.get('content')
            if isinstance(content, str):
                self.learn_text(content)
                if m.get('role') == 'user':
                    self.learn_typed_names(content)
            for tc in m.get('tool_calls') or []:
                self.learn_text((tc.get('function') or {}).get('arguments') or '')
        out = []
        for m in messages:
            mm = dict(m)
            if isinstance(mm.get('content'), str):
                mm['content'] = self.mask(mm['content'])
            if mm.get('tool_calls'):
                calls = []
                for tc in mm['tool_calls']:
                    tc2 = dict(tc)
                    fn = dict(tc2.get('function') or {})
                    if isinstance(fn.get('arguments'), str):
                        fn['arguments'] = self.mask(fn['arguments'])
                    tc2['function'] = fn
                    calls.append(tc2)
                mm['tool_calls'] = calls
            out.append(mm)
        return out

    # ---------------------------------------------------------------- unmasking
    def unmask(self, text: Any) -> Any:
        if not self.enabled or not isinstance(text, str) or '[' not in text:
            return text
        return _TOKEN_RE.sub(lambda m: self._value_for.get(m.group(0), m.group(0)), text)

    def unmask_obj(self, data: Any) -> Any:
        if not self.enabled:
            return data
        if isinstance(data, dict):
            return {k: self.unmask_obj(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self.unmask_obj(v) for v in data]
        return self.unmask(data)

    def summary(self) -> Dict[str, int]:
        """How many values were hidden, by kind (never the values)."""
        return {k.lower(): v for k, v in sorted(self.counts.items()) if v}

    def log(self, where: str) -> None:
        if self.enabled and self.counts:
            logger.info('ai request %s: personal data hidden %s', where, self.summary())


def _names_on_file(text: str, limit: int = 40) -> List[str]:
    """Two- to four-word phrases in the text that are the name of an applicant or guarantor on file."""
    from django.db.models.functions import Lower

    from loans.models import LoanGuarantor, LoanRequest

    words = re.findall(r"[A-Za-z][A-Za-z'.-]+|[ሀ-፿]+", text or '')
    phrases = []
    for n in (4, 3, 2):
        for i in range(len(words) - n + 1):
            chunk = words[i:i + n]
            if all(w[0].isupper() or 'ሀ' <= w[0] <= '፿' for w in chunk):
                phrases.append(' '.join(chunk).casefold())
    phrases = list(dict.fromkeys(phrases))[:limit]
    if not phrases:
        return []
    try:
        found = set(LoanRequest.objects.annotate(n=Lower('applicant_name')).filter(n__in=phrases)
                    .values_list('applicant_name', flat=True)[:limit])
        found |= set(LoanGuarantor.objects.annotate(n=Lower('full_name')).filter(n__in=phrases)
                     .values_list('full_name', flat=True)[:limit])
        found |= set(LoanRequest.objects.annotate(n=Lower('applicant_name_en')).filter(n__in=phrases)
                     .values_list('applicant_name_en', flat=True)[:limit])
        found |= set(LoanGuarantor.objects.annotate(n=Lower('full_name_en')).filter(n__in=phrases)
                     .values_list('full_name_en', flat=True)[:limit])
    except Exception:
        logger.warning('name lookup for masking failed', exc_info=True)
        return []
    return sorted(found, key=len, reverse=True)
