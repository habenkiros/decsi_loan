# loans/models.py

import datetime
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.utils.translation import gettext_noop
from django.utils import timezone


# --- Geography: Region → Zone → City (woreda) ---
class Region(models.Model):
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name


class Zone(models.Model):
    region = models.ForeignKey(Region, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)

    class Meta:
        unique_together = [('region', 'name')]

    def __str__(self):
        return f"{self.name} ({self.region.name})"


class City(models.Model):
    """City / Woreda level — used for unit price per woreda."""
    zone = models.ForeignKey(Zone, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)

    class Meta:
        unique_together = [('zone', 'name')]
        verbose_name_plural = "Cities"

    def __str__(self):
        return f"{self.name} ({self.zone.name})"


# --- District & Branch (operational structure) ---
class District(models.Model):
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name


class Branch(models.Model):
    district = models.ForeignKey(District, on_delete=models.CASCADE)
    name = models.CharField(max_length=255, unique=True)

    def __str__(self):
        return f"{self.name} ({self.district.name})"


class Department(models.Model):
    """Head-office / governance departments (Cooperative, Finance, Credit, Management, Board)."""
    KEY_COOPERATIVE = 'cooperative'
    KEY_FINANCE = 'finance'
    KEY_CREDIT = 'credit'
    KEY_MANAGEMENT = 'management'
    KEY_BOARD = 'board'
    KEY_CHOICES = [
        (KEY_COOPERATIVE, 'Branch Cooperative'),
        (KEY_FINANCE, 'Finance'),
        (KEY_CREDIT, 'Credit'),
        (KEY_MANAGEMENT, 'Management'),
        (KEY_BOARD, 'Board of Directors'),
    ]

    key = models.CharField(max_length=30, unique=True, choices=KEY_CHOICES)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name']

    def __str__(self):
        return self.name

class LoanCategory(models.Model):
    MODE_MSME = 'msme'
    MODE_CORPORATE = 'corporate'
    APPRAISAL_MODE_CHOICES = [
        (MODE_MSME, 'MSME / cashflow'),
        (MODE_CORPORATE, 'Corporate'),
    ]

    name = models.CharField(max_length=255, unique=True)
    appraisal_mode = models.CharField(
        max_length=20,
        choices=APPRAISAL_MODE_CHOICES,
        default=MODE_MSME,
        help_text='Which appraisal wizard content to use for loans in this category.',
    )
    max_loan_amount = models.DecimalField(
        'Maximum loan amount (ETB)', max_digits=14, decimal_places=2, null=True, blank=True,
        help_text='Caps the suggested amount for repeat loans. Blank = no product maximum.',
    )
    processing_fee_etb = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text=(
            'Processing fee (ETB) for branch loans of this type, paid through Ado Pay. '
            '0 = no fee.'
        ),
    )

    LENDING_INDIVIDUAL = 'individual'
    LENDING_SOLIDARITY = 'solidarity'
    LENDING_GROUP = 'group'
    LENDING_MODEL_CHOICES = [
        (LENDING_INDIVIDUAL, 'Individual loan'),
        (LENDING_SOLIDARITY, 'Solidarity group (each member own loan, joint guarantee)'),
        (LENDING_GROUP, 'Group loan (one loan to the group, members co-borrowers)'),
    ]
    lending_model = models.CharField(
        max_length=20,
        choices=LENDING_MODEL_CHOICES,
        default=LENDING_INDIVIDUAL,
        help_text='Group types are opened from Group loans and use the simplified group appraisal.',
    )

    # Product information shown to applicants on Digital Apply (editable by DECSI).
    applicant_summary = models.CharField(
        'Short description',
        max_length=300,
        blank=True,
        help_text='One or two sentences shown when an applicant picks this loan type.',
    )
    applicant_eligibility = models.TextField(
        'Who can apply',
        blank=True,
        help_text='One point per line, e.g. "Ethiopian resident aged 18 or over".',
    )
    applicant_notes = models.TextField(
        'Other notes',
        blank=True,
        help_text='Optional: terms, typical amounts, repayment period. One point per line.',
    )

    guarantors_required = models.PositiveSmallIntegerField(
        'Guarantors needed',
        default=0,
        help_text='How many personal guarantors an applicant must name when applying (0 = none).',
    )
    # Guarantor rules (loans/guarantor_checks.py). Findings are always shown on the loan;
    # these decide which ones stop the file going to committee.
    guarantor_require_fayda = models.BooleanField(
        'Guarantors must be Fayda-verified', default=False,
        help_text='Each guarantor’s Fayda FIN must be verified (OTP) before committee.',
    )
    guarantor_require_verified_income = models.BooleanField(
        'Guarantor income must be verified', default=False,
        help_text='Staff must confirm each guarantor’s income from evidence (pay slip, letter, statement).',
    )
    guarantor_income_multiple = models.DecimalField(
        'Guaranteed amount ≤ monthly income ×', max_digits=5, decimal_places=2, null=True, blank=True,
        help_text='E.g. 10: a guarantor earning 5,000 a month can guarantee up to 50,000. Blank = no limit.',
    )
    guarantor_max_open_guarantees = models.PositiveSmallIntegerField(
        'Other loans a guarantor may already guarantee', null=True, blank=True,
        help_text='Open loans (any branch) this person already guarantees. Blank = no limit; 0 = none allowed.',
    )
    guarantor_max_days_past_due = models.PositiveSmallIntegerField(
        'Guarantor’s own loans: most days past due allowed', null=True, blank=True,
        help_text='Block a guarantor whose own loan is further in arrears than this (0 = any arrears). Blank = warn only.',
    )
    guarantor_min_salaried = models.PositiveSmallIntegerField(
        'Salaried guarantors needed', default=0,
        help_text='How many of the guarantors must be salaried (income source: salary).',
    )
    guarantor_require_spouse_consent = models.BooleanField(
        'Married guarantors need spouse consent', default=False,
        help_text='Staff must record the spouse’s consent for a married guarantor.',
    )
    collateral_lending_pct = models.DecimalField(
        'Collateral lending value (%)',
        max_digits=5, decimal_places=2, default=50,
        help_text=(
            'Share of collateral value that counts as security (Excel Sheet 5 "max guarantee '
            'possible"): 100 for WEDP, 50 for other MSME products.'
        ),
    )

    @property
    def is_group_lending(self) -> bool:
        return self.lending_model in (self.LENDING_SOLIDARITY, self.LENDING_GROUP)

    @staticmethod
    def _lines(text):
        return [line.strip(' \t-•') for line in (text or '').splitlines() if line.strip(' \t-•')]

    def applicant_eligibility_lines(self):
        return self._lines(self.applicant_eligibility)

    def applicant_notes_lines(self):
        return self._lines(self.applicant_notes)

    def applicant_info_payload(self) -> dict:
        """What Digital Apply shows for this product (text plus documents needed)."""
        docs = [
            {'name': req.document_type.name, 'required': req.is_required}
            for req in self.document_requirements.select_related('document_type').order_by('order', 'id')
        ]
        return {
            'summary': self.applicant_summary,
            'eligibility': self.applicant_eligibility_lines(),
            'notes': self.applicant_notes_lines(),
            'documents': docs,
        }

    def __str__(self):
        return self.name


class LoanCategoryDocumentRequirement(models.Model):
    """Which application document types apply to a given loan category (loan type)."""

    category = models.ForeignKey(
        LoanCategory,
        on_delete=models.CASCADE,
        related_name='document_requirements',
    )
    document_type = models.ForeignKey(
        'LoanApplicationDocumentType',
        on_delete=models.CASCADE,
        related_name='category_requirements',
    )
    is_required = models.BooleanField(
        default=True,
        help_text='If True, this document is required before collateral for this loan type.',
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text='Display order within this loan type (lower first).',
    )

    class Meta:
        ordering = ['order', 'document_type__order', 'document_type__name']
        constraints = [
            models.UniqueConstraint(
                fields=['category', 'document_type'],
                name='loans_unique_category_document_type',
            ),
        ]
        verbose_name = 'Loan type document requirement'
        verbose_name_plural = 'Loan type document requirements'

    def __str__(self):
        req = 'required' if self.is_required else 'optional'
        return f'{self.category.name}: {self.document_type.name} ({req})'


class CollateralType(models.Model):
    KIND_BUILDING = 'building'
    KIND_LAND = 'land'
    KIND_MOVABLE = 'movable'
    KIND_LIVESTOCK = 'livestock'
    KIND_MIXED = 'mixed'
    KIND_CHOICES = [
        (KIND_BUILDING, 'Building / house (BOQ)'),
        (KIND_LAND, 'Land (size × price)'),
        (KIND_MOVABLE, 'Vehicle / machinery / other movable'),
        (KIND_LIVESTOCK, 'Livestock (head count × price, age and condition)'),
        (KIND_MIXED, 'Mixed (sum engines that apply)'),
    ]

    name = models.CharField(max_length=255, unique=True)
    kind = models.CharField(
        max_length=20,
        choices=KIND_CHOICES,
        blank=True,
        default='',
        db_index=True,
        help_text='Which estimation engine(s) this type uses. Blank infers from the name. Mixed sums building + land + movable that have data.',
    )

    def __str__(self):
        return self.name

    def resolved_kind(self) -> str:
        from loans.collateral_kind import resolve_type_kind
        return resolve_type_kind(self)

    def uses_building(self) -> bool:
        from loans.collateral_kind import uses_building
        return uses_building(self)

    def uses_land(self) -> bool:
        from loans.collateral_kind import uses_land
        return uses_land(self)

    def uses_movable(self) -> bool:
        from loans.collateral_kind import uses_movable
        return uses_movable(self)

    def uses_livestock(self) -> bool:
        from loans.collateral_kind import uses_livestock
        return uses_livestock(self)


class LoanApplicationDocumentType(models.Model):
    """Configurable document type required or optional for loan application (e.g. National ID, Proof of income)."""
    name = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=0, help_text='Display order (lower first).')
    is_required = models.BooleanField(
        default=True,
        help_text=(
            'Fallback required flag when a loan type has no document pack configured. '
            'When a pack exists for a loan category, that pack controls required/optional.'
        ),
    )
    allowed_extensions = models.CharField(
        max_length=255,
        blank=True,
        help_text='Comma-separated (e.g. pdf,jpg,png). Leave blank to use bank-wide default.',
    )
    max_file_size_mb = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Max upload size for this document type. Leave blank to use bank-wide default.',
    )
    require_officer_verification = models.BooleanField(
        default=False,
        help_text='If checked, officer must manually verify — auto-pass is not enough for collateral.',
    )
    enable_ocr_match = models.BooleanField(
        default=False,
        help_text='Match applicant name, phone, TIN, business name from the loan against OCR text in the upload.',
    )
    identity_match_fields = models.CharField(
        max_length=255,
        blank=True,
        default='applicant_name,phone_number,tin_number',
        help_text='Comma-separated fields to verify in the document: applicant_name, phone_number, tin_number, business_name, fayda_fin.',
    )
    identity_match_strict = models.BooleanField(
        default=False,
        help_text='If checked, reject upload when identity fields do not match (otherwise flag for officer review).',
    )
    enable_llm_check = models.BooleanField(
        default=False,
        help_text='Run LLM plausibility check on extracted text (e.g. bank statements).',
    )
    enable_external_id = models.BooleanField(
        default=False,
        help_text='Run Fayda National ID / core-banking verification when FIN or TIN is on the file.',
    )
    auth_notes = models.CharField(
        max_length=255,
        blank=True,
        help_text='Optional hint shown to branch manager at upload (e.g. “Clear scan of both sides”).',
    )
    content_validation_sample = models.TextField(
        blank=True,
        help_text=(
            'Expected phrases or sample text for this document type — one phrase per line. '
            'Uploaded files are scanned (PDF/image/DOCX) and must contain enough matching phrases.'
        ),
    )
    content_validation_min_matches = models.PositiveSmallIntegerField(
        default=1,
        help_text='Minimum number of sample phrases that must appear in the upload.',
    )
    content_validation_strict = models.BooleanField(
        default=True,
        help_text='If checked, uploads that fail content validation are rejected before save.',
    )
    content_extraction_mappings = models.TextField(
        blank=True,
        help_text=(
            'Auto-fill appraisal fields from this document — one per line: '
            'field_name=Label in document, or field_name=regex:pattern. '
            'Example: tin_number=TIN  business_name=Business Name'
        ),
    )
    for_appraisal_mode = models.CharField(
        max_length=20,
        blank=True,
        default='',
        choices=[
            ('', 'All modes'),
            ('msme', 'MSME only'),
            ('corporate', 'Corporate only'),
        ],
        help_text='Limit this document type to MSME or Corporate loans (blank = both).',
    )
    reference_sample = models.FileField(
        upload_to='document_type_samples/%Y/%m/',
        blank=True,
        null=True,
        help_text='Official blank/sample PDF or image — system learns validation phrases from this file.',
    )
    reference_sample_profile = models.JSONField(
        default=dict,
        blank=True,
        help_text='Auto-generated OCR profile from reference_sample (phrases, mappings, similarity).',
    )
    reference_sample_analyzed_at = models.DateTimeField(null=True, blank=True)
    use_reference_sample_validation = models.BooleanField(
        default=True,
        help_text='Compare uploads to the analyzed reference sample (in addition to manual phrases).',
    )
    reference_min_similarity = models.DecimalField(
        max_digits=4,
        decimal_places=3,
        default=Decimal('0.080'),
        help_text='Minimum text similarity (0–1) vs reference sample. Lower = more lenient for scans.',
    )

    class Meta:
        ordering = ['order', 'name']
        verbose_name = 'Loan application document type'
        verbose_name_plural = 'Loan application document types'

    def __str__(self):
        return self.name

    def _global_auth_defaults(self):
        policy = DocumentAuthenticationPolicy.objects.first()
        if policy:
            return policy
        return DocumentAuthenticationPolicy()

    def get_allowed_extensions_list(self):
        raw = (self.allowed_extensions or '').strip()
        if not raw:
            raw = self._global_auth_defaults().allowed_extensions
        return [x.strip().lstrip('.').lower() for x in raw.split(',') if x.strip()]

    def get_max_file_size_mb(self) -> int:
        if self.max_file_size_mb:
            return self.max_file_size_mb
        return self._global_auth_defaults().max_file_size_mb

    def get_accept_attribute(self) -> str:
        exts = self.get_allowed_extensions_list()
        return ','.join(f'.{e}' for e in exts)

    def get_identity_match_field_list(self) -> list:
        raw = (self.identity_match_fields or 'applicant_name,phone_number,tin_number').strip()
        return [x.strip() for x in raw.split(',') if x.strip()]

    def get_content_validation_phrases(self) -> list:
        phrases = []
        for line in (self.content_validation_sample or '').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                phrases.append(line)
        return phrases

    def has_content_validation(self) -> bool:
        if self.use_reference_sample_validation and self.reference_sample:
            profile = self.reference_sample_profile or {}
            if profile.get('validation_phrases'):
                return True
        return bool(self.get_content_validation_phrases())

    def get_effective_validation_phrases(self) -> list:
        manual = self.get_content_validation_phrases()
        profile = self.reference_sample_profile or {}
        ref_phrases = profile.get('validation_phrases') or []
        if self.use_reference_sample_validation and ref_phrases:
            if manual:
                merged = list(manual)
                for p in ref_phrases:
                    if p not in merged:
                        merged.append(p)
                return merged
            return list(ref_phrases)
        return manual

    def has_reference_sample(self) -> bool:
        return bool(self.reference_sample)

    def get_extraction_mappings(self) -> list:
        from loans.services.appraisal_prefill import parse_extraction_mappings
        return parse_extraction_mappings(self.content_extraction_mappings)

    def auth_checks_summary(self) -> str:
        parts = [f'{self.get_max_file_size_mb()}MB', '/'.join(self.get_allowed_extensions_list())]
        if self.has_reference_sample():
            parts.append('ref sample')
        if self.has_content_validation():
            n = len(self.get_effective_validation_phrases())
            parts.append(f'content≥{self.content_validation_min_matches}/{n}')
        if (self.content_extraction_mappings or '').strip():
            parts.append(f'extract:{len(self.get_extraction_mappings())}')
        if self.require_officer_verification:
            parts.append('officer verify')
        if self.enable_ocr_match:
            fields = ','.join(self.get_identity_match_field_list())
            parts.append(f'OCR({fields})')
            if self.identity_match_strict:
                parts.append('identity strict')
        if self.enable_llm_check:
            parts.append('LLM')
        if self.enable_external_id:
            parts.append('ext. ID')
        return ' · '.join(parts)


class CollateralEstimationConfig(models.Model):
    """
    Bank-wide config: who does collateral estimation.
    One row only (managed in admin). When 'loan_officer', branch manager assigns loan officer.
    When 'engineering_team', branch manager sends to engineering head who then assigns an engineer.
    When 'both', either can be used: loan officers see their assigned loans, engineers see theirs.
    """
    MODE_LOAN_OFFICER = 'loan_officer'
    MODE_ENGINEERING_TEAM = 'engineering_team'
    MODE_BOTH = 'both'
    MODE_CHOICES = [
        (MODE_LOAN_OFFICER, 'Loan Officer (branch manager assigns loan officer)'),
        (MODE_ENGINEERING_TEAM, 'Engineering Team (branch manager sends to engineering head; engineering head assigns engineer)'),
        (MODE_BOTH, 'Both (loan officers and engineering team can both be used)'),
    ]
    mode = models.CharField(
        max_length=20,
        choices=MODE_CHOICES,
        default=MODE_LOAN_OFFICER,
        help_text='Who performs collateral estimation: loan officer, engineering team, or both.',
    )

    class Meta:
        verbose_name = 'Collateral estimation config'
        verbose_name_plural = 'Collateral estimation config'

    def __str__(self):
        return dict(self.MODE_CHOICES).get(self.mode, self.mode)


class CustomUserManager(UserManager):
    """Ensure createsuperuser gets hub role=superadmin, not the loan_officer default."""

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault('role', 'superadmin')
        return super().create_superuser(username, email, password, **extra_fields)


class CustomUser(AbstractUser):
    ROLE_CHOICES = [
        ('superadmin', gettext_noop('Super Administrator')),
        ('admin', gettext_noop('System Administrator')),
        ('engineering_head', gettext_noop('Engineering Head')),
        ('engineer', gettext_noop('Engineer / Valuer')),
        ('loan_officer', gettext_noop('Loan Officer')),
        ('branch_manager', gettext_noop('Branch Manager')),
        ('accountant', gettext_noop('Accountant')),
        ('district_manager', gettext_noop('District Manager')),
        ('cooperative_manager', gettext_noop('Branch Cooperative Manager')),
        ('finance_manager', gettext_noop('Finance Manager')),
        ('credit_head', gettext_noop('Credit Department Head')),
        ('credit_loan_officer', gettext_noop('Credit Loan Officer')),
        ('ceo', gettext_noop('Chief Executive Officer')),
        ('vp', gettext_noop('Vice President')),
        ('vp_operations', gettext_noop('VP Operations')),
        ('vp_it', gettext_noop('VP IT')),
        ('vp_customer_service', gettext_noop('VP Customer Service')),
        ('board_member', gettext_noop('Board Member')),
        ('risk_compliance', gettext_noop('Risk & Compliance Officer')),
        ('legal_officer', gettext_noop('Legal Officer')),
        ('auditor', gettext_noop('Auditor / Viewer')),
        # Legacy aliases (data-migrated; kept so old rows/forms do not crash).
        ('operation_manager', gettext_noop('Operation Manager (legacy)')),
        ('credit_committee', gettext_noop('Credit Committee Member (legacy)')),
    ]
    MANAGEMENT_VP_ROLES = ('vp', 'vp_operations', 'vp_it', 'vp_customer_service')

    objects = CustomUserManager()

    role = models.CharField(max_length=30, choices=ROLE_CHOICES, default='loan_officer')
    preferred_language = models.CharField(
        max_length=5, default='en', choices=[('en', 'English'), ('ti', 'ትግርኛ')],
        help_text='Language for hub screens and the daily digest.',
    )
    phone_number = models.CharField(max_length=20)
    district = models.ForeignKey(District, on_delete=models.SET_NULL, null=True, blank=True)
    branch = models.ForeignKey(Branch, on_delete=models.SET_NULL, null=True, blank=True)
    department = models.ForeignKey(
        'Department',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='users',
        help_text='Head-office department (Cooperative, Finance, Credit, Management, Board).',
    )
    failed_login_attempts = models.PositiveSmallIntegerField(default=0)
    lockout_until = models.DateTimeField(blank=True, null=True, db_index=True)
    mfa_enabled = models.BooleanField(
        default=False,
        help_text='When True, staff must enter a TOTP code after password login.',
    )
    mfa_secret_encrypted = models.TextField(
        blank=True,
        default='',
        help_text='Encrypted TOTP shared secret (not plaintext).',
    )

    def is_login_locked(self) -> bool:
        if self.lockout_until is None:
            return False
        from django.utils import timezone
        return self.lockout_until > timezone.now()

    def is_cooperative_manager(self) -> bool:
        return self.role in ('cooperative_manager', 'operation_manager')

    def is_credit_staff(self) -> bool:
        return self.role in ('credit_head', 'credit_loan_officer')

    def is_district_loan_officer(self) -> bool:
        return self.role == 'loan_officer' and bool(self.district_id) and not self.branch_id

    def is_management_vp(self) -> bool:
        return self.role in self.MANAGEMENT_VP_ROLES

    def save(self, *args, **kwargs):
        # A Super Administrator needs Django's superuser and staff flags: most admin
        # screens (users, settings, policy) check is_superuser, not the role.
        if self.role == 'superadmin' and not (self.is_superuser and self.is_staff):
            self.is_superuser = True
            self.is_staff = True
            fields = kwargs.get('update_fields')
            if fields is not None:
                kwargs['update_fields'] = set(fields) | {'is_superuser', 'is_staff'}
        super().save(*args, **kwargs)


