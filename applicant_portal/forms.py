from typing import Optional
import re

from django import forms
from django.db.models import Q
from django.core.exceptions import ValidationError

from loans.models import Branch, CollateralType, District, LoanCategory

from applicant_portal.models import ApplicantAccount, ApplicantPortalSettings, OnlineApplication
from applicant_portal.security import (
    get_portal_settings,
    normalize_customer_number,
    normalize_phone,
    password_policy_hints,
    validate_applicant_password,
    validate_customer_number_format,
    validate_phone_format,
)
from django.utils.translation import gettext_lazy as _


class ApplicantPortalSettingsForm(forms.ModelForm):
    """Hub settings form for digital-apply policy (superuser)."""

    class Meta:
        model = ApplicantPortalSettings
        fields = [
            'enabled',
            'processing_fee_etb',
            'min_password_length',
            'require_uppercase',
            'require_lowercase',
            'require_digit',
            'require_special',
            'max_failed_logins',
            'lockout_minutes',
            'register_rate_limit_per_hour',
            'session_idle_minutes',
            'require_terms_acceptance',
            'require_customer_lookup',
            'require_fayda_kyc',
            'reminder_after_hours',
            'reminder_repeat_hours',
            'reminder_max_count',
        ]
        widgets = {
            'processing_fee_etb': forms.NumberInput(attrs={'step': '0.01', 'min': '0'}),
            'min_password_length': forms.NumberInput(attrs={'min': '8', 'max': '64'}),
            'max_failed_logins': forms.NumberInput(attrs={'min': '3', 'max': '20'}),
            'lockout_minutes': forms.NumberInput(attrs={'min': '5', 'max': '1440'}),
            'register_rate_limit_per_hour': forms.NumberInput(attrs={'min': '1', 'max': '100'}),
            'session_idle_minutes': forms.NumberInput(attrs={'min': '5', 'max': '480'}),
            'reminder_after_hours': forms.NumberInput(attrs={'min': '0', 'max': '720'}),
            'reminder_repeat_hours': forms.NumberInput(attrs={'min': '12', 'max': '720'}),
            'reminder_max_count': forms.NumberInput(attrs={'min': '0', 'max': '10'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault('class', 'form-control')


class ApplicantRegisterForm(forms.Form):
    customer_number = forms.CharField(
        max_length=50,
        label=_('DECSI customer number'),
        widget=forms.TextInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'off',
            'inputmode': 'numeric',
            'pattern': r'[0-9\s\-]*',
            'placeholder': _('Your bank customer ID'),
            'id': 'id_customer_number',
        }),
        help_text=_('Required. We load your name and phone from DECSI when the core-banking API is available.'),
    )
    fayda_fin = forms.CharField(
        max_length=20,
        required=False,
        label=_('Fayda National ID (FIN)'),
        widget=forms.TextInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'off',
            'inputmode': 'numeric',
            'placeholder': _('12-digit Fayda ID'),
            'id': 'id_fayda_fin',
        }),
        help_text=_('Optional unless the bank requires it. Verify with OTP to lock your official identity.'),
    )
    full_name = forms.CharField(
        max_length=255,
        label=_('Full name'),
        widget=forms.TextInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'name',
            'autocapitalize': 'words',
            'id': 'id_full_name',
        }),
        help_text=_('Filled from DECSI when found — edit only if your record is wrong.'),
    )
    phone_number = forms.CharField(
        max_length=30,
        label=_('Mobile number'),
        widget=forms.TextInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'tel',
            'inputmode': 'tel',
            'pattern': r'[0-9+\s\-()]*',
            'placeholder': '09… / 07… / +251…',
            'id': 'id_phone_number',
        }),
        help_text=_('Must match your mobile on file with DECSI when core banking is connected.'),
    )
    password = forms.CharField(
        label=_('Password'),
        widget=forms.PasswordInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'new-password',
        }),
    )
    password_confirm = forms.CharField(
        label=_('Confirm password'),
        widget=forms.PasswordInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'new-password',
        }),
    )
    accept_terms = forms.BooleanField(
        required=False,
        label=_('I accept the terms of digital application and privacy notice.'),
    )
    # Honeypot — bots fill this; humans leave empty.
    website = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        super().__init__(*args, **kwargs)
        self.policy = get_portal_settings()
        self.fields['password'].help_text = _('Required:') + ' ' + '; '.join(
            password_policy_hints(self.policy),
        )
        self.customer_profile = None
        self.fayda_profile = None
        if self.policy.require_terms_acceptance:
            self.fields['accept_terms'].required = True
        if self.policy.require_fayda_kyc:
            self.fields['fayda_fin'].required = True
            self.fields['fayda_fin'].help_text = (
                'Required. Verify your Fayda National ID — we load your official name and mobile.'
            )
        # Enforce field order: customer number first, then Fayda
        self.order_fields([
            'customer_number', 'fayda_fin', 'full_name', 'phone_number',
            'password', 'password_confirm', 'accept_terms', 'website',
        ])

    def clean_phone_number(self):
        phone = normalize_phone(self.cleaned_data.get('phone_number') or '')
        validate_phone_format(phone)
        if ApplicantAccount.objects.filter(phone_number=phone).exists():
            raise ValidationError(
                _('An account with this phone already exists. Sign in instead.'),
            )
        return phone

    def clean_customer_number(self):
        from loans.services.customer import portal_customer_lookup

        raw = self.data.get(self.add_prefix('customer_number'), self.cleaned_data.get('customer_number'))
        try:
            cn = normalize_customer_number(raw if raw is not None else '')
        except ValidationError:
            raise
        validate_customer_number_format(cn)
        if ApplicantAccount.objects.filter(customer_number__iexact=cn).exists():
            raise ValidationError(
                _('An account with this customer number already exists. Sign in instead.'),
            )
        profile, msg = portal_customer_lookup(cn)
        if profile is None:
            # portal_customer_lookup already applies require based on live API / settings
            raise ValidationError(msg)
        self.customer_profile = profile
        return cn

    def clean_fayda_fin(self):
        raw = (self.cleaned_data.get('fayda_fin') or '').strip()
        if not raw:
            if self.policy.require_fayda_kyc:
                raise ValidationError(_('Enter your Fayda National ID (12-digit FIN) and verify it.'))
            return ''
        from loans.services.fayda import validate_fin
        try:
            return validate_fin(raw)
        except ValueError as exc:
            raise ValidationError(str(exc))

    def clean_full_name(self):
        name = (self.cleaned_data.get('full_name') or '').strip()
        if len(name) < 3:
            raise ValidationError(_('Enter your full name.'))
        return name

    def clean(self):
        cleaned = super().clean()
        if (cleaned.get('website') or '').strip():
            raise ValidationError(_('Registration blocked.'))
        password = cleaned.get('password') or ''
        confirm = cleaned.get('password_confirm') or ''
        if password != confirm:
            self.add_error('password_confirm', _('Passwords do not match.'))
        if password and not self.errors.get('password'):
            try:
                validate_applicant_password(
                    password,
                    phone=cleaned.get('phone_number') or '',
                    full_name=cleaned.get('full_name') or '',
                    policy=self.policy,
                )
            except ValidationError as exc:
                self.add_error('password', exc)
        if self.policy.require_terms_acceptance and not cleaned.get('accept_terms'):
            self.add_error('accept_terms', _('You must accept the terms to register.'))

        # Prefer / enforce bank identity when DECSI returned a profile on LIVE API
        profile = self.customer_profile or {}
        bank_name = (profile.get('name') or '').strip()
        bank_phone = (profile.get('phone_number') or '').strip()
        from loans.services.customer import customer_api_is_live
        if customer_api_is_live() and bank_name and len(bank_name) >= 3:
            cleaned['full_name'] = bank_name[:255]
        if bank_phone:
            try:
                bank_phone_n = normalize_phone(bank_phone)
                validate_phone_format(bank_phone_n)
                entered = cleaned.get('phone_number') or ''
                if customer_api_is_live() and entered and entered != bank_phone_n:
                    self.add_error(
                        'phone_number',
                        _('This phone does not match DECSI records for this customer number. '
                        'Use the mobile number on your account or visit a branch to update it.'),
                    )
                elif not entered:
                    cleaned['phone_number'] = bank_phone_n
            except ValidationError:
                pass

        from loans.services.fayda import get_verified_session
        fin = cleaned.get('fayda_fin') or ''
        sess = get_verified_session(self.request, fin) if self.request else None
        if sess:
            self.fayda_profile = sess
        fayda = self.fayda_profile or {}
        if self.policy.require_fayda_kyc and not (fayda.get('fin') and str(fayda.get('verified', 'true')).lower() in ('true', '1', 'yes')):
            self.add_error(
                'fayda_fin',
                _('Verify your Fayda National ID with the OTP sent to your registered mobile.'),
            )
        elif fin and fayda.get('fin') and str(fayda.get('fin')) != str(fin):
            self.add_error('fayda_fin', _('Verify the same Fayda ID you entered.'))
        elif fayda.get('fin'):
            fayda_name = (fayda.get('name') or '').strip()
            if fayda_name and len(fayda_name) >= 3:
                cleaned['full_name'] = fayda_name[:255]
            fayda_phone = (fayda.get('phone_number') or '').strip()
            if fayda_phone:
                try:
                    fayda_phone_n = normalize_phone(fayda_phone)
                    validate_phone_format(fayda_phone_n)
                    cleaned['phone_number'] = fayda_phone_n
                except ValidationError:
                    pass
        return cleaned

    def save(self) -> ApplicantAccount:
        from django.utils import timezone
        from loans.services.customer import apply_profile_to_account_fields, customer_api_is_live

        profile = self.customer_profile or {}
        fields = apply_profile_to_account_fields(profile)
        # Fayda verified identity wins for name/phone; else live CBS; else typed.
        fayda = self.fayda_profile or {}
        if fayda.get('name') and len(str(fayda.get('name') or '').strip()) >= 3:
            full_name = str(fayda['name'])[:255]
        elif customer_api_is_live() and fields.get('full_name'):
            full_name = fields['full_name']
        else:
            full_name = fields.get('full_name') or self.cleaned_data['full_name']
        if fayda.get('phone_number'):
            try:
                phone = normalize_phone(fayda['phone_number'])
                validate_phone_format(phone)
            except ValidationError:
                phone = self.cleaned_data['phone_number']
        elif customer_api_is_live() and fields.get('phone_number'):
            try:
                phone = normalize_phone(fields['phone_number'])
                validate_phone_format(phone)
            except ValidationError:
                phone = self.cleaned_data['phone_number']
        else:
            phone = self.cleaned_data['phone_number']

        account = ApplicantAccount(
            full_name=full_name,
            phone_number=phone,
            customer_number=self.cleaned_data['customer_number'],
            email=fields.get('email') or '',
            customer_profile_snapshot=profile,
            terms_accepted_at=timezone.now() if self.cleaned_data.get('accept_terms') else None,
        )
        fayda = self.fayda_profile or {}
        if fayda.get('fin'):
            from django.utils.dateparse import parse_datetime
            from loans.services.fayda import STATUS_VERIFIED
            account.fayda_fin = str(fayda.get('fin') or '')[:20]
            account.fayda_status = STATUS_VERIFIED
            account.fayda_kyc_snapshot = fayda
            raw_when = fayda.get('verified_at') or ''
            when = parse_datetime(str(raw_when)) if raw_when else None
            account.fayda_verified_at = when or timezone.now()
        account.set_password(self.cleaned_data['password'])
        account.save()
        return account


