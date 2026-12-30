"""Daily CBS loan file: read it, match rows to disbursed loans, show what would change, apply.

DECSI's core banking (Temenos) has no API for Loan Hub yet. Finance exports the loan
book as CSV or Excel and uploads it here (or drops it in the import folder). Each row is
matched to a loan by the CBS loan account recorded at disbursement. Applying a file:

* keeps a dated snapshot per loan and the latest figures (``CbsLoanPosition``);
* sets the arrears status from days past due (the file wins; the change goes into the
  arrears history as coming from CBS);
* feeds the outstanding balance to collateral coverage;
* marks closed loans "repaid — waiting for Finance to confirm";
* flags mismatches (written off in CBS but not here, closed with a balance, ...).

Nothing is saved at upload: the preview shows matches, unknown accounts, loans missing
from the file and every change, and only Apply writes them.
"""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import shutil
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

IMPORT_ROLES = {'finance_manager', 'accountant', 'admin', 'superadmin'}
MAX_LISTED = 500  # rows kept per preview list


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # text / money / int / date
    required: bool = False
    aliases: Tuple[str, ...] = ()


FIELDS: Tuple[Field, ...] = (
    Field('account_number', 'CBS loan account', 'text', True,
          ('account', 'loan_account', 'account_no', 'arrangement_id', 'contract_id', 'loan_id')),
    Field('as_of_date', 'Date of the figures', 'date', False, ('report_date', 'date', 'value_date', 'balance_date')),
    Field('customer_number', 'Customer number', 'text', False, ('customer', 'customer_id', 'customer_no', 'cif')),
    Field('principal_outstanding', 'Principal outstanding', 'money', False, ('principal', 'principal_balance')),
    Field('interest_outstanding', 'Interest outstanding', 'money', False, ('interest', 'interest_balance')),
    Field('total_outstanding', 'Total outstanding', 'money', False,
          ('outstanding', 'balance', 'outstanding_balance', 'total_balance')),
    Field('days_past_due', 'Days past due', 'int', False, ('dpd', 'days_overdue', 'arrears_days', 'overdue_days')),
    Field('overdue_amount', 'Overdue amount', 'money', False, ('arrears_amount', 'amount_overdue', 'overdue')),
    Field('last_payment_date', 'Last payment date', 'date', False, ('last_repayment_date', 'last_paid_date')),
    Field('last_payment_amount', 'Last payment amount', 'money', False, ('last_repayment_amount', 'last_paid_amount')),
    Field('status', 'Status (active / closed / written off)', 'text', False, ('loan_status', 'account_status')),
    Field('closed_date', 'Closing date', 'date', False, ('closure_date', 'settlement_date', 'close_date')),
    Field('reference', 'Closing reference', 'text', False, ('closing_reference', 'txn_reference', 'transaction_ref')),
)
FIELD_BY_KEY = {f.key: f for f in FIELDS}

CLOSED_WORDS = ('closed', 'settled', 'repaid', 'liquidated', 'paid off', 'paid_off', 'matured')
WRITTEN_OFF_WORDS = ('written', 'write off', 'write_off', 'writeoff', 'w/o')


# ---------------------------------------------------------------- permissions and settings

def can_import(user) -> bool:
    return bool(getattr(user, 'is_authenticated', False)
                and (getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in IMPORT_ROLES))


def get_settings():
    from loans.models import CbsImportSettings

    row = CbsImportSettings.objects.first()
    return row or CbsImportSettings.objects.create()


def import_folder() -> Optional[Path]:
    raw = getattr(settings, 'CBS_IMPORT_DIR', '') or ''
    return Path(raw) if raw else None


# ---------------------------------------------------------------- reading the file

def _norm(key: Any) -> str:
    from loans.excel_import import _norm_key
    return _norm_key(key)


def _cell(value: Any) -> str:
    from loans.excel_import import stringify

    if isinstance(value, float) and value != value:  # NaN
        return ''
    return stringify(value)