class IpLoginThrottle(models.Model):
    """Per-IP login failure throttle used by staff auth hardening."""

    ip_address = models.GenericIPAddressField(unique=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    lockout_until = models.DateTimeField(blank=True, null=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    def is_locked(self) -> bool:
        if self.lockout_until is None:
            return False
        from django.utils import timezone
        return self.lockout_until > timezone.now()

    def __str__(self):
        return f'{self.ip_address} ({self.failed_attempts})'


class SecurityAuditLog(models.Model):
    """Append-only security and auth events for staff portal hardening."""

    EVT_LOGIN_SUCCESS = 'login_success'
    EVT_LOGIN_FAILED = 'login_failed'
    EVT_LOGIN_LOCKED = 'login_locked'
    EVT_LOGOUT = 'logout'
    EVT_MFA_CHALLENGE = 'mfa_challenge'
    EVT_MFA_SUCCESS = 'mfa_success'
    EVT_MFA_FAILED = 'mfa_failed'
    EVT_MFA_ENROLLED = 'mfa_enrolled'
    EVT_MFA_DISABLED = 'mfa_disabled'
    EVT_USER_CREATED = 'user_created'
    EVT_USER_UPDATED = 'user_updated'
    EVT_USER_UNLOCKED = 'user_unlocked'
    EVT_PASSWORD_RESET_REQUESTED = 'password_reset_requested'
    EVT_PASSWORD_RESET_COMPLETED = 'password_reset_completed'
    EVT_PASSWORD_CHANGED = 'password_changed'
    EVT_AUDIT_EXPORTED = 'audit_exported'
    EVT_SESSION_TIMEOUT = 'session_timeout'
    EVT_LOAN_AUDIT_PACK = 'loan_audit_pack'
    EVT_MFA_KEY_ROTATED = 'mfa_key_rotated'
    EVT_LOAN_VIEWED = 'loan_viewed'
    EVT_FILE_OPENED = 'file_opened'
    EVT_OUTSIDE_HOURS = 'outside_hours'
    EVT_AGENT_ACTION = 'agent_action'
    EVT_CBS_FILE_APPLIED = 'cbs_file_applied'
    EVT_CBS_ACCOUNT_LINKED = 'cbs_account_linked'
    EVT_CHOICES = [
        (EVT_LOGIN_SUCCESS, 'Login success'),
        (EVT_LOGIN_FAILED, 'Login failed'),
        (EVT_LOGIN_LOCKED, 'Account locked'),
        (EVT_LOGOUT, 'Logout'),
        (EVT_MFA_CHALLENGE, 'MFA challenge issued'),
        (EVT_MFA_SUCCESS, 'MFA success'),
        (EVT_MFA_FAILED, 'MFA failed'),
        (EVT_MFA_ENROLLED, 'MFA enrolled'),
        (EVT_MFA_DISABLED, 'MFA disabled'),
        (EVT_USER_CREATED, 'User created'),
        (EVT_USER_UPDATED, 'User updated'),
        (EVT_USER_UNLOCKED, 'User unlocked'),
        (EVT_PASSWORD_RESET_REQUESTED, 'Password reset requested'),
        (EVT_PASSWORD_RESET_COMPLETED, 'Password reset completed'),
        (EVT_PASSWORD_CHANGED, 'Password changed'),
        (EVT_AUDIT_EXPORTED, 'Security audit exported'),
        (EVT_SESSION_TIMEOUT, 'Session idle timeout'),
        (EVT_LOAN_AUDIT_PACK, 'Loan audit pack exported'),
        (EVT_MFA_KEY_ROTATED, 'MFA secrets moved to new key'),
        (EVT_LOAN_VIEWED, 'Loan file viewed'),
        (EVT_FILE_OPENED, 'Document / file opened'),
        (EVT_OUTSIDE_HOURS, 'Refused outside sign-in hours'),
        (EVT_AGENT_ACTION, 'Assistant action (confirmed by user)'),
        (EVT_CBS_FILE_APPLIED, 'CBS loan file applied'),
        (EVT_CBS_ACCOUNT_LINKED, 'CBS account linked to a loan'),
    ]

    event_type = models.CharField(max_length=32, choices=EVT_CHOICES, db_index=True)
    username = models.CharField(max_length=150, blank=True, default='', db_index=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    user_agent = models.CharField(max_length=512, blank=True, default='')
    detail = models.JSONField(blank=True, default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='security_events',
    )

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['event_type', '-created_at']),
        ]

    def __str__(self):
        return f'{self.event_type} · {self.username or "—"}'

class LoanStageEvent(models.Model):
    """One stay of a loan in one stage: when it came in, when it moved on, how long it took.

    Written by loans.loan_age whenever the stage clock changes. ``estimated`` marks rows
    filled in from older timestamps (before the history existed).
    """

    loan_request = models.ForeignKey('LoanRequest', on_delete=models.CASCADE, related_name='stage_events')
    stage = models.CharField(max_length=60, db_index=True)
    stage_label = models.CharField(max_length=120, blank=True, default='')
    started_at = models.DateTimeField(db_index=True)
    ended_at = models.DateTimeField(null=True, blank=True, db_index=True)
    limit_days = models.PositiveIntegerField(null=True, blank=True)
    # Days the stay took (set when it ends) and whether it kept to the limit.
    days = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    within_limit = models.BooleanField(null=True, blank=True)
    branch = models.ForeignKey('Branch', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    district = models.ForeignKey('District', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    loan_officer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    estimated = models.BooleanField(default=False)

    class Meta:
        ordering = ['started_at', 'id']
        indexes = [models.Index(fields=['stage', 'ended_at'])]

    def __str__(self):
        return f'{self.loan_request_id} {self.stage} {self.started_at:%Y-%m-%d}'


class LoanAgePolicy(models.Model):
    """Singleton: day limits per loan stage and who hears when a file is late."""

    enabled = models.BooleanField(default=True, help_text='Send loan age alerts (hourly).')
    escalate_after_multiple = models.DecimalField(
        max_digits=4, decimal_places=1, default=2,
        help_text='Escalate when a file has waited this many times its limit (2 = double).',
    )
    limits = models.JSONField(
        default=dict, blank=True,
        help_text='Per stage: {"stage_key": {"days": 3, "escalate": ["district_manager"]}}. Blank = defaults.',
    )
    # When older loans' stage history was filled in from their dates (runs once).
    history_backfilled_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        verbose_name = 'Loan age alert policy'
        verbose_name_plural = 'Loan age alert policy'

    def __str__(self):
        return 'Loan age alert policy'


def _default_digest_days():
    return [0, 1, 2, 3, 4]  # Monday–Friday


class DailyDigestPolicy(models.Model):
    """Settings → Daily digest (singleton): when the morning "waiting on you" digest goes out."""

    enabled = models.BooleanField(default=True)
    send_hour = models.PositiveSmallIntegerField(default=7, help_text='Local hour (0–23) the digest is sent from.')
    days = models.JSONField(default=_default_digest_days, blank=True, help_text='Weekdays, 0 = Monday.')
    send_email = models.BooleanField(default=True)
    skip_empty = models.BooleanField(default=True, help_text='Send nothing to people with nothing to act on.')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        verbose_name = 'Daily digest policy'


class DailyDigestLog(models.Model):
    """One row per person per day the digest ran for them (stops double sends)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    date = models.DateField(db_index=True)
    sent_at = models.DateTimeField(auto_now=True)
    items = models.PositiveIntegerField(default=0)
    emailed = models.BooleanField(default=False)
    skipped = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'date'], name='uniq_daily_digest_per_day')]


class StaffMfaPolicy(models.Model):
    """Singleton: who must use an authenticator, set in the hub (access review finding 3).

    Adds to the server settings MFA_REQUIRED / MFA_REQUIRED_ROLES; it can't take
    away a role the server already requires.
    """

    require_everyone = models.BooleanField(
        default=False,
        help_text='Every staff user must set up an authenticator at their next sign-in.',
    )
    required_roles = models.JSONField(
        default=list, blank=True,
        help_text='Roles that must set up an authenticator at their next sign-in.',
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        verbose_name = 'Two-factor sign-in policy'
        verbose_name_plural = 'Two-factor sign-in policy'

    def __str__(self):
        return 'Two-factor sign-in policy'


class AIProviderSettings(models.Model):
    """Singleton: OpenAI key and model set in Settings → AI assistant.

    The key is stored encrypted with the server SECRET_KEY and is never shown
    again after saving. When no key is saved here, OPENAI_API_KEY from the
    server environment is used, as before.
    """

    enabled = models.BooleanField(
        default=True,
        help_text='Off: Assist and the AI document checks run in offline mode, even with a key.',
    )
    mask_personal_data = models.BooleanField(
        default=True,
        help_text='Replace names, phone, ID and account numbers with placeholders before anything is sent to '
                  'the AI provider (loans/ai_privacy.py). Turn off only for testing.',
    )
    api_key_encrypted = models.TextField(blank=True, default='')
    api_key_last4 = models.CharField(max_length=4, blank=True, default='')
    model = models.CharField(
        max_length=64, blank=True, default='',
        help_text='For example gpt-4o-mini. Blank uses the server setting (OPENAI_MODEL).',
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        verbose_name = 'AI assistant settings'
        verbose_name_plural = 'AI assistant settings'

    def __str__(self):
        return 'AI assistant settings'


def _default_access_days():
    return [0, 1, 2, 3, 4, 5]  # Monday–Saturday


def _default_access_exempt_roles():
    return ['superadmin', 'admin']


class StaffAccessHoursPolicy(models.Model):
    """Singleton: optional working-hours limit on staff sign-in (access review finding 8)."""

    enabled = models.BooleanField(
        default=False,
        help_text='When on, staff can only sign in and use the hub during these hours.',
    )
    start_time = models.TimeField(default=datetime.time(7, 0))
    end_time = models.TimeField(
        default=datetime.time(19, 0),
        help_text='If earlier than the start, the window runs overnight.',
    )
    working_days = models.JSONField(
        default=_default_access_days,
        help_text='Weekday numbers, 0 = Monday … 6 = Sunday.',
    )
    exempt_roles = models.JSONField(
        default=_default_access_exempt_roles,
        help_text='Roles that may sign in at any time. Superusers are always exempt.',
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        verbose_name = 'Staff sign-in hours'
        verbose_name_plural = 'Staff sign-in hours'

    def __str__(self):
        return 'Staff sign-in hours'


# loans/models.py
class LatestLoanRequestID(models.Model):
    latest_id = models.BigIntegerField(default=0)

    def __str__(self):
        return str(self.latest_id)
    
# loans/models.py

class LoanRequest(models.Model):
    loan_request_id = models.CharField(max_length=22, unique=True)
    applicant_name = models.CharField(max_length=255)
    applicant_name_en = models.CharField(
        'Name in English letters', max_length=255, blank=True,
        help_text='Optional Latin-letter spelling when the name is written in Tigrinya or Amharic.',
    )
    phone_number = models.CharField(max_length=15, default='0953333311')
    customer_number = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        db_index=True,
        help_text='Core banking / Temenos-style customer id for party lookup.',
    )
    email = models.EmailField(null=True, blank=True)
    customer_profile_snapshot = models.JSONField(
        null=True,
        blank=True,
        help_text='Important core-banking / party API fields (subset) for staff display.',
    )
    FAYDA_NONE = 'none'
    FAYDA_PENDING = 'pending'
    FAYDA_VERIFIED = 'verified'
    FAYDA_FAILED = 'failed'
    FAYDA_MISMATCH = 'mismatch'
    FAYDA_STATUS_CHOICES = [
        (FAYDA_NONE, 'Not verified'),
        (FAYDA_PENDING, 'OTP pending'),
        (FAYDA_VERIFIED, 'Fayda verified'),
        (FAYDA_FAILED, 'Fayda failed'),
        (FAYDA_MISMATCH, 'Mismatch vs CBS'),
    ]
    fayda_fin = models.CharField(
        max_length=20,
        blank=True,
        default='',
        db_index=True,
        help_text='Fayda Identification Number (12-digit national ID).',
    )
    fayda_status = models.CharField(
        max_length=20,
        choices=FAYDA_STATUS_CHOICES,
        default=FAYDA_NONE,
        db_index=True,
        help_text='National ID eKYC status from Fayda / NIDP.',
    )
    fayda_verified_at = models.DateTimeField(null=True, blank=True)
    fayda_kyc_snapshot = models.JSONField(
        null=True,
        blank=True,
        help_text='Verified Fayda eKYC subset (name, DOB, gender, phone, address).',
    )
    category = models.ForeignKey(LoanCategory, on_delete=models.CASCADE)
    collateral = models.ForeignKey(CollateralType, on_delete=models.CASCADE)
    amount_requested = models.DecimalField(max_digits=20, decimal_places=2)
    reason = models.TextField()
    status = models.CharField(max_length=20, null=True, blank=True)
    operation_manager_approval = models.BooleanField(
        default=False,
        help_text='Branch Cooperative intake-queue approval (field name kept for DB compatibility).',
    )
    finance_approval = models.BooleanField(
        default=False,
        help_text='Legacy intake flag; no longer required for queue. Prefer finance_disbursement_approval.',
    )
    finance_disbursement_approval = models.BooleanField(
        default=False,
        help_text='Finance department approval required before confirming disbursement.',
    )

    # Collateral legal papers (post-approval → before disbursement)
    require_collateral_restriction = models.BooleanField(
        default=True,
        help_text='Applicant must bring a government Collateral Restriction paper before disbursement.',
    )
    collateral_held_via_poa = models.BooleanField(
        default=False,
        help_text='Collateral is pledged under a Loan Collateral Power of Attorney (POA required).',
    )
    poa_grantor_name = models.CharField(
        max_length=255,
        blank=True,
        help_text='POA grantor (collateral owner) captured at registration.',
    )
    poa_attorney_name = models.CharField(
        max_length=255,
        blank=True,
        help_text='Attorney-in-fact named in the POA (often the borrower).',
    )
    require_agreement_signatures = models.BooleanField(
        default=True,
        help_text='Loan agreement must be digitally signed before disbursement.',
    )
    require_title_search = models.BooleanField(
        default=False,
        help_text='Title / ownership search paper must be uploaded and verified before disbursement.',
    )
    require_mortgage_registration = models.BooleanField(
        default=False,
        help_text='Mortgage / restriction registration proof must be verified before disbursement.',
    )
    require_notary_stamp = models.BooleanField(
        default=False,
        help_text='Notary / stamp-duty receipt must be verified before disbursement.',
    )
    own_contribution_required = models.BooleanField(
        default=False,
        help_text='Borrower own-contribution / equity must be verified before first disbursement.',
    )
    own_contribution_amount = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
    )
    own_contribution_verified_at = models.DateTimeField(null=True, blank=True)
    own_contribution_verified_by = models.ForeignKey(
        'CustomUser',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans_own_contribution_verified',
    )
    own_contribution_note = models.TextField(blank=True)
    ORIGIN_BRANCH = 'branch'
    ORIGIN_HEAD_OFFICE = 'head_office'
    ORIGIN_CHOICES = [
        (ORIGIN_BRANCH, 'Branch'),
        (ORIGIN_HEAD_OFFICE, 'Head Office / Credit'),
    ]
    origin_level = models.CharField(
        max_length=20,
        choices=ORIGIN_CHOICES,
        default=ORIGIN_BRANCH,
        db_index=True,
        help_text='Where the loan was originated: branch (default) or head-office Credit.',
    )
    # Processing fee (paid through Ado Pay). '' = not decided yet; set on first save.
    FEE_NOT_REQUIRED = 'not_required'
    FEE_UNPAID = 'unpaid'
    FEE_PENDING = 'pending'
    FEE_PAID = 'paid'
    FEE_WAIVED = 'waived'
    FEE_STATUS_CHOICES = [
        (FEE_NOT_REQUIRED, 'No fee'),
        (FEE_UNPAID, 'Unpaid'),
        (FEE_PENDING, 'Payment requested'),
        (FEE_PAID, 'Paid'),
        (FEE_WAIVED, 'Waived'),
    ]
    processing_fee_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
    )
    processing_fee_status = models.CharField(
        max_length=20, choices=FEE_STATUS_CHOICES, blank=True, default='', db_index=True,
    )
    processing_fee_reference = models.CharField(max_length=64, blank=True)
    processing_fee_paid_at = models.DateTimeField(null=True, blank=True)
    processing_fee_waived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    processing_fee_waive_reason = models.CharField(max_length=255, blank=True)

    SOURCE_STAFF = 'staff'
    SOURCE_ONLINE = 'online'
    SOURCE_CHANNEL_CHOICES = [
        (SOURCE_STAFF, 'Staff / branch entry'),
        (SOURCE_ONLINE, 'Applicant digital apply'),
    ]
    source_channel = models.CharField(
        max_length=20,
        choices=SOURCE_CHANNEL_CHOICES,
        default=SOURCE_STAFF,
        db_index=True,
        help_text='How the application entered the system (staff desk vs applicant portal).',
    )
    # date_requested = models.DateTimeField(auto_now_add=True)
    date_requested = models.DateTimeField(default=timezone.now)
    date_reviewed = models.DateTimeField(null=True, blank=True)
    district = models.ForeignKey(District, on_delete=models.CASCADE, null=True, blank=True)
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE)
    queue_approved = models.BooleanField(
        default=False,
        help_text="When True, loan is eligible for collateral valuation workflow.",
    )
    customer_history = models.CharField(null=True, blank=True, max_length=50, choices=[('new', 'New'), ('existing', 'Existing')])
    repeat_of = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='repeat_loans',
        help_text='The previous loan this repeat loan follows.',
    )
    repeat_cycle = models.PositiveSmallIntegerField(default=1, help_text='1 = first loan, 2 = first repeat, …')
    repeat_tier = models.CharField(max_length=12, blank=True, help_text='excellent / good when started as a repeat loan.')
    repeat_fast_track = models.BooleanField(
        default=False, help_text='Repeat loan within the tier limit: only branch-level committee levels run.',
    )
    repeat_suggested_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    repeat_checklist = models.JSONField(default=dict, blank=True, help_text='What the officer confirmed changed.')
    assigned_loan_officer = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_loan_requests',
        limit_choices_to=models.Q(role__in=['loan_officer', 'credit_loan_officer']),
        help_text='Loan officer assigned for analysis and collateral estimation.',
    )
    collateral_submitted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='When the loan officer submitted the collateral estimation (summary). All building valuations, land, other collateral are saved when submitted.',
    )
    collateral_submitted_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='collateral_submissions',
        help_text='User (e.g. loan officer) who submitted the collateral estimation.',
    )
    ENG_COLLATERAL_NA = ''
    ENG_COLLATERAL_PENDING = 'pending_review'
    ENG_COLLATERAL_APPROVED = 'approved'
    ENG_COLLATERAL_RETURNED = 'returned'
    COLLATERAL_ENGINEERING_STATUS_CHOICES = [
        (ENG_COLLATERAL_NA, 'Not applicable'),
        (ENG_COLLATERAL_PENDING, 'Pending engineering review'),
        (ENG_COLLATERAL_APPROVED, 'Engineering approved'),
        (ENG_COLLATERAL_RETURNED, 'Returned for correction'),
    ]
    collateral_engineering_status = models.CharField(
        max_length=30,
        choices=COLLATERAL_ENGINEERING_STATUS_CHOICES,
        default=ENG_COLLATERAL_NA,
        blank=True,
        help_text='Engineering QA after collateral submit (when engineering team mode is enabled).',
    )
    collateral_engineering_reviewed_at = models.DateTimeField(null=True, blank=True)
    collateral_engineering_reviewed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='collateral_engineering_reviews',
    )
    collateral_engineering_return_note = models.TextField(blank=True)
    declared_address_text = models.TextField(
        blank=True,
        help_text='Cached address text used for geocoding (from Sheet 1).',
    )
    declared_address_lat = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
    )
    declared_address_lon = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
    )
    declared_address_geocoded_at = models.DateTimeField(null=True, blank=True)
    declared_address_source = models.CharField(
        max_length=20, blank=True,
        help_text='business or home — which Sheet 1 address was geocoded.',
    )
    sent_to_engineering_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='When branch manager sent this loan to engineering head for collateral estimation.',
    )
    assigned_engineer = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_engineer_loan_requests',
        limit_choices_to={'role': 'engineer'},
        help_text='Engineer assigned by engineering head for collateral estimation (when mode is Engineering Team).',
    )
    documents_reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='When the assigned loan officer or engineer marked documents reviewed and proceeded to collateral.',
    )
    documents_reviewed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_requests_documents_reviewed',
        help_text='Loan officer or engineer who reviewed documents and proceeded to collateral estimation.',
    )

    COMMITTEE_NOT_SUBMITTED = ''
    COMMITTEE_PENDING = 'pending_committee'
    COMMITTEE_APPROVED = 'committee_approved'
    COMMITTEE_DECLINED = 'committee_declined'
    COMMITTEE_RETURNED = 'returned_to_officer'
    COMMITTEE_STATUS_CHOICES = [
        (COMMITTEE_NOT_SUBMITTED, gettext_noop('Not submitted')),
        (COMMITTEE_PENDING, 'Pending committee'),
        (COMMITTEE_APPROVED, 'Committee approved'),
        (COMMITTEE_DECLINED, 'Committee declined'),
        (COMMITTEE_RETURNED, gettext_noop('Returned to loan officer')),
    ]

    appraisal_completed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='When the assigned loan officer finished appraisal (locks Sheets 1–7 until returned).',
    )
    committee_status = models.CharField(
        max_length=30,
        choices=COMMITTEE_STATUS_CHOICES,
        default=COMMITTEE_NOT_SUBMITTED,
        blank=True,
        help_text='Credit committee workflow status (separate from queue op/finance approval).',
    )
    submitted_to_committee_at = models.DateTimeField(null=True, blank=True)
    submitted_to_committee_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_requests_submitted_to_committee',
        limit_choices_to={'role': 'loan_officer'},
    )
    committee_submission_notes = models.TextField(
        blank=True,
        help_text='Loan officer notes when submitting to the approval committee.',
    )
    committee_final_decision = models.CharField(
        max_length=20,
        blank=True,
        choices=[('approve', 'Approve'), ('decline', 'Decline')],
    )
    committee_final_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Final amount after committee majority decision.',
    )
    committee_decided_at = models.DateTimeField(null=True, blank=True)
    current_approval_level = models.ForeignKey(
        'ApprovalCommitteeLevel',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_requests_at_level',
        help_text='Active approval level (branch → district → head office → management).',
    )
    committee_return_notes = models.TextField(
        blank=True,
        help_text='Committee feedback when returned to the loan officer for corrections.',
    )
    committee_returned_at = models.DateTimeField(null=True, blank=True)
    committee_returned_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_requests_returned_to_officer',
    )

    # Risk & Compliance desk review (gates committee when policy requires it)
    risk_reviewed_at = models.DateTimeField(null=True, blank=True)
    risk_reviewed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_requests_risk_reviewed',
        limit_choices_to={'role': 'risk_compliance'},
    )
    risk_review_note = models.TextField(
        blank=True,
        help_text='Risk & Compliance note on credit / E&S / coverage concerns.',
    )

    # Legal Administration desk (after authorization — clears for disbursement)
    legal_cleared_at = models.DateTimeField(null=True, blank=True)
    legal_cleared_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_requests_legal_cleared',
        limit_choices_to={'role': 'legal_officer'},
    )
    legal_clearance_note = models.TextField(
        blank=True,
        help_text='Legal Administration clearance or return note.',
    )

    # Post-committee disbursement track (conditions → schedule → ready → disbursed)
    DISBURSE_NONE = ''
    DISBURSE_AWAITING_CONDITIONS = 'awaiting_conditions'
    DISBURSE_SCHEDULE_CONFIRMED = 'schedule_confirmed'
    DISBURSE_READY = 'ready_for_disbursement'
    DISBURSE_PARTIAL = 'partially_disbursed'
    DISBURSE_DISBURSED = 'disbursed'
    DISBURSE_STATUS_CHOICES = [
        (DISBURSE_NONE, 'Not started'),
        (DISBURSE_AWAITING_CONDITIONS, 'Awaiting conditions'),
        (DISBURSE_SCHEDULE_CONFIRMED, 'Schedule confirmed'),
        (DISBURSE_READY, 'Ready for disbursement'),
        (DISBURSE_PARTIAL, 'Partially disbursed'),
        (DISBURSE_DISBURSED, 'Disbursed'),
    ]
    disbursement_status = models.CharField(
        max_length=30,
        choices=DISBURSE_STATUS_CHOICES,
        default=DISBURSE_NONE,
        blank=True,
        help_text='Post-committee track: conditions → schedule → ready → disbursed.',
    )
    schedule_confirmed_at = models.DateTimeField(null=True, blank=True)
    schedule_confirmed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_schedules_confirmed',
    )
    ready_for_disbursement_at = models.DateTimeField(null=True, blank=True)
    ready_for_disbursement_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans_marked_ready_disbursement',
    )
    disbursed_at = models.DateTimeField(null=True, blank=True)
    # Stage clock (loan age alerts): current workflow stage and when the loan entered it.
    # Kept up to date on save and by the hourly tick; see loans/loan_age.py.
    age_stage = models.CharField(max_length=60, blank=True, default='', db_index=True)
    age_stage_since = models.DateTimeField(null=True, blank=True)
    disbursed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans_disbursed',
    )
    disbursement_notes = models.TextField(blank=True)

    # CBS / Temenos booking result (written when DECSI_CBS_BOOK_ON_DISBURSE)
    CBS_BOOK_NONE = ''
    CBS_BOOK_MOCK = 'mock'
    CBS_BOOK_BOOKED = 'booked'
    CBS_BOOK_FAILED = 'failed'
    CBS_BOOK_SKIPPED = 'skipped'
    CBS_BOOK_MANUAL = 'manual'
    CBS_BOOKING_STATUS_CHOICES = [
        (CBS_BOOK_NONE, 'Not booked'),
        (CBS_BOOK_MOCK, 'Mock booked'),
        (CBS_BOOK_BOOKED, 'Booked in CBS'),
        (CBS_BOOK_FAILED, 'CBS booking failed'),
        (CBS_BOOK_SKIPPED, 'Skipped'),
        (CBS_BOOK_MANUAL, 'Booked in CBS (recorded by hand)'),
    ]
    cbs_booking_status = models.CharField(
        max_length=20,
        choices=CBS_BOOKING_STATUS_CHOICES,
        default=CBS_BOOK_NONE,
        blank=True,
    )
    cbs_booking_ref = models.CharField(max_length=120, blank=True)
    cbs_loan_account = models.CharField(max_length=120, blank=True)
    cbs_booked_at = models.DateTimeField(null=True, blank=True)
    cbs_outstanding_at_booking = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Customer outstanding snapshot from CBS at booking time (ETB).',
    )

    # Post-book monitoring / collections (hub case file; CBS still posts money)
    watchlist = models.BooleanField(default=False, db_index=True)
    watchlist_reason = models.CharField(max_length=400, blank=True)
    watchlist_at = models.DateTimeField(null=True, blank=True)
    watchlist_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans_watchlisted',
    )
    ARREARS_CURRENT = 'current'
    ARREARS_30 = 'dpd_30'
    ARREARS_60 = 'dpd_60'
    ARREARS_90 = 'dpd_90'
    ARREARS_NPL = 'npl'
    ARREARS_CHOICES = [
        (ARREARS_CURRENT, 'Current'),
        (ARREARS_30, '1–30 days past due'),
        (ARREARS_60, '31–60 days past due'),
        (ARREARS_90, '61–90 days past due'),
        (ARREARS_NPL, 'NPL / 90+ days'),
    ]
    arrears_status = models.CharField(
        max_length=20,
        choices=ARREARS_CHOICES,
        default=ARREARS_CURRENT,
        blank=True,
        db_index=True,
    )
    WORKOUT_NONE = ''
    WORKOUT_REQUESTED = 'requested'
    WORKOUT_APPROVED = 'approved'
    WORKOUT_REJECTED = 'rejected'
    WORKOUT_CHOICES = [
        (WORKOUT_NONE, 'None'),
        (WORKOUT_REQUESTED, 'Reschedule requested'),
        (WORKOUT_APPROVED, 'Reschedule approved'),
        (WORKOUT_REJECTED, 'Reschedule rejected'),
    ]
    workout_status = models.CharField(
        max_length=20, choices=WORKOUT_CHOICES, default=WORKOUT_NONE, blank=True, db_index=True,
    )
    workout_proposed_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    workout_proposed_term_months = models.PositiveIntegerField(null=True, blank=True)
    workout_note = models.TextField(blank=True)
    workout_decided_at = models.DateTimeField(null=True, blank=True)
    workout_decided_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans_workout_decided',
    )
    WRITEOFF_NONE = ''
    WRITEOFF_REQUESTED = 'requested'
    WRITEOFF_APPROVED = 'approved'
    WRITEOFF_WRITTEN_BACK = 'written_back'
    WRITEOFF_CHOICES = [
        (WRITEOFF_NONE, 'None'),
        (WRITEOFF_REQUESTED, 'Write-off requested'),
        (WRITEOFF_APPROVED, 'Written off'),
        (WRITEOFF_WRITTEN_BACK, 'Written back'),
    ]
    writeoff_status = models.CharField(
        max_length=20, choices=WRITEOFF_CHOICES, default=WRITEOFF_NONE, blank=True, db_index=True,
    )
    writeoff_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    writeoff_note = models.TextField(blank=True)
    writeoff_decided_at = models.DateTimeField(null=True, blank=True)
    writeoff_decided_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loans_writeoff_decided',
    )

    # def save(self, *args, **kwargs):
    #     # If this is a new record without a status, apply system rules
    #     if not self.status:
    #         if self.operation_manager_approval and self.finance_approval:
    #             self.status = 'Approved'
    #         else:
    #             self.status = 'pending'
    #     # Otherwise, preserve whatever status is already set (e.g., during migration)
    #     super(LoanRequest, self).save(*args, **kwargs)
    
    @property
    def cooperative_approval(self) -> bool:
        """Alias for Branch Cooperative intake approval."""
        return bool(self.operation_manager_approval)

    @cooperative_approval.setter
    def cooperative_approval(self, value: bool) -> None:
        self.operation_manager_approval = bool(value)

    @property
    def applicant_name_display(self) -> str:
        """Name as typed, with the English-letter spelling in brackets when there is one."""
        from loans.name_latin import with_english

        return with_english(self.applicant_name, self.applicant_name_en)

    @property
    def amount_approved_display(self):
        """Credit-approved amount when committee has approved; else None."""
        if self.committee_status == self.COMMITTEE_APPROVED:
            if self.committee_final_amount is not None:
                return self.committee_final_amount
            appr = getattr(self, 'appraisal', None)
            if appr is not None and getattr(appr, 'amount_approved', None) is not None:
                return appr.amount_approved
            return self.amount_requested
        return None

    @property
    def cbs_highlights(self) -> dict:
        """Important party/API fields for list/detail (excludes email)."""
        from loans.services.customer import loan_cbs_highlights
        return loan_cbs_highlights(self)

    def managers_queue_approved(self) -> bool:
        """Initial queue gate: Branch Cooperative only (before loan officer / engineering)."""
        if self.origin_level == self.ORIGIN_HEAD_OFFICE:
            return True
        return bool(self.operation_manager_approval)

    def committee_allows_final_approval(self) -> bool:
        """Post-appraisal credit committee decision (separate from initial manager queue)."""
        return self.committee_status == self.COMMITTEE_APPROVED

    def committee_approval_block_reason(self) -> str:
        if self.committee_status == self.COMMITTEE_APPROVED:
            return ''
        if self.committee_status == self.COMMITTEE_PENDING:
            return 'Loan is still in the approval committee workflow.'
        if self.committee_status == self.COMMITTEE_RETURNED:
            return 'Loan was returned to the loan officer — resubmit to committee after corrections.'
        if self.committee_status == self.COMMITTEE_DECLINED:
            return 'Loan was declined by the approval committee.'
        if self.appraisal_completed_at:
            return 'Loan must be submitted and approved by the credit committee.'
        return 'Complete appraisal and submit to the credit committee.'

    def processing_fee_satisfied(self) -> bool:
        return self.processing_fee_status in (
            '', self.FEE_NOT_REQUIRED, self.FEE_PAID, self.FEE_WAIVED,
        )

    def save(self, *args, **kwargs):
        if self._state.adding and not self.processing_fee_status:
            fee = getattr(self.category, 'processing_fee_etb', None) if self.category_id else None
            if fee and fee > 0:
                self.processing_fee_amount = fee
                self.processing_fee_status = self.FEE_UNPAID
            else:
                self.processing_fee_status = self.FEE_NOT_REQUIRED
        if self.origin_level == self.ORIGIN_HEAD_OFFICE and not self.operation_manager_approval:
            self.operation_manager_approval = True
        if self.managers_queue_approved():
            self.status = 'Approved'
            self.queue_approved = True
            if not self.date_reviewed:
                self.date_reviewed = timezone.now()
        elif self.status != 'Rejected':
            self.status = 'Pending'
            self.queue_approved = False

        super(LoanRequest, self).save(*args, **kwargs)


class LoanRequestDocument(models.Model):
    """An uploaded document attached to a loan request (e.g. ID, proof of income)."""
    AUTH_PENDING = 'pending'
    AUTH_AUTO_PASSED = 'auto_passed'
    AUTH_NEEDS_REVIEW = 'needs_review'
    AUTH_VERIFIED = 'verified'
    AUTH_REJECTED = 'rejected'
    AUTH_STATUS_CHOICES = [
        (AUTH_PENDING, gettext_noop('Pending checks')),
        (AUTH_AUTO_PASSED, gettext_noop('Auto-passed (integrity OK)')),
        (AUTH_NEEDS_REVIEW, gettext_noop('Needs manual review')),
        (AUTH_VERIFIED, gettext_noop('Verified authentic')),
        (AUTH_REJECTED, gettext_noop('Rejected / not authentic')),
    ]
    VERDICT_AUTHENTIC = 'authentic'
    VERDICT_SUSPICIOUS = 'suspicious'
    VERDICT_NOT_AUTHENTIC = 'not_authentic'
    VERDICT_INCONCLUSIVE = 'inconclusive'
    AUTH_VERDICT_CHOICES = [
        (VERDICT_AUTHENTIC, 'Authentic'),
        (VERDICT_SUSPICIOUS, 'Suspicious'),
        (VERDICT_NOT_AUTHENTIC, 'Not authentic'),
        (VERDICT_INCONCLUSIVE, 'Inconclusive'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='application_documents',
    )
    document_type = models.ForeignKey(
        LoanApplicationDocumentType,
        on_delete=models.CASCADE,
        related_name='documents',
    )
    file = models.FileField(upload_to='loan_application_docs/%Y/%m/')
    original_filename = models.CharField(max_length=255, blank=True)
    file_size = models.PositiveIntegerField(null=True, blank=True)
    file_sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    uploaded_at = models.DateTimeField(default=timezone.now)
    uploaded_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_documents_uploaded',
    )
    auth_status = models.CharField(max_length=20, choices=AUTH_STATUS_CHOICES, default=AUTH_PENDING)
    auth_verdict = models.CharField(max_length=20, choices=AUTH_VERDICT_CHOICES, null=True, blank=True)
    auth_notes = models.TextField(blank=True)
    automated_checks = models.JSONField(default=dict, blank=True)
    authenticated_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_documents_authenticated',
    )
    authenticated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['document_type__order', 'document_type__name', 'uploaded_at']
        verbose_name = 'Loan request document'
        verbose_name_plural = 'Loan request documents'

    def __str__(self):
        return f'{self.document_type.name} – {self.loan_request.loan_request_id}'

    def get_display_filename(self) -> str:
        if self.original_filename:
            return self.original_filename
        if self.file:
            return self.file.name.split('/')[-1]
        return ''

    def get_file_extension(self) -> str:
        name = self.get_display_filename()
        if '.' not in name:
            return ''
        return name.rsplit('.', 1)[-1].lower()

    def is_viewable_inline(self) -> bool:
        return self.get_file_extension() in ('pdf', 'jpg', 'jpeg', 'png', 'gif', 'webp')

    def file_is_available(self) -> bool:
        if not self.file:
            return False
        try:
            return self.file.storage.exists(self.file.name)
        except Exception:
            return False


class LoanDocumentRequest(models.Model):
    """Request by assigned loan officer or engineer for a document type (branch manager can then upload)."""
    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='document_requests',
    )
    document_type = models.ForeignKey(
        LoanApplicationDocumentType,
        on_delete=models.CASCADE,
        related_name='loan_requests_requested',
    )
    requested_by = models.ForeignKey(
        'CustomUser',
        on_delete=models.CASCADE,
        related_name='document_requests_made',
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-requested_at']
        verbose_name = 'Loan document request'
        verbose_name_plural = 'Loan document requests'
        unique_together = [('loan_request', 'document_type')]  # one pending request per type per loan

    def __str__(self):
        return f'{self.document_type.name} for {self.loan_request.loan_request_id}'


class LoanRequestBasicInfo(models.Model):
    """
    Sheet (1) Basic Info and loan request – client, business, and loan request details.
    One-to-one with LoanRequest. Data we don't already have on LoanRequest.
    """
    loan_request = models.OneToOneField(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='basic_info',
    )

    # ----- Client (personal) -----
    tin_number = models.CharField(max_length=50, null=True, blank=True)
    gender = models.CharField(max_length=20, null=True, blank=True, choices=[('Male', 'Male'), ('Female', 'Female')])
    age = models.PositiveIntegerField(null=True, blank=True)
    MARITAL_SINGLE = 'Single'
    MARITAL_MARRIED = 'Married'
    MARITAL_DIVORCED = 'Divorced'
    MARITAL_WIDOWED = 'Widowed'
    MARITAL_CHOICES = [(MARITAL_SINGLE, 'Single'), (MARITAL_MARRIED, 'Married'), (MARITAL_DIVORCED, 'Divorced'), (MARITAL_WIDOWED, 'Widowed')]
    marital_status = models.CharField(max_length=30, null=True, blank=True, choices=MARITAL_CHOICES)
    EDUCATION_NONE = 'None'
    EDUCATION_PRIMARY = 'Primary'
    EDUCATION_SECONDARY = 'Secondary'
    EDUCATION_COLLEGE = 'College'
    EDUCATION_BA = 'BA and above'
    EDUCATION_CHOICES = [(EDUCATION_NONE, 'None'), (EDUCATION_PRIMARY, 'Primary'), (EDUCATION_SECONDARY, 'Secondary'), (EDUCATION_COLLEGE, 'College'), (EDUCATION_BA, 'BA and above')]
    education_level = models.CharField(max_length=100, null=True, blank=True, choices=EDUCATION_CHOICES)
    home_address = models.TextField(null=True, blank=True)
    spouse_name = models.CharField(max_length=255, null=True, blank=True)
    spouse_occupation = models.CharField(max_length=255, null=True, blank=True)
    father_name = models.CharField(max_length=255, null=True, blank=True)
    grandfather_name = models.CharField(max_length=255, null=True, blank=True)

    # ----- Business -----
    business_name = models.CharField(max_length=255, null=True, blank=True)
    business_description = models.TextField(null=True, blank=True)
    business_address = models.TextField(null=True, blank=True)
    date_business_started = models.DateField(null=True, blank=True)
    OWNERSHIP_SOLE = 'Sole Proprietorship'
    OWNERSHIP_PLC = 'PLC'
    OWNERSHIP_PARTNERSHIP = 'Partnership'
    OWNERSHIP_ASSOCIATION = 'Association'
    OWNERSHIP_SHARE = 'Share Company'
    OWNERSHIP_CHOICES = [(OWNERSHIP_SOLE, 'Sole Proprietorship'), (OWNERSHIP_PLC, 'PLC'), (OWNERSHIP_PARTNERSHIP, 'Partnership'), (OWNERSHIP_ASSOCIATION, 'Association'), (OWNERSHIP_SHARE, 'Share Company')]
    form_of_ownership = models.CharField(max_length=100, null=True, blank=True, choices=OWNERSHIP_CHOICES)
    SECTOR_MANUFACTURING = 'Manufacturing'
    SECTOR_TRADE = 'Trade'
    SECTOR_SERVICE = 'Service'
    SECTOR_CONSTRUCTION = 'Construction'
    SECTOR_AGRICULTURE = 'Agriculture'
    SECTOR_CHOICES = [(SECTOR_MANUFACTURING, 'Manufacturing'), (SECTOR_TRADE, 'Trade'), (SECTOR_SERVICE, 'Service'), (SECTOR_CONSTRUCTION, 'Construction'), (SECTOR_AGRICULTURE, 'Agriculture')]
    economic_sector = models.CharField(max_length=100, null=True, blank=True, choices=SECTOR_CHOICES)
    subsector_activity = models.CharField(max_length=255, null=True, blank=True)
    employees_full_time = models.PositiveIntegerField(null=True, blank=True)
    employees_part_time = models.PositiveIntegerField(null=True, blank=True)
    employees_seasonal = models.PositiveIntegerField(null=True, blank=True)
    employees_ft_equivalent = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    family_members_employed = models.PositiveIntegerField(null=True, blank=True)
    peak_sales_months = models.CharField(max_length=100, null=True, blank=True)
    lowest_sales_months = models.CharField(max_length=100, null=True, blank=True)
    peak_sales_percent = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text='Peak-season sales as % of average (Excel seasonality).',
    )
    lowest_sales_percent = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text='Low-season sales as % of average (Excel seasonality).',
    )
    number_business_owners = models.PositiveIntegerField(null=True, blank=True)
    women_owners = models.PositiveIntegerField('Women owners', null=True, blank=True)
    # Excel Sheet 1 staff grid: current / women / planned (cumulative) per row.
    employees_full_time_women = models.PositiveIntegerField(null=True, blank=True)
    employees_full_time_planned = models.PositiveIntegerField(null=True, blank=True)
    employees_part_time_women = models.PositiveIntegerField(null=True, blank=True)
    employees_part_time_planned = models.PositiveIntegerField(null=True, blank=True)
    employees_seasonal_women = models.PositiveIntegerField(null=True, blank=True)
    employees_seasonal_planned = models.PositiveIntegerField(null=True, blank=True)
    family_members_women = models.PositiveIntegerField(null=True, blank=True)
    family_members_planned = models.PositiveIntegerField(null=True, blank=True)
    part_time_hours_per_month = models.DecimalField(
        'Part-time and seasonal hours per month', max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Total hours worked by part-time and seasonal staff in a month; works out the FT equivalent.',
    )
    number_of_dependants = models.PositiveIntegerField('Number of dependants', null=True, blank=True)

    # ----- Loan request (additional to LoanRequest.amount_requested, etc.) -----
    term_months = models.PositiveIntegerField(null=True, blank=True)
    FREQ_BIWEEKLY = 'Bi-Weekly'
    FREQ_MONTHLY = 'Monthly'
    FREQ_QUARTERLY = 'Quarterly'
    FREQ_SEMI = 'Semi-annual'
    FREQ_ANNUAL = 'Annual'
    REPAYMENT_FREQUENCY_CHOICES = [(FREQ_BIWEEKLY, 'Bi-Weekly'), (FREQ_MONTHLY, 'Monthly'), (FREQ_QUARTERLY, 'Quarterly'), (FREQ_SEMI, 'Semi-annual'), (FREQ_ANNUAL, 'Annual')]
    repayment_frequency = models.CharField(max_length=50, null=True, blank=True, choices=REPAYMENT_FREQUENCY_CHOICES)
    interest_rate = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    INTEREST_DECLINING = 'Declining'
    INTEREST_FLAT = 'Flat'
    INTEREST_BASIS_CHOICES = [(INTEREST_DECLINING, 'Declining'), (INTEREST_FLAT, 'Flat')]
    interest_basis = models.CharField(max_length=50, null=True, blank=True, choices=INTEREST_BASIS_CHOICES)
    grace_period_months = models.PositiveIntegerField(null=True, blank=True)
    interest_only_months = models.PositiveIntegerField(null=True, blank=True)
    instalments_per_year = models.PositiveIntegerField(null=True, blank=True)
    cash_contribution = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    purpose_working_capital = models.DecimalField(
        'Loan purpose — working capital', max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Excel D51: working-capital share of loan plus cash contribution.',
    )
    purpose_investment = models.DecimalField(
        'Loan purpose — investment (fixed assets)', max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Excel D52: investment share of loan plus cash contribution.',
    )

    # Per-field provenance for Sheet 1 (registration / document / banking / manual / default).
    # Shape: {field_name: {"source": "...", "label": "...", "document_id": optional}}
    field_sources = models.JSONField(default=dict, blank=True)

    # Corporate / entity KYC (shown when appraisal_mode=corporate)
    legal_registration_number = models.CharField(
        max_length=100, null=True, blank=True,
        help_text='Company registration / CR number.',
    )
    directors_summary = models.TextField(
        null=True, blank=True,
        help_text='Directors / board summary.',
    )
    ubo_summary = models.TextField(
        null=True, blank=True,
        help_text='Ultimate beneficial owners (UBO) summary.',
    )

    def __str__(self):
        return f'Basic info – {self.loan_request.loan_request_id}'


class AppraisalPurposeLine(models.Model):
    """Sheet 1 purpose / investment breakdown (qty × unit price → value)."""
    basic_info = models.ForeignKey(
        LoanRequestBasicInfo,
        on_delete=models.CASCADE,
        related_name='purpose_lines',
    )
    TYPE_WORKING_CAPITAL = 'wc'
    TYPE_INVESTMENT = 'investment'
    TYPE_CHOICES = [
        (TYPE_WORKING_CAPITAL, 'Working capital'),
        (TYPE_INVESTMENT, 'Investment (fixed asset)'),
    ]
    line_type = models.CharField(
        'Type', max_length=20, choices=TYPE_CHOICES, default=TYPE_WORKING_CAPITAL,
    )
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    unit_price = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    value = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'id']

    def __str__(self):
        return self.description or f'Purpose line {self.pk}'

    def compute_value(self):
        if self.quantity is not None and self.unit_price is not None:
            return (self.quantity * self.unit_price).quantize(Decimal('0.01'))
        return self.value


class AppraisalTradeItem(models.Model):
    """Sheet 3 sales or purchase item (Excel rows 8-14 and 18-25): units per period x unit price."""
    KIND_SALE = 'sale'
    KIND_PURCHASE = 'purchase'
    KIND_CHOICES = [(KIND_SALE, 'Sale'), (KIND_PURCHASE, 'Purchase')]
    appraisal = models.ForeignKey('LoanAppraisal', on_delete=models.CASCADE, related_name='trade_items')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField('Units per period', max_digits=14, decimal_places=2, null=True, blank=True)
    unit_price = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    stock_units = models.DecimalField('Stock (units)', max_digits=14, decimal_places=2, null=True, blank=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['kind', 'display_order', 'id']

    def __str__(self):
        return self.description or f'{self.get_kind_display()} item {self.pk}'


class LoanAppraisal(models.Model):
    """
    Cashflow-based loan appraisal linked to a loan request.
    One appraisal per loan request, created by the assigned loan officer.
    """
    RECOMMEND_APPROVE = 'approve'
    RECOMMEND_DECLINE = 'decline'
    RECOMMEND_ESCALATE = 'escalate'
    RECOMMEND_CHOICES = [
        (RECOMMEND_APPROVE, 'Approve'),
        (RECOMMEND_DECLINE, 'Decline'),
        (RECOMMEND_ESCALATE, 'Escalate / further review'),
    ]

    loan_request = models.OneToOneField(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='appraisal',
    )
    created_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='loan_appraisals_created',
        help_text='Loan officer who created this appraisal.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Locked at appraisal create from LoanCategory.appraisal_mode
    appraisal_mode = models.CharField(
        max_length=20,
        choices=[
            ('msme', 'MSME / cashflow'),
            ('corporate', 'Corporate'),
        ],
        default='msme',
        db_index=True,
        help_text='MSME vs Corporate sheet content (copied from category at create).',
    )

    # Financial / cashflow analysis
    monthly_business_income = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    monthly_business_expenses = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    other_monthly_income = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    other_monthly_expenses = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    proposed_monthly_installment = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    net_monthly_cashflow = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Calculated as (business + other income) – (business + other expenses).',
    )
    dscr = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Debt service coverage ratio (net cashflow / proposed installment).',
    )

    # Sheet (3) Phase 1 – P&L breakdown (monthly)
    cf_monthly_sales = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_cogs = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_salaries = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_rent = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_utilities = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_transport = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_other_operating = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_taxes = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    cf_monthly_repairs = models.DecimalField(
        'Monthly repairs and maintenance', max_digits=18, decimal_places=2, null=True, blank=True,
    )
    cf_monthly_interest = models.DecimalField(
        'Monthly interest on existing loans', max_digits=18, decimal_places=2, null=True, blank=True,
    )
    cf_monthly_lease = models.DecimalField(
        'Monthly lease (rent expense)', max_digits=18, decimal_places=2, null=True, blank=True,
    )

    # Sheet (3) build-up, as in the Excel: sales and purchase items (AppraisalTradeItem),
    # period basis, cash share, inventory, taxes and growth rates.
    PERIOD_DAY = 'day'
    PERIOD_WEEK = 'week'
    PERIOD_MONTH = 'month'
    PERIOD_CHOICES = [(PERIOD_DAY, 'Per day'), (PERIOD_WEEK, 'Per week'), (PERIOD_MONTH, 'Per month')]
    cf_sales_period = models.CharField(
        'Sales entered', max_length=10, choices=PERIOD_CHOICES, default=PERIOD_DAY,
    )
    cf_purchase_period = models.CharField(
        'Purchases entered', max_length=10, choices=PERIOD_CHOICES, default=PERIOD_WEEK,
    )
    cf_sales_cash_pct = models.DecimalField(
        'Cash sales %', max_digits=5, decimal_places=2, default=100,
    )
    cf_purchase_cash_pct = models.DecimalField(
        'Cash purchases %', max_digits=5, decimal_places=2, default=100,
    )
    cf_opening_inventory = models.DecimalField(
        'Opening inventory (value)', max_digits=20, decimal_places=2, null=True, blank=True,
    )
    cf_wip_stock_value = models.DecimalField(
        'Work in progress and other stock (value)', max_digits=20, decimal_places=2, null=True, blank=True,
    )
    TAX_AUTO = 'auto'
    TAX_VAT = 'vat'
    TAX_TOT = 'tot'
    TAX_NONE = 'none'
    TAX_REGIME_CHOICES = [
        (TAX_AUTO, 'As the Excel: VAT from 500,000 sales a year, else TOT'),
        (TAX_VAT, 'VAT 15%'),
        (TAX_TOT, 'TOT'),
        (TAX_NONE, 'No VAT / TOT'),
    ]
    cf_tax_regime = models.CharField(
        'VAT / TOT', max_length=10, choices=TAX_REGIME_CHOICES, default=TAX_AUTO,
    )
    cf_tot_rate_pct = models.DecimalField(
        'TOT rate %', max_digits=5, decimal_places=2, default=10,
        help_text='The Excel uses 10%.',
    )
    cf_growth = models.JSONField(
        default=dict, blank=True,
        help_text='Excel Sheet 3 growth rates: {line: {"pct": "10", "why": "..."}}.',
    )
    cf_annual_net_cashflow = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    cf_annual_debt_service = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    dscr_annual = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    # Bureau / credit score summary
    BUREAU_BAND_EXCELLENT = 'excellent'
    BUREAU_BAND_GOOD = 'good'
    BUREAU_BAND_FAIR = 'fair'
    BUREAU_BAND_POOR = 'poor'
    BUREAU_BAND_THIN = 'thin'
    BUREAU_BAND_CHOICES = [
        (BUREAU_BAND_EXCELLENT, 'Excellent'),
        (BUREAU_BAND_GOOD, 'Good'),
        (BUREAU_BAND_FAIR, 'Fair'),
        (BUREAU_BAND_POOR, 'Poor'),
        (BUREAU_BAND_THIN, 'Thin file / No bureau'),
    ]
    bureau_score = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    bureau_score_band = models.CharField(max_length=20, choices=BUREAU_BAND_CHOICES, null=True, blank=True)
    bureau_report_date = models.DateField(null=True, blank=True)
    bureau_active_loans_count = models.PositiveIntegerField(null=True, blank=True)
    bureau_total_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bureau_total_monthly_debt_service = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bureau_inquiries_6m = models.PositiveIntegerField(null=True, blank=True)
    bureau_defaults_ever = models.BooleanField(null=True, blank=True)
    bureau_restructured_ever = models.BooleanField(null=True, blank=True)
    bureau_thin_file = models.BooleanField(null=True, blank=True)

    # Stress test
    stress_sales_drop_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    stress_cost_increase_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    stressed_net_monthly_cashflow = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    stressed_dscr = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    # Sheet (3) balance sheet / ratios (Excel depth)
    bs_current_assets = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bs_current_liabilities = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bs_inventory = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bs_total_assets = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bs_total_liabilities = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    bs_equity = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    # Excel Sheet 3 balance sheet line items (rows 75-89). When any is filled, the totals above
    # are worked out from them and equity is the balancing figure.
    bs_cash = models.DecimalField('Cash', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_bank = models.DecimalField('Cash in MFI / bank', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_receivables = models.DecimalField('Accounts receivable', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_iqqub_receivable = models.DecimalField('Iqqub receivable', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_prepaid = models.DecimalField('Prepaid expenses', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_other_current = models.DecimalField('Other current assets', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_furniture = models.DecimalField('Furniture', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_machines = models.DecimalField('Machines, vehicles and equipment', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_buildings_land = models.DecimalField('Buildings / land', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_payables = models.DecimalField('Accounts payable', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_short_term_loans = models.DecimalField('Short-term loans', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_iqqub_payables = models.DecimalField('Iqqub payables', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_current_ltd = models.DecimalField('Current portion of long-term debt', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_long_term_debt = models.DecimalField('Long-term debt', max_digits=20, decimal_places=2, null=True, blank=True)
    bs_other_long_term = models.DecimalField('Other long-term debt', max_digits=20, decimal_places=2, null=True, blank=True)
    RECORD_ESTIMATION = 'estimation'
    RECORD_PARTIAL = 'partial'
    RECORD_COMPLETE = 'complete'
    RECORD_AUDITED = 'audited'
    RECORD_TYPE_CHOICES = [
        (RECORD_ESTIMATION, 'Estimation'), (RECORD_PARTIAL, 'Partial records'),
        (RECORD_COMPLETE, 'Complete records'), (RECORD_AUDITED, 'Audited'),
    ]
    bs_record_type = models.CharField(
        'Balance sheet source', max_length=20, choices=RECORD_TYPE_CHOICES, blank=True, default='',
    )
    # Excel Sheet 3 row 93: off-balance-sheet lease.
    bs_lease_value = models.DecimalField('Lease value', max_digits=18, decimal_places=2, null=True, blank=True)
    bs_lease_term_years = models.DecimalField('Lease term (years)', max_digits=5, decimal_places=1, null=True, blank=True)
    bs_lease_rate_pct = models.DecimalField('Lease rate (%)', max_digits=6, decimal_places=2, null=True, blank=True)
    cf_other_sources = models.JSONField(
        default=dict, blank=True,
        help_text='Excel Sheet 3 rows 62-67: annual inflow (+) or outflow (-) by type.',
    )
    cf_seasonality = models.JSONField(
        default=list, blank=True,
        help_text='Excel Sheet 3 row 117: 12 monthly seasonality % (100 = average month).',
    )
    ratio_current = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Current assets / current liabilities.',
    )
    ratio_acid_test = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='(Current assets − inventory) / current liabilities.',
    )
    ratio_debt_equity = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Total liabilities / equity.',
    )
    # 12-month cashflow grid: [{month, sales, expenses, net}, ...]
    monthly_cashflow_grid = models.JSONField(default=list, blank=True)

    # Corporate statement highlights (also usable for MSME when filled)
    corp_annual_revenue = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    corp_operating_profit = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='EBIT / operating profit.',
    )

    # ----- Sheet (2) Business & character assessment -----
    nbe_credit_report_obtained = models.BooleanField(null=True, blank=True, help_text='NBE Credit Report obtained (Y/N).')
    nbe_report_date_received = models.DateField(null=True, blank=True)
    total_number_repaid_loans = models.PositiveIntegerField(null=True, blank=True)
    credit_history_max_score = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    credit_history_score = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text='Sheet 2 credit history points from loan statuses (capped at 10; computed).',
    )
    qualitative_total_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Business and character total score (0–100). Applicant needs ≥75% to proceed.',
    )
    qualitative_passed = models.BooleanField(
        null=True,
        blank=True,
        help_text='True if qualitative assessment passed (≥75%). Proceed to Cashflow Analysis.',
    )
    business_assessment = models.TextField(null=True, blank=True, help_text='Summary of business assessment.')
    character_assessment = models.TextField(null=True, blank=True, help_text='Summary of character / E&S assessment.')

    # ----- Sheet (4) E&S Assessment -----
    ES_RISK_LOW = 'low'
    ES_RISK_MEDIUM = 'medium'
    ES_RISK_HIGH = 'high'
    ES_RISK_CHOICES = [
        (ES_RISK_LOW, 'Low'),
        (ES_RISK_MEDIUM, 'Medium'),
        (ES_RISK_HIGH, 'High'),
    ]
    ES_ELIGIBILITY_PASS = 'pass'
    ES_ELIGIBILITY_PASS_ACTION = 'pass_action'
    ES_ELIGIBILITY_REJECT = 'reject'
    ES_ELIGIBILITY_CHOICES = [
        (ES_ELIGIBILITY_PASS, 'PASS'),
        (ES_ELIGIBILITY_PASS_ACTION, 'PASS WITH ACTION POINTS'),
        (ES_ELIGIBILITY_REJECT, 'REJECT'),
    ]
    es_risk_category = models.CharField(
        max_length=20, choices=ES_RISK_CHOICES, null=True, blank=True,
        help_text='E&S risk category.',
    )
    es_eligibility_decision = models.CharField(
        max_length=20, choices=ES_ELIGIBILITY_CHOICES, null=True, blank=True,
        help_text='Decision on eligibility: PASS / PASS WITH ACTION POINTS / REJECT.',
    )
    es_screened_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='es_screened_appraisals',
        help_text='Loan officer who screened the E&S checklist.',
        verbose_name='Screened by (loan officer)',
    )
    es_checked_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='es_checked_appraisals',
        help_text='Loan officer who checked checklist answers and mitigations.',
        verbose_name='Checked by (loan officer)',
    )
    es_approved_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='es_approved_appraisals',
        help_text=(
            'Loan officer confirmation of E&S eligibility. '
            'Credit committee signs the loan decision separately via committee voting.'
        ),
        verbose_name='E&S confirmed by (loan officer)',
    )
    es_assessment_date = models.DateField(null=True, blank=True)
    es_notes = models.TextField(null=True, blank=True, help_text='E&S checklist summary / action points.')
    es_risk_justification = models.TextField(
        'Risk category justification', blank=True, default='',
        help_text='Excel Sheet 4 row 29: why this E&S risk category.',
    )

    # ----- Sheet (5) Collateral Worksheet -----
    collateral_total_value = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Total collateral value considered in this appraisal (snapshot).',
    )
    collateral_immovable_value = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Immovable (land/buildings) value.',
    )
    collateral_moveable_value = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Moveable / fixed deposits value.',
    )
    collateral_intangible_value = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Intangible / securities / contracts value.',
    )
    collateral_guarantors_value = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Guarantors value.',
    )
    collateral_lending_value = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True,
        help_text='Sheet 5 total collateral value after the product lending % plus guarantor capacity (Excel C39).',
    )
    collateral_excel_coverage = models.DecimalField(
        max_digits=10, decimal_places=4, null=True, blank=True,
        help_text='Sheet 5 lending value / (loan + total interest) (Excel C41). Norm 0.80.',
    )
    collateral_coverage_ratio = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Collateral coverage (total collateral / loan amount).',
    )

    # ----- Sheet (6) Summary & decision -----
    recommendation = models.CharField(
        max_length=20,
        choices=RECOMMEND_CHOICES,
        null=True,
        blank=True,
    )
    recommendation_comment = models.TextField(
        null=True,
        blank=True,
        help_text='Reasoning behind the recommendation.',
    )
    strengths = models.TextField(null=True, blank=True, help_text='Key strengths.')
    weaknesses = models.TextField(null=True, blank=True, help_text='Key weaknesses.')
    committee_comments = models.TextField(null=True, blank=True, help_text='Credit committee comments.')
    amount_approved = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Amount approved by committee (if different from requested).',
    )
    term_approved_months = models.PositiveIntegerField(null=True, blank=True, help_text='Term approved (months).')
    rate_approved = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True,
        help_text='Interest rate approved (%).',
    )
    # Excel Sheet 6 rows 75-77. Blank keeps the Sheet 1 request.
    interest_basis_approved = models.CharField(
        'Recommended interest basis', max_length=50, blank=True, default='',
        choices=[('Declining', 'Declining'), ('Flat', 'Flat')],
    )
    grace_approved_months = models.PositiveIntegerField('Recommended grace (months)', null=True, blank=True)
    interest_only_approved_months = models.PositiveIntegerField(
        'Recommended interest-only months', null=True, blank=True,
    )

    # Credit scorecard (explainable, AI-ready) — computed on Sheet 6 / finish
    credit_score_total = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        help_text='Composite 0–100 explainable credit score.',
    )
    credit_score_band = models.CharField(max_length=20, null=True, blank=True)
    scorecard_detail = models.JSONField(
        null=True, blank=True, default=dict,
        help_text='Pillars + contributions for explainability / training.',
    )
    EXCEL_COLLATERAL_CHOICES = [
        ('with', 'With collateral'),
        ('without', 'Without collateral'),
    ]
    excel_collateral_consideration = models.CharField(
        max_length=10, choices=EXCEL_COLLATERAL_CHOICES, default='with',
        help_text='Sheet 6 collateral consideration (Excel F51): coverage is checked only "with collateral".',
    )
    excel_decision = models.JSONField(
        null=True, blank=True,
        help_text='Sheet 6 Excel four-factor decision (ACCEPT / REJECT) as last saved.',
    )
    feature_snapshot = models.JSONField(
        null=True, blank=True,
        help_text='Versioned appraisal_features_v1 JSON for future ML.',
    )
    suggested_monthly_installment = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True,
        help_text='Suggested installment from Sheet 1 terms (not from rate workbook).',
    )
    max_loan_capacity = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True,
        help_text='Max loan capacity from cashflow at target DSCR.',
    )
    # Banking conduct (live/mock account transactions) — CREDIT_SCORE_ALGORITHM_V2
    banking_behavior = models.JSONField(
        null=True, blank=True, default=dict,
        help_text='Account transaction metrics for banking pillar (turnover, NSF, stability, …).',
    )
    banking_refreshed_at = models.DateTimeField(
        null=True, blank=True,
        help_text='When banking_behavior was last refreshed from core banking / mock.',
    )

    def __str__(self):
        return f'Appraisal for {self.loan_request.loan_request_id}'


class AppraisalRiskMitigation(models.Model):
    """Sheet (6) – structured risks and mitigations."""
    SEVERITY_LOW = 'low'
    SEVERITY_MEDIUM = 'medium'
    SEVERITY_HIGH = 'high'
    SEVERITY_CHOICES = [
        (SEVERITY_LOW, 'Low'),
        (SEVERITY_MEDIUM, 'Medium'),
        (SEVERITY_HIGH, 'High'),
    ]

    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.CASCADE,
        related_name='risk_mitigations',
    )
    risk = models.CharField(max_length=255, help_text='Risk statement (what could go wrong).')
    severity = models.CharField(
        max_length=10,
        choices=SEVERITY_CHOICES,
        null=True,
        blank=True,
    )
    mitigation = models.TextField(
        null=True,
        blank=True,
        help_text='Mitigation / control / condition to reduce the risk.',
    )
    owner = models.CharField(
        max_length=120,
        null=True,
        blank=True,
        help_text='Who will implement the mitigation (e.g., client, branch, credit).',
    )
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=40,
        null=True,
        blank=True,
        help_text='Open / In progress / Done (free text).',
    )
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'id']

    def __str__(self):
        return f'{self.risk[:50]} – {self.appraisal.loan_request.loan_request_id}'


class AppraisalCondition(models.Model):
    """Sheet (6) – conditions precedent / covenants."""
    TYPE_CP = 'cp'
    TYPE_COVENANT = 'covenant'
    TYPE_OTHER = 'other'
    TYPE_CHOICES = [
        (TYPE_CP, 'Condition precedent'),
        (TYPE_COVENANT, 'Covenant / monitoring'),
        (TYPE_OTHER, 'Other'),
    ]

    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.CASCADE,
        related_name='conditions',
    )
    condition_type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        null=True,
        blank=True,
    )
    description = models.TextField(help_text='Condition text (clear and measurable).')
    responsible_party = models.CharField(max_length=120, null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    fulfilled = models.BooleanField(null=True, blank=True)
    required_before_disbursement = models.BooleanField(
        default=True,
        help_text='If true (typical for conditions precedent), must be fulfilled before schedule confirm / disbursement.',
    )
    fulfilled_at = models.DateTimeField(null=True, blank=True)
    fulfilled_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='appraisal_conditions_fulfilled',
    )
    evidence_note = models.TextField(
        blank=True,
        help_text='How this condition was satisfied (document ref, date, etc.).',
    )
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'id']

    def __str__(self):
        return f'{self.description[:50]} – {self.appraisal.loan_request.loan_request_id}'


class AppraisalCreditHistoryEntry(models.Model):
    """Sheet (2) – one row per existing loan/lease in credit history."""
    STATUS_REGULAR = 'regular'
    STATUS_SETTLED_ON_TIME = 'settled_on_time'
    STATUS_SETTLED_LATE = 'settled_late'
    STATUS_IRREGULAR = 'irregular'
    STATUS_DEFAULTED = 'defaulted'
    STATUS_NONE = 'none'
    STATUS_CHOICES = [
        (STATUS_REGULAR, 'Regular'),
        (STATUS_SETTLED_ON_TIME, 'Settled on time'),
        (STATUS_SETTLED_LATE, 'Settled late'),
        (STATUS_IRREGULAR, 'Irregular'),
        (STATUS_DEFAULTED, 'Defaulted'),
        (STATUS_NONE, 'None'),
    ]
    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.CASCADE,
        related_name='credit_history_entries',
    )
    lender = models.CharField(max_length=255, null=True, blank=True)
    loan_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    date_received = models.DateField('Date received', null=True, blank=True)
    current_balance = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    maturity_date = models.DateField(null=True, blank=True)
    PURPOSE_CHOICES = [('Working capital', 'Working capital'), ('Fixed Asset', 'Fixed Asset')]
    purpose = models.CharField(max_length=255, null=True, blank=True, choices=PURPOSE_CHOICES)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, null=True, blank=True)
    REPAYMENT_CHOICES = [('Regular', 'Regular'), ('Irregular', 'Irregular'), ('On time', 'On time'), ('Delayed', 'Delayed')]
    repayment = models.CharField(max_length=100, null=True, blank=True, choices=REPAYMENT_CHOICES)
    LETTER_CHOICES = [('Yes', 'Yes'), ('No', 'No')]
    letter_from_lender = models.CharField(max_length=100, null=True, blank=True, choices=LETTER_CHOICES)
    score = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'id']

    def __str__(self):
        return f'{self.lender} – {self.appraisal.loan_request.loan_request_id}'


# Per-factor rating options from Excel Sheet (2)
QUALITATIVE_RATING_CHOICES_BY_FACTOR = {
    'years_operation': [
        'Startup (< 6months)', '6-12 months', '12-24 months', '> 24 months',
    ],
    'management_competence': [
        'Competent/ well performing', 'Average/Adequate business skills', 'Below average',
    ],
    'supplier_quality': [
        'Very reliable supply chain', 'Satisfactory/ Adequate supply chain', 'Often face challenge',
    ],
    'sales_prospects': [
        'Very good/ High demand projection', 'Adequate demand projection', 'Unrelaible demand projection',
    ],
    'project_plan': ['Well planned', 'Some gaps', 'unclear'],
    'savings_record': [
        'Regular pattern/ verified saving habit', 'Some savings habit', 'No savings habit',
    ],
    'character': [
        'Cooperative/shared all relevant info/doc ',
        'Average-Provided some but not all',
        'Not willing to share any documents',
    ],
    'asset_management': [
        'Financial record all in order', 'Basic record keeping',
        'inconsistent record of daily sales/ expenses',
    ],
    'third_party_opinion': ['Positive, Respected', 'Moderate', 'No feedback received'],
    # Corporate governance factors
    'board_governance': ['Strong board / clear oversight', 'Adequate governance', 'Weak / informal board'],
    'management_depth': ['Deep bench / succession ready', 'Adequate management', 'Key-person risk'],
    'financial_discipline': ['Strong controls & reporting', 'Adequate discipline', 'Weak controls'],
    'transparency': ['High transparency', 'Adequate disclosure', 'Opaque / delayed reporting'],
    'related_party': ['Low / well managed', 'Moderate exposure', 'High / poorly controlled'],
    'industry_position': ['Market leader / strong niche', 'Average position', 'Weak / declining'],
    'shareholder_stability': ['Stable ownership', 'Some changes', 'Unstable / contested'],
    'audit_quality': ['Clean audited statements', 'Qualified / limited scope', 'Unaudited / unreliable'],
    'covenant_compliance': ['Full compliance history', 'Minor breaches resolved', 'Material breaches'],
    'reputation': ['Strong market/bank reputation', 'Neutral', 'Adverse reputation signals'],
}


def qualitative_rating_field_choices(factor_key):
    opts = QUALITATIVE_RATING_CHOICES_BY_FACTOR.get(factor_key) or []
    return [('', '—')] + [(v, v) for v in opts]


QUALITATIVE_RATING_CHOICES = [
    ('', '—'),
    ('Poor', 'Poor'),
    ('basic', 'Basic'),
    ('Professional', 'Professional'),
]

# 9 factors from Sheet (2) Bus. and Character Assess. – MSME (credit history is the 10th
# part of the 100). Points per option: loans/qualitative_scoring.EXCEL_FACTOR_POINTS.
QUALITATIVE_FACTOR_KEYS = [
    ('years_operation', 'Years of business operation'),
    ('management_competence', 'Management competence'),
    ('supplier_quality', 'Supplier quality'),
    ('sales_prospects', 'Sales prospects / market suitability'),
    ('project_plan', 'Project plan (preparation)'),
    ('savings_record', 'Savings record'),
    ('character', 'Responsiveness'),
    ('asset_management', 'Record keeping and asset management'),
    ('third_party_opinion', '3rd party opinion'),
]

# Corporate Sheet 2 – governance / character (10 factors, same 0–100 scoring scale)
CORPORATE_QUALITATIVE_FACTOR_KEYS = [
    ('board_governance', 'Board / governance quality'),
    ('management_depth', 'Management depth & succession'),
    ('financial_discipline', 'Financial discipline / controls'),
    ('transparency', 'Transparency & disclosure'),
    ('related_party', 'Related-party exposure'),
    ('industry_position', 'Industry / competitive position'),
    ('shareholder_stability', 'Shareholder / ownership stability'),
    ('audit_quality', 'Audit quality & reporting'),
    ('covenant_compliance', 'Covenant / regulatory compliance'),
    ('reputation', 'Market / bank reputation'),
]


class AppraisalQualitativeFactor(models.Model):
    """Sheet (2) – one row per qualitative factor (9 MSME / 10 corporate). Rating and notes per factor."""
    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.CASCADE,
        related_name='qualitative_factors',
    )
    factor_key = models.CharField(max_length=50)  # e.g. years_operation
    factor_name = models.CharField(max_length=255, null=True, blank=True)
    rating = models.CharField(max_length=255, null=True, blank=True)
    weight = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True,
        help_text='Excel weight / maximum score for this factor.',
    )
    earned_score = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True,
        help_text='Excel earned score based on selected rating.',
    )
    notes = models.TextField(null=True, blank=True, help_text='Observation / justification.')
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'id']
        unique_together = [('appraisal', 'factor_key')]

    def __str__(self):
        return f'{self.factor_key} – {self.appraisal.loan_request.loan_request_id}'


# Sheet (4) E&S – structured checklist (21 questions)
ES_CHECKLIST_STRUCTURE = [
    (
        'exposure',
        'Exposure & compliance',
        [
            (
                'excluded_activities',
                'Does or will the client carry out any activities listed on the List of Excluded Activities? '
                '(If yes, describe in the adjacent column.)',
            ),
            ('owner_of_premises', 'Are you the owner of the premises of the business?'),
            ('displacement', 'Would the proposed activity involve the displacement of people?'),
            (
                'green_area',
                'Is the proposed activity situated within a green area designated by the municipality?',
            ),
            ('child_labour', 'Would the proposed project employ children under the age of 18?'),
            (
                'assistance_checklist',
                'Were you provided assistance by the project staff in filling out this checklist?',
            ),
        ],
    ),
    (
        'enterprise',
        'Enterprise & sub-project',
        [
            (
                'representative_details',
                'Name of the representative of the enterprise, function and contact details (describe).',
            ),
            ('subproject_description', 'Provide a brief technical description of the sub-project.'),
            (
                'chemicals_pesticides',
                'Would the project utilize chemicals and/or pesticides? '
                '(If yes, describe type, quantity, storage and handling.)',
            ),
        ],
    ),
    (
        'environmental',
        'Environmental aspects',
        [
            (
                'surface_water',
                'Is there a surface water body in the surroundings that could be affected by the sub-project?',
            ),
            (
                'groundwater',
                'Are there groundwater resources in the area that could be affected by the sub-project?',
            ),
            ('pollutants', 'Would the sub-project emit pollutants to air, water or soil? (If yes, describe.)'),
            ('vegetation', 'Would the sub-project involve the removal or clearance of vegetation?'),
            ('waste_types', 'List the type(s) of waste the sub-project will generate.'),
            ('waste_disposal', 'How do you plan to dispose of this waste?'),
            ('waste_minimization', 'Do you intend to have a waste minimization, recycling or recovery plan?'),
        ],
    ),
    (
        'osh',
        'Occupational health & safety',
        [
            ('labour_intensive', 'Does the enterprise engage in manufacturing or other labour-intensive activities?'),
            ('ohs_issues', 'Are there existing and/or anticipated occupational health and safety issues? (Describe.)'),
            ('ohs_reduction', 'What do you intend to do to reduce occupational health and safety risks?'),
        ],
    ),
    (
        'health',
        'Health & sanitation',
        [
            (
                'employees_health',
                'State the number of employees and describe the nature of work and any health-related concerns.',
            ),
            ('sanitation', 'Are there sanitation and hygiene services adequate for workers and the community?'),
        ],
    ),
]


def es_checklist_item_count():
    return sum(len(rows) for _s, _t, rows in ES_CHECKLIST_STRUCTURE)


class AppraisalESChecklistItem(models.Model):
    """Sheet (4) – one row per E&S checklist question."""
    YES_NO_NA_CHOICES = [
        ('', '—'),
        ('yes', 'Yes'),
        ('no', 'No'),
        ('na', 'N/A'),
    ]
    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.CASCADE,
        related_name='es_checklist_items',
    )
    section_key = models.CharField(max_length=40)
    section_label = models.CharField(max_length=120)
    item_key = models.CharField(max_length=80)
    question_text = models.TextField(help_text='Checklist question (from workbook).')
    response_yes_no = models.CharField(
        max_length=10,
        choices=YES_NO_NA_CHOICES,
        null=True,
        blank=True,
    )
    description = models.TextField(null=True, blank=True)
    mitigation = models.TextField(null=True, blank=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['display_order', 'id']
        unique_together = [('appraisal', 'item_key')]
        verbose_name = 'E&S checklist item'
        verbose_name_plural = 'E&S checklist items'

    def __str__(self):
        return f'{self.item_key} – {self.appraisal.loan_request.loan_request_id}'


class AppraisalAmortizationEntry(models.Model):
    """Sheet (7) / Loan Amortization Schedule – one row per payment."""
    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.CASCADE,
        related_name='amortization_entries',
    )
    period_number = models.PositiveIntegerField(help_text='Payment number.')
    payment_date = models.DateField(null=True, blank=True)
    payment_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    principal = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    interest = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    balance_after = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ['period_number']
        verbose_name_plural = 'Appraisal amortization entries'

    def __str__(self):
        return f'#{self.period_number} – {self.appraisal.loan_request.loan_request_id}'


class LoanAnalysisPolicyConfig(models.Model):
    """Singleton: DSCR / bureau warning and hard-block thresholds for appraisal analysis."""
    warn_monthly_dscr_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.2)
    warn_annual_dscr_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.2)
    warn_stressed_dscr_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.0)
    warn_collateral_coverage_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.0)
    warn_bureau_inquiries_count = models.PositiveIntegerField(default=3)
    hard_block_qualitative_fail = models.BooleanField(default=True)
    hard_block_es_reject = models.BooleanField(default=True)
    hard_block_es_high_risk = models.BooleanField(default=False)
    hard_block_annual_dscr = models.BooleanField(default=True)
    hard_annual_dscr_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.0)
    hard_block_stressed_dscr = models.BooleanField(default=True)
    hard_stressed_dscr_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.0)
    hard_block_monthly_dscr = models.BooleanField(default=False)
    hard_monthly_dscr_min = models.DecimalField(max_digits=6, decimal_places=4, default=1.0)
    hard_block_bureau_defaults = models.BooleanField(default=True)
    hard_block_bureau_restructured = models.BooleanField(default=False)
    hard_block_bureau_inquiries = models.BooleanField(default=False)
    hard_bureau_inquiries_count = models.PositiveIntegerField(default=3)
    hard_block_incomplete_sheets = models.BooleanField(default=True)
    require_sheets_complete_before_finish = models.BooleanField(default=True)
    require_sheets_in_order = models.BooleanField(
        default=True,
        help_text='Officers fill appraisal sheets in order: a sheet opens only when every sheet before it is complete.',
    )
    require_risk_review_before_committee = models.BooleanField(
        default=True,
        help_text='Loan officer cannot submit to committee until Risk & Compliance has signed off.',
    )

    class Meta:
        verbose_name = 'Loan analysis policy'
        verbose_name_plural = 'Loan analysis policy'

    def __str__(self):
        return 'Loan analysis policy'


class LoanProcessPolicyConfig(models.Model):
    """Singleton: who may use Monitoring / Collections and who may decide workout."""

    book_ops_roles = models.JSONField(
        default=list,
        blank=True,
        help_text='Staff roles that may open Monitoring and Collections.',
    )
    workout_decide_roles = models.JSONField(
        default=list,
        blank=True,
        help_text='Staff roles that may approve or reject workout and write-off.',
    )
    require_collateral_restriction = models.BooleanField(
        default=False,
        help_text='Bank-wide: government Collateral Restriction must be verified before disbursement.',
    )
    require_agreement_signatures = models.BooleanField(
        default=False,
        help_text='Bank-wide: digital loan agreement signatures required before disbursement.',
    )
    require_title_search = models.BooleanField(
        default=False,
        help_text='Bank-wide: title / ownership search required before disbursement.',
    )
    require_mortgage_registration = models.BooleanField(
        default=False,
        help_text='Bank-wide: mortgage / restriction registration proof required before disbursement.',
    )
    require_notary_stamp = models.BooleanField(
        default=False,
        help_text='Bank-wide: notary / stamp-duty receipt required before disbursement.',
    )
    require_own_contribution = models.BooleanField(
        default=False,
        help_text='Bank-wide: borrower own-contribution / equity required before first disbursement.',
    )
    require_legal_clearance = models.BooleanField(
        default=True,
        help_text=(
            'Bank-wide: Legal Administration must clear the file before disbursement '
            'when any collateral legal paper is required.'
        ),
    )
    enable_disbursement_tranches = models.BooleanField(
        default=True,
        help_text='Allow staged (tranche) disbursement on post-approval.',
    )

    class Meta:
        verbose_name = 'Loan process policy'
        verbose_name_plural = 'Loan process policy'

    def __str__(self):
        return 'Loan process policy'


class DocumentAuthenticationPolicy(models.Model):
    """Singleton: upload validation rules."""
    allowed_extensions = models.CharField(max_length=255, default='pdf,jpg,jpeg,png,doc,docx')
    max_file_size_mb = models.PositiveIntegerField(default=15)
    require_verified_documents_for_collateral = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Document authentication policy'
        verbose_name_plural = 'Document authentication policy'

    def __str__(self):
        return 'Document authentication policy'


class CommitteeApprovalPolicy(models.Model):
    """Legacy singleton — per-level thresholds are on ApprovalCommitteeLevel."""
    min_approvals_required = models.PositiveIntegerField(default=2)
    min_declines_required = models.PositiveIntegerField(default=2)

    class Meta:
        verbose_name = 'Committee approval policy (legacy)'
        verbose_name_plural = 'Committee approval policy (legacy)'

    def __str__(self):
        return f'Legacy policy (approve≥{self.min_approvals_required})'


class ApprovalCommitteeLevel(models.Model):
    """
    Configurable approval tier in the committee chain.
    Loans pass through active levels in sequence_order (amount filters apply).

    Well-known keys (branch, district, head_office, management) ship by default;
    admins may add extra levels with any unique key and a voter_scope.
    """
    LEVEL_BRANCH = 'branch'
    LEVEL_DISTRICT = 'district'
    LEVEL_HEAD_OFFICE = 'head_office'
    LEVEL_MANAGEMENT = 'management'

    SCOPE_BRANCH = 'branch'
    SCOPE_DISTRICT = 'district'
    SCOPE_ORGANIZATION = 'organization'
    VOTER_SCOPE_CHOICES = [
        (SCOPE_BRANCH, 'Loan’s branch (role users at that branch)'),
        (SCOPE_DISTRICT, 'Loan’s district (role users in that district)'),
        (SCOPE_ORGANIZATION, 'Organization-wide (roles or named users)'),
    ]

    key = models.SlugField(
        max_length=50,
        unique=True,
        help_text='Stable id (e.g. branch, regional_risk). Used in URLs/logs; unique.',
    )
    name = models.CharField(max_length=120, help_text='Display name in UI.')
    voter_scope = models.CharField(
        max_length=20,
        choices=VOTER_SCOPE_CHOICES,
        default=SCOPE_ORGANIZATION,
        help_text='How role-based voters are scoped for this level.',
    )
    sequence_order = models.PositiveIntegerField(
        default=1,
        help_text='Order in the chain (1 = first after loan officer submits).',
    )
    is_active = models.BooleanField(default=True)
    min_approvals_required = models.PositiveIntegerField(
        default=2,
        help_text='Approve votes needed at this level (e.g. 2 of 3 branch members).',
    )
    min_declines_required = models.PositiveIntegerField(
        default=2,
        help_text='Decline votes needed to reject at this level.',
    )
    tiebreaker_role = models.CharField(
        max_length=30,
        blank=True,
        choices=CustomUser.ROLE_CHOICES,
        help_text=(
            'When approve and decline votes are equal, this role’s vote decides. '
            'Defaults by level: branch→branch_manager, district→district_manager, '
            'head_office→credit_head, management→board_member then ceo.'
        ),
    )
    min_loan_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Optional: level applies only if requested amount ≥ this.',
    )
    max_loan_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Optional: level applies only if requested amount ≤ this.',
    )

    class Meta:
        ordering = ['sequence_order', 'id']
        verbose_name = 'Approval committee level'
        verbose_name_plural = 'Approval committee levels'

    def __str__(self):
        return f'{self.name} (order {self.sequence_order})'

    def get_key_display(self):
        """Human label for key (backwards-compatible with old choices)."""
        labels = {
            self.LEVEL_BRANCH: 'Branch committee',
            self.LEVEL_DISTRICT: 'District committee',
            self.LEVEL_HEAD_OFFICE: 'Head office committee',
            self.LEVEL_MANAGEMENT: 'Management committee (CEO / VP / Board)',
        }
        return labels.get(self.key, self.key.replace('_', ' ').title())

    def applies_to_amount(self, amount: 'Decimal') -> bool:
        from decimal import Decimal

        amt = amount if amount is not None else Decimal('0')
        if self.min_loan_amount is not None and amt < self.min_loan_amount:
            return False
        if self.max_loan_amount is not None and amt > self.max_loan_amount:
            return False
        return True

    def skip_reason_for_amount(self, amount) -> str:
        from decimal import Decimal

        amt = amount if amount is not None else Decimal('0')
        if self.min_loan_amount is not None and amt < self.min_loan_amount:
            return f'Recommended/requested amount ({amt:,.2f}) is below minimum {self.min_loan_amount:,.2f} for this level.'
        if self.max_loan_amount is not None and amt > self.max_loan_amount:
            return f'Recommended/requested amount ({amt:,.2f}) exceeds maximum {self.max_loan_amount:,.2f} for this level.'
        return 'Level is inactive.'

    @property
    def allows_branch_override(self) -> bool:
        return self.voter_scope == self.SCOPE_BRANCH

    @property
    def member_scope_description(self) -> str:
        """How member rules resolve to voters for a given loan (shown in admin / settings)."""
        if self.voter_scope == self.SCOPE_BRANCH:
            return (
                'Configure roles (e.g. loan officer, branch manager, accountant). '
                'At vote time the system includes every active user with that role '
                'who is assigned to the same branch as the loan.'
            )
        if self.voter_scope == self.SCOPE_DISTRICT:
            return (
                'Configure roles (e.g. district manager, accountant). '
                'Voters are users with that role assigned to the loan’s district.'
            )
        return (
            'Configure roles organization-wide, or add specific users '
            '(executives, board members, standing committee).'
        )


class ApprovalCommitteeMemberRule(models.Model):
    """
    Who may vote at a level: by role (scoped to branch/district) or named user (e.g. CEO).
    """
    PARTICIPANT_ROLE = 'role'
    PARTICIPANT_USER = 'user'
    PARTICIPANT_CHOICES = [
        (PARTICIPANT_ROLE, 'Anyone with role'),
        (PARTICIPANT_USER, 'Specific user'),
    ]

    level = models.ForeignKey(
        ApprovalCommitteeLevel,
        on_delete=models.CASCADE,
        related_name='member_rules',
    )
    participant_type = models.CharField(max_length=10, choices=PARTICIPANT_CHOICES, default=PARTICIPANT_ROLE)
    role = models.CharField(
        max_length=30,
        blank=True,
        choices=CustomUser.ROLE_CHOICES,
        help_text='For branch: user must belong to the loan branch. For district: loan district.',
    )
    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='approval_committee_rules',
        help_text='Named participant (e.g. CEO) when not using role.',
    )
    label = models.CharField(
        max_length=120,
        blank=True,
        help_text='Optional label shown in admin (e.g. Branch accountant).',
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['level__sequence_order', 'id']
        verbose_name = 'Committee member rule'

    def __str__(self):
        if self.participant_type == self.PARTICIPANT_USER and self.user_id:
            return f'{self.level.name}: {self.user.username}'
        return f'{self.level.name}: role {self.role}'


class BranchCommitteeOverride(models.Model):
    """
    Optional per-branch committee setup for the branch approval level.
    When active member rules exist here, they replace the global branch-level rules for that branch.
    """
    branch = models.ForeignKey(
        Branch,
        on_delete=models.CASCADE,
        related_name='committee_overrides',
    )
    level = models.ForeignKey(
        ApprovalCommitteeLevel,
        on_delete=models.CASCADE,
        related_name='branch_overrides',
        limit_choices_to={'voter_scope': ApprovalCommitteeLevel.SCOPE_BRANCH},
    )
    is_active = models.BooleanField(default=True)
    min_approvals_required = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Leave blank to use the global level default.',
    )
    min_declines_required = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Leave blank to use the global level default.',
    )
    notes = models.CharField(
        max_length=255,
        blank=True,
        help_text='Optional note (e.g. “Main street branch — 3-person committee”).',
    )

    class Meta:
        unique_together = [('branch', 'level')]
        verbose_name = 'Branch committee override'
        verbose_name_plural = 'Branch committee overrides'

    def __str__(self):
        return f'{self.branch.name} — {self.level.name}'

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.level_id and self.level.voter_scope != ApprovalCommitteeLevel.SCOPE_BRANCH:
            raise ValidationError(
                {'level': 'Per-branch overrides are only supported for branch-scoped committee levels.'}
            )


class BranchCommitteeMemberRule(models.Model):
    """Member rules for a branch-specific committee override."""
    PARTICIPANT_ROLE = 'role'
    PARTICIPANT_USER = 'user'
    PARTICIPANT_CHOICES = [
        (PARTICIPANT_ROLE, 'Anyone with role'),
        (PARTICIPANT_USER, 'Specific user'),
    ]

    override = models.ForeignKey(
        BranchCommitteeOverride,
        on_delete=models.CASCADE,
        related_name='member_rules',
    )
    participant_type = models.CharField(max_length=10, choices=PARTICIPANT_CHOICES, default=PARTICIPANT_ROLE)
    role = models.CharField(max_length=30, blank=True, choices=CustomUser.ROLE_CHOICES)
    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='branch_committee_rules',
    )
    label = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Branch committee member rule'

    def __str__(self):
        if self.participant_type == self.PARTICIPANT_USER and self.user_id:
            return f'{self.override.branch.name}: {self.user.username}'
        return f'{self.override.branch.name}: role {self.role}'


class LoanApprovalLevelProgress(models.Model):
    """Tracks each loan at each approval level."""
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_DECLINED = 'declined'
    STATUS_SKIPPED = 'skipped'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_DECLINED, 'Declined'),
        (STATUS_SKIPPED, 'Skipped'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='approval_level_progress',
    )
    level = models.ForeignKey(
        ApprovalCommitteeLevel,
        on_delete=models.CASCADE,
        related_name='loan_progress',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [('loan_request', 'level')]
        ordering = ['level__sequence_order']
        verbose_name = 'Loan approval level progress'

    def __str__(self):
        return f'{self.loan_request.loan_request_id} @ {self.level.name}: {self.status}'


class LoanCommitteeVote(models.Model):
    """One member vote per loan per approval level."""
    VOTE_APPROVE = 'approve'
    VOTE_DECLINE = 'decline'
    VOTE_CHOICES = [
        (VOTE_APPROVE, 'Approve'),
        (VOTE_DECLINE, 'Decline'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='committee_votes',
    )
    approval_level = models.ForeignKey(
        ApprovalCommitteeLevel,
        on_delete=models.CASCADE,
        related_name='votes',
    )
    member = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='committee_votes',
    )
    cast_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='committee_votes_cast_for_others',
        help_text='If set, this vote was cast by a delegate acting for member.',
    )
    vote = models.CharField(max_length=20, choices=VOTE_CHOICES)
    amount_supported = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Amount this member approves (optional; defaults to officer recommendation).',
    )
    comments = models.TextField(blank=True)
    voted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-voted_at']
        unique_together = [('loan_request', 'member', 'approval_level')]
        verbose_name = 'Committee vote'

    def __str__(self):
        return f'{self.member.username} – {self.vote} @ {self.approval_level.key}'


class CommitteeMemo(models.Model):
    """One-page credit memo for the committee, drafted from the file (loans.committee_memo).

    Each draft is kept; the newest is shown. Members may edit the summary and points to check.
    """
    SOURCE_AI = 'ai'
    SOURCE_RULES = 'rules'
    SOURCE_CHOICES = [(SOURCE_AI, 'Drafted with AI'), (SOURCE_RULES, 'Drafted from the file')]

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='committee_memos')
    level_name = models.CharField(max_length=120, blank=True, help_text='Committee level when drafted.')
    facts = models.JSONField(default=dict, help_text='Figures from the file when drafted.')
    summary = models.TextField()
    questions = models.JSONField(default=list, help_text='Points for the committee to check.')
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=SOURCE_RULES)
    drafted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='committee_memos_drafted')
    drafted_at = models.DateTimeField(default=timezone.now)
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='committee_memos_edited')
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-drafted_at', '-id']

    def __str__(self):
        return f'Committee memo {self.loan_request_id} {self.drafted_at:%Y-%m-%d %H:%M}'


class LoanNotification(models.Model):
    """In-app notification for committee workflow and related events."""
    KIND_VOTE_NEEDED = 'vote_needed'
    KIND_LEVEL_ADVANCED = 'level_advanced'
    KIND_COMMITTEE_APPROVED = 'committee_approved'
    KIND_COMMITTEE_DECLINED = 'committee_declined'
    KIND_RETURNED_TO_OFFICER = 'returned_to_officer'
    KIND_DOCUMENT_UPLOADED = 'document_uploaded'
    KIND_DOCUMENT_NEEDS_REVIEW = 'document_needs_review'
    KIND_DOCUMENT_VERIFIED = 'document_verified'
    KIND_DOCUMENT_REJECTED = 'document_rejected'
    KIND_DOCUMENT_REQUESTED = 'document_requested'
    KIND_COLLATERAL_ASSIGNED = 'collateral_assigned'
    KIND_COLLATERAL_SUBMITTED = 'collateral_submitted'
    KIND_COLLATERAL_ENGINEERING_RETURN = 'collateral_engineering_return'
    KIND_COLLATERAL_ENGINEERING_APPROVED = 'collateral_engineering_approved'
    KIND_DISBURSEMENT_READY = 'disbursement_ready'
    KIND_DISBURSED = 'disbursed'
    KIND_COMPLIANCE_CASE_OPENED = 'compliance_case_opened'
    KIND_AGING_APPRAISAL = 'aging_appraisal'
    KIND_COMMITTEE_SLA = 'committee_sla'
    KIND_STAGE_OVERDUE = 'stage_overdue'
    KIND_STAGE_ESCALATED = 'stage_escalated'
    KIND_DAILY_DIGEST = 'daily_digest'
    KIND_COLLATERAL_EXPIRY = 'collateral_expiry'
    KIND_COLLATERAL_REVALUATION = 'collateral_revaluation'
    KIND_COLLATERAL_COVERAGE = 'collateral_coverage'
    KIND_COLLATERAL_RELEASE = 'collateral_release'
    KIND_COLLATERAL_FIELD_REVIEW = 'collateral_field_review'
    KIND_CBS_ARREARS = 'cbs_arrears'
    KIND_CBS_IMPORT = 'cbs_import'
    KIND_COLLECTIONS = 'collections'
    KIND_CHOICES = [
        (KIND_VOTE_NEEDED, 'Vote needed'),
        (KIND_LEVEL_ADVANCED, 'Advanced to next level'),
        (KIND_COMMITTEE_APPROVED, 'Committee approved'),
        (KIND_COMMITTEE_DECLINED, 'Committee declined'),
        (KIND_RETURNED_TO_OFFICER, gettext_noop('Returned to loan officer')),
        (KIND_DOCUMENT_UPLOADED, 'Document uploaded'),
        (KIND_DOCUMENT_NEEDS_REVIEW, 'Document needs review'),
        (KIND_DOCUMENT_VERIFIED, 'Document verified'),
        (KIND_DOCUMENT_REJECTED, 'Document rejected'),
        (KIND_DOCUMENT_REQUESTED, 'Document requested'),
        (KIND_COLLATERAL_ASSIGNED, 'Collateral assigned'),
        (KIND_COLLATERAL_SUBMITTED, 'Collateral submitted'),
        (KIND_COLLATERAL_ENGINEERING_RETURN, 'Collateral returned by engineering'),
        (KIND_COLLATERAL_ENGINEERING_APPROVED, 'Collateral approved by engineering'),
        (KIND_DISBURSEMENT_READY, 'Ready for disbursement'),
        (KIND_DISBURSED, 'Disbursed'),
        (KIND_COMPLIANCE_CASE_OPENED, 'Compliance case opened'),
        (KIND_AGING_APPRAISAL, 'Aging appraisal'),
        (KIND_COMMITTEE_SLA, 'Committee SLA'),
        (KIND_STAGE_OVERDUE, 'Loan stage overdue'),
        (KIND_STAGE_ESCALATED, 'Loan stage escalated'),
        (KIND_DAILY_DIGEST, 'Daily digest'),
        (KIND_COLLATERAL_EXPIRY, 'Collateral paper expiring'),
        (KIND_COLLATERAL_REVALUATION, 'Collateral revaluation'),
        (KIND_COLLATERAL_COVERAGE, 'Collateral coverage low'),
        (KIND_COLLATERAL_RELEASE, 'Collateral release'),
        (KIND_COLLATERAL_FIELD_REVIEW, 'Field data waiting for review'),
        (KIND_CBS_ARREARS, 'Arrears worse in CBS'),
        (KIND_CBS_IMPORT, 'CBS file imported'),
        (KIND_COLLECTIONS, 'Collections follow-up'),
    ]

    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='loan_notifications',
    )
    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='notifications',
        null=True,
        blank=True,
    )
    kind = models.CharField(max_length=40, choices=KIND_CHOICES)
    title = models.CharField(max_length=200)
    message = models.TextField()
    url = models.CharField(max_length=500, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Loan notification'

    def __str__(self):
        return f'{self.title} → {self.user.username}'


class AgentRun(models.Model):
    """Audit trail for in-app Agentic Assist pipeline runs."""
    STATUS_OK = 'ok'
    STATUS_ERROR = 'error'
    STATUS_PARTIAL = 'partial'
    STATUS_CHOICES = [
        (STATUS_OK, 'Completed'),
        (STATUS_ERROR, 'Failed'),
        (STATUS_PARTIAL, 'Partial'),
    ]

    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='agent_runs',
    )
    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='agent_runs',
    )
    conversation = models.ForeignKey(
        'AgentConversation',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='runs',
    )
    intent_text = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_OK)
    steps = models.JSONField(default=list, blank=True, help_text='Ordered tool results.')
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Agent assist run'
        verbose_name_plural = 'Agent assist runs'

    def __str__(self):
        code = self.loan_request.loan_request_id if self.loan_request_id else '—'
        return f'AgentRun #{self.pk} by {self.user_id} → {code} ({self.status})'


class AgentConversation(models.Model):
    """Multi-turn Agentic Assist chat (LLM + tool audit)."""
    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='agent_conversations',
    )
    title = models.CharField(max_length=200, blank=True)
    # OpenAI-compatible message list for continuity (user/assistant/tool).
    messages = models.JSONField(default=list, blank=True)
    # UI timeline: {role, content, tools?} without raw tool payloads.
    ui_messages = models.JSONField(default=list, blank=True)
    # A write the AI model asked for, parked until the user presses Confirm.
    pending_action = models.JSONField(default=dict, blank=True)
    llm_provider = models.CharField(max_length=40, blank=True)
    last_loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='agent_conversations',
    )
    # Editable draft the user can correct before commit (loan bootstrap story).
    story = models.JSONField(
        default=dict,
        blank=True,
        help_text='Held loan draft: applicant, amount, flags, revision history.',
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'Agent conversation'
        verbose_name_plural = 'Agent conversations'

    def __str__(self):
        return f'AgentChat #{self.pk} ({self.user_id}) {self.title[:40]}'


class LoanCollateralLegalDocument(models.Model):
    """
    Post-approval legal papers for collateral:
    - Government Collateral Restriction (required before disbursement when flagged on the loan)
    - Loan Collateral Power of Attorney (when collateral is pledged via POA)
    """

    KIND_RESTRICTION = 'collateral_restriction'
    KIND_POA = 'power_of_attorney'
    KIND_TITLE_SEARCH = 'title_search'
    KIND_MORTGAGE_REG = 'mortgage_registration'
    KIND_NOTARY_STAMP = 'notary_stamp'
    KIND_PROHIBITION_LETTER = 'prohibition_letter'
    KIND_CHOICES = [
        (KIND_RESTRICTION, 'Collateral Restriction (government)'),
        (KIND_POA, 'Loan Collateral Power of Attorney'),
        (KIND_TITLE_SEARCH, 'Title / ownership search'),
        (KIND_MORTGAGE_REG, 'Mortgage / restriction registration'),
        (KIND_NOTARY_STAMP, 'Notary / stamp-duty receipt'),
        (KIND_PROHIBITION_LETTER, 'Prohibition request letter (issued by DECSI)'),
    ]

    STATUS_UPLOADED = 'uploaded'
    STATUS_VERIFIED = 'verified'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_UPLOADED, 'Uploaded — pending verification'),
        (STATUS_VERIFIED, 'Verified'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='collateral_legal_documents',
    )
    kind = models.CharField(max_length=32, choices=KIND_CHOICES, db_index=True)
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_UPLOADED,
        db_index=True,
    )
    reference_number = models.CharField(
        max_length=120,
        blank=True,
        help_text='Government restriction ref / POA deed number.',
    )
    issuing_office = models.CharField(
        max_length=255,
        blank=True,
        help_text='e.g. Land Administration / Municipality / Notary.',
    )
    issue_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    # POA parties
    grantor_name = models.CharField(
        max_length=255,
        blank=True,
        help_text='Person/entity granting the Power of Attorney (collateral owner).',
    )
    attorney_name = models.CharField(
        max_length=255,
        blank=True,
        help_text='Attorney-in-fact named in the POA (often the borrower).',
    )
    parcel_reference = models.CharField(
        max_length=160,
        blank=True,
        help_text='Plot / parcel / kebele / title deed number.',
    )
    property_location = models.CharField(
        max_length=255,
        blank=True,
        help_text='Woreda / kebele / site of the restricted or pledged property.',
    )
    gps_lat = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Latitude of the pledged property (typed or device GPS).',
    )
    gps_lon = models.DecimalField(
        max_digits=12, decimal_places=8, null=True, blank=True,
        help_text='Longitude of the pledged property (typed or device GPS).',
    )
    verification_note = models.CharField(
        max_length=400,
        blank=True,
        help_text='Staff note recorded when verifying or rejecting.',
    )
    file = models.FileField(
        upload_to='collateral_legal/%Y/%m/',
        blank=True,
        null=True,
        help_text='Scan/photo of the restriction paper or POA deed.',
    )
    notes = models.TextField(blank=True)
    uploaded_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='collateral_legal_uploads',
    )
    verified_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='collateral_legal_verifications',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Collateral legal document'
        verbose_name_plural = 'Collateral legal documents'
        indexes = [
            models.Index(fields=['loan_request', 'kind', 'status']),
        ]

    def __str__(self):
        return f'{self.get_kind_display()} — {self.loan_request_id} [{self.status}]'


class LoanAgreement(models.Model):
    """Loan / collateral agreement prepared after approval; signed digitally before disbursement."""

    KIND_LOAN = 'loan_agreement'
    KIND_COLLATERAL_PLEDGE = 'collateral_pledge'
    KIND_GUARANTEE = 'guarantee'
    KIND_RESTRUCTURE = 'restructure_addendum'
    KIND_CHOICES = [
        (KIND_LOAN, 'Loan agreement'),
        (KIND_COLLATERAL_PLEDGE, 'Collateral pledge agreement'),
        (KIND_GUARANTEE, 'Guarantee agreement'),
        (KIND_RESTRUCTURE, 'Restructure addendum'),
    ]

    STATUS_DRAFT = 'draft'
    STATUS_PENDING = 'pending_signatures'
    STATUS_PARTIAL = 'partially_signed'
    STATUS_SIGNED = 'fully_signed'
    STATUS_VOID = 'void'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'Draft'),
        (STATUS_PENDING, 'Pending signatures'),
        (STATUS_PARTIAL, 'Partially signed'),
        (STATUS_SIGNED, 'Fully signed'),
        (STATUS_VOID, 'Void'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='agreements',
    )
    kind = models.CharField(max_length=32, choices=KIND_CHOICES, default=KIND_LOAN, db_index=True)
    title = models.CharField(max_length=255)
    body_text = models.TextField(help_text='Agreement text snapshot at generation time.')
    content_hash = models.CharField(
        max_length=64,
        blank=True,
        help_text='SHA-256 of body_text; signatures bind to this hash.',
    )
    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
        db_index=True,
    )
    require_borrower = models.BooleanField(default=True)
    require_guarantor = models.BooleanField(default=False)
    require_officer = models.BooleanField(default=True)
    require_branch_manager = models.BooleanField(default=False)
    required_guarantor_ids = models.JSONField(
        default=list, blank=True,
        help_text='Guarantors (LoanGuarantor ids) who must each sign. Empty on older agreements: one guarantor signature.',
    )
    generated_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='agreements_generated',
    )
    generated_at = models.DateTimeField(auto_now_add=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-generated_at']
        verbose_name = 'Loan agreement'
        verbose_name_plural = 'Loan agreements'

    def __str__(self):
        return f'{self.title} ({self.loan_request_id}) [{self.status}]'

    def refresh_status(self):
        from loans.agreement_signing import needed_slots, slot_is_signed

        if self.status == self.STATUS_VOID:
            return
        slots = needed_slots(self)
        signed = [slot_is_signed(self, role, g) for role, g in slots]
        if not slots or all(signed):
            self.status = self.STATUS_SIGNED
        elif any(signed):
            self.status = self.STATUS_PARTIAL
        else:
            self.status = self.STATUS_PENDING
        self.save(update_fields=['status'])


class LoanAgreementSignature(models.Model):
    """One digital (drawn) signature on an agreement, with audit metadata."""

    METHOD_DRAWN_HASH = 'drawn_hash'
    METHOD_REMOTE_OTP = 'remote_otp'
    METHOD_PKI_QUALIFIED = 'pki_qualified'
    METHOD_CHOICES = [
        (METHOD_DRAWN_HASH, 'Drawn mark + content hash (branch e-sign)'),
        (METHOD_REMOTE_OTP, 'Remote OTP acceptance (SMS link)'),
        (METHOD_PKI_QUALIFIED, 'PKI / qualified e-signature'),
    ]

    ROLE_BORROWER = 'borrower'
    ROLE_GUARANTOR = 'guarantor'
    ROLE_OFFICER = 'officer'
    ROLE_BRANCH_MANAGER = 'branch_manager'
    ROLE_CHOICES = [
        (ROLE_BORROWER, 'Borrower / applicant'),
        (ROLE_GUARANTOR, 'Guarantor'),
        (ROLE_OFFICER, 'Loan officer'),
        (ROLE_BRANCH_MANAGER, 'Branch manager'),
    ]

    agreement = models.ForeignKey(
        LoanAgreement,
        on_delete=models.CASCADE,
        related_name='signatures',
    )
    role = models.CharField(max_length=24, choices=ROLE_CHOICES, db_index=True)
    guarantor = models.ForeignKey(
        'LoanGuarantor', on_delete=models.SET_NULL, null=True, blank=True, related_name='agreement_signatures',
        help_text='Which guarantor signed (role guarantor).',
    )
    signer_name = models.CharField(max_length=255)
    typed_name = models.CharField(
        max_length=255,
        blank=True,
        help_text='Name typed by the signer to confirm identity (must match signer_name).',
    )
    signer_id_number = models.CharField(
        max_length=80,
        blank=True,
        help_text='National ID / kebele ID / passport / staff ID shown at signing.',
    )
    declaration_accepted = models.BooleanField(
        default=False,
        help_text='Signer confirmed they have read the agreement and intend to be bound.',
    )
    signer_user = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='agreement_signatures',
        help_text='Staff user when an officer/BM signs; blank for walk-in borrower.',
    )
    signature_image = models.ImageField(
        upload_to='agreement_signatures/%Y/%m/',
        blank=True,
        help_text='PNG from signature pad (drawn_hash). Optional for remote_otp.',
    )
    signature_method = models.CharField(
        max_length=24,
        choices=METHOD_CHOICES,
        default=METHOD_DRAWN_HASH,
        db_index=True,
        help_text=(
            'drawn_hash = pad image + SHA-256 content binding (branch). '
            'remote_otp = SMS OTP + content hash (remote). '
            'pki_qualified = reserved for future CA/TSP qualified e-sign.'
        ),
    )
    signature_image_sha256 = models.CharField(
        max_length=64,
        blank=True,
        help_text='SHA-256 of the signature image bytes at capture time.',
    )
    pki_certificate_serial = models.CharField(
        max_length=128,
        blank=True,
        help_text='Reserved: signer certificate serial when PKI qualified e-sign is enabled.',
    )
    pki_timestamp_token = models.TextField(
        blank=True,
        help_text='Reserved: RFC 3161 / TSP timestamp token for qualified e-sign.',
    )
    pki_issuer = models.CharField(max_length=255, blank=True, help_text='Certificate issuer (CA) for qualified e-sign.')
    pki_provider = models.CharField(max_length=40, blank=True, help_text='E-sign provider key (loans.esign).')
    pki_provider_ref = models.CharField(max_length=128, blank=True, db_index=True,
                                        help_text='Provider transaction / signature id.')
    pki_signature_value = models.TextField(blank=True, help_text='Signature value returned by the provider.')
    content_hash_at_sign = models.CharField(
        max_length=64,
        help_text='Must match agreement.content_hash at time of signing.',
    )
    signed_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=512, blank=True)
    is_valid = models.BooleanField(default=True)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['signed_at']
        verbose_name = 'Agreement signature'
        verbose_name_plural = 'Agreement signatures'
        constraints = [
            models.UniqueConstraint(
                fields=['agreement', 'role'],
                condition=models.Q(is_valid=True, guarantor__isnull=True),
                name='loans_unique_valid_signature_per_role',
            ),
            models.UniqueConstraint(
                fields=['agreement', 'guarantor'],
                condition=models.Q(is_valid=True, guarantor__isnull=False),
                name='loans_unique_valid_signature_per_guarantor',
            ),
        ]

    def __str__(self):
        return f'{self.get_role_display()} — {self.signer_name} @ {self.signed_at}'


class LoanAgreementRemoteChallenge(models.Model):
    """One-time remote OTP challenge for agreement signing outside the branch pad."""

    agreement = models.ForeignKey(
        LoanAgreement,
        on_delete=models.CASCADE,
        related_name='remote_challenges',
    )
    role = models.CharField(max_length=24, choices=LoanAgreementSignature.ROLE_CHOICES, db_index=True)
    guarantor = models.ForeignKey(
        'LoanGuarantor', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    otp_hash = models.CharField(max_length=128)
    signer_name = models.CharField(max_length=255)
    signer_phone = models.CharField(max_length=30)
    signer_id_number = models.CharField(max_length=80, blank=True)
    content_hash = models.CharField(max_length=64, help_text='Agreement content hash when OTP was issued.')
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='agreement_remote_challenges',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    request_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Remote OTP {self.role} · {self.token[:8]}…'


class CbsBookingAttempt(models.Model):
    """Append-only log of CBS / Temenos disbursement booking attempts (mock or live)."""

    STATUS_MOCK = 'mock'
    STATUS_BOOKED = 'booked'
    STATUS_FAILED = 'failed'
    STATUS_SKIPPED = 'skipped'
    STATUS_CHOICES = [
        (STATUS_MOCK, 'Mock booked'),
        (STATUS_BOOKED, 'Booked in CBS'),
        (STATUS_FAILED, 'Failed'),
        (STATUS_SKIPPED, 'Skipped'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='cbs_booking_attempts',
    )
    attempted_at = models.DateTimeField(auto_now_add=True, db_index=True)
    attempted_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cbs_booking_attempts',
    )
    provider = models.CharField(max_length=40, blank=True, default='')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, db_index=True)
    booking_ref = models.CharField(max_length=120, blank=True, default='')
    loan_account = models.CharField(max_length=120, blank=True, default='')
    message = models.TextField(blank=True, default='')
    idempotency_key = models.CharField(
        max_length=80,
        blank=True,
        default='',
        db_index=True,
        help_text='Typically loan_request_id — used to detect duplicate booking attempts.',
    )
    request_payload = models.JSONField(blank=True, default=dict)
    response_raw = models.JSONField(blank=True, default=dict)

    class Meta:
        ordering = ['-attempted_at']
        verbose_name = 'CBS booking attempt'
        verbose_name_plural = 'CBS booking attempts'

    def __str__(self):
        return f'{self.loan_request_id} · {self.status} · {self.booking_ref or "—"}'


class StaffDelegation(models.Model):
    """Temporary authority: principal proposes a delegate; admin approves before it is live."""

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_REVOKED = 'revoked'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending approval'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_REVOKED, 'Revoked'),
    ]

    principal = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='delegations_given',
        help_text='User whose authority is granted.',
    )
    delegate = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='delegations_received',
        help_text='Proposed / signed user who may act with principal authority.',
    )
    scopes = models.JSONField(
        default=list,
        help_text='List of scope keys: committee_vote, cooperative_intake, appraisal, …',
    )
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField(db_index=True)
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    is_active = models.BooleanField(
        default=False,
        db_index=True,
        help_text='True only while approved and not revoked (authority gate also checks dates).',
    )
    reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delegations_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delegations_reviewed',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=255, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delegations_revoked',
    )

    class Meta:
        ordering = ['-starts_at']
        verbose_name = 'Staff delegation'
        verbose_name_plural = 'Staff delegations'
        indexes = [
            models.Index(fields=['delegate', 'status', 'is_active', 'starts_at', 'ends_at']),
            models.Index(fields=['principal', 'status', 'is_active']),
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self):
        return (
            f'{self.principal_id} → {self.delegate_id} '
            f'[{self.status}] ({", ".join(self.scopes or [])})'
        )

    def is_currently_active(self) -> bool:
        now = timezone.now()
        return bool(
            self.status == self.STATUS_APPROVED
            and self.is_active
            and self.revoked_at is None
            and self.starts_at <= now <= self.ends_at
        )

    def scope_labels(self) -> list:
        from loans.delegation import SCOPE_CHOICES
        labels = dict(SCOPE_CHOICES)
        return [labels.get(s, s) for s in (self.scopes or [])]

    @property
    def status_label(self) -> str:
        return dict(self.STATUS_CHOICES).get(self.status, self.status)


class DelegationActionLog(models.Model):
    """Audit when a delegate uses principal authority."""

    delegation = models.ForeignKey(
        StaffDelegation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='action_logs',
    )
    actor = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='delegation_actions_as_actor',
    )
    principal = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='delegation_actions_as_principal',
    )
    action = models.CharField(max_length=64, db_index=True)
    loan_request = models.ForeignKey(
        'LoanRequest',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delegation_actions',
    )
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.action} by {self.actor_id} as {self.principal_id}'


class LoanDisbursementTranche(models.Model):
    """Optional additional drawdowns after committee approval. Schedule stays on full amount."""

    STATUS_PENDING = 'pending'
    STATUS_DISBURSED = 'disbursed'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_DISBURSED, 'Disbursed'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest, on_delete=models.CASCADE, related_name='disbursement_tranches',
    )
    sequence = models.PositiveSmallIntegerField(default=1)
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    note = models.CharField(max_length=400, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    disbursed_at = models.DateTimeField(null=True, blank=True)
    disbursed_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='tranches_disbursed',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['loan_request', 'sequence', 'id']
        unique_together = [('loan_request', 'sequence')]

    def __str__(self):
        return f'Tranche {self.sequence} {self.loan_request.loan_request_id} {self.amount}'


class LoanMonitoringVisit(models.Model):
    """Post-disbursement follow-up visit."""

    loan_request = models.ForeignKey(
        LoanRequest, on_delete=models.CASCADE, related_name='monitoring_visits',
    )
    visited_at = models.DateField()
    notes = models.TextField()
    gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    problems_found = models.BooleanField(default=False, help_text='The visit found problems with the business or customer.')
    problem_note = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='monitoring_visits_recorded',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-visited_at', '-id']

    def __str__(self):
        return f'Visit {self.loan_request.loan_request_id} {self.visited_at}'


class LoanCollectionAction(models.Model):
    """Collections case-file action (reminder, demand, visit, legal). Money posting stays in CBS."""

    KIND_REMINDER = 'reminder'
    KIND_CALL = 'call'
    KIND_DEMAND = 'demand'
    KIND_VISIT = 'visit'
    KIND_BM_REVIEW = 'bm_review'
    KIND_LEGAL = 'legal_referral'
    KIND_CHOICES = [
        (KIND_CALL, 'Phone call'),
        (KIND_REMINDER, 'Reminder'),
        (KIND_DEMAND, 'Demand notice'),
        (KIND_VISIT, 'Collection visit'),
        (KIND_BM_REVIEW, 'Branch Manager review'),
        (KIND_LEGAL, 'Legal referral'),
    ]
    RESULT_REACHED = 'reached'
    RESULT_NOT_REACHED = 'not_reached'
    RESULT_PROMISED = 'promised'
    RESULT_REFUSED = 'refused'
    RESULT_CHOICES = [
        (RESULT_REACHED, 'Reached'),
        (RESULT_NOT_REACHED, 'Not reached'),
        (RESULT_PROMISED, 'Promised to pay'),
        (RESULT_REFUSED, 'Refused'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest, on_delete=models.CASCADE, related_name='collection_actions',
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, db_index=True)
    result = models.CharField(max_length=20, choices=RESULT_CHOICES, blank=True)
    notes = models.TextField()
    stage = models.CharField(max_length=20, blank=True, help_text='Collections stage when recorded.')
    gps_lat = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_lon = models.DecimalField(max_digits=12, decimal_places=8, null=True, blank=True)
    gps_accuracy_m = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    recorded_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='collection_actions_recorded',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.kind} {self.loan_request.loan_request_id}'


class LoanArrearsEvent(models.Model):
    """Each change of a loan's arrears status, kept so repayment history can be studied (worst status ever)."""

    loan_request = models.ForeignKey(
        LoanRequest, on_delete=models.CASCADE, related_name='arrears_events',
    )
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20, db_index=True)
    source = models.CharField(max_length=20, default='collections', help_text='collections / cbs_sync / import')
    changed_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    changed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-changed_at']
        verbose_name = 'Arrears status change'

    def __str__(self):
        return f'{self.loan_request_id}: {self.from_status or "—"} → {self.to_status}'


class CompliancePolicy(models.Model):
    """Singleton: fraud / AML case engine thresholds and gates."""

    compliance_engine_enabled = models.BooleanField(
        default=True,
        help_text='Master switch for auto-opening compliance cases and desk.',
    )
    anomaly_score_threshold = models.PositiveSmallIntegerField(
        default=60,
        help_text='Open AML case when transaction anomaly score ≥ this (0–100).',
    )
    anomaly_score_warn = models.PositiveSmallIntegerField(
        default=40,
        help_text='Surface warning in banking metrics below case threshold.',
    )
    auto_open_document_duplicate = models.BooleanField(
        default=True,
        help_text='Open fraud case when document SHA matches another loan file.',
    )
    auto_open_document_suspicious = models.BooleanField(
        default=True,
        help_text='Open fraud case when officer marks document suspicious.',
    )
    auto_open_banking_anomaly = models.BooleanField(
        default=True,
        help_text='Open AML case when banking anomaly score exceeds threshold.',
    )
    auto_open_sanctions_hit = models.BooleanField(
        default=True,
        help_text='Open sanctions case when name / customer number hits a sanctions list.',
    )
    auto_open_pep_hit = models.BooleanField(
        default=True,
        help_text='Open sanctions/PEP case when subject matches a PEP list.',
    )
    require_compliance_clear_before_committee = models.BooleanField(
        default=True,
        help_text='Block committee submit while open fraud/AML cases block origination.',
    )
    require_compliance_clear_before_disbursement = models.BooleanField(
        default=True,
        help_text='Block disbursement while open cases block disbursement.',
    )

    class Meta:
        verbose_name = 'Compliance policy'
        verbose_name_plural = 'Compliance policy'

    def __str__(self):
        return 'Compliance policy'


class ComplianceCase(models.Model):
    """Fraud or AML investigation case tied to a loan file (or standalone alert)."""

    TYPE_FRAUD = 'fraud'
    TYPE_AML = 'aml'
    TYPE_SANCTIONS = 'sanctions'
    TYPE_CHOICES = [
        (TYPE_FRAUD, 'Fraud'),
        (TYPE_AML, 'AML / transaction monitoring'),
        (TYPE_SANCTIONS, 'Sanctions / PEP'),
    ]

    STATUS_OPEN = 'open'
    STATUS_INVESTIGATING = 'investigating'
    STATUS_ESCALATED = 'escalated'
    STATUS_CLOSED = 'closed'
    STATUS_FALSE_POSITIVE = 'false_positive'
    STATUS_CHOICES = [
        (STATUS_OPEN, 'Open'),
        (STATUS_INVESTIGATING, 'Investigating'),
        (STATUS_ESCALATED, 'Escalated'),
        (STATUS_CLOSED, 'Closed — confirmed'),
        (STATUS_FALSE_POSITIVE, 'Closed — false positive'),
    ]

    SOURCE_DOCUMENT = 'document_auth'
    SOURCE_BANKING = 'banking_anomaly'
    SOURCE_MANUAL = 'manual'
    SOURCE_DIGITAL_APPLY = 'digital_apply'
    SOURCE_DISBURSEMENT = 'disbursement'
    SOURCE_NAME_SCREEN = 'name_screen'
    SOURCE_CHOICES = [
        (SOURCE_DOCUMENT, 'Document authentication'),
        (SOURCE_BANKING, 'Banking / transaction anomaly'),
        (SOURCE_MANUAL, 'Manual referral'),
        (SOURCE_DIGITAL_APPLY, 'Digital Apply'),
        (SOURCE_DISBURSEMENT, 'Disbursement'),
        (SOURCE_NAME_SCREEN, 'Sanctions / PEP screening'),
    ]

    PRIORITY_LOW = 'low'
    PRIORITY_MEDIUM = 'medium'
    PRIORITY_HIGH = 'high'
    PRIORITY_CRITICAL = 'critical'
    PRIORITY_CHOICES = [
        (PRIORITY_LOW, 'Low'),
        (PRIORITY_MEDIUM, 'Medium'),
        (PRIORITY_HIGH, 'High'),
        (PRIORITY_CRITICAL, 'Critical'),
    ]

    case_number = models.CharField(max_length=32, unique=True, db_index=True)
    case_type = models.CharField(max_length=16, choices=TYPE_CHOICES, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    priority = models.CharField(max_length=12, choices=PRIORITY_CHOICES, default=PRIORITY_MEDIUM, db_index=True)
    source = models.CharField(max_length=24, choices=SOURCE_CHOICES, db_index=True)
    summary = models.CharField(max_length=500)
    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='compliance_cases',
    )
    document = models.ForeignKey(
        'LoanRequestDocument',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='compliance_cases',
    )
    assigned_to = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='compliance_cases_assigned',
    )
    blocks_origination = models.BooleanField(default=True)
    blocks_disbursement = models.BooleanField(default=True)
    metadata = models.JSONField(default=dict, blank=True)
    opened_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='compliance_cases_opened',
    )
    opened_at = models.DateTimeField(auto_now_add=True, db_index=True)
    closed_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='compliance_cases_closed',
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-opened_at']
        indexes = [
            models.Index(fields=['status', 'priority']),
            models.Index(fields=['loan_request', 'status']),
        ]

    def __str__(self):
        return f'{self.case_number} ({self.get_case_type_display()})'

    @property
    def is_open(self) -> bool:
        return self.status in (
            self.STATUS_OPEN,
            self.STATUS_INVESTIGATING,
            self.STATUS_ESCALATED,
        )


