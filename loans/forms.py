# loans/forms.py

from django import forms
from django.contrib.auth.forms import UserCreationForm, UserChangeForm
from django.db.models import Q
from django.forms.utils import pretty_name
from django.utils import translation
from django.utils.functional import Promise
from django.utils.translation import gettext
from .auto_order import AutoOrderFormMixin, next_number
from .models import (
    CustomUser, LoanRequest, District, Branch, Department, Region, Zone, City,
    LoanCategory, CollateralType, LoanApplicationDocumentType, LoanAppraisal, CollateralEstimationConfig,
    LoanRequestBasicInfo, AppraisalPurposeLine, AppraisalCreditHistoryEntry, AppraisalQualitativeFactor,
    AppraisalRiskMitigation, AppraisalCondition,
    AppraisalESChecklistItem, AppraisalTradeItem,
    ApprovalCommitteeLevel, ApprovalCommitteeMemberRule,
    QUALITATIVE_FACTOR_KEYS, qualitative_rating_field_choices,
    es_checklist_item_count,
)


_SKIP_FORM_CONTROL = (
    forms.CheckboxInput,
    forms.HiddenInput,
    forms.MultipleHiddenInput,
    forms.FileInput,
    forms.ClearableFileInput,
    forms.CheckboxSelectMultiple,
    forms.RadioSelect,
)


def apply_form_control(form):
    """Give every visible text/select widget a consistent hub input class."""
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, _SKIP_FORM_CONTROL):
            if isinstance(widget, forms.CheckboxInput):
                classes = widget.attrs.get('class', '').split()
                if 'form-check-input' not in classes and 'form-control' not in classes:
                    classes.append('form-check-input')
                    widget.attrs['class'] = ' '.join(classes)
            continue
        classes = widget.attrs.get('class', '').split()
        if 'form-control' not in classes:
            classes.append('form-control')
            widget.attrs['class'] = ' '.join(c for c in classes if c)


def _tr(value):
    if isinstance(value, str) or isinstance(value, Promise):
        text = str(value)
        return gettext(text) if text else value
    return value


def _tr_choices(choices):
    out = []
    for key, label in choices:
        if isinstance(label, (list, tuple)):
            out.append((_tr(key), _tr_choices(label)))
        else:
            out.append((key, _tr(label)))
    return out


def translate_form(form):
    """Hub screens in Tigrinya: translate labels, help text, choices and placeholders at build time.

    The English stays in the models and forms; strings without a Tigrinya entry stay English.
    """
    if (translation.get_language() or 'en').startswith('en'):
        return
    for name, field in form.fields.items():
        field.label = _tr(field.label if field.label is not None else pretty_name(name))
        if field.help_text:
            field.help_text = _tr(field.help_text)
        if getattr(field, 'empty_label', None):
            field.empty_label = _tr(field.empty_label)
        if isinstance(field, forms.ChoiceField) and not isinstance(field, forms.ModelChoiceField):
            try:
                field.choices = _tr_choices(list(field.choices))
            except (TypeError, ValueError):
                pass
        placeholder = field.widget.attrs.get('placeholder')
        if placeholder:
            field.widget.attrs['placeholder'] = _tr(placeholder)


class HubForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self)
        translate_form(self)


class HubModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_form_control(self)
        translate_form(self)


# Roles shown in user admin forms (exclude legacy aliases).
ACTIVE_USER_ROLE_CHOICES = [
    c for c in CustomUser.ROLE_CHOICES
    if c[0] not in ('operation_manager', 'credit_committee')
]


class DepartmentForm(AutoOrderFormMixin, HubModelForm):
    auto_order_field = 'sort_order'

    def next_order(self, instance):
        return next_number(Department.objects.all(), 'sort_order')

    class Meta:
        model = Department
        fields = ['key', 'name', 'is_active', 'sort_order']


class CustomUserCreationForm(UserCreationForm):
    class Meta:
        model = CustomUser
        fields = ['username', 'password1', 'password2', 'role', 'phone_number', 'department', 'district', 'branch']

    def __init__(self, *args, editor=None, **kwargs):
        from loans.user_admin import assignable_role_choices

        super().__init__(*args, **kwargs)
        self.fields['role'].choices = assignable_role_choices(editor, ACTIVE_USER_ROLE_CHOICES)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('sort_order', 'name')
        self.fields['department'].required = False
        self.fields['branch'].queryset = Branch.objects.none()

        if 'district' in self.data:
            try:
                district_id = int(self.data.get('district'))
                self.fields['branch'].queryset = Branch.objects.filter(district_id=district_id).order_by('name')
            except (ValueError, TypeError):
                pass
        elif self.instance.pk and self.instance.district:
            self.fields['branch'].queryset = self.instance.district.branch_set.order_by('name')
        apply_form_control(self)

class CustomUserChangeForm(UserChangeForm):
    # Django's UserChangeForm adds a read-only password field whose help text
    # links to "../password/", which only exists inside Django admin. Staff set
    # passwords from the "Set new password" page instead (set_user_password).
    password = None

    class Meta:
        model = CustomUser
        fields = ['username', 'email', 'role', 'phone_number', 'department', 'district', 'branch']

    def __init__(self, *args, editor=None, **kwargs):
        self.editor = editor
        self._was_superadmin = False
        super().__init__(*args, **kwargs)
        self._was_superadmin = bool(self.instance.pk and self.instance.role == 'superadmin')
        from loans.user_admin import assignable_role_choices
        self.fields['role'].choices = assignable_role_choices(editor, ACTIVE_USER_ROLE_CHOICES)
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('sort_order', 'name')
        self.fields['department'].required = False
        self.fields['branch'].queryset = Branch.objects.none()
        if 'district' in self.data:
            try:
                district_id = int(self.data.get('district'))
                self.fields['branch'].queryset = Branch.objects.filter(district_id=district_id).order_by('name')
            except (ValueError, TypeError):
                pass
        elif self.instance.pk and self.instance.district_id:
            self.fields['branch'].queryset = Branch.objects.filter(
                district_id=self.instance.district_id,
            ).order_by('name')
        apply_form_control(self)

    def clean_role(self):
        role = self.cleaned_data.get('role')
        if self._was_superadmin and role != 'superadmin':
            if self.editor is not None and self.editor.pk == self.instance.pk:
                raise forms.ValidationError(
                    'You cannot remove your own Super Administrator role. Ask another Super Administrator.'
                )
            others = CustomUser.objects.filter(role='superadmin', is_active=True).exclude(pk=self.instance.pk)
            if not others.exists():
                raise forms.ValidationError('This is the last active Super Administrator; add another one first.')
        return role

    def save(self, commit=True):
        user = super().save(commit=False)
        if self._was_superadmin and user.role != 'superadmin':
            # Moving off Super Administrator takes the full rights away too.
            user.is_superuser = False
            user.is_staff = False
        if commit:
            user.save()
            self.save_m2m()
        return user


class DistrictForm(HubModelForm):
    class Meta:
        model = District
        fields = ['name']


class BranchForm(HubModelForm):
    class Meta:
        model = Branch
        fields = ['district', 'name']


class RegionForm(HubModelForm):
    class Meta:
        model = Region
        fields = ['name']


class ZoneForm(HubModelForm):
    class Meta:
        model = Zone
        fields = ['region', 'name']


class CityForm(HubModelForm):
    class Meta:
        model = City
        fields = ['zone', 'name']

