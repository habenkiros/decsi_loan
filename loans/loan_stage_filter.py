"""One "Stage" filter for loan lists.

A loan has two separate "approved" states that used to share one Status
filter: the queue / cooperative intake accepting the file (``status``)
and the credit committee approving the loan (``committee_status``).
This filter names them apart and adds the stages in between.
"""

from django.db.models import Q

STAGE_GROUPS = (
    ('Intake (queue / cooperative)', (
        ('intake_pending', 'Pending intake'),
        ('intake_ok', 'Intake accepted (not yet a loan approval)'),
        ('intake_rejected', 'Rejected at intake'),
    )),
    ('Credit decision', (
        ('in_appraisal', 'In appraisal (not sent to committee)'),
        ('committee', 'Committee pending'),
        ('returned', 'Returned to officer'),
        ('loan_approved', 'Loan approved (committee)'),
        ('declined', 'Not approved (committee)'),
    )),
    ('After approval', (
        ('awaiting_disbursement', 'Approved, not yet disbursed'),
        ('disbursed', 'Disbursed (full or partial)'),
    )),
)
STAGES = {code: label for _, opts in STAGE_GROUPS for code, label in opts}

# Old ?status= values from bookmarks and links.
LEGACY = {'approved': 'intake_ok', 'rejected': 'intake_rejected', 'pending': 'intake_pending'}

_NOT_SUBMITTED = Q(committee_status='') | Q(committee_status__isnull=True)


def normalize_stage(value):
    v = (value or '').strip()
    if v in STAGES:
        return v
    return LEGACY.get(v.lower(), '')


def apply_stage_filter(qs, value):
    stage = normalize_stage(value)
    if not stage:
        return qs
    if stage == 'intake_pending':
        return qs.filter(status__iexact='pending')
    if stage == 'intake_ok':
        return qs.filter(status__iexact='approved')
    if stage == 'intake_rejected':
        return qs.filter(status__iexact='rejected')
    if stage == 'in_appraisal':
        return qs.filter(_NOT_SUBMITTED).filter(status__iexact='approved')
    if stage == 'committee':
        return qs.filter(committee_status='pending_committee')
    if stage == 'returned':
        return qs.filter(committee_status='returned_to_officer')
    if stage == 'loan_approved':
        return qs.filter(committee_status='committee_approved')
    if stage == 'declined':
        return qs.filter(committee_status='committee_declined')
    if stage == 'awaiting_disbursement':
        return qs.filter(committee_status='committee_approved').exclude(
            disbursement_status__in=('disbursed', 'partially_disbursed'),
        )
    if stage == 'disbursed':
        return qs.filter(disbursement_status__in=('disbursed', 'partially_disbursed'))
    return qs
