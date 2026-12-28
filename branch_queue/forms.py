from datetime import datetime

from django import forms
from django.utils import timezone

from loans.forms import apply_form_control
from django.utils.translation import gettext_lazy as _


class _BaseTicketForm(forms.Form):
    customer_name = forms.CharField(max_length=255, label=_('Full name'))
    phone_number = forms.CharField(max_length=15, label=_('Mobile number'))
    customer_number = forms.CharField(
        max_length=40, required=False, label=_('DECSI customer number (if you have one)'),
    )
    category = forms.ModelChoiceField(queryset=None, required=False, label=_('Loan type'), empty_label=_('Not sure yet'))
    note = forms.CharField(max_length=255, required=False, label=_('What do you need?'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from loans.models import LoanCategory

        self.fields['category'].queryset = LoanCategory.objects.order_by('name')

    def clean_phone_number(self):
        from loans.services.adopay import normalize_phone

        phone = (self.cleaned_data.get('phone_number') or '').strip()
        if not normalize_phone(phone):
            raise forms.ValidationError(_('Enter an Ethiopian mobile number (09… or 07…).'))
        return phone


class JoinQueueForm(_BaseTicketForm):
    """Public: join today's line or book an appointment."""

    WHEN_NOW = 'now'
    WHEN_APPOINTMENT = 'appointment'

    district = forms.ModelChoiceField(queryset=None, label=_('District'))
    branch = forms.ModelChoiceField(queryset=None, label=_('Branch'))
    when = forms.ChoiceField(
        choices=[(WHEN_NOW, _('Join the line now')), (WHEN_APPOINTMENT, _('Book an appointment'))],
        widget=forms.RadioSelect, initial=WHEN_NOW, label=_('When'),
    )
    appointment_date = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    appointment_time = forms.TimeField(required=False, widget=forms.Select(choices=[]), label=_('Time'))

    field_order = [
        'district', 'branch', 'category', 'customer_name', 'phone_number', 'customer_number',
        'note', 'when', 'appointment_date', 'appointment_time',
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from loans.models import Branch, District

        self.fields['district'].queryset = District.objects.order_by('name')
        self.fields['branch'].queryset = Branch.objects.order_by('name')
        apply_form_control(self)

    def clean(self):
        data = super().clean()
        branch, district = data.get('branch'), data.get('district')
        if branch and district and branch.district_id != district.id:
            self.add_error('branch', _('Choose a branch in the selected district.'))
        if data.get('when') == self.WHEN_APPOINTMENT:
            day, at = data.get('appointment_date'), data.get('appointment_time')
            if not day or not at:
                self.add_error('appointment_date', _('Choose the appointment date and time.'))
            else:
                data['appointment_at'] = timezone.make_aware(datetime.combine(day, at))
        return data


class WalkInForm(_BaseTicketForm):
    """Staff: add a customer standing at the branch."""

    priority = forms.BooleanField(required=False, label=_('Priority (elderly, disability, …)'))
    priority_reason = forms.CharField(max_length=160, required=False, label=_('Priority reason'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self)