class LoanCategoryForm(HubModelForm):
    class Meta:
        model = LoanCategory
        fields = [
            'name', 'appraisal_mode', 'lending_model', 'processing_fee_etb', 'guarantors_required',
            'guarantor_min_salaried', 'guarantor_require_fayda', 'guarantor_require_verified_income',
            'guarantor_income_multiple', 'guarantor_max_open_guarantees', 'guarantor_max_days_past_due',
            'guarantor_require_spouse_consent',
            'collateral_lending_pct',
            'applicant_summary', 'applicant_eligibility', 'applicant_notes',
        ]
        widgets = {
            'applicant_eligibility': forms.Textarea(attrs={'rows': 4}),
            'applicant_notes': forms.Textarea(attrs={'rows': 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['guarantors_required'].required = False
        self.fields['guarantors_required'].widget.attrs.update({'min': 0, 'max': 5})
        self.fields['collateral_lending_pct'].required = False
        self.fields['collateral_lending_pct'].widget.attrs.update({'min': 1, 'max': 100, 'step': '0.01'})
        self.fields['guarantor_min_salaried'].required = False
        self.fields['guarantor_min_salaried'].widget.attrs.update({'min': 0, 'max': 5})
        self.fields['guarantor_income_multiple'].widget.attrs.update({'min': '0.5', 'step': '0.5'})

    def clean_guarantor_min_salaried(self):
        value = self.cleaned_data.get('guarantor_min_salaried') or 0
        need = self.cleaned_data.get('guarantors_required') or 0
        if value > need:
            raise forms.ValidationError('Cannot be more than the guarantors needed.')
        return value

    def clean_guarantor_income_multiple(self):
        value = self.cleaned_data.get('guarantor_income_multiple')
        if value is not None and value <= 0:
            raise forms.ValidationError('Use a number above 0, or leave blank for no limit.')
        return value

    def clean_guarantors_required(self):
        value = self.cleaned_data.get('guarantors_required') or 0
        if value > 5:
            raise forms.ValidationError('Use 5 or fewer.')
        return value

    def clean_collateral_lending_pct(self):
        from decimal import Decimal
        value = self.cleaned_data.get('collateral_lending_pct')
        if value is None:
            # Left blank: keep the product's current value (50 for a new product).
            return self.instance.collateral_lending_pct if self.instance.pk else Decimal('50')
        if value <= 0 or value > 100:
            raise forms.ValidationError('Use a percentage above 0 and up to 100.')
        return value


class CollateralTypeForm(HubModelForm):
    class Meta:
        model = CollateralType
        fields = ['name', 'kind']


PROCESS_ROLE_CHOICES = [
    c for c in CustomUser.ROLE_CHOICES if c[0] != 'credit_committee'
]


class ProcessPolicyForm(HubForm):
    """Settings → Process policy (superuser)."""

    require_risk_review_before_committee = forms.BooleanField(
        required=False,
        label='Require Risk & Compliance sign-off before committee',
        help_text='When on, the officer cannot submit to committee until Risk clears the file.',
    )
    require_sheets_in_order = forms.BooleanField(
        required=False,
        label='Fill appraisal sheets in order',
        help_text='When on, a sheet opens only after every earlier sheet is complete '
                  '(Sheet 1, then 2, …). The engineer\'s collateral estimate does not hold up Sheet 6, '
                  'but Finish still needs it.',
    )
    book_ops_roles = forms.MultipleChoiceField(
        required=True,
        choices=PROCESS_ROLE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label='Monitoring and Collections roles',
    )
    workout_decide_roles = forms.MultipleChoiceField(
        required=True,
        choices=PROCESS_ROLE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        label='Workout / write-off decision roles',
    )
    require_collateral_restriction = forms.BooleanField(
        required=False,
        label='Require government Collateral Restriction before disbursement',
        help_text='Applies to every loan. Officers cannot turn this off on the file.',
    )
    require_agreement_signatures = forms.BooleanField(
        required=False,
        label='Require digital loan agreement signatures before disbursement',
        help_text='Applies to every loan. Officers cannot turn this off on the file.',
    )
    require_title_search = forms.BooleanField(
        required=False,
        label='Require title / ownership search before disbursement',
    )
    require_mortgage_registration = forms.BooleanField(
        required=False,
        label='Require mortgage / restriction registration proof before disbursement',
    )
    require_notary_stamp = forms.BooleanField(
        required=False,
        label='Require notary / stamp-duty receipt before disbursement',
    )
    require_own_contribution = forms.BooleanField(
        required=False,
        label='Require borrower own-contribution / equity before first disbursement',
        help_text='Officers still enter and verify the amount on post-approval.',
    )
    require_legal_clearance = forms.BooleanField(
        required=False,
        label='Require Legal Administration clearance before disbursement',
        help_text=(
            'When on, and any collateral legal paper is required, Legal must stamp '
            'the file before Finance can disburse.'
        ),
    )
    enable_disbursement_tranches = forms.BooleanField(
        required=False,
        label='Allow staged (tranche) disbursement',
        help_text='When on, officers can add draw amounts on post-approval. When off, one disbursement only.',
    )


class LoanApplicationDocumentTypeForm(AutoOrderFormMixin, HubModelForm):
    """Superadmin: document type + per-type authentication rules."""

    def next_order(self, instance):
        return next_number(LoanApplicationDocumentType.objects.all(), 'order')
    class Meta:
        model = LoanApplicationDocumentType
        fields = [
            'name', 'order', 'is_required',
            'allowed_extensions', 'max_file_size_mb', 'auth_notes',
            'content_validation_sample', 'content_validation_min_matches',
            'content_validation_strict', 'content_extraction_mappings',
            'require_officer_verification', 'enable_ocr_match',
            'identity_match_fields', 'identity_match_strict',
            'enable_llm_check', 'enable_external_id', 'for_appraisal_mode',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'order': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'is_required': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'allowed_extensions': forms.TextInput(
                attrs={'class': 'form-control', 'placeholder': 'pdf,jpg,jpeg,png (blank = bank default)'},
            ),
            'max_file_size_mb': forms.NumberInput(
                attrs={'class': 'form-control', 'min': 1, 'placeholder': 'Bank default'},
            ),
            'auth_notes': forms.TextInput(attrs={'class': 'form-control'}),
            'content_validation_sample': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 6,
                    'placeholder': 'One expected phrase per line, e.g.\nFEDERAL DEMOCRATIC REPUBLIC OF ETHIOPIA\nIDENTITY CARD\nTrade License',
                },
            ),
            'content_validation_min_matches': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'content_validation_strict': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'content_extraction_mappings': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 5,
                    'placeholder': 'tin_number=TIN\nbusiness_name=Business Name\nfather_name=Father Name\ntin_number=regex:\\b(\\d{10})\\b',
                },
            ),
            'require_officer_verification': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'enable_ocr_match': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'identity_match_fields': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'applicant_name,phone_number,tin_number,business_name',
                },
            ),
            'identity_match_strict': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'enable_llm_check': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'enable_external_id': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }
        help_texts = {
            'allowed_extensions': 'Only these extensions accepted for this document type.',
            'max_file_size_mb': 'Leave empty to use the bank-wide default below.',
            'content_validation_sample': (
                'Paste phrases that must appear in a valid upload (one per line). '
                'The system reads PDF/image/DOCX text and rejects wrong documents.'
            ),
            'content_validation_min_matches': 'How many of the phrases above must be found in the file.',
            'content_validation_strict': 'Reject upload immediately when content validation fails.',
            'content_extraction_mappings': (
                'Map document labels to appraisal fields for auto-fill (Sheet 1 / 2). '
                'One per line: field_name=Label in document.'
            ),
            'identity_match_fields': (
                'Comma-separated loan fields to find in the document via OCR: '
                'applicant_name, phone_number, tin_number, business_name, fayda_fin.'
            ),
            'identity_match_strict': (
                'Reject upload when configured identity fields do not match loan data. '
                'Leave unchecked to accept upload but flag for officer review.'
            ),
        }

    def clean(self):
        cleaned = super().clean()
        phrases = []
        sample = cleaned.get('content_validation_sample') or ''
        for line in sample.splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                phrases.append(line)
        min_matches = cleaned.get('content_validation_min_matches') or 1
        if phrases and min_matches > len(phrases):
            raise forms.ValidationError(
                f'Minimum matches ({min_matches}) cannot exceed number of phrases ({len(phrases)}).'
            )
        return cleaned


class LoanApplicationDocumentTypeEditForm(LoanApplicationDocumentTypeForm):
    """Edit form includes official reference sample file upload."""

    class Meta(LoanApplicationDocumentTypeForm.Meta):
        fields = LoanApplicationDocumentTypeForm.Meta.fields + [
            'reference_sample',
            'use_reference_sample_validation',
            'reference_min_similarity',
        ]
        widgets = {
            **LoanApplicationDocumentTypeForm.Meta.widgets,
            'reference_sample': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.pdf,.jpg,.jpeg,.png'}),
            'use_reference_sample_validation': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'reference_min_similarity': forms.NumberInput(
                attrs={'class': 'form-control', 'step': '0.01', 'min': '0', 'max': '1'},
            ),
        }
        help_texts = {
            **LoanApplicationDocumentTypeForm.Meta.help_texts,
            'reference_sample': 'Upload the official blank/sample document (PDF or image). Save to analyze and seed validation rules.',
            'use_reference_sample_validation': 'Reject uploads that do not match the reference sample text/layout.',
            'reference_min_similarity': '0.08 is lenient for phone scans; increase to 0.15+ for stricter matching.',
        }


class DocumentAuthenticationDefaultsForm(HubForm):
    """Bank-wide defaults when a document type leaves size/extensions blank."""

    def __init__(self, *args, **kwargs):
        from .models import DocumentAuthenticationPolicy
        self.policy = DocumentAuthenticationPolicy.objects.first()
        if not self.policy:
            self.policy = DocumentAuthenticationPolicy()
        super().__init__(*args, **kwargs)
        self.fields['allowed_extensions'] = forms.CharField(
            required=True,
            initial=self.policy.allowed_extensions,
            widget=forms.TextInput(attrs={'class': 'form-control'}),
            help_text='Used when a document type does not set its own allowed extensions.',
        )
        self.fields['max_file_size_mb'] = forms.IntegerField(
            min_value=1,
            initial=self.policy.max_file_size_mb,
            widget=forms.NumberInput(attrs={'class': 'form-control'}),
            help_text='Used when a document type does not set its own max size.',
        )
        self.fields['require_verified_documents_for_collateral'] = forms.BooleanField(
            required=False,
            initial=self.policy.require_verified_documents_for_collateral,
            widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            help_text='Required document types must pass authentication before collateral.',
        )
        apply_form_control(self)

    def save(self):
        from .models import DocumentAuthenticationPolicy
        if not self.policy.pk:
            self.policy = DocumentAuthenticationPolicy.objects.create(
                allowed_extensions=self.cleaned_data['allowed_extensions'],
                max_file_size_mb=self.cleaned_data['max_file_size_mb'],
                require_verified_documents_for_collateral=self.cleaned_data['require_verified_documents_for_collateral'],
            )
        else:
            self.policy.allowed_extensions = self.cleaned_data['allowed_extensions']
            self.policy.max_file_size_mb = self.cleaned_data['max_file_size_mb']
            self.policy.require_verified_documents_for_collateral = self.cleaned_data['require_verified_documents_for_collateral']
            self.policy.save()
        return self.policy