def read_rows(data: bytes, name: str) -> List[Dict[str, str]]:
    """Rows as {normalised header: text}. Everything is read as text so account numbers keep leading zeros."""
    lower = (name or '').lower()
    if lower.endswith('.xlsx') or lower.endswith('.xlsm'):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        header: Optional[List[str]] = None
        rows: List[Dict[str, str]] = []
        for values in ws.iter_rows(values_only=True):
            cells = [_cell(v) for v in values]
            if not any(cells):
                continue
            if header is None:
                header = [_norm(c) for c in cells]
                continue
            rows.append({h: cells[i] if i < len(cells) else '' for i, h in enumerate(header) if h})
        wb.close()
        return rows
    if lower.endswith('.xls'):
        raise ValueError('Save the file as .xlsx or .csv and upload it again.')
    text = None
    for enc in ('utf-8-sig', 'cp1252', 'latin-1'):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    header = None
    rows = []
    for cells in reader:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        if header is None:
            header = [_norm(c) for c in cells]
            continue
        rows.append({h: cells[i] if i < len(cells) else '' for i, h in enumerate(header) if h})
    return rows


def _column_names(column_map: Dict[str, str]) -> Dict[str, List[str]]:
    names = {}
    for f in FIELDS:
        mapped = (column_map or {}).get(f.key, '')
        names[f.key] = [_norm(mapped)] if mapped else [f.key, *f.aliases]
    return names


def _parse_value(kind: str, raw: str):
    from loans.excel_import import as_date, as_decimal, as_int

    raw = (raw or '').strip()
    if not raw:
        return None
    if kind == 'money':
        return as_decimal(raw.replace(' ', '').replace('ETB', '').replace('Br', ''))
    if kind == 'int':
        value = as_int(raw)
        if value is not None and value < 0:
            raise ValueError(f'Negative number: {raw!r}')
        return value
    if kind == 'date':
        for fmt in ('%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%Y%m%d'):
            try:
                from datetime import datetime
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
        return as_date(raw)
    return raw


def normalise_status(raw: str) -> str:
    from loans.models import CbsLoanPosition

    text = (raw or '').strip().lower()
    if any(w in text for w in WRITTEN_OFF_WORDS):
        return CbsLoanPosition.STATUS_WRITTEN_OFF
    if any(w in text for w in CLOSED_WORDS):
        return CbsLoanPosition.STATUS_CLOSED
    return CbsLoanPosition.STATUS_ACTIVE


def account_key(raw: str) -> str:
    return ''.join((raw or '').split()).upper()


def parse_rows(raw_rows: List[Dict[str, str]], *, column_map=None, default_as_of: Optional[date] = None):
    """(rows, missing_columns). Each row: line, values (JSON-safe), errors."""
    names = _column_names(column_map or {})
    present = set().union(*(r.keys() for r in raw_rows)) if raw_rows else set()
    missing = [FIELD_BY_KEY[k].label for k in ('account_number',) if not any(n in present for n in names[k])]
    has_figures = any(any(n in present for n in names[k]) for k in
                      ('total_outstanding', 'principal_outstanding', 'days_past_due', 'status'))
    if raw_rows and not has_figures:
        missing.append('at least one of total / principal outstanding, days past due or status')
    out = []
    for i, raw in enumerate(raw_rows, start=2):  # line 1 is the header
        values: Dict[str, Any] = {}
        errors: List[str] = []
        for f in FIELDS:
            text = next((raw.get(n, '') for n in names[f.key] if raw.get(n, '')), '')
            try:
                values[f.key] = _parse_value(f.kind, text)
            except ValueError as exc:
                errors.append(f'{f.label}: {exc}')
                values[f.key] = None
        if not values.get('account_number'):
            errors.append('No CBS loan account.')
        if values.get('as_of_date') is None:
            values['as_of_date'] = default_as_of
        if values.get('as_of_date') is None:
            errors.append('No date for the figures.')
        if values.get('total_outstanding') is None and (
                values.get('principal_outstanding') is not None or values.get('interest_outstanding') is not None):
            values['total_outstanding'] = (values.get('principal_outstanding') or Decimal('0')) + (
                values.get('interest_outstanding') or Decimal('0'))
        values['status'] = normalise_status(values.get('status') or '')
        out.append({'line': i, 'values': _jsonable(values), 'errors': errors})
    return out, missing