class ApplicantLoginForm(forms.Form):
    login_id = forms.CharField(
        max_length=50,
        label=_('Phone or customer number'),
        widget=forms.TextInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'username',
            'placeholder': _('09… or customer number'),
        }),
        help_text=_('Mobile number or core-banking customer number.'),
    )
    password = forms.CharField(
        label=_('Password'),
        widget=forms.PasswordInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'current-password',
        }),
    )

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        super().__init__(*args, **kwargs)
        self.account: Optional[ApplicantAccount] = None

    def clean(self):
        from applicant_portal.security import (
            is_ip_locked,
            lockout_message,
            register_failed_login,
        )

        cleaned = super().clean()
        raw_id = (cleaned.get('login_id') or '').strip()
        password = cleaned.get('password') or ''

        if self.request is not None and is_ip_locked(self.request):
            raise ValidationError(lockout_message())

        account = None
        phone = ''
        # Prefer phone if it looks like a mobile number
        try:
            phone = normalize_phone(raw_id)
            validate_phone_format(phone)
            account = ApplicantAccount.objects.filter(phone_number=phone).first()
        except ValidationError:
            phone = ''
            try:
                cn = normalize_customer_number(raw_id)
                validate_customer_number_format(cn)
                account = ApplicantAccount.objects.filter(customer_number__iexact=cn).first()
                phone = account.phone_number if account else cn
            except ValidationError:
                raise ValidationError(_('Enter a valid phone or customer number.'))

        if account and account.is_login_locked():
            raise ValidationError(lockout_message())

        if not account or not account.is_active or not account.check_password(password):
            register_failed_login(account, self.request, phone or raw_id)
            raise ValidationError(_('Invalid credentials.'))

        if account.is_login_locked() or not account.can_use_portal():
            raise ValidationError(lockout_message())

        self.account = account
        return cleaned


