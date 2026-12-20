"""Automatic display-order numbers for settings and catalog forms.

When a user adds an item, the order field is left out of the form and the item
gets the next number after the existing ones. When editing, the field is shown
so items can be moved, but it is optional: leaving it blank keeps the current
number.
"""
from decimal import Decimal

from django.db.models import Max


def next_number(queryset, field, step=1):
    """Highest value of ``field`` in ``queryset`` plus ``step`` (``step`` if empty)."""
    current = queryset.aggregate(m=Max(field))['m']
    return (current or 0) + step


class AutoOrderFormMixin:
    """ModelForm mixin: fill ``auto_order_field`` automatically.

    Subclasses set ``auto_order_field`` and implement ``next_order(instance)``,
    which gets the unsaved instance with every other field already set.
    """

    auto_order_field = 'order'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        name = self.auto_order_field
        if name not in self.fields:
            return
        if self.instance.pk is None:
            # Adding: the number is chosen on save.
            del self.fields[name]
        else:
            field = self.fields[name]
            field.required = False
            field.help_text = 'Leave blank to keep the current position.'

    def clean(self):
        cleaned = super().clean()
        name = self.auto_order_field
        if name in self.fields and cleaned.get(name) in (None, ''):
            cleaned[name] = getattr(self.instance, name)
        return cleaned

    def next_order(self, instance):
        raise NotImplementedError

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.pk is None:
            setattr(instance, self.auto_order_field, self.next_order(instance))
        if commit:
            instance.save()
            self.save_m2m()
        return instance


def format_decimal_order(value):
    """Decimal('1.10') -> '1.1', Decimal('2.00') -> '2'."""
    value = Decimal(value or 0)
    text = format(value.normalize(), 'f')
    return text


def next_child_decimal(parent_order, sibling_max):
    """Next order under a parent numbered like 1 -> 1.1, 1.2, …

    Uses steps of 0.1 while they fit (1.1 … 1.9), then 0.01 (1.91, 1.92 …),
    so the new item always sorts after its siblings and stays below the next
    parent number.
    """
    base = Decimal(parent_order or 0)
    top = base + 1
    if sibling_max is None or Decimal(sibling_max) < base:
        return base + Decimal('0.1')
    current = Decimal(sibling_max)
    tenths = current + Decimal('0.1')
    if tenths < top and (current * 10) == (current * 10).to_integral_value():
        return tenths
    return current + Decimal('0.01')


def next_child_label(parent_label, sibling_labels):
    """Next dotted label under ``parent_label``: '1.1' -> '1.1.1', '1.1.2', …"""
    prefix = f'{parent_label}.'
    highest = 0
    for label in sibling_labels:
        label = (label or '').strip()
        if label.startswith(prefix):
            tail = label[len(prefix):]
            if tail.isdigit():
                highest = max(highest, int(tail))
    return f'{prefix}{highest + 1}'