class ComplianceCaseEvent(models.Model):
    """Append-only audit trail on a compliance case."""

    TYPE_OPENED = 'opened'
    TYPE_NOTE = 'note'
    TYPE_STATUS = 'status_change'
    TYPE_ASSIGNMENT = 'assignment'
    TYPE_ESCALATION = 'escalation'
    TYPE_EVIDENCE = 'evidence'
    TYPE_CHOICES = [
        (TYPE_OPENED, 'Opened'),
        (TYPE_NOTE, 'Note'),
        (TYPE_STATUS, 'Status change'),
        (TYPE_ASSIGNMENT, 'Assignment'),
        (TYPE_ESCALATION, 'Escalation'),
        (TYPE_EVIDENCE, 'Evidence'),
    ]

    case = models.ForeignKey(ComplianceCase, on_delete=models.CASCADE, related_name='events')
    event_type = models.CharField(max_length=20, choices=TYPE_CHOICES, db_index=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='compliance_case_events',
    )
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.case.case_number} · {self.event_type}'


class TransactionAnomalyAssessment(models.Model):
    """Persisted transaction-fraud score each time banking behavior is refreshed."""

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='transaction_anomaly_assessments',
    )
    appraisal = models.ForeignKey(
        LoanAppraisal,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transaction_anomaly_assessments',
    )
    score = models.PositiveSmallIntegerField(default=0)
    risk_band = models.CharField(max_length=16, default='low', db_index=True)
    signals = models.JSONField(default=list, blank=True)
    provider = models.CharField(max_length=24, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    computed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-computed_at']

    def __str__(self):
        return f'{self.loan_request.loan_request_id} score={self.score}'


class SanctionsScreeningResult(models.Model):
    """Persisted sanctions / PEP screen each time a subject is checked."""

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        related_name='sanctions_screenings',
    )
    hit = models.BooleanField(default=False, db_index=True)
    score = models.PositiveSmallIntegerField(default=0)
    match_types = models.JSONField(default=list, blank=True)
    matches = models.JSONField(default=list, blank=True)
    provider = models.CharField(max_length=24, blank=True)
    subject = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    compliance_case = models.ForeignKey(
        ComplianceCase,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sanctions_screenings',
    )
    screened_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-screened_at']

    def __str__(self):
        flag = 'HIT' if self.hit else 'clear'
        return f'{self.loan_request.loan_request_id} sanctions={flag}'