class PasswordResetRequestForm(forms.Form):
    login_id = forms.CharField(
        max_length=50,
        label=_('Phone or customer number'),
        widget=forms.TextInput(attrs={'class': 'ap-input', 'autocomplete': 'username'}),
    )

    def clean_login_id(self):
        raw = (self.cleaned_data.get('login_id') or '').strip()
        account = None
        try:
            phone = normalize_phone(raw)
            validate_phone_format(phone)
            account = ApplicantAccount.objects.filter(phone_number=phone).first()
        except ValidationError:
            try:
                cn = normalize_customer_number(raw)
                account = ApplicantAccount.objects.filter(customer_number__iexact=cn).first()
            except ValidationError:
                pass
        # Always succeed wording to avoid account enumeration — but store account for view.
        self.account = account
        return raw


class PasswordResetConfirmForm(forms.Form):
    login_id = forms.CharField(
        max_length=50,
        label=_('Phone or customer number'),
        widget=forms.TextInput(attrs={'class': 'ap-input'}),
    )
    code = forms.CharField(
        max_length=12,
        label=_('6-digit code'),
        widget=forms.TextInput(attrs={
            'class': 'ap-input', 'inputmode': 'numeric', 'autocomplete': 'one-time-code',
        }),
    )
    new_password = forms.CharField(
        label=_('New password'),
        widget=forms.PasswordInput(attrs={'class': 'ap-input', 'autocomplete': 'new-password'}),
    )
    new_password_confirm = forms.CharField(
        label=_('Confirm new password'),
        widget=forms.PasswordInput(attrs={'class': 'ap-input', 'autocomplete': 'new-password'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.policy = get_portal_settings()
        self.fields['new_password'].help_text = _('Required:') + ' ' + '; '.join(
            password_policy_hints(self.policy),
        )
        self.account: Optional[ApplicantAccount] = None

    def clean(self):
        cleaned = super().clean()
        raw = (cleaned.get('login_id') or '').strip()
        account = None
        try:
            phone = normalize_phone(raw)
            validate_phone_format(phone)
            account = ApplicantAccount.objects.filter(phone_number=phone).first()
        except ValidationError:
            try:
                cn = normalize_customer_number(raw)
                account = ApplicantAccount.objects.filter(customer_number__iexact=cn).first()
            except ValidationError:
                account = None
        if not account:
            raise ValidationError(_('Account not found.'))
        self.account = account
        new = cleaned.get('new_password') or ''
        confirm = cleaned.get('new_password_confirm') or ''
        if new != confirm:
            self.add_error('new_password_confirm', _('Passwords do not match.'))
        if new:
            try:
                validate_applicant_password(
                    new, phone=account.phone_number, full_name=account.full_name, policy=self.policy,
                )
            except ValidationError as exc:
                self.add_error('new_password', exc)
        return cleaned


class ApplicantChangePasswordForm(forms.Form):
    current_password = forms.CharField(
        label=_('Current password'),
        widget=forms.PasswordInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'current-password',
        }),
    )
    new_password = forms.CharField(
        label=_('New password'),
        widget=forms.PasswordInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'new-password',
        }),
    )
    new_password_confirm = forms.CharField(
        label=_('Confirm new password'),
        widget=forms.PasswordInput(attrs={
            'class': 'ap-input',
            'autocomplete': 'new-password',
        }),
    )

    def __init__(self, *args, account=None, **kwargs):
        self.account = account
        super().__init__(*args, **kwargs)
        self.policy = get_portal_settings()
        self.fields['new_password'].help_text = _('Required:') + ' ' + '; '.join(
            password_policy_hints(self.policy),
        )

    def clean_current_password(self):
        pwd = self.cleaned_data.get('current_password') or ''
        if not self.account or not self.account.check_password(pwd):
            raise ValidationError(_('Current password is incorrect.'))
        return pwd

    def clean(self):
        cleaned = super().clean()
        new = cleaned.get('new_password') or ''
        confirm = cleaned.get('new_password_confirm') or ''
        if new != confirm:
            self.add_error('new_password_confirm', _('Passwords do not match.'))
        if new and not self.errors.get('new_password'):
            try:
                validate_applicant_password(
                    new,
                    phone=getattr(self.account, 'phone_number', ''),
                    full_name=getattr(self.account, 'full_name', ''),
                    policy=self.policy,
                )
            except ValidationError as exc:
                self.add_error('new_password', exc)
        if (
            new
            and self.account
            and self.account.check_password(new)
            and not self.errors.get('new_password')
        ):
            self.add_error('new_password', _('New password must be different from the current one.'))
        return cleaned

    def save(self) -> None:
        self.account.set_password(self.cleaned_data['new_password'])
        self.account.save(update_fields=['password_hash', 'password_changed_at', 'updated_at'])