class CollateralEstimationConfigForm(HubModelForm):
    """Superadmin: who does collateral estimation – loan officer or engineering team."""
    class Meta:
        model = CollateralEstimationConfig
        fields = ['mode']
        widgets = {
            'mode': forms.Select(attrs={'class': 'form-control'}),
        }

class LoanRequestForm(HubModelForm):
    class Meta:
        model = LoanRequest
        fields = [
            'customer_number',
            'fayda_fin',
            'applicant_name',
            'applicant_name_en',
            'phone_number',
            'category',
            'collateral',
            'amount_requested',
            'reason',
            'customer_history',
        ]
        widgets = {
            'date_requested': forms.DateInput(attrs={'type': 'date'}),
            'customer_number': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. 2000050042 Samrawit',
                'autocomplete': 'off',
                'inputmode': 'numeric',
            }),
            'fayda_fin': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': '12-digit Fayda FIN',
                'autocomplete': 'off',
                'inputmode': 'numeric',
                'id': 'id_fayda_fin',
            }),
            'applicant_name': forms.TextInput(attrs={'class': 'form-control'}),
            'applicant_name_en': forms.TextInput(attrs={
                'class': 'form-control', 'autocomplete': 'off', 'lang': 'en', 'spellcheck': 'false',
                'placeholder': 'e.g. Hagos Tesfay',
            }),
            'phone_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '09…'}),
            'amount_requested': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'reason': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'category': forms.Select(attrs={'class': 'form-control'}),
            'collateral': forms.Select(attrs={'class': 'form-control'}),
            'customer_history': forms.Select(attrs={'class': 'form-control'}),
        }
        labels = {
            'customer_number': 'Customer number',
            'fayda_fin': 'Fayda National ID (FIN)',
            'applicant_name': 'Applicant name',
            'applicant_name_en': 'Name in English letters',
            'phone_number': 'Phone number',
            'amount_requested': 'Amount requested (ETB)',
            'customer_history': 'New or existing customer',
        }
        help_texts = {
            'customer_number': '',
            'fayda_fin': '',
            'applicant_name': '',
            'applicant_name_en': 'Optional. Fill in when the name is in Tigrinya or Amharic.',
            'phone_number': '',
        }

    def __init__(self, *args, credit_origin=False, **kwargs):
        super(LoanRequestForm, self).__init__(*args, **kwargs)
        self.fields['customer_number'].required = True
        self.fields['customer_number'].error_messages = {
            'required': 'Enter the DECSI customer number.',
        }
        self.fields['fayda_fin'].required = False
        # Filled from Look up / clean(); required only after party resolve.
        self.fields['applicant_name'].required = False
        self.fields['phone_number'].required = False
        self.fields['phone_number'].initial = ''
        self.initial.setdefault('phone_number', '')
        if credit_origin:
            self.fields['branch'] = forms.ModelChoiceField(
                queryset=Branch.objects.select_related('district').order_by('district__name', 'name'),
                required=True,
                widget=forms.Select(attrs={'class': 'form-control'}),
                help_text='Servicing branch for this head-office Credit loan.',
            )

    def clean_customer_number(self):
        raw = (self.cleaned_data.get('customer_number') or '').strip()
        if not raw:
            raise forms.ValidationError('Customer number is required.')
        # Digits preferred; allow alphanumeric codes used by bank
        cn = ''.join(ch for ch in raw if ch.isalnum())
        if len(cn) < 4:
            raise forms.ValidationError('Customer number looks too short.')
        return cn

    def clean_applicant_name_en(self):
        from loans.name_latin import clean_latin_name

        return clean_latin_name(self.cleaned_data.get('applicant_name_en'))

    def clean_fayda_fin(self):
        raw = (self.cleaned_data.get('fayda_fin') or '').strip()
        if not raw:
            return ''
        from loans.services.fayda import validate_fin
        try:
            return validate_fin(raw)
        except ValueError as exc:
            raise forms.ValidationError(str(exc))

    def clean(self):
        cleaned = super().clean()
        cn = cleaned.get('customer_number')
        self._lookup_profile = None
        self._fayda_profile = None
        if not cn:
            return cleaned
        from loans.services.customer import fetch_customer_by_number
        profile = fetch_customer_by_number(cn)
        self._lookup_profile = profile
        if profile:
            if not (cleaned.get('applicant_name') or '').strip() and profile.get('name'):
                cleaned['applicant_name'] = str(profile['name'])[:255]
            if not (cleaned.get('phone_number') or '').strip() and profile.get('phone_number'):
                cleaned['phone_number'] = str(profile['phone_number'])[:15]
        fin = cleaned.get('fayda_fin') or ''
        if fin:
            from loans.services.fayda import fayda_otp_required, fetch_kyc
            if not fayda_otp_required():
                kyc = fetch_kyc(fin)
                self._fayda_profile = kyc
                if kyc:
                    if not (cleaned.get('applicant_name') or '').strip() and kyc.get('name'):
                        cleaned['applicant_name'] = str(kyc['name'])[:255]
                    if not (cleaned.get('phone_number') or '').strip() and kyc.get('phone_number'):
                        cleaned['phone_number'] = str(kyc['phone_number'])[:15]
        if not (cleaned.get('applicant_name') or '').strip():
            self.add_error(
                'applicant_name',
                'Name is required. Look up the customer number or type the name.',
            )
        if not (cleaned.get('phone_number') or '').strip():
            self.add_error(
                'phone_number',
                'Phone is required. Look up the customer number or enter a phone.',
            )
        return cleaned