class ProcessingFeePayment(models.Model):
    """One Ado Pay attempt to collect a loan processing fee.

    Linked to a branch LoanRequest or a Digital Apply OnlineApplication (exactly one).
    """

    PROVIDER_ADOPAY = 'adopay'
    PROVIDER_CHOICES = [(PROVIDER_ADOPAY, 'Ado Pay')]

    METHOD_PUSH = 'push'
    METHOD_REFERENCE = 'reference'
    METHOD_CHOICES = [
        (METHOD_PUSH, 'Payment request to phone'),
        (METHOD_REFERENCE, 'Customer paid, reference entered'),
    ]

    STATUS_PENDING = 'pending'
    STATUS_PAID = 'paid'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_PAID, 'Paid'),
        (STATUS_FAILED, 'Failed'),
    ]

    loan_request = models.ForeignKey(
        LoanRequest,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='fee_payments',
    )
    online_application = models.ForeignKey(
        'applicant_portal.OnlineApplication',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='fee_payments',
    )
    provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES, default=PROVIDER_ADOPAY)
    method = models.CharField(max_length=20, choices=METHOD_CHOICES)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='ETB')
    phone_number = models.CharField(max_length=20, blank=True)
    tx_ref = models.CharField(max_length=64, unique=True)
    provider_reference = models.CharField(max_length=64, blank=True, db_index=True)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True,
    )
    message = models.CharField(max_length=255, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)
    is_mock = models.BooleanField(default=False)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            # One Ado Pay transaction can only pay one fee.
            models.UniqueConstraint(
                fields=['provider', 'provider_reference'],
                condition=models.Q(status='paid') & ~models.Q(provider_reference=''),
                name='loans_fee_payment_unique_paid_reference',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(loan_request__isnull=False, online_application__isnull=True)
                    | models.Q(loan_request__isnull=True, online_application__isnull=False)
                ),
                name='loans_fee_payment_one_target',
            ),
        ]

    def __str__(self):
        return f'{self.tx_ref} · {self.amount} {self.currency} · {self.status}'