class ApplicationDetailsForm(forms.ModelForm):
    district = forms.ModelChoiceField(
        queryset=District.objects.none(),
        required=True,
        label=_('District'),
        empty_label=_('— Select district —'),
        widget=forms.Select(attrs={'class': 'ap-input', 'id': 'id_district'}),
    )

    class Meta:
        model = OnlineApplication
        fields = [
            'applicant_name',
            'applicant_name_en',
            'phone_number',
            'customer_number',
            'customer_history',
            'category',
            'collateral',
            'branch',
            'amount_requested',
            'reason',
        ]
        widgets = {
            'reason': forms.Textarea(attrs={'rows': 2}),
            'branch': forms.Select(attrs={'class': 'ap-input', 'id': 'id_branch'}),
        }
        labels = {
            'applicant_name': _('Applicant name'),
            'applicant_name_en': _('Name in English letters'),
            'phone_number': _('Phone number'),
            'customer_number': _('Customer number'),
            'customer_history': _('Customer history'),
            'category': _('Loan type'),
            'collateral': _('Collateral'),
            'branch': _('Branch'),
            'amount_requested': _('Amount requested'),
            'reason': _('Purpose of the loan'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['district'].queryset = District.objects.order_by('name')
        # Group loans are opened by the loan officer from the group's page, so
        # individual online applications only offer individual loan types and
        # never the group-guarantee "collateral". A draft that already holds
        # one of them keeps it, so it can still be saved.
        from group_lending.services import GUARANTEE_COLLATERAL_NAME

        current_category = getattr(self.instance, 'category_id', None)
        current_collateral = getattr(self.instance, 'collateral_id', None)
        self.fields['category'].queryset = LoanCategory.objects.filter(
            Q(lending_model=LoanCategory.LENDING_INDIVIDUAL) | Q(pk=current_category),
        ).order_by('name')
        self.fields['collateral'].queryset = CollateralType.objects.order_by('name').exclude(
            name__icontains='to be determined',
        ).exclude(Q(name=GUARANTEE_COLLATERAL_NAME) & ~Q(pk=current_collateral))
        self.fields['collateral'].required = True
        self.fields['category'].empty_label = _('— Select loan type —')
        self.fields['collateral'].empty_label = _('— Select collateral type —')
        self.fields['customer_number'].required = True
        self.fields['customer_number'].help_text = ''
        self.fields['applicant_name'].help_text = ''
        self.fields['phone_number'].help_text = ''
        from loans.name_latin import HELP as LATIN_HELP

        self.fields['applicant_name_en'].help_text = LATIN_HELP
        self.fields['applicant_name_en'].widget.attrs.update({
            'lang': 'en', 'autocomplete': 'off', 'autocapitalize': 'words', 'spellcheck': 'false',
        })

        if self.instance and self.instance.pk:
            acct = getattr(self.instance, 'applicant', None)
            snap = (getattr(acct, 'customer_profile_snapshot', None) or {}) if acct else {}
            if snap.get('name') and not self.initial.get('applicant_name'):
                self.fields['applicant_name'].initial = snap.get('name')

        district_id = None
        if self.data.get('district'):
            try:
                district_id = int(self.data.get('district'))
            except (TypeError, ValueError):
                district_id = None
        elif self.instance and self.instance.branch_id:
            district_id = self.instance.branch.district_id
            self.fields['district'].initial = district_id

        if district_id:
            self.fields['branch'].queryset = Branch.objects.filter(
                district_id=district_id,
            ).order_by('name')
        else:
            self.fields['branch'].queryset = Branch.objects.none()
        self.fields['branch'].empty_label = _('— Select branch —')
        self.fields['branch'].required = True

        self.fields['phone_number'].widget.attrs.update({
            'inputmode': 'tel',
            'pattern': r'[0-9+\s\-()]*',
            'placeholder': '09… / 07… / +251…',
        })
        self.fields['customer_number'].widget.attrs.update({
            'inputmode': 'numeric',
            'pattern': r'[0-9\s\-]*',
            'placeholder': _('Digits only'),
        })
        self.fields['customer_number'].help_text = ''
        self.fields['amount_requested'].widget = forms.NumberInput(attrs={
            'class': 'ap-input',
            'min': '1',
            'step': '0.01',
            'inputmode': 'decimal',
        })
        self.fields['amount_requested'].help_text = ''

        desired = [
            'applicant_name', 'applicant_name_en', 'phone_number', 'customer_number', 'customer_history',
            'category', 'collateral', 'district', 'branch', 'amount_requested', 'reason',
        ]
        self.order_fields(desired)
        self.fields['customer_history'].choices = [
            ('new', _('New customer')), ('existing', _('Existing customer')),
        ]

        for name, field in self.fields.items():
            field.widget.attrs.setdefault('class', 'ap-input')
            if name == 'district':
                field.widget.attrs['id'] = 'id_district'
            if name == 'branch':
                field.widget.attrs['id'] = 'id_branch'

    def clean_applicant_name_en(self):
        from loans.name_latin import clean_latin_name

        return clean_latin_name(self.cleaned_data.get('applicant_name_en'))

    def clean_phone_number(self):
        phone = normalize_phone(self.cleaned_data.get('phone_number') or '')
        validate_phone_format(phone)
        # When live, prefer bank phone; do not force mismatch errors on apply so staff can adjust later
        return phone

    def clean_customer_number(self):
        raw = self.cleaned_data.get('customer_number') or ''
        if not str(raw).strip():
            raise ValidationError(_('Customer number is required.'))
        cn = normalize_customer_number(raw)
        validate_customer_number_format(cn)
        return cn

    def clean_amount_requested(self):
        raw = (self.data.get(self.add_prefix('amount_requested')) if self.data else None)
        if raw is None:
            raw = ''
        raw = str(raw).strip()
        if raw and re.search(r'[A-Za-z]', raw):
            raise ValidationError(_('Amount must be a number — letters are not allowed.'))
        if raw and re.search(r'[^\d.,\s]', raw):
            raise ValidationError(_('Amount may only contain digits and a decimal point.'))
        amount = self.cleaned_data.get('amount_requested')
        if amount is None or amount <= 0:
            raise ValidationError(_('Enter a positive loan amount.'))
        return amount

    def clean(self):
        cleaned = super().clean()
        district = cleaned.get('district')
        branch = cleaned.get('branch')
        if district and branch and branch.district_id != district.pk:
            self.add_error('branch', _('Select a branch that belongs to the chosen district.'))
        return cleaned

    def save(self, commit=True):
        return super().save(commit=commit)
