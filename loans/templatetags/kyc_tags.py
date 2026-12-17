from django import template

register = template.Library()


@register.inclusion_tag('loans/_kyc_chips.html')
def kyc_chips(loan, chips=None):
    """Fayda / document check / AML chips for a loan (pass precomputed chips on list pages)."""
    if chips is None:
        from loans.kyc_status import chips_for_loan

        chips = chips_for_loan(loan) if loan is not None and getattr(loan, 'pk', None) else []
    return {'chips': chips}
