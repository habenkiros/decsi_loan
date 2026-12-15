from decimal import Decimal

from django import forms

from group_lending.models import GroupMember, LoanGroup
from loans.forms import HubModelForm, apply_form_control


class LoanGroupForm(HubModelForm):
    class Meta:
        model = LoanGroup
        fields = ['name', 'branch', 'kebele', 'meeting_day', 'formed_on', 'notes']
        widgets = {
            'formed_on': forms.DateInput(attrs={'type': 'date'}),
            'notes': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        from loans.models import Branch

        branch_id = getattr(user, 'branch_id', None)
        district_id = getattr(user, 'district_id', None)
        role = getattr(user, 'role', '') or ''
        if branch_id and role not in ('admin', 'superadmin', 'credit_head', 'district_manager'):
            self.fields['branch'].queryset = Branch.objects.filter(pk=branch_id)
            self.fields['branch'].initial = branch_id
        elif role == 'district_manager' and district_id:
            self.fields['branch'].queryset = Branch.objects.filter(district_id=district_id)


class GroupMemberForm(HubModelForm):
    class Meta:
        model = GroupMember
        fields = [
            'full_name', 'phone_number', 'customer_number', 'fayda_fin', 'role',
            'business_activity', 'savings_balance',
        ]

    def clean_phone_number(self):
        from loans.services.adopay import normalize_phone

        phone = (self.cleaned_data.get('phone_number') or '').strip()
        if not normalize_phone(phone):
            raise forms.ValidationError('Enter an Ethiopian mobile number (09… or 07…).')
        return phone

    def clean(self):
        data = super().clean()
        group = self.instance.group if self.instance.group_id else getattr(self, 'group', None)
        if group and data.get('role') == GroupMember.ROLE_LEADER:
            others = group.members.filter(is_active=True, role=GroupMember.ROLE_LEADER)
            if self.instance.pk:
                others = others.exclude(pk=self.instance.pk)
            if others.exists():
                self.add_error('role', 'This group already has a leader.')
        return data


class StartApplicationForm(forms.Form):
    category = forms.ModelChoiceField(queryset=None, label='Loan type')
    purpose = forms.CharField(widget=forms.Textarea(attrs={'rows': 2}))
    term_months = forms.IntegerField(min_value=1, max_value=60, initial=12)
    annual_rate_pct = forms.DecimalField(
        min_value=Decimal('0'), max_value=Decimal('100'), decimal_places=2, initial=Decimal('18.00'),
        label='Annual rate (%)',
    )
    officer = forms.ModelChoiceField(queryset=None, label='Loan officer')

    def __init__(self, *args, group=None, **kwargs):
        super().__init__(*args, **kwargs)
        from django.contrib.auth import get_user_model
        from loans.models import LoanCategory

        self.fields['category'].queryset = LoanCategory.objects.filter(
            lending_model__in=[LoanCategory.LENDING_SOLIDARITY, LoanCategory.LENDING_GROUP],
        ).order_by('name')
        users = get_user_model().objects.filter(
            is_active=True, role__in=['loan_officer', 'credit_loan_officer'],
        )
        if group is not None:
            users = users.filter(branch_id=group.branch_id) | users.filter(
                role='loan_officer', branch__isnull=True, district_id=group.branch.district_id,
            )
        self.fields['officer'].queryset = users.order_by('first_name', 'username').distinct()
        apply_form_control(self)
