# loans/appraisal_pack.py
"""Read-only appraisal data bundle for committee reviewers."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

from .models import (
    AppraisalCreditHistoryEntry,
    AppraisalQualitativeFactor,
    CORPORATE_QUALITATIVE_FACTOR_KEYS,
    LoanAppraisal,
    LoanRequest,
    LoanRequestBasicInfo,
    LoanRequestDocument,
    QUALITATIVE_FACTOR_KEYS,
)
from .appraisal_mode import is_corporate, mode_label, resolve_appraisal_mode

logger = logging.getLogger(__name__)


def _safe(label: str, build: Callable[[], Any]) -> Any:
    """One workbook section; a failure is logged and leaves that section out instead of
    stopping the committee from opening the pack."""
    try:
        return build()
    except Exception:
        logger.exception('Appraisal pack: could not build %s', label)
        return None


def workbook_results(loan_request, appraisal, basic_info) -> Dict[str, Any]:
    """The Excel workbook results (Sheets 1, 3, 4, 5, 6) the officer saw, for the committee."""
    from .appraisal_scorecard import evaluate_analysis_gates
    from .cashflow_projection import build_projection
    from .collateral_worksheet import build_collateral_worksheet
    from .excel_decision import build_excel_decision, es_answer_shares
    from .sheet1_checks import build_sheet1_checks

    gates = _safe('analysis gates', lambda: evaluate_analysis_gates(appraisal, basic_info)) or ([], [])
    return {
        'excel_decision': _safe('Excel decision', lambda: build_excel_decision(appraisal, basic_info)),
        'analysis_blocks': gates[0],
        'analysis_warnings': gates[1],
        'sheet1_checks': (
            _safe('Sheet 1 checks', lambda: build_sheet1_checks(basic_info, loan_request))
            if basic_info is not None and basic_info.pk else None
        ),
        'projection_ctx': _safe('Sheet 3 projection', lambda: build_projection(appraisal, basic_info)),
        'es_shares': _safe('E&S result', lambda: es_answer_shares(appraisal)),
        'collateral_ws': _safe('collateral worksheet', lambda: build_collateral_worksheet(appraisal, basic_info)),
    }


def _display(instance, field_name: str, default='—'):
    if not instance:
        return default
    val = getattr(instance, field_name, None)
    if val is None or val == '':
        return default
    if hasattr(val, 'strftime'):
        return val.strftime('%Y-%m-%d')
    if isinstance(val, bool):
        return 'Yes' if val else 'No'
    field = instance._meta.get_field(field_name)
    if field.choices:
        return dict(field.choices).get(val, val)
    return val


def build_committee_appraisal_pack(loan_request: LoanRequest) -> Dict[str, Any]:
    basic_info = LoanRequestBasicInfo.objects.filter(loan_request=loan_request).first()
    appraisal = (
        LoanAppraisal.objects.filter(loan_request=loan_request)
        .select_related('created_by', 'es_screened_by', 'es_checked_by', 'es_approved_by')
        .first()
    )

    credit_entries = []
    qualitative = []
    es_items = []
    risks = []
    conditions = []
    amortization = []
    documents = []

    if appraisal:
        credit_entries = list(
            AppraisalCreditHistoryEntry.objects.filter(appraisal=appraisal).order_by('id')
        )
        qualitative = list(
            AppraisalQualitativeFactor.objects.filter(appraisal=appraisal).order_by('factor_key')
        )
        es_items = list(appraisal.es_checklist_items.order_by('display_order', 'id'))
        risks = list(appraisal.risk_mitigations.order_by('display_order', 'id'))
        conditions = list(appraisal.conditions.order_by('display_order', 'id'))
        amortization = list(appraisal.amortization_entries.order_by('period_number'))

    documents = list(
        loan_request.application_documents.select_related('document_type', 'uploaded_by').order_by('uploaded_at')
    )

    qual_labels = dict(QUALITATIVE_FACTOR_KEYS)
    mode = resolve_appraisal_mode(loan_request, appraisal)
    if mode == 'corporate':
        qual_labels = dict(CORPORATE_QUALITATIVE_FACTOR_KEYS)

    scorecard = None
    if appraisal:
        scorecard = getattr(appraisal, 'scorecard_detail', None)
        if not scorecard:
            from .appraisal_scorecard import build_credit_scorecard
            scorecard = build_credit_scorecard(appraisal)

    workbook = {}
    if appraisal and not is_corporate(loan_request, appraisal):
        workbook = workbook_results(loan_request, appraisal, basic_info)
    for q in qualitative:
        q.label = qual_labels.get(q.factor_key) or q.factor_name or q.factor_key

    return {
        **workbook,
        'loan_request': loan_request,
        'basic_info': basic_info,
        'appraisal': appraisal,
        'appraisal_mode': mode,
        'mode_label': mode_label(mode),
        'is_corporate': is_corporate(loan_request, appraisal),
        'credit_entries': credit_entries,
        'qualitative': qualitative,
        'qual_labels': qual_labels,
        'es_items': es_items,
        'risks': risks,
        'conditions': conditions,
        'amortization': amortization,
        'documents': documents,
        'display': _display,
        'scorecard': scorecard,
        'feature_snapshot': getattr(appraisal, 'feature_snapshot', None) if appraisal else None,
    }
