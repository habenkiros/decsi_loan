"""
Front: what an outbox item carries when the core collects it.

A submitted application is described at collection time (not stored in the outbox),
so the payload always matches what is on the front now. Files are listed with their
checksum; the core downloads each one separately and checks it.
"""

from __future__ import annotations

from typing import Any, Dict, List

from frontlink.serial import fields_of, sha256_of

ACCOUNT_FIELDS = (
    'public_id', 'full_name', 'phone_number', 'customer_number', 'email',
    'preferred_language', 'is_active', 'terms_accepted_at', 'customer_profile_snapshot',
    'fayda_fin', 'fayda_status', 'fayda_verified_at', 'fayda_kyc_snapshot',
    'preferred_branch_id', 'created_at',
)
APPLICATION_FIELDS = (
    'public_id', 'applicant_name', 'applicant_name_en', 'phone_number', 'email',
    'customer_number', 'customer_history', 'category_id', 'collateral_id', 'branch_id',
    'amount_requested', 'reason', 'processing_fee_amount', 'payment_status',
    'payment_reference', 'payment_paid_at', 'payment_method', 'created_at', 'submitted_at',
)
GUARANTOR_FIELDS = (
    'full_name', 'full_name_en', 'phone_number', 'relationship', 'id_number', 'address',
    'monthly_income_etb', 'guarantee_document_name', 'created_at',
)
DOCUMENT_FIELDS = ('document_type_id', 'original_filename', 'file_size', 'uploaded_at')
PAYMENT_FIELDS = (
    'provider', 'method', 'amount', 'currency', 'phone_number', 'tx_ref',
    'provider_reference', 'status', 'message', 'raw_response', 'is_mock', 'created_at', 'paid_at',
)


def _file_entry(key: str, field_file, name: str) -> Dict[str, Any]:
    digest, size = sha256_of(field_file)
    return {'key': key, 'name': name, 'sha256': digest, 'size': size}


def submit_payload(application) -> Dict[str, Any]:
    from loans.models import ProcessingFeePayment

    files: List[Dict[str, Any]] = []
    documents = []
    for doc in application.documents.all().order_by('id'):
        key = f'doc:{doc.pk}'
        row = fields_of(doc, DOCUMENT_FIELDS)
        row['file_key'] = key if doc.file else ''
        documents.append(row)
        if doc.file:
            files.append(_file_entry(key, doc.file, doc.original_filename or doc.file.name.rsplit('/', 1)[-1]))
    guarantors = []
    for g in application.guarantors.all().order_by('created_at', 'id'):
        row = fields_of(g, GUARANTOR_FIELDS)
        key = f'guarantor:{g.pk}'
        row['file_key'] = key if g.guarantee_document else ''
        guarantors.append(row)
        if g.guarantee_document:
            files.append(_file_entry(
                key, g.guarantee_document,
                g.guarantee_document_name or g.guarantee_document.name.rsplit('/', 1)[-1],
            ))
    payments = [
        fields_of(p, PAYMENT_FIELDS)
        for p in ProcessingFeePayment.objects.filter(online_application=application).order_by('created_at')
    ]
    return {
        'account': fields_of(application.applicant, ACCOUNT_FIELDS),
        'application': fields_of(application, APPLICATION_FIELDS),
        'documents': documents,
        'guarantors': guarantors,
        'payments': payments,
        'files': files,
    }


def file_for_key(application, key: str):
    """The stored file behind a payload file key, or None."""
    kind, _, raw_id = (key or '').partition(':')
    try:
        pk = int(raw_id)
    except ValueError:
        return None
    if kind == 'doc':
        doc = application.documents.filter(pk=pk).first()
        return doc.file if doc and doc.file else None
    if kind == 'guarantor':
        g = application.guarantors.filter(pk=pk).first()
        return g.guarantee_document if g and g.guarantee_document else None
    return None


def item_payload(item) -> Dict[str, Any]:
    from applicant_portal.models import OnlineApplication
    from frontlink.models import FrontOutbox

    if item.kind == FrontOutbox.KIND_SUBMIT:
        app = (
            OnlineApplication.objects.select_related('applicant')
            .filter(public_id=item.ref).first()
        )
        if app is None:
            return {'missing': True}
        return submit_payload(app)
    if item.kind == 'field.capture':
        from fieldapi.front_side import capture_payload
        from fieldapi.models import FieldCapture

        capture = FieldCapture.objects.select_related('device').filter(pk=item.ref).first()
        return capture_payload(capture) if capture is not None else {'missing': True}
    return dict(item.payload or {})
