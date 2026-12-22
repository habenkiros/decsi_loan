"""Group lending: solidarity groups and group loans.

LoanGroup          — a standing borrower group at a branch
GroupMember        — a person in the group (leader / secretary / treasurer / member)
GroupLoanApplication — one borrowing cycle; its LoanCategory decides the model:
    solidarity: each participating member gets their own LoanRequest,
                all members jointly guarantee each other
    group:      one LoanRequest to the group; members are co-borrowers
GroupApplicationMember — a member's line in the cycle (amounts, capacity,
                guarantee sign-off, member LoanRequest for solidarity)
GroupDocument      — documents shared by the whole group (bylaws, minutes,
                joint guarantee agreement), copied to each member loan
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

# Cohesion checklist for the simplified group appraisal (key, label).
COHESION_ITEMS = [
    ('same_area', 'Members live or work in the same kebele / area'),
    ('self_selected', 'Members chose each other and know each other well'),
    ('meets_regularly', 'Group meets regularly (minutes kept)'),
    ('bylaws_signed', 'Group bylaws signed by all members'),
    ('few_relatives', 'No more than two close relatives in the group'),
    ('orientation_done', 'All members attended DECSI pre-loan orientation'),
    ('saves_regularly', 'Members save regularly'),
    ('no_arrears', 'No member is in arrears with DECSI'),
]
COHESION_PASS_PCT = Decimal('75')
# A member's installment may use at most this share of their monthly surplus.
CAPACITY_MAX_SHARE = Decimal('0.50')


class LoanGroup(models.Model):
    STATUS_FORMING = 'forming'
    STATUS_ACTIVE = 'active'
    STATUS_CLOSED = 'closed'
    STATUS_CHOICES = [
        (STATUS_FORMING, 'Forming'),
        (STATUS_ACTIVE, 'Active'),
        (STATUS_CLOSED, 'Closed'),
    ]

    name = models.CharField(max_length=150)
    branch = models.ForeignKey('loans.Branch', on_delete=models.PROTECT, related_name='loan_groups')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_FORMING, db_index=True)
    kebele = models.CharField(max_length=120, blank=True, help_text='Kebele / village where the group meets.')
    meeting_day = models.CharField(max_length=60, blank=True, help_text='e.g. Every Tuesday')
    formed_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['branch', 'name'], name='group_unique_name_per_branch'),
        ]

    def __str__(self):
        return f'{self.name} ({self.branch})'

    def active_members(self):
        return self.members.filter(is_active=True)

    @property
    def leader(self):
        return self.members.filter(is_active=True, role=GroupMember.ROLE_LEADER).first()


class GroupMember(models.Model):
    ROLE_LEADER = 'leader'
    ROLE_SECRETARY = 'secretary'
    ROLE_TREASURER = 'treasurer'
    ROLE_MEMBER = 'member'
    ROLE_CHOICES = [
        (ROLE_LEADER, 'Leader'),
        (ROLE_SECRETARY, 'Secretary'),
        (ROLE_TREASURER, 'Treasurer'),
        (ROLE_MEMBER, 'Member'),
    ]

    group = models.ForeignKey(LoanGroup, on_delete=models.CASCADE, related_name='members')
    full_name = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=15)
    customer_number = models.CharField(max_length=40, blank=True, help_text='Core banking customer number.')
    fayda_fin = models.CharField(max_length=20, blank=True, help_text='Fayda national ID (FIN).')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_MEMBER)
    business_activity = models.CharField(max_length=255, blank=True)
    savings_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal('0.00'),
        help_text='Compulsory savings held for the group guarantee (ETB).',
    )
    is_active = models.BooleanField(default=True)
    joined_on = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['group', '-is_active', 'full_name']

    def __str__(self):
        return f'{self.full_name} · {self.group.name}'


def _q(value) -> Decimal:
    return Decimal(value or 0).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


class GroupLoanApplication(models.Model):
    STATUS_DRAFT = 'draft'
    STATUS_APPRAISED = 'appraised'
    STATUS_SUBMITTED = 'submitted'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'Preparing'),
        (STATUS_APPRAISED, 'Appraisal finished'),
        (STATUS_SUBMITTED, 'Submitted to committee'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]
    RECOMMEND_CHOICES = [
        ('approve', 'Approve'),
        ('escalate', 'Escalate / further review'),
        ('decline', 'Decline'),
    ]

    group = models.ForeignKey(LoanGroup, on_delete=models.PROTECT, related_name='applications')
    category = models.ForeignKey('loans.LoanCategory', on_delete=models.PROTECT, related_name='+')
    cycle_number = models.PositiveIntegerField(default=1)
    purpose = models.TextField()
    term_months = models.PositiveIntegerField(default=12)
    annual_rate_pct = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal('18.00'),
        help_text='Flat annual interest rate used for the installment estimate.',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    # Group model: the single loan to the group
    loan_request = models.OneToOneField(
        'loans.LoanRequest', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='group_application',
    )
    assigned_loan_officer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    # Simplified group appraisal
    cohesion = models.JSONField(default=dict, blank=True)
    recommendation = models.CharField(max_length=20, choices=RECOMMEND_CHOICES, blank=True)
    appraisal_comment = models.TextField(blank=True)
    appraised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    appraised_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.group.name} · cycle {self.cycle_number}'

    @property
    def lending_model(self) -> str:
        return self.category.lending_model

    @property
    def is_solidarity(self) -> bool:
        from loans.models import LoanCategory

        return self.category.lending_model == LoanCategory.LENDING_SOLIDARITY

    def participating(self):
        """Every member of this cycle, whether or not they are still in the group today.

        A cycle's members are fixed when it is opened (a member in an open application
        cannot be removed), so past cycles keep their members, amounts and loans.
        """
        return self.member_lines.select_related('member', 'loan_request', 'application')

    def total_requested(self) -> Decimal:
        return _q(sum((m.requested_amount or 0) for m in self.participating()))

    def total_recommended(self) -> Decimal:
        return _q(sum((m.recommended_amount or 0) for m in self.participating()))

    def total_savings(self) -> Decimal:
        return _q(sum(m.savings() for m in self.participating()))

    def cohesion_score_pct(self) -> Decimal:
        data = self.cohesion or {}
        yes = sum(1 for key, _label in COHESION_ITEMS if data.get(key))
        return _q(Decimal(yes) * 100 / Decimal(len(COHESION_ITEMS)))

    def guarantee_coverage_pct(self):
        total = self.total_recommended() or self.total_requested()
        if not total:
            return None
        return _q(self.total_savings() * 100 / total)

    def loan_requests(self):
        if self.is_solidarity:
            return [m.loan_request for m in self.participating() if m.loan_request_id]
        return [self.loan_request] if self.loan_request_id else []


class GroupApplicationMember(models.Model):
    application = models.ForeignKey(GroupLoanApplication, on_delete=models.CASCADE, related_name='member_lines')
    member = models.ForeignKey(GroupMember, on_delete=models.PROTECT, related_name='application_lines')
    requested_amount = models.DecimalField(max_digits=14, decimal_places=2)
    monthly_income = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    monthly_expenses = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    other_debt_payments = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True,
        help_text='Monthly repayments on other loans.',
    )
    recommended_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    # Solidarity: the member's own loan
    loan_request = models.OneToOneField(
        'loans.LoanRequest', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='group_member_line',
    )
    savings_balance = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True,
        help_text="Member's savings for this cycle, fixed when the appraisal is finished (ETB).",
    )
    guarantee_confirmed_at = models.DateTimeField(null=True, blank=True)
    guarantee_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        ordering = ['member__full_name']
        constraints = [
            models.UniqueConstraint(fields=['application', 'member'], name='group_unique_member_per_cycle'),
        ]

    def __str__(self):
        return f'{self.member.full_name} · {self.requested_amount}'

    def savings(self) -> Decimal:
        """Savings counted for this cycle: live while preparing, then the figure fixed at appraisal."""
        if self.application.status == GroupLoanApplication.STATUS_DRAFT or self.savings_balance is None:
            return _q(self.member.savings_balance)
        return _q(self.savings_balance)

    def monthly_surplus(self):
        if self.monthly_income is None:
            return None
        return _q((self.monthly_income or 0) - (self.monthly_expenses or 0) - (self.other_debt_payments or 0))

    def installment(self):
        """Flat-rate monthly installment on the recommended (else requested) amount."""
        amount = self.recommended_amount if self.recommended_amount is not None else self.requested_amount
        app = self.application
        term = Decimal(app.term_months or 1)
        interest = Decimal(amount or 0) * Decimal(app.annual_rate_pct or 0) / Decimal(100) * term / Decimal(12)
        return _q((Decimal(amount or 0) + interest) / term)

    def capacity_ok(self):
        surplus = self.monthly_surplus()
        if surplus is None:
            return None
        if surplus <= 0:
            return False
        return self.installment() <= _q(surplus * CAPACITY_MAX_SHARE)


def group_document_path(instance, filename):
    return f'group_documents/{instance.application.group_id}/{instance.application_id}/{filename}'


class GroupDocument(models.Model):
    application = models.ForeignKey(GroupLoanApplication, on_delete=models.CASCADE, related_name='documents')
    document_type = models.ForeignKey('loans.LoanApplicationDocumentType', on_delete=models.PROTECT, related_name='+')
    file = models.FileField(upload_to=group_document_path)
    original_filename = models.CharField(max_length=255, blank=True)
    file_sha256 = models.CharField(
        max_length=64, blank=True, db_index=True,
        help_text='Fingerprint of the shared file; its copies on member loans are not fraud duplicates.',
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_at']

    def __str__(self):
        return f'{self.document_type} · {self.application}'