GUARANTOR_RELATIONSHIP_CHOICES = [
    ('family', 'Family member'),
    ('spouse', 'Spouse'),
    ('friend', 'Friend / neighbour'),
    ('employer', 'Employer'),
    ('business', 'Business partner'),
    ('salary', 'Salaried guarantor (salary deduction)'),
    ('other', 'Other'),
]


class LoanGuarantor(models.Model):
    """A personal guarantor on a loan, captured at apply time or by staff."""

    SOURCE_DIGITAL_APPLY = 'digital_apply'
    SOURCE_STAFF = 'staff'
    SOURCE_CHOICES = [
        (SOURCE_DIGITAL_APPLY, 'Digital Apply'),
        (SOURCE_STAFF, 'Staff'),
    ]

    INCOME_SALARY = 'salary'
    INCOME_SOURCE_CHOICES = [
        (INCOME_SALARY, 'Salary'),
        ('business', 'Own business / trade'),
        ('farming', 'Farming / livestock'),
        ('pension', 'Pension'),
        ('rent', 'Rental income'),
        ('other', 'Other'),
    ]
    MARRIED = 'married'
    MARITAL_CHOICES = [
        ('single', 'Single'),
        (MARRIED, 'Married'),
        ('divorced', 'Divorced'),
        ('widowed', 'Widowed'),
    ]

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='guarantors')
    full_name = models.CharField(max_length=255)
    full_name_en = models.CharField('Name in English letters', max_length=255, blank=True)
    phone_number = models.CharField(max_length=30)
    relationship = models.CharField(max_length=20, choices=GUARANTOR_RELATIONSHIP_CHOICES, default='other')
    id_number = models.CharField('ID number', max_length=80, blank=True,
                                 help_text='Fayda FIN, kebele ID or passport number.')
    customer_number = models.CharField('DECSI customer no.', max_length=50, blank=True)
    address = models.CharField(max_length=255, blank=True)
    monthly_income_etb = models.DecimalField(
        'Monthly income (ETB)', max_digits=12, decimal_places=2, null=True, blank=True,
    )
    guaranteed_amount = models.DecimalField(
        'Amount guaranteed (ETB)', max_digits=14, decimal_places=2, null=True, blank=True,
        help_text='Blank = the loan amount shared equally between the guarantors.',
    )

    # Identity: Fayda (verified by OTP to the guarantor's phone) and T24.
    fayda_fin = models.CharField('Fayda FIN', max_length=16, blank=True, db_index=True)
    fayda_verified_at = models.DateTimeField(null=True, blank=True)
    fayda_name = models.CharField(max_length=255, blank=True)
    fayda_provider = models.CharField(max_length=30, blank=True)
    cbs_checked_at = models.DateTimeField('T24 checked', null=True, blank=True)
    cbs_name = models.CharField('Name in T24', max_length=255, blank=True)
    cbs_total_outstanding = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    cbs_npl_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    cbs_active_loans = models.PositiveIntegerField(null=True, blank=True)
    cbs_provider = models.CharField(max_length=30, blank=True)

    # Capacity
    income_source = models.CharField(max_length=20, choices=INCOME_SOURCE_CHOICES, blank=True)
    employer_or_business = models.CharField('Employer or business', max_length=255, blank=True)
    income_evidence = models.CharField(
        'Income evidence', max_length=255, blank=True,
        help_text='What the income was checked against, e.g. "Pay slip Nov 2026, Mekelle University".',
    )
    income_verified_at = models.DateTimeField(null=True, blank=True)
    income_verified_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    # Spouse consent
    marital_status = models.CharField(max_length=10, choices=MARITAL_CHOICES, blank=True)
    spouse_name = models.CharField(max_length=255, blank=True)
    spouse_consent_at = models.DateTimeField(null=True, blank=True)
    spouse_consent_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    guarantee_document = models.FileField(
        upload_to='guarantor_docs/%Y/%m/', blank=True,
        help_text='Guarantor ID or signed guarantee letter.',
    )
    guarantee_document_name = models.CharField(max_length=255, blank=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_STAFF)
    added_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']
        indexes = [
            models.Index(fields=['customer_number'], name='loans_guarantor_cust_idx'),
            models.Index(fields=['phone_number'], name='loans_guarantor_phone_idx'),
        ]

    def __str__(self):
        return f'{self.full_name} (guarantor, {self.loan_request.loan_request_id})'

    @property
    def full_name_display(self) -> str:
        from loans.name_latin import with_english

        return with_english(self.full_name, self.full_name_en)

    @property
    def is_salaried(self) -> bool:
        return self.income_source == self.INCOME_SALARY or self.relationship == 'salary'