class LoanRequestBasicInfoForm(HubModelForm):
    """Sheet (1) Basic Info and loan request – client, business, loan details."""
    class Meta:
        model = LoanRequestBasicInfo
        fields = [
            'tin_number', 'gender', 'age', 'marital_status', 'education_level', 'home_address',
            'spouse_name', 'spouse_occupation', 'father_name', 'grandfather_name',
            'business_name', 'business_description', 'business_address', 'date_business_started',
            'form_of_ownership', 'economic_sector', 'subsector_activity',
            'legal_registration_number', 'directors_summary', 'ubo_summary',
            'employees_full_time', 'employees_part_time', 'employees_seasonal',
            'employees_ft_equivalent', 'family_members_employed',
            'peak_sales_months', 'lowest_sales_months',
            'peak_sales_percent', 'lowest_sales_percent',
            'number_business_owners', 'women_owners',
            'employees_full_time_women', 'employees_full_time_planned',
            'employees_part_time_women', 'employees_part_time_planned',
            'employees_seasonal_women', 'employees_seasonal_planned',
            'family_members_women', 'family_members_planned',
            'part_time_hours_per_month', 'number_of_dependants',
            'term_months', 'repayment_frequency', 'interest_rate', 'interest_basis',
            'grace_period_months', 'interest_only_months', 'instalments_per_year', 'cash_contribution',
            'purpose_working_capital', 'purpose_investment',
        ]
        widgets = {
            'date_business_started': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'home_address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'business_description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'business_address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'directors_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'ubo_summary': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            if self.fields[name].widget.attrs.get('class') != 'form-control':
                self.fields[name].widget.attrs.setdefault('class', 'form-control')
        if 'employees_ft_equivalent' in self.fields:
            self.fields['employees_ft_equivalent'].label = gettext('FT equivalent')

    def clean(self):
        from types import SimpleNamespace

        from loans.repayment_schedule import GRACE_FIELD, INTEREST_ONLY_FIELD, term_problems_for

        data = super().clean()
        terms = SimpleNamespace(**{
            k: data.get(k) for k in (
                'repayment_frequency', 'instalments_per_year', 'grace_period_months', 'interest_only_months',
            )
        })
        found = term_problems_for(data.get('term_months'), terms)
        if found:
            field = {
                GRACE_FIELD: 'grace_period_months',
                INTEREST_ONLY_FIELD: 'interest_only_months',
            }.get(found[0], 'term_months')
            self.add_error(field, found[1])

        owners, women = data.get('number_business_owners'), data.get('women_owners')
        if owners is not None and women is not None and women > owners:
            self.add_error('women_owners', 'Cannot be more than the number of owners.')
        for current_name, prefix in (
            ('employees_full_time', 'employees_full_time'),
            ('employees_part_time', 'employees_part_time'),
            ('employees_seasonal', 'employees_seasonal'),
            ('family_members_employed', 'family_members'),
        ):
            current, women = data.get(current_name), data.get(f'{prefix}_women')
            if current is not None and women is not None and women > current:
                self.add_error(f'{prefix}_women', 'Cannot be more than the current number.')

        # Excel Sheet 1 H38: FT equivalent from part-time and seasonal hours.
        from loans.sheet1_checks import ft_equivalent
        fte = ft_equivalent(data.get('part_time_hours_per_month'))
        if fte is not None:
            data['employees_ft_equivalent'] = fte
        return data

    def changed_data_for_sources(self):
        """Fields the officer changed (or newly filled) for provenance badges."""
        return list(self.changed_data)

    def save(self, commit=True):
        instance = super().save(commit=False)
        changed = self.changed_data_for_sources()
        if changed:
            sources = dict(instance.field_sources or {})
            for name in changed:
                sources[name] = {'source': 'manual', 'label': 'Officer'}
            instance.field_sources = sources
        if commit:
            instance.save()
        return instance


class AppraisalPurposeLineForm(HubModelForm):
    class Meta:
        model = AppraisalPurposeLine
        fields = ['line_type', 'description', 'quantity', 'unit_price', 'value', 'display_order']
        widgets = {
            'line_type': forms.Select(attrs={'class': 'form-control'}),
            'description': forms.TextInput(attrs={'class': 'form-control'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'unit_price': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'display_order': forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Hidden field must not block Save when omitted from the template/POST
        self.fields['display_order'].required = False
        # Older forms and imports post no type: keep working capital.
        self.fields['line_type'].required = False
        if self.fields['display_order'].initial is None and not self.instance.pk:
            self.fields['display_order'].initial = 0

    def clean(self):
        from decimal import Decimal
        data = super().clean()
        if data.get('display_order') in (None, ''):
            data['display_order'] = self.instance.display_order or 0
        if not data.get('line_type'):
            data['line_type'] = self.instance.line_type or AppraisalPurposeLine.TYPE_WORKING_CAPITAL
        qty = data.get('quantity')
        price = data.get('unit_price')
        if qty is not None and price is not None and data.get('value') is None:
            data['value'] = (Decimal(str(qty)) * Decimal(str(price))).quantize(Decimal('0.01'))
        return data


def get_purpose_line_formset():
    from django.forms import inlineformset_factory
    return inlineformset_factory(
        LoanRequestBasicInfo,
        AppraisalPurposeLine,
        form=AppraisalPurposeLineForm,
        extra=2,
        can_delete=True,
    )


class AppraisalCreditHistoryEntryForm(HubModelForm):
    """One row of credit history (Sheet 2). Dropdowns per Excel: Status, Purpose, Repayment, Letter from lender."""
    class Meta:
        model = AppraisalCreditHistoryEntry
        fields = [
            'lender', 'date_received', 'loan_amount', 'current_balance', 'maturity_date', 'purpose',
            'status', 'repayment', 'letter_from_lender', 'score',
        ]
        widgets = {
            'date_received': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'maturity_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'purpose': forms.Select(attrs={'class': 'form-control'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'repayment': forms.Select(attrs={'class': 'form-control'}),
            'letter_from_lender': forms.Select(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].widget.attrs.setdefault('class', 'form-control')
        for name in ('purpose', 'status', 'repayment', 'letter_from_lender'):
            self.fields[name].required = False
            self.fields[name].empty_label = '—'
        # Points come from the status (Excel Sheet 2 lookup); computed on save, shown live.
        self.fields['score'].disabled = True
        self.fields['score'].required = False
        self.fields['score'].widget.attrs.update({'class': 'form-control credit-score', 'tabindex': '-1'})
        self.fields['status'].widget.attrs['class'] = 'form-control credit-status'


class AppraisalQualitativeFactorForm(HubModelForm):
    """One qualitative factor (Sheet 2) – rating dropdown per Excel (options vary by factor_key)."""
    class Meta:
        model = AppraisalQualitativeFactor
        # weight / earned_score are computed server-side (+ live JS); not posted.
        fields = [
            'factor_key', 'factor_name',
            'rating',
            'notes', 'display_order',
        ]
        widgets = {
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['factor_key'].widget = forms.HiddenInput()
        self.fields['factor_name'].widget = forms.HiddenInput()
        self.fields['display_order'].widget = forms.HiddenInput()
        self.fields['display_order'].required = False

        factor_key = ''
        if getattr(self.instance, 'pk', None) and self.instance.factor_key:
            factor_key = self.instance.factor_key
        elif self.data is not None and self.prefix:
            # Bound formset POST: factor_key comes as hidden input
            factor_key = self.data.get(f'{self.prefix}-factor_key') or ''
        elif self.initial.get('factor_key'):
            factor_key = self.initial['factor_key']

        choices = qualitative_rating_field_choices(factor_key)
        current = ''
        if self.data is not None and self.prefix:
            current = self.data.get(f'{self.prefix}-rating') or ''
        if not current:
            current = getattr(self.instance, 'rating', None) or self.initial.get('rating') or ''
        if current and not any(current == c[0] for c in choices):
            # Tolerate Excel trailing-space / drift vs stored value
            stripped = current.strip()
            matched = next((c[0] for c in choices if c[0] and c[0].strip() == stripped), None)
            if matched:
                current = matched
            else:
                choices = list(choices) + [(current, current)]

        # Must use ChoiceField — CharField + Select does not render options from .choices
        self.fields['rating'] = forms.ChoiceField(
            choices=choices,
            required=False,
            widget=forms.Select(attrs={
                'class': 'form-control rating-select',
                'data-factor-key': factor_key,
            }),
            label='Rating',
        )
        if current:
            self.fields['rating'].initial = current
        apply_form_control(self)


def get_credit_history_formset():
    from django.forms import inlineformset_factory
    return inlineformset_factory(
        LoanAppraisal,
        AppraisalCreditHistoryEntry,
        form=AppraisalCreditHistoryEntryForm,
        extra=1,
        can_delete=True,
    )


def get_qualitative_factors_formset():
    from django.forms import inlineformset_factory
    return inlineformset_factory(
        LoanAppraisal,
        AppraisalQualitativeFactor,
        form=AppraisalQualitativeFactorForm,
        extra=0,
        can_delete=False,
        max_num=10,
    )


class AppraisalESChecklistItemForm(HubModelForm):
    """One E&S checklist row (Sheet 4) – Yes/No/N/A, description, mitigation."""

    class Meta:
        model = AppraisalESChecklistItem
        fields = [
            'section_key', 'section_label', 'item_key', 'question_text',
            'response_yes_no', 'description', 'mitigation', 'display_order',
        ]
        widgets = {
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'mitigation': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('section_key', 'section_label', 'item_key', 'question_text', 'display_order'):
            self.fields[name].widget = forms.HiddenInput()
        self.fields['response_yes_no'].required = False
        self.fields['response_yes_no'].widget.attrs.setdefault('class', 'form-control')


class AppraisalTradeItemForm(HubModelForm):
    class Meta:
        model = AppraisalTradeItem
        fields = ['description', 'quantity', 'unit_price', 'stock_units', 'display_order']
        widgets = {
            'description': forms.TextInput(attrs={'class': 'form-control'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'unit_price': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'stock_units': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'display_order': forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['display_order'].required = False

    def clean(self):
        data = super().clean()
        if data.get('display_order') in (None, ''):
            data['display_order'] = self.instance.display_order or 0
        return data


def get_trade_item_formset():
    from django.forms import inlineformset_factory
    return inlineformset_factory(
        LoanAppraisal, AppraisalTradeItem, form=AppraisalTradeItemForm,
        extra=3, can_delete=True,
    )


def get_es_checklist_formset():
    from django.forms import inlineformset_factory
    n = es_checklist_item_count()
    return inlineformset_factory(
        LoanAppraisal,
        AppraisalESChecklistItem,
        form=AppraisalESChecklistItemForm,
        extra=0,
        can_delete=False,
        max_num=n,
    )


class AppraisalRiskMitigationForm(HubModelForm):
    class Meta:
        model = AppraisalRiskMitigation
        fields = [
            'risk', 'severity', 'mitigation', 'owner', 'due_date', 'status',
        ]
        widgets = {
            'mitigation': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'due_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].widget.attrs.setdefault('class', 'form-control')

    def save(self, commit=True):
        obj = super().save(commit=False)
        if obj.display_order is None:
            obj.display_order = 0
        if commit:
            obj.save()
        return obj


def get_risk_mitigation_formset():
    from django.forms import inlineformset_factory
    return inlineformset_factory(
        LoanAppraisal,
        AppraisalRiskMitigation,
        form=AppraisalRiskMitigationForm,
        extra=1,
        can_delete=True,
    )


class AppraisalConditionForm(HubModelForm):
    class Meta:
        model = AppraisalCondition
        fields = [
            'condition_type', 'description', 'responsible_party', 'due_date',
            'required_before_disbursement', 'fulfilled',
        ]
        widgets = {
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'due_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            if name not in ('fulfilled', 'required_before_disbursement'):
                self.fields[name].widget.attrs.setdefault('class', 'form-control')
        self.fields['fulfilled'].widget.attrs.setdefault('class', 'form-check-input')
        self.fields['required_before_disbursement'].widget.attrs.setdefault('class', 'form-check-input')
        self.fields['required_before_disbursement'].label = 'Before disbursement'

    def save(self, commit=True):
        obj = super().save(commit=False)
        if obj.display_order is None:
            obj.display_order = 0
        if commit:
            obj.save()
        return obj


def get_conditions_formset():
    from django.forms import inlineformset_factory
    return inlineformset_factory(
        LoanAppraisal,
        AppraisalCondition,
        form=AppraisalConditionForm,
        extra=1,
        can_delete=True,
    )


# Step-based appraisal: one form per sheet so saving a step doesn't overwrite others.
class AppraisalSheet2Form(HubModelForm):
    """Sheet (2) Business & character – NBE, credit history summary, qualitative score, assessments."""
    class Meta:
        model = LoanAppraisal
        fields = [
            'nbe_credit_report_obtained', 'nbe_report_date_received', 'total_number_repaid_loans',
            'qualitative_total_score', 'qualitative_passed',
            'bureau_score', 'bureau_score_band', 'bureau_report_date',
            'bureau_active_loans_count', 'bureau_total_outstanding', 'bureau_total_monthly_debt_service',
            'bureau_inquiries_6m', 'bureau_defaults_ever', 'bureau_restructured_ever', 'bureau_thin_file',
            'business_assessment', 'character_assessment',
        ]
        widgets = {
            'nbe_report_date_received': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'bureau_report_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'business_assessment': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'character_assessment': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            if name not in ('nbe_credit_report_obtained', 'qualitative_passed'):
                self.fields[name].widget.attrs.setdefault('class', 'form-control')
        # Yes / No / Unknown dropdowns (nullable booleans), not checkboxes: the
        # checkbox class shrank the select so the chosen value did not show.
        self.fields['nbe_credit_report_obtained'].widget.attrs['class'] = 'form-control'
        self.fields['qualitative_passed'].widget.attrs['class'] = 'form-control'
        # Computed from qualitative factors earned scores.
        self.fields['qualitative_total_score'].disabled = True
        self.fields['qualitative_passed'].disabled = True


class AppraisalSheet3Form(HubModelForm):
    """
    Sheet (3) Cashflow analysis.
    Phase 0: aggregate income/expense + installment → net cashflow, DSCR (computed).
    Phase 1: optional P&L lines roll into business income (from sales) / expenses when filled.
    Phase 2: annual net cashflow, annual debt service, annual DSCR (computed from Sheet 1 frequency).
    """
    class Meta:
        model = LoanAppraisal
        fields = [
            # Phase 1 – structured monthly P&L
            'cf_monthly_sales', 'cf_monthly_cogs', 'cf_monthly_salaries', 'cf_monthly_rent',
            'cf_monthly_utilities', 'cf_monthly_transport', 'cf_monthly_other_operating', 'cf_monthly_taxes',
            'cf_monthly_repairs', 'cf_monthly_interest', 'cf_monthly_lease',
            # Excel build-up settings (items come from the trade item formsets)
            'cf_sales_period', 'cf_purchase_period', 'cf_sales_cash_pct', 'cf_purchase_cash_pct',
            'cf_opening_inventory', 'cf_wip_stock_value', 'cf_tax_regime', 'cf_tot_rate_pct',
            # Phase 0 – aggregates (optional if Phase 1 breakdown used)
            'monthly_business_income', 'monthly_business_expenses', 'other_monthly_income', 'other_monthly_expenses',
            'proposed_monthly_installment',
            # Stress test (sensitivity)
            'stress_sales_drop_pct', 'stress_cost_increase_pct',
            # Balance sheet / ratios
            'bs_current_assets', 'bs_current_liabilities', 'bs_inventory',
            'bs_total_assets', 'bs_total_liabilities', 'bs_equity',
            'bs_cash', 'bs_bank', 'bs_receivables', 'bs_iqqub_receivable', 'bs_prepaid', 'bs_other_current',
            'bs_furniture', 'bs_machines', 'bs_buildings_land',
            'bs_payables', 'bs_short_term_loans', 'bs_iqqub_payables', 'bs_current_ltd',
            'bs_long_term_debt', 'bs_other_long_term', 'bs_record_type',
            'bs_lease_value', 'bs_lease_term_years', 'bs_lease_rate_pct',
            'corp_annual_revenue', 'corp_operating_profit',
        ]
        widgets = {
            'cf_monthly_sales': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_cogs': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_salaries': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_rent': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_utilities': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_transport': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_other_operating': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_taxes': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_repairs': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_interest': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_monthly_lease': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_sales_cash_pct': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0', 'max': '100'}),
            'cf_purchase_cash_pct': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0', 'max': '100'}),
            'cf_opening_inventory': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_wip_stock_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'cf_tot_rate_pct': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0', 'max': '100'}),
            'monthly_business_income': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'monthly_business_expenses': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'other_monthly_income': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'other_monthly_expenses': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'proposed_monthly_installment': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'stress_sales_drop_pct': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'stress_cost_increase_pct': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'bs_current_assets': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'bs_current_liabilities': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'bs_inventory': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'bs_total_assets': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'bs_total_liabilities': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'bs_equity': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'corp_annual_revenue': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'corp_operating_profit': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
        }

    def __init__(self, *args, basic_info=None, trade_items=None, **kwargs):
        from .cashflow_buildup import GROWTH_LINES

        self.basic_info = basic_info
        # (sales_items, purchase_items) from the Sheet 3 item tables; None = use the saved items.
        self.trade_items = trade_items
        self.buildup = None
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].widget.attrs.setdefault('class', 'form-control')
        # Defaults have values; old forms and tests that post none keep the saved ones.
        for name in ('cf_sales_period', 'cf_purchase_period', 'cf_sales_cash_pct', 'cf_purchase_cash_pct',
                     'cf_tax_regime', 'cf_tot_rate_pct'):
            self.fields[name].required = False
        from .cashflow_projection import BS_ITEM_ONLY, OTHER_SOURCES

        for name in BS_ITEM_ONLY:
            self.fields[name].widget = forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'})
        saved_other = dict(getattr(self.instance, 'cf_other_sources', None) or {})
        self.other_rows = []
        for key, label in OTHER_SOURCES:
            self.fields[f'other_{key}'] = forms.DecimalField(
                label=label, required=False, max_digits=20, decimal_places=2, initial=saved_other.get(key),
                widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            )
            self.other_rows.append(self[f'other_{key}'])
        saved_season = list(getattr(self.instance, 'cf_seasonality', None) or [])
        self.season_fields = []
        for i in range(1, 13):
            self.fields[f'season_{i}'] = forms.DecimalField(
                label=f'Month {i}', required=False, max_digits=6, decimal_places=1, min_value=0,
                initial=saved_season[i - 1] if i - 1 < len(saved_season) else 100,
                widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '1', 'min': '0'}),
            )
            self.season_fields.append(self[f'season_{i}'])
        growth = dict(getattr(self.instance, 'cf_growth', None) or {})
        self.growth_rows = []
        for key, label in GROWTH_LINES:
            saved = growth.get(key) or {}
            self.fields[f'growth_{key}_pct'] = forms.DecimalField(
                label=f'{label} growth %', required=False, max_digits=7, decimal_places=2,
                initial=saved.get('pct'),
                widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            )
            self.fields[f'growth_{key}_why'] = forms.CharField(
                label=f'{label} justification', required=False, max_length=500, initial=saved.get('why', ''),
                widget=forms.TextInput(attrs={'class': 'form-control'}),
            )
            self.growth_rows.append((label, self[f'growth_{key}_pct'], self[f'growth_{key}_why']))
        self.fields['monthly_business_income'].help_text = (
            'Leave blank to use Monthly sales (Phase 1) as business income when sales is filled.'
        )
        self.fields['monthly_business_expenses'].help_text = (
            'When P&L expense lines sum to more than 0, that sum replaces monthly business expenses.'
        )
        freq = getattr(basic_info, 'repayment_frequency', None) if basic_info else None
        self.fields['proposed_monthly_installment'].label = 'Proposed installment per repayment'
        self.fields['proposed_monthly_installment'].help_text = (
            f'Amount due each repayment ({freq or "Monthly"}, from Sheet 1). '
            'DSCR converts it to a monthly equivalent.'
        )

    def clean(self):
        from decimal import Decimal, InvalidOperation
        from .cashflow_utils import (
            annual_debt_service,
            monthly_equivalent_installment,
            payments_per_year_from_repayment_frequency,
        )

        data = super().clean()
        for name in ('cf_sales_period', 'cf_purchase_period', 'cf_sales_cash_pct', 'cf_purchase_cash_pct',
                     'cf_tax_regime', 'cf_tot_rate_pct'):
            if data.get(name) in (None, ''):
                data[name] = getattr(self.instance, name)
        for name in ('cf_sales_cash_pct', 'cf_purchase_cash_pct', 'cf_tot_rate_pct'):
            value = data.get(name)
            if value is not None and not (0 <= value <= 100):
                self.add_error(name, 'Use a percentage from 0 to 100.')

        from .cashflow_buildup import GROWTH_LINES, build_cashflow_buildup

        growth = {}
        for key, _label in GROWTH_LINES:
            pct = data.get(f'growth_{key}_pct')
            why = (data.get(f'growth_{key}_why') or '').strip()
            if pct is not None or why:
                growth[key] = {'pct': str(pct) if pct is not None else '', 'why': why}
            if pct not in (None, Decimal('0')) and not why:
                self.add_error(f'growth_{key}_why', 'Give the basis for this growth rate.')
        data['cf_growth'] = growth

        if self.trade_items is not None:
            sales_items, purchase_items = self.trade_items
        elif self.instance.pk:
            saved = list(self.instance.trade_items.all())
            sales_items = [i for i in saved if i.kind == 'sale']
            purchase_items = [i for i in saved if i.kind == 'purchase']
        else:
            sales_items, purchase_items = [], []
        self.buildup = build_cashflow_buildup(data, sales_items, purchase_items)
        if self.buildup['active']:
            # Excel Sheet 3: sales, COGS and taxes come from the build-up (cash basis, per month).
            data.update(self.buildup['monthly'])
            data['monthly_business_income'] = data['cf_monthly_sales']

        from .cashflow_projection import BS_ITEM_ONLY, OTHER_SOURCES, balance_sheet, other_sources

        data['cf_other_sources'] = {
            key: str(data[f'other_{key}']) for key, _label in OTHER_SOURCES
            if data.get(f'other_{key}') is not None
        }
        others = other_sources(data)
        if others['filled']:
            # Excel rows 62-67: other sources replace the typed other income / expenses.
            data['other_monthly_income'] = others['monthly_income']
            data['other_monthly_expenses'] = others['monthly_expenses']

        season = [data.get(f'season_{i}') for i in range(1, 13)]
        data['cf_seasonality'] = (
            [str(v if v is not None else Decimal('100')) for v in season]
            if any(v is not None and v != Decimal('100') for v in season) else []
        )

        self.balance_sheet = balance_sheet(data, self.buildup)
        if self.balance_sheet['itemised']:
            # Excel rows 75-91: line items give the totals; equity balances.
            data.update(self.balance_sheet['suggested'])
            data.update(self.balance_sheet['totals'])

        def d(v):
            return v if v is not None else Decimal('0')

        pl_exp = (
            d(data.get('cf_monthly_cogs'))
            + d(data.get('cf_monthly_salaries'))
            + d(data.get('cf_monthly_rent'))
            + d(data.get('cf_monthly_utilities'))
            + d(data.get('cf_monthly_transport'))
            + d(data.get('cf_monthly_other_operating'))
            + d(data.get('cf_monthly_taxes'))
            + d(data.get('cf_monthly_repairs'))
            + d(data.get('cf_monthly_interest'))
            + d(data.get('cf_monthly_lease'))
        )
        if pl_exp > 0:
            data['monthly_business_expenses'] = pl_exp

        sales = data.get('cf_monthly_sales')
        if data.get('monthly_business_income') is None and sales is not None:
            data['monthly_business_income'] = sales

        inc1 = d(data.get('monthly_business_income'))
        inc2 = d(data.get('other_monthly_income'))
        exp1 = d(data.get('monthly_business_expenses'))
        exp2 = d(data.get('other_monthly_expenses'))
        net = inc1 + inc2 - exp1 - exp2
        self._computed_net_monthly = net

        # The installment is per repayment period (Sheet 1 frequency); compare monthly
        # cashflow with its monthly equivalent, never with the raw quarterly/annual amount.
        installment = data.get('proposed_monthly_installment')
        freq = getattr(self.basic_info, 'repayment_frequency', None) if self.basic_info else None
        ppy = payments_per_year_from_repayment_frequency(freq)
        self._payments_per_year = ppy
        monthly_installment = monthly_equivalent_installment(installment, ppy)
        self._computed_dscr_monthly = None
        if monthly_installment:
            try:
                self._computed_dscr_monthly = (net / monthly_installment).quantize(Decimal('0.01'))
            except (InvalidOperation, ZeroDivisionError):
                pass
        self._computed_annual_debt = annual_debt_service(installment, ppy)
        self._computed_annual_net = (net * Decimal('12')).quantize(Decimal('0.01')) if net is not None else None
        self._computed_dscr_annual = None
        if self._computed_annual_net is not None and self._computed_annual_debt and self._computed_annual_debt > 0:
            try:
                self._computed_dscr_annual = (
                    self._computed_annual_net / self._computed_annual_debt
                ).quantize(Decimal('0.01'))
            except (InvalidOperation, ZeroDivisionError):
                pass

        # Stress test: apply % shock to income and expenses, then recompute net + DSCR.
        drop_pct = data.get('stress_sales_drop_pct')
        cost_pct = data.get('stress_cost_increase_pct')
        self._computed_stressed_net = None
        self._computed_stressed_dscr = None
        if (drop_pct is not None) or (cost_pct is not None):
            try:
                drop = d(drop_pct) / Decimal('100')
                cost = d(cost_pct) / Decimal('100')
                stressed_inc = (inc1 + inc2) * (Decimal('1') - drop)
                stressed_exp = (exp1 + exp2) * (Decimal('1') + cost)
                self._computed_stressed_net = (stressed_inc - stressed_exp).quantize(Decimal('0.01'))
                if monthly_installment:
                    self._computed_stressed_dscr = (
                        self._computed_stressed_net / monthly_installment
                    ).quantize(Decimal('0.01'))
            except (InvalidOperation, ZeroDivisionError):
                pass

        return data

    def save(self, commit=True):
        from decimal import Decimal
        from .cashflow_utils import (
            max_loan_capacity_from_cashflow,
            suggested_installment_declining,
            compute_balance_sheet_ratios,
        )
        from .appraisal_policy import get_loan_analysis_policy

        obj = super().save(commit=False)
        obj.cf_growth = self.cleaned_data.get('cf_growth', obj.cf_growth or {})
        obj.cf_other_sources = self.cleaned_data.get('cf_other_sources', obj.cf_other_sources or {})
        obj.cf_seasonality = self.cleaned_data.get('cf_seasonality', obj.cf_seasonality or [])
        if self.buildup and self.buildup['active'] and not obj.bs_inventory:
            # Excel C79: inventory = stock of sales items + purchase items + WIP.
            obj.bs_inventory = self.buildup['closing_stock'] or None
        obj.net_monthly_cashflow = self._computed_net_monthly
        obj.dscr = self._computed_dscr_monthly
        obj.cf_annual_net_cashflow = self._computed_annual_net
        obj.cf_annual_debt_service = self._computed_annual_debt
        obj.dscr_annual = self._computed_dscr_annual
        obj.stressed_net_monthly_cashflow = getattr(self, '_computed_stressed_net', None)
        obj.stressed_dscr = getattr(self, '_computed_stressed_dscr', None)

        ratios = compute_balance_sheet_ratios(
            current_assets=obj.bs_current_assets,
            current_liabilities=obj.bs_current_liabilities,
            inventory=obj.bs_inventory,
            total_liabilities=obj.bs_total_liabilities,
            equity=obj.bs_equity,
        )
        obj.ratio_current = ratios['ratio_current']
        obj.ratio_acid_test = ratios['ratio_acid_test']
        obj.ratio_debt_equity = ratios['ratio_debt_equity']

        bi = self.basic_info
        loan = obj.loan_request
        ppy = getattr(self, '_payments_per_year', 12) or 12
        term = getattr(bi, 'term_months', None) if bi else None
        rate = getattr(bi, 'interest_rate', None) if bi else None
        principal = getattr(loan, 'amount_requested', None) if loan else None
        obj.suggested_monthly_installment = suggested_installment_declining(
            principal, rate, term, payments_per_year=ppy,
        )
        policy = get_loan_analysis_policy()
        target = getattr(policy, 'warn_annual_dscr_min', None) or Decimal('1.2')
        obj.max_loan_capacity = max_loan_capacity_from_cashflow(
            self._computed_annual_net, rate, term, target_dscr=target, payments_per_year=ppy,
        )
        if commit:
            obj.save()
        return obj


class AppraisalESForm(HubModelForm):
    """Sheet (4) E&S Assessment — loan officer screening; committee signs later."""
    class Meta:
        model = LoanAppraisal
        fields = [
            'es_risk_category', 'es_eligibility_decision',
            'es_screened_by', 'es_checked_by', 'es_approved_by',
            'es_assessment_date', 'es_notes', 'es_risk_justification',
        ]
        widgets = {
            'es_assessment_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'es_risk_justification': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'es_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
        }
        labels = {
            'es_risk_category': 'E&S risk category',
            'es_eligibility_decision': 'E&S eligibility (loan officer)',
            'es_screened_by': 'Screened by (loan officer)',
            'es_checked_by': 'Checked by (loan officer)',
            'es_approved_by': 'E&S confirmed by (loan officer)',
            'es_assessment_date': 'Assessment date',
            'es_notes': 'E&S notes / action points',
        }
        help_texts = {
            'es_eligibility_decision': (
                'Loan officer E&S screening result. Credit committee signs the loan decision '
                'separately on the committee pack / voting — not on this sheet.'
            ),
            'es_screened_by': 'Officer who completed the E&S checklist screening.',
            'es_checked_by': 'Officer who verified checklist answers and mitigations.',
            'es_approved_by': (
                'Loan officer confirmation of E&S eligibility. Not a credit-committee signature.'
            ),
        }

    def __init__(self, *args, **kwargs):
        officer = kwargs.pop('officer', None)
        super().__init__(*args, **kwargs)
        from .models import CustomUser
        qs = CustomUser.objects.filter(
            is_active=True,
            role__in=('loan_officer', 'branch_manager'),
        ).order_by('username')
        for f in ('es_screened_by', 'es_checked_by', 'es_approved_by'):
            self.fields[f].queryset = qs
            self.fields[f].required = False
        for name in self.fields:
            self.fields[name].widget.attrs.setdefault('class', 'form-control')
        # Default empty sign-off fields to the assigned / current loan officer
        if officer and officer.is_authenticated:
            for f in ('es_screened_by', 'es_checked_by', 'es_approved_by'):
                if not self.initial.get(f) and not getattr(self.instance, f'{f}_id', None):
                    self.initial[f] = officer.pk
            if not self.initial.get('es_assessment_date') and not self.instance.es_assessment_date:
                from django.utils import timezone
                self.initial['es_assessment_date'] = timezone.localdate()



class AppraisalCollateralForm(HubModelForm):
    """Sheet (5) Collateral worksheet – breakdown and total, coverage ratio."""
    class Meta:
        model = LoanAppraisal
        fields = [
            'collateral_immovable_value', 'collateral_moveable_value',
            'collateral_intangible_value', 'collateral_guarantors_value',
            'collateral_total_value', 'collateral_coverage_ratio',
        ]
        widgets = {
            'collateral_immovable_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'collateral_moveable_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'collateral_intangible_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'collateral_guarantors_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'collateral_total_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'collateral_coverage_ratio': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].widget.attrs.setdefault('class', 'form-control')
        labels = {
            'collateral_immovable_value': 'Immovable assets — market / forced-sale value',
            'collateral_moveable_value': 'Moveable assets — market / forced-sale value or sum insured',
            'collateral_intangible_value': 'Cash collateral, blocked savings, shares, bonds, sales contracts',
            'collateral_guarantors_value': 'Guarantors — capacity over the term',
            'collateral_total_value': 'Total value (before lending %)',
            'collateral_coverage_ratio': 'Total value / loan amount',
        }
        for name, label in labels.items():
            self.fields[name].label = label
        # Worked out on save (loans/collateral_worksheet.py); shown, not typed.
        for name in ('collateral_total_value', 'collateral_coverage_ratio'):
            self.fields[name].disabled = True
            self.fields[name].required = False
        loan = getattr(self.instance, 'loan_request', None) if self.instance.pk else None
        if loan is not None and loan.guarantors.filter(monthly_income_etb__gt=0).exists():
            self.fields['collateral_guarantors_value'].disabled = True
            self.fields['collateral_guarantors_value'].help_text = (
                'From the guarantors\' monthly income × 33% × loan term (Excel Sheet 5).'
            )
        else:
            self.fields['collateral_guarantors_value'].help_text = (
                'Add guarantors with a monthly income to work this out (salary × 33% × term).'
            )


class AppraisalSummaryForm(HubModelForm):
    """Sheet (6) Summary & decision – recommendation, strengths/weaknesses, committee."""
    class Meta:
        model = LoanAppraisal
        fields = [
            'recommendation', 'recommendation_comment',
            'strengths', 'weaknesses', 'committee_comments',
            'amount_approved', 'term_approved_months', 'rate_approved',
            'interest_basis_approved', 'grace_approved_months', 'interest_only_approved_months',
            'excel_collateral_consideration',
        ]
        widgets = {
            'recommendation': forms.Select(attrs={'class': 'form-control'}),
            'recommendation_comment': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'strengths': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'weaknesses': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'committee_comments': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'amount_approved': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'term_approved_months': forms.NumberInput(attrs={'class': 'form-control'}),
            'rate_approved': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].widget.attrs.setdefault('class', 'form-control')
        # Rendered only for MSME (the Excel sheet); a POST without it keeps the saved value.
        self.fields['excel_collateral_consideration'].required = False
        self.fields['excel_collateral_consideration'].label = 'Collateral consideration'
        self.fields['excel_collateral_consideration'].help_text = (
            'As in the Excel: with collateral, coverage of loan plus interest must be 80% or more.'
        )
        self.fields['amount_approved'].label = 'Recommended amount (ETB)'
        self.fields['amount_approved'].help_text = (
            'Amount the loan officer recommends; sent to the approval committee after appraisal.'
        )
        self.fields['term_approved_months'].label = 'Recommended term (months)'
        self.fields['rate_approved'].label = 'Recommended rate (%)'
        self.fields['interest_basis_approved'].required = False
        self.fields['interest_basis_approved'].choices = [('', '— as requested —')] + [
            c for c in self.fields['interest_basis_approved'].choices if c[0]
        ]
        for name in ('grace_approved_months', 'interest_only_approved_months'):
            self.fields[name].widget.attrs.setdefault('min', '0')
            self.fields[name].help_text = 'Blank keeps the Sheet 1 request.'
        self.fields['committee_comments'].label = 'Notes for committee (optional)'

    def clean(self):
        from loans.models import LoanRequestBasicInfo
        from loans.repayment_schedule import term_problem_for

        from loans.repayment_schedule import payments_per_year_for, term_problems

        data = super().clean()
        loan_id = getattr(self.instance, 'loan_request_id', None)
        basic_info = LoanRequestBasicInfo.objects.filter(loan_request_id=loan_id).first() if loan_id else None
        term = data.get('term_approved_months') or getattr(basic_info, 'term_months', None)
        grace = data.get('grace_approved_months')
        io = data.get('interest_only_approved_months')
        if term and (data.get('term_approved_months') or grace is not None or io is not None):
            found = term_problems(
                term, payments_per_year_for(basic_info),
                grace if grace is not None else getattr(basic_info, 'grace_period_months', None) or 0,
                io if io is not None else getattr(basic_info, 'interest_only_months', None) or 0,
            )
            if found:
                field = {
                    'grace': 'grace_approved_months', 'interest_only': 'interest_only_approved_months',
                }.get(found[0], 'term_approved_months')
                self.add_error(field, found[1])
        return data


    def clean_excel_collateral_consideration(self):
        value = self.cleaned_data.get('excel_collateral_consideration')
        return value or getattr(self.instance, 'excel_collateral_consideration', None) or 'with'

class CommitteeVoteForm(HubForm):
    vote = forms.ChoiceField(
        choices=[
            ('approve', 'Approve'),
            ('decline', 'Decline'),
        ],
        widget=forms.Select(attrs={'class': 'form-control'}),
    )
    amount_supported = forms.DecimalField(
        required=False,
        min_value=0,
        decimal_places=2,
        max_digits=20,
        label='Amount you approve (ETB)',
        help_text='Leave blank to use the loan officer’s recommended amount.',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
    )
    comments = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
    )


def _explain_level_amounts(form):
    """Plain-language labels for the escalation chain (branch → district → HO → management)."""
    form.fields['min_loan_amount'].required = False
    form.fields['max_loan_amount'].required = False
    form.fields['min_loan_amount'].label = 'Escalate to this level from (ETB)'
    form.fields['min_loan_amount'].help_text = (
        'Loans at or above this amount come up to this level after the levels before it approve. '
        'Set it just above the previous level\'s approval limit (e.g. 1,000,000.01 for the district when the branch approves up to 1 million). '
        'Leave blank on the first level (branch) so every loan starts there.'
    )
    form.fields['max_loan_amount'].label = 'Skip this level above (ETB)'
    form.fields['max_loan_amount'].help_text = (
        'Usually blank. A value here makes larger loans skip this level and go straight '
        'to the next one, so leave it blank for the branch → district → head office chain.'
    )


class ApprovalCommitteeLevelForm(HubModelForm):
    """Settings UI: edit an approval committee level (thresholds + routing)."""

    class Meta:
        model = ApprovalCommitteeLevel
        fields = [
            'name', 'voter_scope', 'sequence_order', 'is_active',
            'min_approvals_required', 'min_declines_required',
            'tiebreaker_role',
            'min_loan_amount', 'max_loan_amount',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'voter_scope': forms.Select(attrs={'class': 'form-control'}),
            'sequence_order': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'is_active': forms.CheckboxInput(),
            'min_approvals_required': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'min_declines_required': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'tiebreaker_role': forms.Select(attrs={'class': 'form-control'}),
            'min_loan_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'max_loan_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tiebreaker_role'].required = False
        self.fields['tiebreaker_role'].choices = [('', '— Default by level —')] + list(ACTIVE_USER_ROLE_CHOICES)
        self.fields['tiebreaker_role'].help_text = (
            'On equal approve/reject votes, this role decides. '
            'Defaults: Branch→BM, District→DM, HO→Credit Head, Management→Board then CEO.'
        )
        _explain_level_amounts(self)


class ApprovalCommitteeLevelCreateForm(AutoOrderFormMixin, HubModelForm):
    """Settings UI: add a new custom approval level (placed last in the chain)."""

    auto_order_field = 'sequence_order'

    def next_order(self, instance):
        return next_number(ApprovalCommitteeLevel.objects.all(), 'sequence_order')

    class Meta:
        model = ApprovalCommitteeLevel
        fields = [
            'name', 'key', 'voter_scope', 'sequence_order', 'is_active',
            'min_approvals_required', 'min_declines_required',
            'tiebreaker_role',
            'min_loan_amount', 'max_loan_amount',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Regional risk committee'}),
            'key': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. regional_risk (leave blank to auto-generate)',
            }),
            'voter_scope': forms.Select(attrs={'class': 'form-control'}),
            'sequence_order': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'is_active': forms.CheckboxInput(),
            'min_approvals_required': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'min_declines_required': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'tiebreaker_role': forms.Select(attrs={'class': 'form-control'}),
            'min_loan_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'max_loan_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['key'].required = False
        self.fields['key'].help_text = 'Unique slug. Leave blank to generate from the name.'
        _explain_level_amounts(self)
        self.fields['tiebreaker_role'].required = False
        self.fields['tiebreaker_role'].choices = [('', '— Default by level —')] + list(ACTIVE_USER_ROLE_CHOICES)

    def clean_key(self):
        from django.utils.text import slugify

        key = (self.cleaned_data.get('key') or '').strip()
        name = (self.data.get('name') or '').strip()
        if not key:
            key = slugify(name).replace('-', '_')[:50]
        key = slugify(key).replace('-', '_')[:50]
        if not key:
            raise forms.ValidationError('Provide a name or key for this level.')
        qs = ApprovalCommitteeLevel.objects.filter(key=key)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(f'Key “{key}” is already used. Choose another.')
        return key


class ApprovalCommitteeMemberRuleForm(HubModelForm):
    """Who may vote at a committee level (by role or named user)."""

    class Meta:
        model = ApprovalCommitteeMemberRule
        fields = ['participant_type', 'role', 'user', 'label', 'is_active']
        widgets = {
            'participant_type': forms.Select(attrs={'class': 'form-control'}),
            'role': forms.Select(attrs={'class': 'form-control'}),
            'user': forms.Select(attrs={'class': 'form-control'}),
            'label': forms.TextInput(attrs={'class': 'form-control'}),
            'is_active': forms.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['user'].queryset = CustomUser.objects.filter(is_active=True).order_by('username')
        self.fields['user'].required = False
        self.fields['role'].required = False
        self.fields['role'].choices = [('', '---------')] + list(ACTIVE_USER_ROLE_CHOICES)
        self.fields['label'].required = False

    def clean(self):
        cleaned = super().clean()
        if self.cleaned_data.get('DELETE'):
            return cleaned
        ptype = cleaned.get('participant_type')
        role = cleaned.get('role')
        user = cleaned.get('user')
        if ptype == ApprovalCommitteeMemberRule.PARTICIPANT_ROLE:
            if not role:
                raise forms.ValidationError('Select a role when type is “Anyone with role”.')
            cleaned['user'] = None
        elif ptype == ApprovalCommitteeMemberRule.PARTICIPANT_USER:
            if not user:
                raise forms.ValidationError('Select a user when type is “Specific user”.')
            cleaned['role'] = ''
        return cleaned


def get_approval_committee_member_rule_formset(extra=1):
    return forms.inlineformset_factory(
        ApprovalCommitteeLevel,
        ApprovalCommitteeMemberRule,
        form=ApprovalCommitteeMemberRuleForm,
        extra=extra,
        can_delete=True,
    )


class LoanAppraisalForm(HubModelForm):
    """Full appraisal form (single-page fallback): Sheet 2 + cashflow + collateral + decision."""
    class Meta:
        model = LoanAppraisal
        fields = [
            'nbe_credit_report_obtained', 'nbe_report_date_received', 'total_number_repaid_loans',
            'credit_history_max_score', 'qualitative_total_score', 'qualitative_passed',
            'business_assessment', 'character_assessment',
            'monthly_business_income', 'monthly_business_expenses', 'other_monthly_income', 'other_monthly_expenses',
            'proposed_monthly_installment', 'net_monthly_cashflow', 'dscr',
            'collateral_total_value', 'recommendation', 'recommendation_comment',
        ]
        widgets = {
            'nbe_report_date_received': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'monthly_business_income': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'monthly_business_expenses': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'other_monthly_income': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'other_monthly_expenses': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'proposed_monthly_installment': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'net_monthly_cashflow': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'dscr': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'business_assessment': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'character_assessment': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'collateral_total_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'recommendation': forms.Select(attrs={'class': 'form-control'}),
            'recommendation_comment': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            if name != 'nbe_credit_report_obtained' and name != 'qualitative_passed':
                self.fields[name].widget.attrs.setdefault('class', 'form-control')
        # Yes / No / Unknown dropdowns (nullable booleans), not checkboxes: the
        # checkbox class shrank the select so the chosen value did not show.
        self.fields['nbe_credit_report_obtained'].widget.attrs['class'] = 'form-control'
        self.fields['qualitative_passed'].widget.attrs['class'] = 'form-control'

    def clean(self):
        from decimal import Decimal, InvalidOperation
        data = super().clean()
        inc1 = data.get('monthly_business_income') or Decimal('0')
        inc2 = data.get('other_monthly_income') or Decimal('0')
        exp1 = data.get('monthly_business_expenses') or Decimal('0')
        exp2 = data.get('other_monthly_expenses') or Decimal('0')
        net = inc1 + inc2 - exp1 - exp2
        data['net_monthly_cashflow'] = net
        from .cashflow_utils import monthly_equivalent_installment, payments_per_year_for_loan

        loan = getattr(self.instance, 'loan_request', None) if self.instance.pk else None
        monthly_installment = monthly_equivalent_installment(
            data.get('proposed_monthly_installment'), payments_per_year_for_loan(loan),
        )
        if monthly_installment:
            try:
                data['dscr'] = (net / monthly_installment).quantize(Decimal('0.01'))
            except (InvalidOperation, ZeroDivisionError):
                data['dscr'] = None
        return data


class AssignLoanOfficerForm(HubForm):
    """Assign a loan officer (branch, district, or credit) to a loan request."""
    assigned_loan_officer = forms.ModelChoiceField(
        queryset=CustomUser.objects.none(),
        required=False,
        empty_label='— Unassigned —',
        widget=forms.Select(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, branch=None, district=None, credit_origin=False, **kwargs):
        super().__init__(*args, **kwargs)
        qs = CustomUser.objects.filter(is_active=True)
        if credit_origin:
            qs = qs.filter(role='credit_loan_officer')
        else:
            branch_officers = Q(role='loan_officer', branch=branch) if branch else Q(pk__in=[])
            district_id = getattr(district, 'id', None) or district
            district_officers = Q(
                role='loan_officer',
                district_id=district_id,
                branch__isnull=True,
            ) if district_id else Q(pk__in=[])
            qs = qs.filter(branch_officers | district_officers)
        self.fields['assigned_loan_officer'].queryset = qs.order_by('username')


class AssignEngineerForm(HubForm):
    """Engineering head assigns an engineer to a loan sent for collateral estimation."""
    assigned_engineer = forms.ModelChoiceField(
        queryset=CustomUser.objects.none(),
        required=False,
        empty_label='— Unassigned —',
        widget=forms.Select(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['assigned_engineer'].queryset = CustomUser.objects.filter(
            role='engineer', is_active=True
        ).order_by('username')

class StaffAccessHoursForm(HubModelForm):
    """Settings → Sign-in hours (superuser)."""

    working_days = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label='Working days',
    )
    exempt_roles = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label='Roles that may sign in at any time',
        help_text='Superusers are always exempt, so you cannot lock yourself out.',
    )

    class Meta:
        from loans.models import StaffAccessHoursPolicy

        model = StaffAccessHoursPolicy
        fields = ['enabled', 'start_time', 'end_time', 'working_days', 'exempt_roles']
        labels = {
            'enabled': 'Limit staff sign-in to working hours',
            'start_time': 'Opens at',
            'end_time': 'Closes at',
        }
        widgets = {
            'start_time': forms.TimeInput(attrs={'type': 'time', 'class': 'form-control'}, format='%H:%M'),
            'end_time': forms.TimeInput(attrs={'type': 'time', 'class': 'form-control'}, format='%H:%M'),
        }

    def __init__(self, *args, **kwargs):
        from loans.access_hours import DAY_CHOICES

        super().__init__(*args, **kwargs)
        self.fields['working_days'].choices = DAY_CHOICES
        self.fields['exempt_roles'].choices = list(PROCESS_ROLE_CHOICES)
        if self.instance and not self.is_bound:
            self.initial['working_days'] = [str(d) for d in (self.instance.working_days or [])]
            self.initial['exempt_roles'] = list(self.instance.exempt_roles or [])

    def clean_working_days(self):
        return sorted({int(d) for d in self.cleaned_data.get('working_days') or []})

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('enabled'):
            if not cleaned.get('working_days'):
                self.add_error('working_days', 'Pick at least one working day, or switch the limit off.')
            if cleaned.get('start_time') and cleaned.get('start_time') == cleaned.get('end_time'):
                self.add_error('end_time', 'Closing time must differ from opening time.')
        return cleaned


class StaffMfaPolicyForm(HubModelForm):
    """Settings → Two-factor sign-in (superuser)."""

    required_roles = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label='Roles that must use an authenticator',
    )

    class Meta:
        from loans.models import StaffMfaPolicy

        model = StaffMfaPolicy
        fields = ['require_everyone', 'required_roles']
        labels = {'require_everyone': 'Require an authenticator for every staff user'}

    def __init__(self, *args, server_roles=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.server_roles = set(server_roles)
        self.fields['required_roles'].choices = list(ACTIVE_USER_ROLE_CHOICES)
        if not self.is_bound:
            self.initial['required_roles'] = sorted(set(self.instance.required_roles or []) | self.server_roles)

    def clean_required_roles(self):
        # Roles the server already requires aren't stored here; they stay required anyway.
        return sorted(set(self.cleaned_data.get('required_roles') or []) - self.server_roles)



class AIProviderSettingsForm(HubForm):
    """Settings → AI assistant (superuser). The key field is write-only."""

    enabled = forms.BooleanField(
        required=False, label='Use OpenAI for DECSI Assist and AI document checks',
        help_text='Off: everything runs in offline mode, even when a key is saved.',
    )
    api_key = forms.CharField(
        required=False, label='OpenAI API key', strip=True,
        widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'off', 'spellcheck': 'false'}),
        help_text='Paste a new key to save or replace it. Leave blank to keep the saved key.',
    )
    remove_key = forms.BooleanField(required=False, label='Remove the saved key')
    mask_personal_data = forms.BooleanField(
        required=False, label='Hide personal data from the AI provider',
        help_text='Names, phone numbers, Fayda / TIN / ID numbers, customer and account numbers, emails and '
                  'addresses are replaced with placeholders such as [PERSON_1] before sending, and put back in '
                  'the answer. Turn off only for testing.',
    )
    model = forms.CharField(
        required=False, max_length=64, label='Model',
        help_text='For example gpt-4o-mini. Leave blank to use the server setting.',
    )

    def clean_api_key(self):
        key = (self.cleaned_data.get('api_key') or '').strip()
        if key and (len(key) < 20 or any(c.isspace() for c in key)):
            raise forms.ValidationError(gettext('That does not look like an OpenAI key (they start with “sk-” and have no spaces).'))
        return key

    def clean_model(self):
        model = (self.cleaned_data.get('model') or '').strip()
        if model and not all(c.isalnum() or c in '-._:' for c in model):
            raise forms.ValidationError(gettext('Use letters, numbers, dots, dashes or colons only.'))
        return model
