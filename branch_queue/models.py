"""Branch customer queue for loan consultations.

A QueueTicket is one customer waiting (or booked) at a branch on one day:
walk-ins added by staff, customers joining online, and booked appointments.
Order in the queue: priority first, then place in line (time of arrival,
unless staff moved the ticket up or down), then ticket number.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class BranchQueueCounter(models.Model):
    """Daily ticket number sequence per branch (A-001, A-002, …)."""

    branch = models.ForeignKey('loans.Branch', on_delete=models.CASCADE, related_name='+')
    service_date = models.DateField()
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['branch', 'service_date'], name='queue_counter_unique_day'),
        ]


class QueueTicket(models.Model):
    CHANNEL_WALK_IN = 'walk_in'
    CHANNEL_ONLINE = 'online'
    CHANNEL_CHOICES = [
        (CHANNEL_WALK_IN, 'Walk-in (added by staff)'),
        (CHANNEL_ONLINE, 'Joined online'),
    ]

    STATUS_BOOKED = 'booked'        # appointment, customer not arrived yet
    STATUS_WAITING = 'waiting'      # in the line
    STATUS_CALLED = 'called'        # called to the desk
    STATUS_SERVING = 'serving'      # with an officer
    STATUS_DONE = 'done'
    STATUS_NO_SHOW = 'no_show'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_BOOKED, 'Appointment booked'),
        (STATUS_WAITING, 'Waiting'),
        (STATUS_CALLED, 'Called to desk'),
        (STATUS_SERVING, 'Being served'),
        (STATUS_DONE, 'Done'),
        (STATUS_NO_SHOW, 'No-show'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]
    OPEN_STATUSES = (STATUS_BOOKED, STATUS_WAITING, STATUS_CALLED, STATUS_SERVING)
    IN_LINE_STATUSES = (STATUS_WAITING,)

    OUTCOME_LOAN_STARTED = 'loan_started'
    OUTCOME_ADVISED = 'advised'
    OUTCOME_DOCS_MISSING = 'docs_missing'
    OUTCOME_NOT_ELIGIBLE = 'not_eligible'
    OUTCOME_REFERRED = 'referred'
    OUTCOME_CHOICES = [
        (OUTCOME_LOAN_STARTED, 'Loan request started'),
        (OUTCOME_ADVISED, 'Information / advice given'),
        (OUTCOME_DOCS_MISSING, 'Sent home to bring documents'),
        (OUTCOME_NOT_ELIGIBLE, 'Not eligible'),
        (OUTCOME_REFERRED, 'Referred elsewhere'),
    ]

    ELIG_UNCHECKED = ''
    ELIG_FAST_TRACK = 'fast_track'
    ELIG_EXISTING = 'existing'
    ELIG_NEW = 'new'
    ELIG_ADVISORY = 'advisory'
    ELIGIBILITY_CHOICES = [
        (ELIG_UNCHECKED, 'Not checked'),
        (ELIG_FAST_TRACK, 'Fast-track: good repayment history'),
        (ELIG_EXISTING, 'Existing customer'),
        (ELIG_NEW, 'New customer'),
        (ELIG_ADVISORY, 'Advisory: check before starting'),
    ]

    branch = models.ForeignKey('loans.Branch', on_delete=models.PROTECT, related_name='queue_tickets')
    service_date = models.DateField(default=timezone.localdate, db_index=True)
    number = models.PositiveIntegerField()
    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, default=CHANNEL_WALK_IN)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_WAITING, db_index=True)

    customer_name = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=15)
    customer_number = models.CharField(max_length=40, blank=True)
    language = models.CharField(max_length=5, default='ti', help_text='Language for this customer\'s SMS.')
    category = models.ForeignKey(
        'loans.LoanCategory', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
        verbose_name='Loan type',
    )
    note = models.CharField(max_length=255, blank=True, help_text='What the customer needs.')

    appointment_at = models.DateTimeField(null=True, blank=True)
    priority = models.BooleanField(default=False, db_index=True)
    priority_reason = models.CharField(max_length=160, blank=True)

    joined_at = models.DateTimeField(default=timezone.now)
    checked_in_at = models.DateTimeField(null=True, blank=True)
    called_at = models.DateTimeField(null=True, blank=True)
    served_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    served_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    desk = models.CharField(max_length=40, blank=True, help_text='Desk / window the customer is called to.')
    outcome = models.CharField(max_length=20, choices=OUTCOME_CHOICES, blank=True)
    loan_request = models.ForeignKey(
        'loans.LoanRequest', on_delete=models.SET_NULL, null=True, blank=True, related_name='queue_tickets',
    )

    eligibility = models.CharField(max_length=20, choices=ELIGIBILITY_CHOICES, blank=True, default='')
    eligibility_detail = models.JSONField(default=dict, blank=True)
    eligibility_checked_at = models.DateTimeField(null=True, blank=True)

    line_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Place in line when staff moved the ticket up or down (otherwise check-in time).',
    )
    no_show_reason = models.CharField(max_length=160, blank=True)

    near_turn_notified = models.BooleanField(default=False)
    public_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    class Meta:
        ordering = ['service_date', '-priority', 'checked_in_at', 'number']
        constraints = [
            models.UniqueConstraint(
                fields=['branch', 'service_date', 'number'], name='queue_ticket_unique_number',
            ),
        ]
        indexes = [models.Index(fields=['branch', 'service_date', 'status'])]

    def __str__(self):
        return f'{self.ticket_code} · {self.customer_name}'

    @property
    def ticket_code(self) -> str:
        prefix = 'B' if self.appointment_at else 'A'
        return f'{prefix}-{self.number:03d}'

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    def wait_minutes(self):
        """Minutes waited so far (or until called)."""
        start = self.checked_in_at
        if not start:
            return None
        end = self.called_at or timezone.now()
        return max(0, int((end - start).total_seconds() // 60))


class QueueTicketEvent(models.Model):
    """Who changed a ticket's place in line, or took it out of the line, and why."""

    MOVED_UP = 'moved_up'
    MOVED_DOWN = 'moved_down'
    PRIORITY_ON = 'priority_on'
    PRIORITY_OFF = 'priority_off'
    NO_SHOW = 'no_show'
    CANCELLED = 'cancelled'
    RETURNED = 'returned'
    ACTION_CHOICES = [
        (MOVED_UP, 'Moved up'),
        (MOVED_DOWN, 'Moved down'),
        (PRIORITY_ON, 'Given priority'),
        (PRIORITY_OFF, 'Priority removed'),
        (NO_SHOW, 'Marked no-show'),
        (CANCELLED, 'Removed from line'),
        (RETURNED, 'Back to line'),
    ]

    ticket = models.ForeignKey(QueueTicket, on_delete=models.CASCADE, related_name='events')
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    reason = models.CharField(max_length=160, blank=True)
    from_position = models.PositiveSmallIntegerField(null=True, blank=True)
    to_position = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.ticket.ticket_code} · {self.get_action_display()}'
