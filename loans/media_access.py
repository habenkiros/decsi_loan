"""Who may open a file under /media/ (access review finding 10).

Files are served only to staff who can open the loan (or group application)
the file belongs to. Paths are year/month + original name, so they can be
guessed; being signed in is not enough.
"""
from __future__ import annotations

from typing import Callable, List, Optional, Tuple


def _is_admin(user) -> bool:
    return bool(
        getattr(user, 'is_superuser', False)
        or getattr(user, 'role', None) in ('superadmin', 'admin')
    )


def _loans_for(model_path: str, field: str, relative: str, to_loan: Callable) -> List:
    from django.apps import apps

    app_label, model_name = model_path.split('.')
    model = apps.get_model(app_label, model_name)
    return [to_loan(obj) for obj in model.objects.filter(**{field: relative})]


# prefix → (model, file field, object → loan, extra rule name)
_LOAN_FILES: Tuple[Tuple[str, str, str, Callable, str], ...] = (
    ('loan_application_docs/', 'loans.LoanRequestDocument', 'file', lambda o: o.loan_request, ''),
    ('guarantor_docs/', 'loans.LoanGuarantor', 'guarantee_document', lambda o: o.loan_request, ''),
    ('collateral_legal/', 'loans.LoanCollateralLegalDocument', 'file', lambda o: o.loan_request, 'legal'),
    (
        'agreement_signatures/', 'loans.LoanAgreementSignature', 'signature_image',
        lambda o: o.agreement.loan_request, 'legal',
    ),
    ('collateral/building/', 'collateral.BuildingImage', 'image', lambda o: o.building.loan_request, 'collateral'),
    ('collateral/land/', 'collateral.LandValuationImage', 'image', lambda o: o.land_valuation.loan_request, 'collateral'),
    ('collateral/other/', 'collateral.OtherCollateralItemImage', 'image', lambda o: o.item.loan_request, 'collateral'),
    (
        'collateral/revaluation/', 'collateral.CollateralRevaluationPhoto', 'image',
        lambda o: o.line.revaluation.loan_request, 'aftercare',
    ),
    ('collateral/insurance/', 'collateral.CollateralInsurancePolicy', 'file', lambda o: o.loan_request, 'aftercare'),
    ('collateral/release/', 'collateral.CollateralAftercare', 'release_letter', lambda o: o.loan_request, 'aftercare'),
    ('online_apply_docs/', 'applicant_portal.OnlineApplicationDocument', 'file', lambda o: o.application.loan_request, ''),
    (
        'online_apply_guarantors/', 'applicant_portal.OnlineApplicationGuarantor', 'guarantee_document',
        lambda o: o.application.loan_request, '',
    ),
)

# Blank templates staff download for reference — no customer data.
_ANY_STAFF_PREFIXES = ('document_type_samples/',)


def _can_open_loan_file(user, loan, extra: str) -> bool:
    from loans.views import _user_can_access_loan_documents, user_can_view_loan

    if loan is None:
        return False
    if user_can_view_loan(user, loan) or _user_can_access_loan_documents(user, loan):
        return True
    if extra == 'legal':
        from loans.legal_desk import user_can_access_legal_desk
        if user_can_access_legal_desk(user):
            return True
    if extra == 'aftercare':
        from collateral.aftercare import user_can_view
        if user_can_view(user, loan):
            return True
    if extra == 'collateral':
        from collateral.views import _can_access_collateral, _collateral_eligible_loans
        if _can_access_collateral(user) and _collateral_eligible_loans(user).filter(pk=loan.pk).exists():
            return True
    return False


def media_owner(relative: str) -> Optional[str]:
    """Short label for the kind of file at this path (None if unknown)."""
    for prefix, *_ in _LOAN_FILES:
        if relative.startswith(prefix):
            return prefix.rstrip('/')
    if relative.startswith('group_documents/'):
        return 'group_documents'
    if relative.startswith(_ANY_STAFF_PREFIXES):
        return 'document_type_samples'
    return None


def user_can_open_media(user, relative: str) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    if _is_admin(user):
        return True
    rel = (relative or '').replace('\\', '/').lstrip('/')
    if rel.startswith(_ANY_STAFF_PREFIXES):
        return True
    for prefix, model_path, field, to_loan, extra in _LOAN_FILES:
        if rel.startswith(prefix):
            return any(
                _can_open_loan_file(user, loan, extra)
                for loan in _loans_for(model_path, field, rel, to_loan)
            )
    if rel.startswith('group_documents/'):
        from group_lending.models import GroupDocument
        from group_lending.services import user_can_manage_group

        for doc in GroupDocument.objects.filter(file=rel).select_related('application__group'):
            app = doc.application
            if user_can_manage_group(user, app.group):
                return True
            if app.loan_request_id and _can_open_loan_file(user, app.loan_request, ''):
                return True
        return False
    # Unknown folder: admins only.
    return False
