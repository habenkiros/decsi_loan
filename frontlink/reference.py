"""
Reference data the front needs to run Digital Apply: districts, branches, loan
products, collateral types, document types and checklists, and the portal settings.

The core owns these tables and sends full copies (same primary keys, so the
portal's foreign keys line up). The front never edits them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

from django.apps import apps
from django.core import serializers
from django.db import models, transaction

# Parents before children.
MODELS = (
    'loans.District',
    'loans.Branch',
    'loans.LoanCategory',
    'loans.CollateralType',
    'loans.LoanApplicationDocumentType',
    'loans.LoanCategoryDocumentRequirement',
    'applicant_portal.ApplicantPortalSettings',
)

# Files stay on the core: the front copy does not carry them.
_STRIP_FILES = True


def _model(label):
    return apps.get_model(label)


def build_rows() -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for label in MODELS:
        model = _model(label)
        rows = json.loads(serializers.serialize('json', model.objects.order_by('pk')))
        if _STRIP_FILES:
            file_fields = [
                f.name for f in model._meta.fields if isinstance(f, models.FileField)
            ]
            for row in rows:
                for name in file_fields:
                    row['fields'][name] = ''
        out[label] = rows
    return out


def capabilities() -> Dict[str, Any]:
    """What the core can do live, so front pages behave as they would here."""
    from loans.services.customer import customer_api_is_live
    from loans.services.fayda import fayda_api_is_live, fayda_otp_required

    try:
        from loans.compliance.sanctions_screen import provider_mode
        sanctions = provider_mode() != 'off'
    except Exception:
        sanctions = False
    return {
        'customer_api_live': bool(customer_api_is_live()),
        'fayda_live': bool(fayda_api_is_live()),
        'fayda_otp_required': bool(fayda_otp_required()),
        'sanctions_enabled': bool(sanctions),
    }


def build_payload() -> Dict[str, Any]:
    return {'rows': build_rows(), 'capabilities': capabilities()}


def fingerprint(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


@transaction.atomic
def apply_payload(payload: Dict[str, Any]) -> Dict[str, int]:
    """Front: replace the reference tables with the core's copy."""
    from frontlink.models import LinkState
    from frontlink.roles import current_db_alias
    from django.utils import timezone

    alias = current_db_alias() or 'default'
    counts: Dict[str, int] = {}
    rows_by_label = payload.get('rows') or {}
    for label in MODELS:
        rows = rows_by_label.get(label)
        if rows is None:
            continue
        model = _model(label)
        keep = set()
        objs = serializers.deserialize('json', json.dumps(rows), ignorenonexistent=True)
        for obj in objs:
            obj.save(using=alias)
            keep.add(obj.object.pk)
        counts[label] = len(keep)
        # Rows the core deleted. Some are still used by drafts here (PROTECT): leave those.
        for stale in model.objects.using(alias).exclude(pk__in=keep):
            try:
                with transaction.atomic(using=alias):
                    stale.delete()
            except models.ProtectedError:
                continue
            except Exception:
                continue
    _reset_sequences(alias)
    state = LinkState.get()
    state.capabilities = payload.get('capabilities') or {}
    state.reference_received_at = timezone.now()
    state.save()
    return counts


def _reset_sequences(alias):
    from django.db import connections

    conn = connections[alias]
    sql = conn.ops.sequence_reset_sql(no_style(), [_model(label) for label in MODELS])
    if not sql:
        return
    with conn.cursor() as cursor:
        for statement in sql:
            cursor.execute(statement)


def no_style():
    from django.core.management.color import no_style as _ns

    return _ns()