def _jsonable(values: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in values.items():
        if isinstance(v, Decimal):
            out[k] = str(v)
        elif isinstance(v, date):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def _dec(v) -> Optional[Decimal]:
    return Decimal(v) if v not in (None, '') else None


def _date(v) -> Optional[date]:
    return date.fromisoformat(v) if v else None


# ---------------------------------------------------------------- matching and preview

def arrears_from_dpd(dpd: Optional[int], status: str) -> Optional[str]:
    from loans.models import CbsLoanPosition, LoanRequest

    if status == CbsLoanPosition.STATUS_WRITTEN_OFF:
        return LoanRequest.ARREARS_NPL
    if status == CbsLoanPosition.STATUS_CLOSED:
        return LoanRequest.ARREARS_CURRENT
    if dpd is None:
        return None
    if dpd <= 0:
        return LoanRequest.ARREARS_CURRENT
    if dpd <= 30:
        return LoanRequest.ARREARS_30
    if dpd <= 60:
        return LoanRequest.ARREARS_60
    if dpd <= 90:
        return LoanRequest.ARREARS_90
    return LoanRequest.ARREARS_NPL


ARREARS_RANK = {'': 0, 'current': 0, 'dpd_30': 1, 'dpd_60': 2, 'dpd_90': 3, 'npl': 4}


def _booked_loans():
    from loans.models import LoanRequest

    return LoanRequest.objects.filter(
        disbursement_status__in=(LoanRequest.DISBURSE_DISBURSED, LoanRequest.DISBURSE_PARTIAL),
    )


def _finished(loan) -> bool:
    """Repaid / released / taken: no longer expected in the CBS file."""
    care = getattr(loan, 'collateral_aftercare', None)
    if care is not None and (care.is_repaid or care.status in ('released', 'foreclosed')):
        return True
    pos = getattr(loan, 'cbs_position', None)
    return bool(pos is not None and pos.cbs_status != pos.STATUS_ACTIVE)


def mismatches_for(loan, values: Dict[str, Any]) -> List[str]:
    from loans.models import CbsLoanPosition, LoanRequest

    status = values['status']
    total = _dec(values.get('total_outstanding'))
    out = []
    if status == CbsLoanPosition.STATUS_WRITTEN_OFF and loan.writeoff_status != LoanRequest.WRITEOFF_APPROVED:
        out.append('CBS shows the loan written off, but no write-off is approved in Loan Hub.')
    if (loan.writeoff_status == LoanRequest.WRITEOFF_APPROVED and status == CbsLoanPosition.STATUS_ACTIVE
            and total and total > 0):
        out.append('A write-off is approved in Loan Hub, but CBS still shows the loan active.')
    if status == CbsLoanPosition.STATUS_CLOSED and loan.workout_status == LoanRequest.WORKOUT_REQUESTED:
        out.append('CBS shows the loan closed while a workout request is open in Loan Hub.')
    if status == CbsLoanPosition.STATUS_CLOSED and total and total > 0:
        out.append(f'CBS shows the loan closed with a balance of ETB {total:,.2f}.')
    return out


def build_preview(rows: List[Dict[str, Any]], *, limit: Optional[int] = MAX_LISTED) -> Dict[str, Any]:
    """What applying these rows would do, without saving anything (lists cut to ``limit``)."""
    from loans.models import CbsLoanPosition, LoanRequest

    booked = list(_booked_loans().select_related('cbs_position', 'collateral_aftercare', 'branch'))
    by_account = {}
    for loan in booked:
        key = account_key(loan.cbs_loan_account)
        if key:
            by_account[key] = loan
    bad, unknown, older, matched = [], [], [], []
    seen: Dict[str, int] = {}
    duplicates = []
    for row in rows:
        v = row['values']
        if row['errors']:
            bad.append({'line': row['line'], 'account': v.get('account_number') or '', 'errors': row['errors']})
            continue
        key = account_key(v['account_number'])
        if key in seen:
            duplicates.append({'line': row['line'], 'account': v['account_number'], 'first_line': seen[key]})
            continue
        seen[key] = row['line']
        loan = by_account.get(key)
        if loan is None:
            unknown.append({'line': row['line'], 'account': v['account_number'],
                            'customer_number': v.get('customer_number') or '',
                            'total': v.get('total_outstanding'), 'status': v['status']})
            continue
        pos = getattr(loan, 'cbs_position', None)
        as_of = _date(v['as_of_date'])
        if pos is not None and pos.as_of_date > as_of:
            older.append({'line': row['line'], 'account': v['account_number'], 'loan_id': loan.pk,
                          'loan_code': loan.loan_request_id, 'as_of': v['as_of_date'],
                          'have': pos.as_of_date.isoformat()})
            continue
        changes = []
        new_arrears = arrears_from_dpd(v.get('days_past_due'), v['status'])
        old_arrears = loan.arrears_status or LoanRequest.ARREARS_CURRENT
        if new_arrears and new_arrears != old_arrears:
            changes.append({'what': 'arrears', 'from': old_arrears, 'to': new_arrears,
                            'worse': ARREARS_RANK.get(new_arrears, 0) > ARREARS_RANK.get(old_arrears, 0)})
        old_total = pos.total_outstanding if pos is not None else None
        new_total = _dec(v.get('total_outstanding'))
        if new_total is not None and new_total != old_total:
            changes.append({'what': 'balance', 'from': str(old_total) if old_total is not None else None,
                            'to': str(new_total)})
        care = getattr(loan, 'collateral_aftercare', None)
        already_repaid = care is not None and care.is_repaid
        if v['status'] == CbsLoanPosition.STATUS_CLOSED and not already_repaid:
            changes.append({'what': 'closed', 'to': v.get('closed_date') or v['as_of_date']})
        if v['status'] == CbsLoanPosition.STATUS_WRITTEN_OFF and (pos is None or pos.cbs_status != v['status']):
            changes.append({'what': 'written_off'})
        matched.append({
            'line': row['line'], 'account': v['account_number'], 'loan_id': loan.pk,
            'loan_code': loan.loan_request_id, 'applicant': loan.applicant_name,
            'branch': getattr(loan.branch, 'name', ''), 'changes': changes,
            'mismatches': mismatches_for(loan, v),
        })
    in_file = set(seen)
    missing = [
        {'loan_id': loan.pk, 'loan_code': loan.loan_request_id, 'applicant': loan.applicant_name,
         'account': loan.cbs_loan_account, 'branch': getattr(loan.branch, 'name', '')}
        for loan in booked
        if account_key(loan.cbs_loan_account) and account_key(loan.cbs_loan_account) not in in_file
        and not _finished(loan)
    ]
    no_account = [
        {'loan_id': loan.pk, 'loan_code': loan.loan_request_id, 'applicant': loan.applicant_name,
         'customer_number': loan.customer_number or '', 'branch': getattr(loan.branch, 'name', '')}
        for loan in booked if not account_key(loan.cbs_loan_account) and not _finished(loan)
    ]
    changed = [m for m in matched if m['changes']]
    return {
        'counts': {
            'rows': len(rows), 'matched': len(matched), 'changed': len(changed), 'unknown': len(unknown),
            'bad': len(bad), 'older': len(older), 'duplicates': len(duplicates), 'missing': len(missing),
            'worse': sum(1 for m in matched for c in m['changes'] if c.get('worse')),
            'closed': sum(1 for m in matched for c in m['changes'] if c['what'] == 'closed'),
            'mismatches': sum(1 for m in matched if m['mismatches']),
        },
        'matched': matched[:limit],
        'unknown': unknown[:limit],
        'bad': bad[:limit],
        'older': older[:limit],
        'duplicates': duplicates[:limit],
        'missing': missing[:limit],
        'no_account': no_account[:limit],
    }


def applied_duplicate(sha: str, exclude_pk=None):
    from loans.models import CbsImportBatch

    qs = CbsImportBatch.objects.filter(file_sha256=sha, status=CbsImportBatch.STATUS_APPLIED)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return qs.first()


def create_batch(data: bytes, name: str, user, *, as_of: Optional[date] = None, source: str = 'upload'):
    """Read and check a file; saves the batch as a preview (nothing applied)."""
    from loans.models import CbsImportBatch

    sha = hashlib.sha256(data).hexdigest()
    batch = CbsImportBatch(original_name=(name or 'cbs-file')[:255], file_sha256=sha, source=source,
                           uploaded_by=user if getattr(user, 'is_authenticated', False) else None)
    batch.file.save(Path(name or 'cbs-file.csv').name, ContentFile(data), save=False)
    dup = applied_duplicate(sha)
    try:
        if dup is not None:
            raise ValueError(f'This exact file was already applied on {dup.applied_at:%d %b %Y %H:%M}.')
        raw = read_rows(data, name)
        if not raw:
            raise ValueError('The file has no data rows.')
        rows, missing_cols = parse_rows(raw, column_map=get_settings().column_map, default_as_of=as_of)
        if missing_cols:
            raise ValueError('Columns not found: ' + '; '.join(missing_cols)
                             + '. Check the column names under "Column names" on the import page.')
    except ValueError as exc:
        batch.status = CbsImportBatch.STATUS_FAILED
        batch.error = str(exc)
        batch.save()
        return batch
    except Exception as exc:  # unreadable file
        logger.warning('CBS file %s could not be read', name, exc_info=True)
        batch.status = CbsImportBatch.STATUS_FAILED
        batch.error = f'The file could not be read ({exc.__class__.__name__}). Upload a CSV or .xlsx file.'
        batch.save()
        return batch
    batch.rows = rows
    dates = [r['values']['as_of_date'] for r in rows if r['values'].get('as_of_date')]
    batch.as_of_date = _date(max(dates)) if dates else as_of
    batch.preview = build_preview(rows)
    batch.save()
    return batch


def refresh_preview(batch) -> None:
    batch.preview = build_preview(batch.rows)
    batch.save(update_fields=['preview'])


def link_account(batch, loan_id: int, account: str, user) -> None:
    """Record an unknown account on a disbursed loan that has none, then re-check the file."""
    loan = _booked_loans().filter(pk=loan_id).first()
    if loan is None:
        raise ValueError('Choose a disbursed loan.')
    if account_key(loan.cbs_loan_account):
        raise ValueError(f'Loan {loan.loan_request_id} already has CBS account {loan.cbs_loan_account}.')
    if not any(account_key(r['values'].get('account_number') or '') == account_key(account) for r in batch.rows):
        raise ValueError('That account is not in this file.')
    loan.cbs_loan_account = account.strip()[:120]
    loan.save(update_fields=['cbs_loan_account'])
    from loans.security import log_security_event
    log_security_event('cbs_account_linked', user=user,
                       detail={'loan': loan.loan_request_id, 'account': loan.cbs_loan_account, 'batch': batch.pk})
    refresh_preview(batch)


# ---------------------------------------------------------------- apply

def _notify_worse(loan, old: str, new: str) -> None:
    from loans.models import LoanNotification, LoanRequest
    from loans.services.notifications import notify_users

    labels = dict(LoanRequest.ARREARS_CHOICES)
    people = list(get_user_model().objects.filter(role='branch_manager', branch_id=loan.branch_id, is_active=True)) \
        if loan.branch_id else []
    if loan.assigned_loan_officer_id:
        people.append(loan.assigned_loan_officer)
    from django.urls import reverse
    notify_users(people, loan_request=loan, kind=LoanNotification.KIND_CBS_ARREARS,
                 title=f'Arrears worse: {loan.loan_request_id}',
                 message=f'CBS shows {loan.applicant_name}\'s loan {labels.get(new, new)} '
                         f'(was {labels.get(old or "current", old)}).',
                 url=reverse('collections_loan', args=[loan.pk]))


def apply_batch(batch, user) -> Dict[str, Any]:
    from loans.models import (
        CbsImportBatch, CbsLoanPosition, CbsLoanSnapshot, LoanArrearsEvent, LoanRequest,
    )

    if batch.status != CbsImportBatch.STATUS_PREVIEW:
        raise ValueError('Only a checked file that is not applied yet can be applied.')
    dup = applied_duplicate(batch.file_sha256, exclude_pk=batch.pk)
    if dup is not None:
        raise ValueError(f'This exact file was already applied on {dup.applied_at:%d %b %Y %H:%M}.')
    who = user if getattr(user, 'is_authenticated', False) else None
    alert = get_settings().alert_on_worse_arrears
    rows_by_line = {r['line']: r for r in batch.rows}
    summary = {'snapshots': 0, 'arrears_changed': 0, 'worse': 0, 'closed': 0, 'balances': 0, 'mismatches': 0}
    touched: List[int] = []
    worse: List[Tuple[Any, str, str]] = []
    with transaction.atomic():
        CbsImportBatch.objects.select_for_update().filter(pk=batch.pk).first()
        preview = build_preview(batch.rows)  # fresh: loans may have changed since the check
        all_matched = build_preview(batch.rows, limit=None)['matched']
        for m in all_matched:
            v = rows_by_line[m['line']]['values']
            loan = LoanRequest.objects.select_for_update().get(pk=m['loan_id'])
            snap = CbsLoanSnapshot.objects.create(
                batch=batch, loan_request=loan, account_number=v['account_number'][:120],
                as_of_date=_date(v['as_of_date']),
                principal_outstanding=_dec(v.get('principal_outstanding')),
                interest_outstanding=_dec(v.get('interest_outstanding')),
                total_outstanding=_dec(v.get('total_outstanding')),
                days_past_due=v.get('days_past_due'), overdue_amount=_dec(v.get('overdue_amount')),
                last_payment_date=_date(v.get('last_payment_date')),
                last_payment_amount=_dec(v.get('last_payment_amount')),
                cbs_status=v['status'], closed_on=_date(v.get('closed_date')),
                reference=(v.get('reference') or '')[:120],
            )
            summary['snapshots'] += 1
            care = getattr(loan, 'collateral_aftercare', None)
            already_repaid = care is not None and care.is_repaid
            pos, _ = CbsLoanPosition.objects.update_or_create(loan_request=loan, defaults={
                'snapshot': snap, 'as_of_date': snap.as_of_date,
                'principal_outstanding': snap.principal_outstanding, 'total_outstanding': snap.total_outstanding,
                'days_past_due': snap.days_past_due, 'overdue_amount': snap.overdue_amount,
                'last_payment_date': snap.last_payment_date, 'last_payment_amount': snap.last_payment_amount,
                'cbs_status': snap.cbs_status, 'closed_on': snap.closed_on, 'reference': snap.reference,
                'repaid_pending': snap.cbs_status == CbsLoanPosition.STATUS_CLOSED and not already_repaid,
                'mismatches': m['mismatches'],
            })
            if pos.repaid_pending:
                summary['closed'] += 1
            if m['mismatches']:
                summary['mismatches'] += 1
            new_arrears = arrears_from_dpd(snap.days_past_due, snap.cbs_status)
            old_arrears = loan.arrears_status or LoanRequest.ARREARS_CURRENT
            if new_arrears and new_arrears != old_arrears:
                loan.arrears_status = new_arrears
                loan.save(update_fields=['arrears_status'])
                LoanArrearsEvent.objects.create(loan_request=loan, from_status=old_arrears, to_status=new_arrears,
                                                source='cbs_sync', changed_by=who)
                summary['arrears_changed'] += 1
                if ARREARS_RANK.get(new_arrears, 0) > ARREARS_RANK.get(old_arrears, 0):
                    summary['worse'] += 1
                    worse.append((loan, old_arrears, new_arrears))
            if snap.total_outstanding is not None and not already_repaid:
                from collateral.aftercare import aftercare_for
                care = aftercare_for(loan)
                if care.cbs_balance_as_of is None or care.cbs_balance_as_of <= snap.as_of_date:
                    care.cbs_balance = snap.total_outstanding
                    care.cbs_balance_as_of = snap.as_of_date
                    care.cbs_balance_by = who
                    care.save(update_fields=['cbs_balance', 'cbs_balance_as_of', 'cbs_balance_by', 'updated_at'])
                    summary['balances'] += 1
            touched.append(loan.pk)
        batch.status = CbsImportBatch.STATUS_APPLIED
        batch.applied_by = who
        batch.applied_at = timezone.now()
        batch.preview = preview
        batch.summary = {**summary, 'missing': preview['counts']['missing'], 'unknown': preview['counts']['unknown'],
                         'bad': preview['counts']['bad'], 'older': preview['counts']['older']}
        batch.save()
        from loans.security import log_security_event
        log_security_event('cbs_file_applied', user=who, username='' if who else 'import folder',
                           detail={'batch': batch.pk, 'file': batch.original_name,
                                   'as_of': str(batch.as_of_date), **summary})
    # After the commit: alerts and collateral attention (never undo the import if these fail).
    if alert:
        for loan, old, new in worse:
            try:
                _notify_worse(loan, old, new)
            except Exception:
                logger.warning('arrears alert failed for loan %s', loan.pk, exc_info=True)
    from collateral.aftercare import refresh_attention
    from loans.models import LoanRequest as LR
    for loan in LR.objects.filter(pk__in=touched):
        try:
            refresh_attention(loan)
        except Exception:
            logger.warning('collateral attention refresh failed for loan %s', loan.pk, exc_info=True)
    from loans.collections_followup import refresh_loans
    refresh_loans(touched)  # collections stages, deadlines and promises
    from loans.provisioning import refresh_loans as classify_loans
    classify_loans(touched)  # loan class and provision from the new days past due
    from loans.early_warning import refresh_loans as warn_loans
    warn_loans(touched)  # early warning on current loans
    from loans.writeoff import cbs_refresh
    cbs_refresh(touched)  # recovery cases: written off in CBS, payments on written-off loans
    from loans.repeat_loans import refresh as repeat_refresh
    for loan in LR.objects.filter(pk__in=touched, repeat_loans__isnull=True):
        try:
            repeat_refresh(loan)
        except Exception:
            logger.warning('repeat loan check failed for loan %s', loan.pk, exc_info=True)
    return batch.summary


def discard_batch(batch) -> None:
    from loans.models import CbsImportBatch

    if batch.status != CbsImportBatch.STATUS_PREVIEW:
        raise ValueError('Only a file that is not applied can be discarded.')
    batch.status = CbsImportBatch.STATUS_DISCARDED
    batch.rows = []
    batch.save(update_fields=['status', 'rows'])


# ---------------------------------------------------------------- repaid confirmation

def repaid_pending_positions(user=None):
    from loans.models import CbsLoanPosition

    qs = CbsLoanPosition.objects.filter(repaid_pending=True).select_related('loan_request', 'loan_request__branch')
    if user is not None and not (getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in IMPORT_ROLES):
        return qs.none()
    return qs.order_by('closed_on', 'as_of_date')


def confirm_repaid_from_cbs(positions: Iterable, user) -> Tuple[int, List[str]]:
    from collateral.aftercare import confirm_repaid

    done, errors = 0, []
    for pos in positions:
        loan = pos.loan_request
        ref = pos.reference or f'{loan.cbs_loan_account} closed (CBS file {pos.as_of_date:%d %b %Y})'
        try:
            confirm_repaid(loan, user, repaid_on=pos.closed_on or pos.as_of_date, cbs_reference=ref[:80])
        except ValueError as exc:
            errors.append(f'{loan.loan_request_id}: {exc}')
            continue
        pos.repaid_pending = False
        pos.save(update_fields=['repaid_pending', 'updated_at'])
        done += 1
    return done, errors


# ---------------------------------------------------------------- freshness

def latest_applied():
    from loans.models import CbsImportBatch

    return (CbsImportBatch.objects.filter(status=CbsImportBatch.STATUS_APPLIED, as_of_date__isnull=False)
            .order_by('-as_of_date', '-applied_at').first())


def stale_info(today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """None when figures are fresh or no file was ever applied; else how old they are."""
    batch = latest_applied()
    if batch is None:
        return None
    today = today or timezone.localdate()
    age = (today - batch.as_of_date).days
    limit = get_settings().stale_after_days
    if age <= limit:
        return None
    return {'as_of': batch.as_of_date, 'days': age, 'limit': limit}


def warn_if_stale() -> bool:
    """Once a day, tell Finance when the newest applied CBS figures are too old. True if sent."""
    from django.urls import reverse

    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    info = stale_info()
    if info is None:
        return False
    title = 'CBS figures are out of date'
    today_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    if LoanNotification.objects.filter(kind=LoanNotification.KIND_CBS_IMPORT, title=title,
                                       created_at__gte=today_start).exists():
        return False
    people = get_user_model().objects.filter(role='finance_manager', is_active=True)
    return bool(notify_users(
        people, loan_request=None, kind=LoanNotification.KIND_CBS_IMPORT, title=title,
        message=(f'The newest CBS loan file applied is from {info["as_of"]:%d %b %Y} ({info["days"]} days ago). '
                 'Arrears, balances and PAR are out of date until today\'s file is uploaded.'),
        url=reverse('cbs_import'),
    ))


# ---------------------------------------------------------------- import folder

def process_folder() -> Dict[str, int]:
    """Hourly: apply new CSV / .xlsx files dropped in CBS_IMPORT_DIR, then move them to processed/ or failed/."""
    from loans.models import CbsImportBatch, LoanNotification
    from loans.services.notifications import notify_users

    folder = import_folder()
    counts = {'applied': 0, 'failed': 0, 'duplicates': 0}
    if folder is None or not folder.is_dir():
        return counts
    for path in sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in ('.csv', '.xlsx')):
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if applied_duplicate(sha) is not None:
            _move(path, folder / 'processed')
            counts['duplicates'] += 1
            continue
        batch = create_batch(data, path.name, None, as_of=timezone.localdate(
            timezone.datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.get_current_timezone())),
            source=CbsImportBatch.SOURCE_FOLDER)
        if batch.status == CbsImportBatch.STATUS_FAILED:
            _move(path, folder / 'failed')
            counts['failed'] += 1
            text = f'{path.name} could not be imported: {batch.error}'
        else:
            try:
                s = apply_batch(batch, None)
            except ValueError as exc:
                batch.status = CbsImportBatch.STATUS_FAILED
                batch.error = str(exc)
                batch.save(update_fields=['status', 'error'])
                _move(path, folder / 'failed')
                counts['failed'] += 1
                text = f'{path.name} could not be applied: {exc}'
            else:
                _move(path, folder / 'processed')
                counts['applied'] += 1
                text = (f'{path.name}: {s["snapshots"]} loans updated, {s["worse"]} with worse arrears, '
                        f'{s["closed"]} closed (waiting for your confirmation), {s["missing"]} missing from the file, '
                        f'{s["unknown"]} unknown accounts.')
        from django.urls import reverse
        people = get_user_model().objects.filter(role='finance_manager', is_active=True)
        notify_users(people, loan_request=None, kind=LoanNotification.KIND_CBS_IMPORT, title='CBS loan file',
                     message=text, url=reverse('cbs_import_detail', args=[batch.pk]))
    return counts


def _move(path: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    dest = target / path.name
    if dest.exists():
        dest = target / f'{path.stem}-{timezone.now():%Y%m%d%H%M%S}{path.suffix}'
    shutil.move(str(path), str(dest))


# ---------------------------------------------------------------- template

def template_rows() -> Tuple[List[str], List[List[str]]]:
    header = [f.key for f in FIELDS]
    today = timezone.localdate().isoformat()
    sample = [
        ['0101LD2600001', today, '1000123', '85000.00', '2100.00', '87100.00', '0', '0', '', '', 'active', '', ''],
        ['0101LD2600002', today, '1000456', '40000.00', '900.00', '40900.00', '45', '6200.00', '', '', 'active', '', ''],
        ['0101LD2600003', today, '1000789', '0', '0', '0', '0', '0', '', '', 'closed', today, 'FT2612345'],
    ]
    return header, sample


def template_csv() -> bytes:
    header, sample = template_rows()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(sample)
    return buf.getvalue().encode('utf-8-sig')
