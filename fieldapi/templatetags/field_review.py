from django import template
from django.urls import reverse

register = template.Library()


@register.inclusion_tag('fieldapi/_review_banner.html')
def field_review_banner(loan_request):
    from fieldapi.models import FieldReview

    count = 0
    if loan_request is not None and getattr(loan_request, 'pk', None):
        count = FieldReview.objects.filter(loan_request=loan_request, status=FieldReview.ST_PENDING).count()
    return {'count': count, 'url': reverse('field_hub:review', args=[loan_request.pk]) if count else ''}
