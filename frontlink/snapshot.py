"""
Applicant-facing status of a submitted application.

The core builds it from the loan record in every customer language (status panel,
repayment schedule, KYC chips, whether withdrawing is still allowed). The front
stores it on the application and shows it as-is, so applicants see exactly what
they would see on a single server.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Dict, Optional

from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext as _


def languages():
    return [code for code, _name in getattr(settings, 'LANGUAGES', [('en', 'English')])]


def core_can_withdraw(application) -> bool:
    from applicant_portal.models import OnlineApplication

    if application.status == OnlineApplication.STATUS_CANCELLED:
        return False
    loan = application.loan_request
    if loan is None:
        return True
    return not (loan.queue_approved or loan.appraisal_completed_at or loan.disbursed_at)


def build(application) -> Dict[str, Any]:
    """Core: snapshot for one application (linked to its loan)."""
    from applicant_portal.schedule import build_repayment_schedule
    from applicant_portal.status import build_applicant_status
    from loans.kyc_status import chips_for_application

    out: Dict[str, Any] = {'can_withdraw': core_can_withdraw(application), 'languages': {}}
    for lang in languages():
        with translation.override(lang):
            out['languages'][lang] = {
                'status': asdict(build_applicant_status(application)),
                'schedule': asdict(build_repayment_schedule(application)),
                'kyc_chips': chips_for_application(application),
            }
    return out


def message_payload(application) -> Dict[str, Any]:
    from frontlink.serial import jsonable

    return jsonable({
        'application': str(application.public_id),
        'queue_id': application.queue_id or getattr(application.loan_request, 'loan_request_id', '') or '',
        'status': application.status,
        'withdraw_reason': application.withdraw_reason or '',
        'snapshot': build(application),
    })


# --------------------------------------------------------------------------- front side

def _for_language(application) -> Optional[Dict[str, Any]]:
    data = (application.core_snapshot or {}).get('languages') or {}
    if not data:
        return None
    lang = (translation.get_language() or 'en').split('-')[0]
    return data.get(lang) or data.get('en') or next(iter(data.values()))


def front_status(application):
    from applicant_portal.status import ApplicantStatus, Stage

    part = _for_language(application)
    if part and part.get('status'):
        raw = dict(part['status'])
        raw['stages'] = [Stage(**s) for s in raw.get('stages') or []]
        known = ApplicantStatus.__dataclass_fields__
        return ApplicantStatus(**{k: v for k, v in raw.items() if k in known})

    sending = application.front_state == application.FRONT_SENDING
    return ApplicantStatus(
        headline=_('Sending to DECSI') if sending else _('Received by DECSI'),
        summary=(
            _('Your application is submitted and is being delivered to DECSI. '
              'Your queue ID appears here shortly.')
            if sending else
            _('DECSI has your application. Its progress appears here shortly.')
        ),
        tone='progress',
        queue_id=application.queue_id or '',
        pipeline_label=_('Submitted'),
        stages=[
            Stage('draft', _('Details'), 'done'),
            Stage('docs', _('Documents'), 'done'),
            Stage('fee', _('Fee'), 'done'),
            Stage('submit', _('Loan request'), 'current'),
        ],
        amount_requested=str(application.amount_requested or ''),
        is_submitted=True,
        is_loan_requested=not sending,
    )


def front_schedule(application):
    from applicant_portal.schedule import ScheduleView

    part = _for_language(application)
    if part and part.get('schedule'):
        raw = dict(part['schedule'])
        known = ScheduleView.__dataclass_fields__
        return ScheduleView(**{k: v for k, v in raw.items() if k in known})
    return ScheduleView(
        available=False,
        message=_('Your repayment schedule will appear here after credit approval, '
                  'once the branch prepares the amortization plan.'),
    )


def front_chips(application):
    part = _for_language(application)
    return list((part or {}).get('kyc_chips') or [])


def front_can_withdraw(application) -> bool:
    if application.status == application.STATUS_CANCELLED or application.withdraw_requested_at:
        return False
    if application.front_state == application.FRONT_SENDING:
        return False
    return bool((application.core_snapshot or {}).get('can_withdraw', True))