# ---------- CBS loan file import (loans/cbs_import.py) ----------

def default_cbs_column_map():
    return {}


class CbsImportSettings(models.Model):
    """Single row: how DECSI's CBS loan export is read."""

    column_map = models.JSONField(
        default=default_cbs_column_map, blank=True,
        help_text='Our field → the column name in DECSI’s export (blank = our template name).',
    )
    stale_after_days = models.PositiveSmallIntegerField(
        default=3, help_text='Warn when the newest applied CBS figures are older than this many days.',
    )
    alert_on_worse_arrears = models.BooleanField(
        default=True, help_text='Notify the officer and Branch Manager when a loan’s arrears get worse.',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'CBS import settings'
        verbose_name_plural = 'CBS import settings'

    def __str__(self):
        return 'CBS import settings'


class CbsImportBatch(models.Model):
    """One CBS loan file: previewed, then applied (or discarded)."""

    STATUS_PREVIEW = 'preview'
    STATUS_APPLIED = 'applied'
    STATUS_DISCARDED = 'discarded'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = [
        (STATUS_PREVIEW, 'Checked, not applied'),
        (STATUS_APPLIED, 'Applied'),
        (STATUS_DISCARDED, 'Discarded'),
        (STATUS_FAILED, 'Could not be read'),
    ]
    SOURCE_UPLOAD = 'upload'
    SOURCE_FOLDER = 'folder'
    SOURCE_CHOICES = [(SOURCE_UPLOAD, 'Uploaded'), (SOURCE_FOLDER, 'Import folder')]

    file = models.FileField(upload_to='cbs_imports/%Y/%m/')
    original_name = models.CharField(max_length=255)
    file_sha256 = models.CharField(max_length=64, db_index=True)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=SOURCE_UPLOAD)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PREVIEW, db_index=True)
    as_of_date = models.DateField(null=True, blank=True)
    rows = models.JSONField(default=list, blank=True, help_text='Rows read from the file (normalised).')
    preview = models.JSONField(default=dict, blank=True, help_text='What applying would change.')
    summary = models.JSONField(default=dict, blank=True, help_text='What applying changed.')
    error = models.TextField(blank=True)
    uploaded_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    uploaded_at = models.DateTimeField(default=timezone.now)
    applied_by = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-uploaded_at', '-id']

    def __str__(self):
        return f'CBS file {self.original_name} ({self.status})'


