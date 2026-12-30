"""Optional spelling of a person's name in English (Latin) letters.

Names are stored as typed, often in Tigrinya or Amharic (Ge'ez script). Staff,
letters, CBS exports and searches by staff who type in English need a Latin
spelling too, so loans and guarantors carry an optional second name field.
"""

import re

from django import forms
from django.utils.translation import gettext_lazy as _

# Letters A–Z plus the separators found in names: space, hyphen, apostrophe, dot.
_LATIN_NAME = re.compile(r"^[A-Za-z][A-Za-z .'\-]*$")
_ETHIOPIC = re.compile('[ሀ-᎟ⶀ-⷟꬀-꬯]')

LABEL = _('Name in English letters')
HELP = _('Optional. Spell the name in English letters if it is written in Tigrinya or Amharic.')


def has_ethiopic(value: str) -> bool:
    return bool(_ETHIOPIC.search(value or ''))


def clean_latin_name(value: str) -> str:
    """Collapse spaces and reject anything other than Latin letters and name separators."""
    name = ' '.join((value or '').split())
    if not name:
        return ''
    if not _LATIN_NAME.match(name):
        raise forms.ValidationError(_('Use English letters only (A–Z), spaces, hyphens or apostrophes.'))
    return name[:255]


def with_english(name: str, name_en: str) -> str:
    """'ሓጎስ ተስፋይ (Hagos Tesfay)'; just the name when there is no different English spelling."""
    name = (name or '').strip()
    name_en = (name_en or '').strip()
    if not name_en or name_en.lower() == name.lower():
        return name
    if not name:
        return name_en
    return f'{name} ({name_en})'


def latin_name_field() -> forms.CharField:
    """Optional form field; the form sets the input's CSS class."""
    return forms.CharField(
        label=LABEL, help_text=HELP, max_length=255, required=False,
        widget=forms.TextInput(attrs={
            'autocomplete': 'off', 'lang': 'en', 'autocapitalize': 'words',
            'spellcheck': 'false',
        }),
    )
