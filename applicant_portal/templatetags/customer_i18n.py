"""Customer-page helpers for Tigrinya / English."""
from django import template
from django.template.defaultfilters import date as date_filter
from django.utils.translation import get_language

register = template.Library()


@register.filter(expects_localtime=True, is_safe=False)
def cdate(value, en_format='j M Y'):
    """Date in the English format given, or day/month/year in Tigrinya (no English month names)."""
    if not value:
        return ''
    if (get_language() or '').startswith('en'):
        return date_filter(value, en_format)
    return date_filter(value, 'd/m/Y H:i' if any(c in en_format for c in 'GHgh') else 'd/m/Y')