class CbsLoanSnapshot(models.Model):
    """A loan's figures in one applied CBS file (history)."""

    batch = models.ForeignKey(CbsImportBatch, on_delete=models.CASCADE, related_name='snapshots')
    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='cbs_snapshots')
    account_number = models.CharField(max_length=120)
    as_of_date = models.DateField()
    principal_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    interest_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    total_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    days_past_due = models.PositiveIntegerField(null=True, blank=True)
    overdue_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    last_payment_date = models.DateField(null=True, blank=True)
    last_payment_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    cbs_status = models.CharField(max_length=20, blank=True)
    closed_on = models.DateField(null=True, blank=True)
    reference = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-as_of_date', '-id']
        indexes = [models.Index(fields=['loan_request', 'as_of_date'])]

    def __str__(self):
        return f'{self.account_number} {self.as_of_date}'


class CbsLoanPosition(models.Model):
    """A loan's latest CBS figures (copied from its newest snapshot) and what they mean here."""

    STATUS_ACTIVE = 'active'
    STATUS_CLOSED = 'closed'
    STATUS_WRITTEN_OFF = 'written_off'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, 'Active'),
        (STATUS_CLOSED, 'Closed'),
        (STATUS_WRITTEN_OFF, 'Written off'),
    ]

    loan_request = models.OneToOneField(LoanRequest, on_delete=models.CASCADE, related_name='cbs_position')
    snapshot = models.ForeignKey(CbsLoanSnapshot, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    as_of_date = models.DateField()
    principal_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    total_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    days_past_due = models.PositiveIntegerField(null=True, blank=True)
    overdue_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    last_payment_date = models.DateField(null=True, blank=True)
    last_payment_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    cbs_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    closed_on = models.DateField(null=True, blank=True)
    reference = models.CharField(max_length=120, blank=True)
    repaid_pending = models.BooleanField(
        default=False, db_index=True,
        help_text='CBS shows the loan closed; Finance has not confirmed it as repaid yet.',
    )
    mismatches = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'CBS loan position'

    def __str__(self):
        return f'{self.loan_request_id} as of {self.as_of_date}'


# ---------- Collections follow-up (loans/collections_followup.py) ----------

DEFAULT_SMS_TEMPLATES = {
    'due_soon': {
        'en': 'Dear {name}, your DECSI loan payment of ETB {amount} is due on {date}. Thank you. {branch} {branch_phone}',
        'ti': 'ክቡር/ቲ {name}፡ ናይ DECSI ልቓሕ ክፍሊት ብር {amount} ብ {date} ይግባእ። የቐንየልና። {branch} {branch_phone}',
    },
    'overdue': {
        'en': 'Dear {name}, your DECSI loan is {days} days overdue. ETB {amount} is unpaid. Please pay at {branch} or call {branch_phone}.',
        'ti': 'ክቡር/ቲ {name}፡ ናይ DECSI ልቓሕኩም {days} መዓልቲ ደንጒዩ ኣሎ። ብር {amount} ኣይተኸፍለን። በጃኹም ኣብ {branch} ክፈሉ ወይ {branch_phone} ደውሉ።',
    },
    'promise_thanks': {
        'en': 'Dear {name}, thank you. We noted your promise to pay ETB {amount} by {date}. DECSI {branch}',
        'ti': 'ክቡር/ቲ {name}፡ የቐንየልና። ብር {amount} ክሳብ {date} ክትከፍሉ ዝኣተኽምዎ ቃል መዝጊብና። DECSI {branch}',
    },
    'repeat_invite': {
        'en': 'Dear {name}, thank you for repaying well. You may qualify for a new DECSI loan of up to ETB {amount}. Visit {branch} or call {branch_phone}.',
        'ti': 'ክቡር/ቲ {name}፡ ልቓሕኩም ብጽቡቕ ስለ ዝኸፈልኩም የቐንየልና። ክሳብ ብር {amount} ሓድሽ ልቓሕ ካብ DECSI ክትረኽቡ ትኽእሉ ኢኹም። ናብ {branch} ምጹ ወይ {branch_phone} ደውሉ።',
    },
    'promise_reminder': {
        'en': 'Dear {name}, reminder: you promised to pay ETB {amount} tomorrow ({date}). DECSI {branch} {branch_phone}',
        'ti': 'ክቡር/ቲ {name}፡ መዘኻኸሪ፡ ጽባሕ ({date}) ብር {amount} ክትከፍሉ ቃል ኣቲኹም ኢኹም። DECSI {branch} {branch_phone}',
    },
    'guarantor_arrears': {
        'en': 'Dear {name}, the DECSI loan of {borrower} that you guaranteed is {days} days overdue. '
              'ETB {amount} is unpaid. Please contact {branch} on {branch_phone}.',
        'ti': 'ክቡር/ቲ {name}፡ ዋሕስ ዝኾንኩምሉ ናይ {borrower} ልቓሕ DECSI {days} መዓልቲ ደንጒዩ ኣሎ። '
              'ብር {amount} ኣይተኸፍለን። በጃኹም ናብ {branch} {branch_phone} ደውሉ።',
    },
}


def default_sms_templates():
    import copy
    return copy.deepcopy(DEFAULT_SMS_TEMPLATES)


DEFAULT_DEMAND_LETTER = (
    'Our records show that your loan is {days} days overdue and ETB {amount} remains unpaid. '
    'You are kindly requested to pay the overdue amount at the {branch} by {pay_by}. '
    'If you are unable to pay, please come to the branch to discuss your situation before that date. '
    'If the amount is not paid, DECSI will take further steps under the loan and collateral agreements.'
)


class CollectionsPolicy(models.Model):
    """Single row: collections stages, deadlines, promises and reminder SMS."""

    reminder_max_days = models.PositiveSmallIntegerField(default=30, help_text='Reminder stage: 1 to this many days past due.')
    demand_max_days = models.PositiveSmallIntegerField(default=60, help_text='Demand stage: up to this many days past due.')
    escalated_max_days = models.PositiveSmallIntegerField(default=90, help_text='Escalated to Branch Manager: up to this many days; after that, Recovery.')
    reminder_action_days = models.PositiveSmallIntegerField(default=3, help_text='Days to make a call or send an SMS.')
    demand_action_days = models.PositiveSmallIntegerField(default=7, help_text='Days to issue a demand notice and visit.')
    escalated_action_days = models.PositiveSmallIntegerField(default=7, help_text='Days for a Branch Manager visit or review.')
    recovery_action_days = models.PositiveSmallIntegerField(default=14, help_text='Days to decide: workout, legal referral or write-off request.')
    promise_tolerance_percent = models.PositiveSmallIntegerField(default=10, help_text='A payment this much below the promise still counts as kept.')
    broken_promises_flag = models.PositiveSmallIntegerField(default=2, help_text='Flag the loan to the Branch Manager after this many broken promises.')
    demand_pay_days = models.PositiveSmallIntegerField(default=10, help_text='Pay-by date on the demand notice: this many days after printing.')
    demand_letter_text = models.TextField(default=DEFAULT_DEMAND_LETTER, help_text='Placeholders: {name} {days} {amount} {branch} {pay_by} {loan}')
    sms_enabled = models.BooleanField(default=True)
    sms_days_before_due = models.PositiveSmallIntegerField(default=3)
    sms_quiet_start_hour = models.PositiveSmallIntegerField(default=8, help_text='No SMS before this hour.')
    sms_quiet_end_hour = models.PositiveSmallIntegerField(default=19, help_text='No SMS from this hour.')
    sms_default_language = models.CharField(max_length=5, default='ti', choices=[('ti', 'ትግርኛ'), ('en', 'English')])
    sms_templates = models.JSONField(default=default_sms_templates, blank=True)
    sms_contact_phone = models.CharField(max_length=30, blank=True, help_text='Phone shown in SMS as {branch_phone}.')
    guarantor_sms_enabled = models.BooleanField(default=True, help_text='Tell guarantors by SMS when the loan falls into arrears.')
    guarantor_sms_after_days = models.PositiveSmallIntegerField(
        default=30, help_text='Days past due before guarantors are told (once each time the loan falls overdue).')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Collections policy'
        verbose_name_plural = 'Collections policy'

    def __str__(self):
        return 'Collections policy'


class LoanCollectionCase(models.Model):
    """A disbursed loan's collections stage, required action and deadline (refreshed from CBS figures)."""

    STAGE_CURRENT = 'current'
    STAGE_REMINDER = 'reminder'
    STAGE_DEMAND = 'demand'
    STAGE_ESCALATED = 'escalated'
    STAGE_RECOVERY = 'recovery'
    STAGE_CHOICES = [
        (STAGE_CURRENT, 'Current'),
        (STAGE_REMINDER, 'Reminder'),
        (STAGE_DEMAND, 'Demand'),
        (STAGE_ESCALATED, 'Escalated to Branch Manager'),
        (STAGE_RECOVERY, 'Recovery'),
    ]
    STAGE_RANK = {STAGE_CURRENT: 0, STAGE_REMINDER: 1, STAGE_DEMAND: 2, STAGE_ESCALATED: 3, STAGE_RECOVERY: 4}

    loan_request = models.OneToOneField(LoanRequest, on_delete=models.CASCADE, related_name='collection_case')
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default=STAGE_CURRENT, db_index=True)
    stage_since = models.DateField(null=True, blank=True)
    days_past_due = models.PositiveIntegerField(null=True, blank=True)
    worse_on = models.DateField(null=True, blank=True, db_index=True, help_text='Day the loan fell overdue or moved to a worse stage.')
    action_due_by = models.DateField(null=True, blank=True)
    action_done = models.BooleanField(default=False)
    action_late = models.BooleanField(default=False, db_index=True)
    paused_by_promise = models.BooleanField(default=False)
    broken_promises = models.PositiveSmallIntegerField(default=0)
    flagged = models.BooleanField(default=False, db_index=True, help_text='Too many broken promises: Branch Manager to follow up.')
    sms_off = models.BooleanField(default=False)
    sms_off_reason = models.CharField(max_length=200, blank=True)
    late_alerted_on = models.DateField(null=True, blank=True)
    overdue_since = models.DateField(null=True, blank=True,
                                     help_text='First day of this arrears episode; cleared when the loan is current again.')
    guarantors_notified_on = models.DateField(null=True, blank=True,
                                              help_text='Day guarantors were told about this arrears episode.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Loan collection case'

    def __str__(self):
        return f'{self.loan_request_id} {self.stage}'


class PromiseToPay(models.Model):
    STATUS_OPEN = 'open'
    STATUS_KEPT = 'kept'
    STATUS_BROKEN = 'broken'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_OPEN, 'Open'),
        (STATUS_KEPT, 'Kept'),
        (STATUS_BROKEN, 'Broken'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]
    CHANNEL_CALL = 'call'
    CHANNEL_VISIT = 'visit'
    CHANNEL_BRANCH = 'branch'
    CHANNEL_CHOICES = [(CHANNEL_CALL, 'Phone call'), (CHANNEL_VISIT, 'Visit'), (CHANNEL_BRANCH, 'At the branch')]

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='promises_to_pay')
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    promised_date = models.DateField()
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default=CHANNEL_CALL)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    made_on = models.DateField(default=timezone.localdate)
    made_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    checked_at = models.DateTimeField(null=True, blank=True)
    check_note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.loan_request_id} ETB {self.amount} by {self.promised_date} ({self.status})'


class CollectionSms(models.Model):
    """A reminder SMS to a borrower (sent, or only logged when no gateway is set)."""

    KIND_DUE_SOON = 'due_soon'
    KIND_OVERDUE = 'overdue'
    KIND_PROMISE_THANKS = 'promise_thanks'
    KIND_PROMISE_REMINDER = 'promise_reminder'
    KIND_REPEAT_INVITE = 'repeat_invite'
    KIND_GUARANTOR_ARREARS = 'guarantor_arrears'
    KIND_CHOICES = [
        (KIND_DUE_SOON, 'Payment due soon'),
        (KIND_OVERDUE, 'Overdue'),
        (KIND_PROMISE_THANKS, 'Promise noted'),
        (KIND_PROMISE_REMINDER, 'Promise reminder'),
        (KIND_REPEAT_INVITE, 'Repeat loan invitation'),
        (KIND_GUARANTOR_ARREARS, 'Guarantor: loan in arrears'),
    ]

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='collection_sms')
    guarantor = models.ForeignKey('LoanGuarantor', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='collection_sms', help_text='Set when the SMS went to a guarantor.')
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    key = models.CharField(max_length=120, unique=True, help_text='One message per event.')
    phone = models.CharField(max_length=30)
    language = models.CharField(max_length=5, default='en')
    body = models.TextField()
    sent = models.BooleanField(default=False, help_text='False = no gateway / gateway refused (kept in the message log).')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.kind} → {self.phone}'


# ---------- Repeat loans for good payers (loans/repeat_loans.py) ----------

class RepeatLoanPolicy(models.Model):
    """Single row: who qualifies for a repeat loan, the suggested amount and the fast track."""

    enabled = models.BooleanField(default=True)
    allow_running_loans = models.BooleanField(
        default=True, help_text='A loan still running qualifies once this share of its term has passed (top-up / next cycle).',
    )
    running_min_term_percent = models.PositiveSmallIntegerField(default=75)
    max_days_past_due = models.PositiveSmallIntegerField(default=30, help_text='Never more than this many days past due.')
    excellent_max_days_past_due = models.PositiveSmallIntegerField(default=7, help_text='Excellent tier: never more than this.')
    max_broken_promises = models.PositiveSmallIntegerField(default=0)
    growth_excellent_percent = models.PositiveSmallIntegerField(default=30)
    growth_good_percent = models.PositiveSmallIntegerField(default=15)
    round_to = models.PositiveIntegerField(default=1000, help_text='Round the suggested amount down to this many ETB.')
    fast_track_limit_excellent = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('150000'))
    fast_track_limit_good = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('80000'))
    invitations_enabled = models.BooleanField(
        default=False, help_text='Send one SMS invitation per customer per cycle (collections SMS settings and limits apply).',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Repeat loan policy'
        verbose_name_plural = 'Repeat loan policy'

    def __str__(self):
        return 'Repeat loan policy'


class RepeatLoanEligibility(models.Model):
    """A disbursed loan checked for a repeat loan (refreshed hourly and after each CBS file)."""

    TIER_EXCELLENT = 'excellent'
    TIER_GOOD = 'good'
    TIER_CHOICES = [(TIER_EXCELLENT, 'Excellent'), (TIER_GOOD, 'Good')]
    BASIS_REPAID = 'repaid'
    BASIS_RUNNING = 'running'
    BASIS_CHOICES = [(BASIS_REPAID, 'Fully repaid'), (BASIS_RUNNING, 'Running, past the term share')]

    loan_request = models.OneToOneField(LoanRequest, on_delete=models.CASCADE, related_name='repeat_eligibility')
    eligible = models.BooleanField(default=False, db_index=True)
    tier = models.CharField(max_length=12, choices=TIER_CHOICES, blank=True)
    basis = models.CharField(max_length=10, choices=BASIS_CHOICES, blank=True)
    rules = models.JSONField(default=list, blank=True, help_text='[{rule, ok, detail}]')
    worst_days_past_due = models.PositiveIntegerField(null=True, blank=True)
    base_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    suggested_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    caps = models.JSONField(default=dict, blank=True)
    eligible_since = models.DateField(null=True, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    contacted_at = models.DateTimeField(null=True, blank=True)
    contacted_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    contact_note = models.CharField(max_length=255, blank=True)
    invited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Repeat loan eligibility'
        verbose_name_plural = 'Repeat loan eligibility'

    def __str__(self):
        return f'{self.loan_request_id} eligible={self.eligible}'


# ---------------------------------------------------------------- loan classification and provisioning

CLASS_PASS = 'pass'
CLASS_SPECIAL = 'special_mention'
CLASS_SUBSTANDARD = 'substandard'
CLASS_DOUBTFUL = 'doubtful'
CLASS_LOSS = 'loss'
LOAN_CLASS_CHOICES = [
    (CLASS_PASS, 'Pass'),
    (CLASS_SPECIAL, 'Special Mention'),
    (CLASS_SUBSTANDARD, 'Substandard'),
    (CLASS_DOUBTFUL, 'Doubtful'),
    (CLASS_LOSS, 'Loss'),
]
LOAN_CLASS_ORDER = [c for c, _ in LOAN_CLASS_CHOICES]


class ProvisionPolicy(models.Model):
    """Days-past-due bands and provision rates (Settings → Provisioning policy). One row."""

    BALANCE_TOTAL = 'total'
    BALANCE_PRINCIPAL = 'principal'
    BALANCE_CHOICES = [(BALANCE_TOTAL, 'Total outstanding'), (BALANCE_PRINCIPAL, 'Principal outstanding')]

    special_from_days = models.PositiveIntegerField(default=30)
    substandard_from_days = models.PositiveIntegerField(default=90)
    doubtful_from_days = models.PositiveIntegerField(default=180)
    loss_from_days = models.PositiveIntegerField(default=360)
    pass_rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('1'))
    special_rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('3'))
    substandard_rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('20'))
    doubtful_rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('50'))
    loss_rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('100'))
    restructured_floor = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES, default=CLASS_SUBSTANDARD)
    restructured_watch_months = models.PositiveIntegerField(
        default=6, help_text='A rescheduled loan keeps at least the floor class until current this many months.')
    collateral_offset_enabled = models.BooleanField(default=False)
    collateral_offset_percent = models.PositiveIntegerField(
        default=50, help_text='Share of the latest collateral value subtracted before the rate (not for Loss).')
    balance_basis = models.CharField(max_length=12, choices=BALANCE_CHOICES, default=BALANCE_TOTAL)
    auto_month_end_run = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = 'Provisioning policy'
        verbose_name_plural = 'Provisioning policy'

    def __str__(self):
        return 'Provisioning policy'

    def rate_for(self, cls: str) -> Decimal:
        return {
            CLASS_PASS: self.pass_rate, CLASS_SPECIAL: self.special_rate, CLASS_SUBSTANDARD: self.substandard_rate,
            CLASS_DOUBTFUL: self.doubtful_rate, CLASS_LOSS: self.loss_rate,
        }.get(cls, self.pass_rate)

    def class_for_days(self, days: int) -> str:
        days = int(days or 0)
        if days >= self.loss_from_days:
            return CLASS_LOSS
        if days >= self.doubtful_from_days:
            return CLASS_DOUBTFUL
        if days >= self.substandard_from_days:
            return CLASS_SUBSTANDARD
        if days >= self.special_from_days:
            return CLASS_SPECIAL
        return CLASS_PASS


class LoanClassification(models.Model):
    """Today's class and provision of one disbursed loan, refreshed daily."""

    SOURCE_CBS = 'cbs'
    SOURCE_HUB = 'hub'
    SOURCE_CHOICES = [(SOURCE_CBS, 'CBS file'), (SOURCE_HUB, 'Loan Hub arrears record (no CBS figures)')]

    loan_request = models.OneToOneField(LoanRequest, on_delete=models.CASCADE, related_name='classification')
    loan_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES, default=CLASS_PASS, db_index=True)
    days_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES, default=CLASS_PASS)
    reason = models.CharField(max_length=255, blank=True)
    days_past_due = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=6, choices=SOURCE_CHOICES, default=SOURCE_HUB)
    balance = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    collateral_offset = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0'))
    provision = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    written_off = models.BooleanField(default=False, db_index=True)
    current_since = models.DateField(null=True, blank=True, help_text='First day of the current run with no days past due.')
    watch_until = models.DateField(null=True, blank=True)
    watch_cleared_on = models.DateField(null=True, blank=True, help_text='Restructure watch period passed on this day.')
    worst_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES, default=CLASS_PASS)
    manual_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES, blank=True)
    manual_reason = models.CharField(max_length=255, blank=True)
    manual_review_on = models.DateField(null=True, blank=True)
    manual_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    manual_at = models.DateTimeField(null=True, blank=True)
    as_of_date = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Loan classification'

    def __str__(self):
        return f'{self.loan_request_id} {self.loan_class}'

    @property
    def rank(self) -> int:
        return LOAN_CLASS_ORDER.index(self.loan_class)

    @property
    def manual_review_due(self) -> bool:
        return bool(self.manual_class and self.manual_review_on and self.manual_review_on <= timezone.localdate())


class LoanClassEvent(models.Model):
    """A change of a loan's class (automatic or a manual downgrade)."""

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='class_events')
    on_date = models.DateField(db_index=True)
    from_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES, blank=True)
    to_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES)
    days_past_due = models.PositiveIntegerField(default=0)
    reason = models.CharField(max_length=255, blank=True)
    by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-on_date', '-id']

    def __str__(self):
        return f'{self.loan_request_id} {self.from_class}→{self.to_class} {self.on_date}'


class ProvisionDailyTotal(models.Model):
    """Total provision per day, by branch, for the daily change in the digest."""

    on_date = models.DateField(unique=True)
    total = models.DecimalField(max_digits=22, decimal_places=2, default=Decimal('0'))
    by_branch = models.JSONField(default=dict, blank=True, help_text='{branch_id: provision}')

    class Meta:
        ordering = ['-on_date']


class ProvisionRun(models.Model):
    """Month-end classification and provision, frozen once approved."""

    STATUS_DRAFT = 'draft'
    STATUS_APPROVED = 'approved'
    STATUS_CHOICES = [(STATUS_DRAFT, 'Draft, waiting for approval'), (STATUS_APPROVED, 'Approved and locked')]

    period_end = models.DateField(unique=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    policy = models.JSONField(default=dict, blank=True, help_text='Bands and rates used')
    totals = models.JSONField(default=dict, blank=True)
    movement = models.JSONField(default=dict, blank=True)
    cbs_as_of = models.DateField(null=True, blank=True)
    previous = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    computed_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    note = models.TextField(blank=True)

    class Meta:
        ordering = ['-period_end']

    def __str__(self):
        return f'Provision run {self.period_end} ({self.status})'

    @property
    def is_locked(self) -> bool:
        return self.status == self.STATUS_APPROVED


class ProvisionRunLine(models.Model):
    run = models.ForeignKey(ProvisionRun, on_delete=models.CASCADE, related_name='lines')
    loan_request = models.ForeignKey(LoanRequest, on_delete=models.SET_NULL, null=True, related_name='+')
    loan_ref = models.CharField(max_length=40)
    applicant_name = models.CharField(max_length=255, blank=True)
    branch = models.ForeignKey(Branch, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    branch_name = models.CharField(max_length=120, blank=True)
    category = models.ForeignKey(LoanCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    category_name = models.CharField(max_length=120, blank=True)
    loan_class = models.CharField(max_length=20, choices=LOAN_CLASS_CHOICES)
    days_past_due = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=6, blank=True)
    balance = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    collateral_offset = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    rate = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0'))
    provision = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    written_off = models.BooleanField(default=False)
    reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['loan_ref']
        indexes = [models.Index(fields=['run', 'loan_class'])]



# ---------------------------------------------------------------- early warning

EW_BAND_NONE = ''
EW_BAND_WATCH = 'watch'
EW_BAND_CONCERN = 'concern'
EW_BAND_HIGH = 'high'
EW_BAND_CHOICES = [
    (EW_BAND_NONE, 'No warning'),
    (EW_BAND_WATCH, 'Watch'),
    (EW_BAND_CONCERN, 'Concern'),
    (EW_BAND_HIGH, 'High'),
]
EW_BAND_ORDER = [EW_BAND_NONE, EW_BAND_WATCH, EW_BAND_CONCERN, EW_BAND_HIGH]


def _ew_default_points():
    return {
        'short_payment': 25, 'later_payments': 15, 'no_payment_since_due': 20, 'recent_late': 15,
        'visit_overdue': 10, 'visit_problems': 25, 'covenant_overdue': 15, 'collateral_down': 15,
        'broken_promise': 20, 'related_overdue': 25, 'peer_deterioration': 10,
    }


class EarlyWarningPolicy(models.Model):
    """Signal points, band limits and action deadlines (Settings → Early warning policy). One row."""

    enabled = models.BooleanField(default=True)
    points = models.JSONField(default=_ew_default_points, blank=True)
    watch_from = models.PositiveIntegerField(default=20)
    concern_from = models.PositiveIntegerField(default=40)
    high_from = models.PositiveIntegerField(default=60)
    short_payment_percent = models.PositiveIntegerField(default=80, help_text='Payment below this share of the instalment.')
    recent_late_days = models.PositiveIntegerField(default=90)
    visit_every_days = models.PositiveIntegerField(default=90)
    collateral_drop_percent = models.PositiveIntegerField(default=20)
    promise_months = models.PositiveIntegerField(default=6)
    related_days_past_due = models.PositiveIntegerField(default=30)
    peer_share_percent = models.PositiveIntegerField(default=10)
    peer_days = models.PositiveIntegerField(default=90)
    peer_min_loans = models.PositiveIntegerField(default=5)
    action_days_watch = models.PositiveIntegerField(default=7)
    action_days_concern = models.PositiveIntegerField(default=5)
    action_days_high = models.PositiveIntegerField(default=3)
    outcome_days = models.PositiveIntegerField(default=90, help_text='Results report: fell behind within this many days.')
    outcome_days_past_due = models.PositiveIntegerField(default=30)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = 'Early warning policy'
        verbose_name_plural = 'Early warning policy'

    def __str__(self):
        return 'Early warning policy'

    def points_for(self, code: str) -> int:
        merged = {**_ew_default_points(), **(self.points or {})}
        try:
            return int(merged.get(code, 0))
        except (TypeError, ValueError):
            return 0

    def band_for(self, score: int) -> str:
        if score >= self.high_from:
            return EW_BAND_HIGH
        if score >= self.concern_from:
            return EW_BAND_CONCERN
        if score >= self.watch_from:
            return EW_BAND_WATCH
        return EW_BAND_NONE

    def action_days(self, band: str) -> int:
        return {EW_BAND_WATCH: self.action_days_watch, EW_BAND_CONCERN: self.action_days_concern,
                EW_BAND_HIGH: self.action_days_high}.get(band, 0)


class EarlyWarning(models.Model):
    """Today's early warning score of one current loan."""

    loan_request = models.OneToOneField(LoanRequest, on_delete=models.CASCADE, related_name='early_warning')
    score = models.PositiveIntegerField(default=0, db_index=True)
    band = models.CharField(max_length=10, choices=EW_BAND_CHOICES, blank=True, db_index=True)
    signals = models.JSONField(default=list, blank=True, help_text='[{code, label, points, detail}]')
    skipped = models.JSONField(default=list, blank=True, help_text='Signals that could not be checked, and why')
    flagged_since = models.DateField(null=True, blank=True, help_text='First day in the current band or worse.')
    band_since = models.DateField(null=True, blank=True)
    action_due = models.DateField(null=True, blank=True)
    last_action_at = models.DateTimeField(null=True, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Early warning'

    def __str__(self):
        return f'{self.loan_request_id} {self.band or "none"} {self.score}'

    @property
    def rank(self) -> int:
        return EW_BAND_ORDER.index(self.band or '')

    @property
    def action_overdue(self) -> bool:
        return bool(self.band and self.action_due and self.action_due < timezone.localdate())

    @property
    def suggested_action(self) -> str:
        return {EW_BAND_WATCH: 'Courtesy call', EW_BAND_CONCERN: 'Visit the customer',
                EW_BAND_HIGH: 'Branch Manager review'}.get(self.band, '')


class EarlyWarningEvent(models.Model):
    """A band change, with the signals behind it (also the base of the results report)."""

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='early_warning_events')
    on_date = models.DateField(db_index=True)
    from_band = models.CharField(max_length=10, choices=EW_BAND_CHOICES, blank=True)
    to_band = models.CharField(max_length=10, choices=EW_BAND_CHOICES, blank=True)
    score = models.PositiveIntegerField(default=0)
    signals = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-on_date', '-id']

    def __str__(self):
        return f'{self.loan_request_id} {self.from_band}→{self.to_band} {self.on_date}'


# ---------- Loan restructuring (loans/restructuring.py) ----------

def _restructure_default_tiers():
    return [
        {'up_to': 50000, 'role': 'branch_manager'},
        {'up_to': 500000, 'role': 'district_manager'},
        {'up_to': None, 'role': 'credit_head'},
    ]


class RestructurePolicy(models.Model):
    """Singleton: limits, affordability rule and approval levels for restructuring."""

    enabled = models.BooleanField(default=True)
    max_per_loan = models.PositiveSmallIntegerField(default=2, help_text='Restructures allowed over a loan\'s life.')
    min_months_between = models.PositiveSmallIntegerField(
        default=6, help_text='Months after the last restructure before another one.')
    max_extension_months = models.PositiveSmallIntegerField(default=12, help_text='Longest term extension.')
    max_grace_months = models.PositiveSmallIntegerField(default=3, help_text='Longest grace (no payment) period.')
    max_installment_percent = models.PositiveSmallIntegerField(
        default=70, help_text='New instalment (monthly) at most this share of the borrower\'s net monthly income.')
    tiers = models.JSONField(
        default=_restructure_default_tiers, blank=True,
        help_text='Approval levels by balance, lowest first: [{"up_to": 50000, "role": "branch_manager"}, ...]. '
                  'The last level has no upper limit.')
    escalate_rate_change = models.BooleanField(default=True, help_text='A rate change needs one level higher.')
    escalate_capitalise = models.BooleanField(
        default=True, help_text='Adding unpaid interest to the balance needs one level higher.')
    escalate_repeat = models.BooleanField(default=True, help_text='A second or later restructure needs one level higher.')
    require_addendum = models.BooleanField(
        default=True, help_text='The borrower signs an addendum before booking (when agreement signing is on).')
    outcome_days_past_due = models.PositiveSmallIntegerField(
        default=30, help_text='Results report: "fell behind again" means at least this many days past due.')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = 'Restructure policy'

    def __str__(self):
        return 'Restructure policy'


class LoanRestructure(models.Model):
    """One restructure / reschedule request on a disbursed loan, from request to booking."""

    STATUS_SUBMITTED = 'submitted'
    STATUS_RETURNED = 'returned'
    STATUS_APPROVED = 'approved'
    STATUS_BOOKED = 'booked'
    STATUS_REJECTED = 'rejected'
    STATUS_WITHDRAWN = 'withdrawn'
    STATUS_CHOICES = [
        (STATUS_SUBMITTED, 'Waiting for approval'),
        (STATUS_RETURNED, 'Sent back to the officer'),
        (STATUS_APPROVED, 'Approved, not booked yet'),
        (STATUS_BOOKED, 'Booked (live)'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
    ]
    OPEN_STATUSES = (STATUS_SUBMITTED, STATUS_RETURNED, STATUS_APPROVED)

    REASON_CHOICES = [
        ('drought', 'Drought or crop failure'),
        ('illness', 'Illness or death in the family'),
        ('business', 'Business decline'),
        ('disaster', 'Disaster, conflict or theft'),
        ('income', 'Loss of job or income'),
        ('other', 'Other'),
    ]
    SOURCE_CBS = 'cbs'
    SOURCE_HUB = 'hub'

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='restructures')
    number = models.PositiveSmallIntegerField(default=1, help_text='1 = first restructure of this loan.')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_SUBMITTED, db_index=True)
    reason = models.CharField(max_length=20, choices=REASON_CHOICES, default='other')
    note = models.TextField(blank=True)

    # What changes
    extend_months = models.PositiveSmallIntegerField(default=0)
    grace_months = models.PositiveSmallIntegerField(default=0)
    interest_only_months = models.PositiveSmallIntegerField(default=0)
    capitalise_arrears = models.BooleanField(default=False, help_text='Unpaid interest added to the balance.')
    new_rate = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True,
                                   help_text='New annual rate (%); blank keeps the current rate.')
    new_payments_per_year = models.PositiveSmallIntegerField(null=True, blank=True,
                                                             help_text='Blank keeps the current frequency.')
    effective_date = models.DateField(null=True, blank=True, help_text='New schedule counts from this day.')

    # Borrower cash flow (monthly)
    monthly_income = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    monthly_expenses = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)

    # Position when asked
    balance_source = models.CharField(max_length=4, blank=True)
    balance_as_of = models.DateField(null=True, blank=True)
    principal_outstanding = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    unpaid_interest = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    overdue_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    days_past_due = models.PositiveIntegerField(null=True, blank=True)
    old_rate = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    old_payments_per_year = models.PositiveSmallIntegerField(null=True, blank=True)
    old_installment = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    old_maturity = models.DateField(null=True, blank=True)
    old_remaining_interest = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    old_schedule = models.JSONField(default=list, blank=True)

    # New terms
    new_principal = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    new_term_months = models.PositiveIntegerField(null=True, blank=True)
    new_installment = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    new_maturity = models.DateField(null=True, blank=True)
    new_total_interest = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    new_schedule = models.JSONField(default=list, blank=True)
    warnings = models.JSONField(default=list, blank=True)

    # Approval
    required_level = models.PositiveSmallIntegerField(default=0, help_text='Index into the policy levels.')
    required_role = models.CharField(max_length=30, blank=True)
    level_reasons = models.JSONField(default=list, blank=True)
    requested_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='restructures_requested')
    requested_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='restructures_decided')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    # Addendum and booking
    agreement = models.ForeignKey('LoanAgreement', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='restructures')
    booked_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='restructures_booked')
    booked_at = models.DateTimeField(null=True, blank=True)
    cbs_reference = models.CharField(max_length=120, blank=True)
    imported = models.BooleanField(default=False, help_text='Copied from the older single reschedule fields.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-requested_at', '-id']
        indexes = [models.Index(fields=['loan_request', 'status'])]

    def __str__(self):
        return f'{self.loan_request_id} restructure #{self.number} ({self.status})'

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    @property
    def required_role_label(self) -> str:
        return dict(CustomUser.ROLE_CHOICES).get(self.required_role, self.required_role)

    @property
    def net_income(self):
        if self.monthly_income is None:
            return None
        return self.monthly_income - (self.monthly_expenses or 0)

    @property
    def extra_interest(self):
        if self.new_total_interest is None or self.old_remaining_interest is None:
            return None
        return self.new_total_interest - self.old_remaining_interest

    @property
    def changes(self) -> list:
        out = []
        if self.extend_months:
            out.append(f'term +{self.extend_months} months')
        if self.grace_months:
            out.append(f'{self.grace_months} months grace')
        if self.interest_only_months:
            out.append(f'{self.interest_only_months} months interest only')
        if self.capitalise_arrears:
            out.append('unpaid interest added to balance')
        if self.new_rate is not None and self.new_rate != self.old_rate:
            out.append(f'rate {self.old_rate}% → {self.new_rate}%')
        if self.new_payments_per_year and self.new_payments_per_year != self.old_payments_per_year:
            out.append('new repayment frequency')
        return out


class LoanRestructureEvent(models.Model):
    ACTION_SUBMITTED = 'submitted'
    ACTION_RESUBMITTED = 'resubmitted'
    ACTION_RETURNED = 'returned'
    ACTION_APPROVED = 'approved'
    ACTION_REJECTED = 'rejected'
    ACTION_WITHDRAWN = 'withdrawn'
    ACTION_ADDENDUM = 'addendum'
    ACTION_BOOKED = 'booked'
    ACTION_CHOICES = [
        (ACTION_SUBMITTED, 'Submitted'),
        (ACTION_RESUBMITTED, 'Changed and sent again'),
        (ACTION_RETURNED, 'Sent back'),
        (ACTION_APPROVED, 'Approved'),
        (ACTION_REJECTED, 'Rejected'),
        (ACTION_WITHDRAWN, 'Withdrawn'),
        (ACTION_ADDENDUM, 'Addendum prepared'),
        (ACTION_BOOKED, 'Booked in core banking'),
    ]

    restructure = models.ForeignKey(LoanRestructure, on_delete=models.CASCADE, related_name='events')
    action = models.CharField(max_length=12, choices=ACTION_CHOICES)
    by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    note = models.TextField(blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['at', 'id']

    def __str__(self):
        return f'{self.restructure_id} {self.action}'


# ---------------------------------------------------------------- write-off and recovery

def _writeoff_default_tiers():
    return [
        {'up_to': 50000, 'role': 'credit_head'},
        {'up_to': 500000, 'role': 'vp_operations'},
        {'up_to': 2000000, 'role': 'ceo'},
        {'up_to': None, 'role': 'board_member'},
    ]


class WriteOffPolicy(models.Model):
    """Singleton: who may be written off, approval levels by amount, and recovery follow-up."""

    enabled = models.BooleanField(default=True)
    min_days_past_due = models.PositiveIntegerField(default=360, help_text='Candidates are at least this many days past due.')
    require_loss_class = models.BooleanField(default=True, help_text='Candidates are in the Loss class.')
    recent_action_months = models.PositiveSmallIntegerField(
        default=6, help_text='A collections step must be logged in this many months before the request (0 = not needed).')
    restructure_gap_months = models.PositiveSmallIntegerField(
        default=6, help_text='No write-off within this many months of a booked restructure.')
    collateral_warn_percent = models.PositiveSmallIntegerField(
        default=50, help_text='Warn when collateral value is above this share of the amount written off.')
    require_risk_review = models.BooleanField(default=True, help_text='Risk & Compliance reviews before the approver.')
    tiers = models.JSONField(
        default=_writeoff_default_tiers, blank=True,
        help_text='Approval levels by amount written off, lowest first. The last level has no upper limit.')
    next_action_days = models.PositiveSmallIntegerField(
        default=30, help_text='A recovery case with no next action date gets one this many days ahead.')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = 'Write-off policy'

    def __str__(self):
        return 'Write-off policy'


class LoanWriteOff(models.Model):
    """One write-off request on a disbursed loan, from request to booking (and write-back)."""

    STATUS_REVIEW = 'review'
    STATUS_APPROVAL = 'approval'
    STATUS_RETURNED = 'returned'
    STATUS_APPROVED = 'approved'
    STATUS_BOOKED = 'booked'
    STATUS_REJECTED = 'rejected'
    STATUS_WITHDRAWN = 'withdrawn'
    STATUS_WRITTEN_BACK = 'written_back'
    STATUS_CHOICES = [
        (STATUS_REVIEW, 'Waiting for Risk review'),
        (STATUS_APPROVAL, 'Waiting for approval'),
        (STATUS_RETURNED, 'Sent back to the officer'),
        (STATUS_APPROVED, 'Approved, not booked yet'),
        (STATUS_BOOKED, 'Written off'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
        (STATUS_WRITTEN_BACK, 'Written back'),
    ]
    OPEN_STATUSES = (STATUS_REVIEW, STATUS_APPROVAL, STATUS_RETURNED, STATUS_APPROVED)

    REASON_CHOICES = [
        ('deceased', 'Borrower died, no estate'),
        ('absconded', 'Borrower cannot be found'),
        ('business', 'Business failed, no income'),
        ('disaster', 'Disaster, conflict or theft'),
        ('fraud', 'Fraud'),
        ('uneconomic', 'Recovery would cost more than it brings'),
        ('other', 'Other'),
    ]
    COLLATERAL_CHOICES = [
        ('none', 'No collateral'),
        ('realisable', 'Collateral can be sold'),
        ('selling', 'Collateral being seized or sold'),
        ('not_realisable', 'Collateral cannot be sold'),
    ]
    SOURCE_CBS = 'cbs'
    SOURCE_HUB = 'hub'

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='writeoffs')
    status = models.CharField(max_length=14, choices=STATUS_CHOICES, default=STATUS_REVIEW, db_index=True)
    reason = models.CharField(max_length=20, choices=REASON_CHOICES, default='other')
    note = models.TextField(blank=True)
    steps_taken = models.TextField(blank=True, help_text='Collection steps already taken.')
    collateral_position = models.CharField(max_length=16, choices=COLLATERAL_CHOICES, default='none')

    # Amount and position when asked
    principal = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    interest = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    charges = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    balance_source = models.CharField(max_length=4, blank=True)
    balance_as_of = models.DateField(null=True, blank=True)
    days_past_due = models.PositiveIntegerField(null=True, blank=True)
    loan_class = models.CharField(max_length=20, blank=True)
    provision_held = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    collateral_value = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    forced_sale_value = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    last_payment_date = models.DateField(null=True, blank=True)
    warnings = models.JSONField(default=list, blank=True)

    # Approval
    required_level = models.PositiveSmallIntegerField(default=0)
    required_role = models.CharField(max_length=30, blank=True)
    requested_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='writeoffs_requested')
    requested_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='writeoffs_reviewed')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)
    decided_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='writeoffs_decided')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    # Booking and write-back
    booked_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='writeoffs_booked')
    booked_at = models.DateTimeField(null=True, blank=True)
    cbs_reference = models.CharField(max_length=120, blank=True)
    written_back_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='writeoffs_written_back')
    written_back_at = models.DateTimeField(null=True, blank=True)
    write_back_note = models.TextField(blank=True)
    imported = models.BooleanField(default=False, help_text='Copied from the older single write-off fields.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-requested_at', '-id']
        indexes = [models.Index(fields=['loan_request', 'status'])]

    def __str__(self):
        return f'{self.loan_request_id} write-off ({self.status})'

    @property
    def total(self):
        return (self.principal or 0) + (self.interest or 0) + (self.charges or 0)

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    @property
    def required_role_label(self) -> str:
        return dict(CustomUser.ROLE_CHOICES).get(self.required_role, self.required_role)


class LoanWriteOffEvent(models.Model):
    ACTION_CHOICES = [
        ('submitted', 'Submitted'),
        ('resubmitted', 'Changed and sent again'),
        ('reviewed', 'Reviewed by Risk'),
        ('returned', 'Sent back'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('withdrawn', 'Withdrawn'),
        ('booked', 'Booked in core banking'),
        ('written_back', 'Written back'),
    ]

    writeoff = models.ForeignKey(LoanWriteOff, on_delete=models.CASCADE, related_name='events')
    action = models.CharField(max_length=14, choices=ACTION_CHOICES)
    by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    note = models.TextField(blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['at', 'id']


class RecoveryCase(models.Model):
    """Follow-up of a written-off loan: steps, recoveries, costs, settlement, closing."""

    STATUS_OPEN = 'open'
    STATUS_CLOSING = 'closing'
    STATUS_CLOSED = 'closed'
    STATUS_CHOICES = [
        (STATUS_OPEN, 'Open'),
        (STATUS_CLOSING, 'Closing: waiting for Risk'),
        (STATUS_CLOSED, 'Closed'),
    ]
    OUTCOME_CHOICES = [
        ('recovered', 'Recovered in full'),
        ('settled', 'Settled'),
        ('uncollectable', 'Uncollectable'),
        ('written_back', 'Written back'),
    ]

    loan_request = models.ForeignKey(LoanRequest, on_delete=models.CASCADE, related_name='recovery_cases')
    writeoff = models.OneToOneField(LoanWriteOff, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='recovery_case')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    outcome = models.CharField(max_length=14, choices=OUTCOME_CHOICES, blank=True)
    amount_due = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'),
                                     help_text='Amount written off.')
    written_off_on = models.DateField(null=True, blank=True)
    owner = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='recovery_cases_owned')
    agent_name = models.CharField(max_length=160, blank=True, help_text='Outside collection agent or lawyer.')
    next_action = models.CharField(max_length=200, blank=True)
    next_action_on = models.DateField(null=True, blank=True, db_index=True)
    cbs_payment_date = models.DateField(null=True, blank=True, help_text='Latest payment the CBS file shows.')
    cbs_payment_amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    cbs_payment_pending = models.BooleanField(default=False, help_text='CBS shows a payment not yet recorded here.')
    opened_at = models.DateTimeField(default=timezone.now)
    opened_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    close_outcome = models.CharField(max_length=14, blank=True, help_text='Outcome asked for while closing.')
    close_note = models.TextField(blank=True)
    close_requested_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
                                           related_name='+')
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-opened_at', '-id']

    def __str__(self):
        return f'{self.loan_request_id} recovery ({self.status})'


class RecoveryStep(models.Model):
    KIND_CHOICES = [
        ('demand_letter', 'Demand letter'),
        ('call', 'Phone call'),
        ('visit', 'Visit'),
        ('guarantor', 'Guarantor contacted'),
        ('agent', 'Handed to an agent'),
        ('legal_filing', 'Case filed in court'),
        ('hearing', 'Court hearing'),
        ('judgment', 'Judgment'),
        ('seizure', 'Collateral seized'),
        ('valuation', 'Collateral valued for sale'),
        ('auction', 'Auction'),
        ('sale', 'Collateral sold'),
        ('other', 'Other'),
    ]

    case = models.ForeignKey(RecoveryCase, on_delete=models.CASCADE, related_name='steps')
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    on = models.DateField(default=timezone.localdate)
    note = models.TextField()
    document = models.FileField(upload_to='recovery/%Y/%m/', blank=True)
    by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-on', '-id']


class RecoveryPayment(models.Model):
    SOURCE_CHOICES = [
        ('borrower', 'Borrower'),
        ('guarantor', 'Guarantor'),
        ('collateral', 'Collateral sale'),
        ('insurance', 'Insurance'),
        ('other', 'Other'),
    ]

    case = models.ForeignKey(RecoveryCase, on_delete=models.CASCADE, related_name='payments')
    paid_on = models.DateField()
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES, default='borrower')
    cbs_reference = models.CharField(max_length=120)
    note = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-paid_on', '-id']


class RecoveryCost(models.Model):
    KIND_CHOICES = [
        ('legal', 'Legal or court fees'),
        ('agent', 'Agent commission'),
        ('auction', 'Auction costs'),
        ('valuation', 'Valuation'),
        ('travel', 'Travel'),
        ('other', 'Other'),
    ]

    case = models.ForeignKey(RecoveryCase, on_delete=models.CASCADE, related_name='costs')
    incurred_on = models.DateField()
    amount = models.DecimalField(max_digits=20, decimal_places=2)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default='other')
    note = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-incurred_on', '-id']


class RecoverySettlement(models.Model):
    """The borrower pays less than the full amount and the rest is given up."""

    STATUS_SUBMITTED = 'submitted'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_WITHDRAWN = 'withdrawn'
    STATUS_PAID = 'paid'
    STATUS_LAPSED = 'lapsed'
    STATUS_CHOICES = [
        (STATUS_SUBMITTED, 'Waiting for approval'),
        (STATUS_APPROVED, 'Approved, being paid'),
        (STATUS_REJECTED, 'Rejected'),
        (STATUS_WITHDRAWN, 'Withdrawn'),
        (STATUS_PAID, 'Paid'),
        (STATUS_LAPSED, 'Lapsed (not paid in time)'),
    ]

    case = models.ForeignKey(RecoveryCase, on_delete=models.CASCADE, related_name='settlements')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_SUBMITTED, db_index=True)
    amount = models.DecimalField(max_digits=20, decimal_places=2, help_text='What the borrower pays in total.')
    recovered_before = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    given_up = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    pay_by = models.DateField()
    note = models.TextField(blank=True)
    required_level = models.PositiveSmallIntegerField(default=0)
    required_role = models.CharField(max_length=30, blank=True)
    requested_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    requested_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    class Meta:
        ordering = ['-requested_at', '-id']

    @property
    def required_role_label(self) -> str:
        return dict(CustomUser.ROLE_CHOICES).get(self.required_role, self.required_role)
