"""
Move Digital Apply to the external front.

  On today's server (before switching it to CREDITNEXA_ROLE=core):
      python manage.py frontlink_moveover export /backups/apply_moveover.zip

  On the new front (CREDITNEXA_ROLE=front, migrated, empty):
      python manage.py frontlink_moveover import /path/apply_moveover.zip

The file holds every applicant account (with its password hash, so people keep
signing in), unfinished drafts with their documents, submitted applications with
their current status, and the applicants' notices — plus the reference data the
portal needs. It contains personal data: move it by a secure channel and delete
it afterwards.
"""

from __future__ import annotations

import json
import zipfile

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from frontlink import roles
from frontlink.serial import fields_of, jsonable, to_datetime, to_decimal

ACCOUNT_FIELDS = (
    'public_id', 'full_name', 'phone_number', 'customer_number', 'email', 'password_hash',
    'preferred_language', 'is_active', 'terms_accepted_at', 'customer_profile_snapshot',
    'fayda_fin', 'fayda_status', 'fayda_verified_at', 'fayda_kyc_snapshot', 'preferred_branch_id',
    'failed_login_attempts', 'locked_until', 'password_changed_at', 'created_at', 'last_login_at',
)
APP_FIELDS = (
    'public_id', 'status', 'applicant_name', 'applicant_name_en', 'phone_number', 'email',
    'customer_number', 'customer_history', 'category_id', 'collateral_id', 'branch_id',
    'amount_requested', 'reason', 'processing_fee_amount', 'payment_status', 'payment_reference',
    'payment_paid_at', 'payment_method', 'withdrawn_at', 'withdraw_reason', 'last_reminder_at',
    'reminder_count', 'queue_id', 'created_at', 'submitted_at',
)
DATETIME_FIELDS = {
    'terms_accepted_at', 'fayda_verified_at', 'locked_until', 'password_changed_at', 'created_at',
    'last_login_at', 'payment_paid_at', 'withdrawn_at', 'last_reminder_at', 'submitted_at',
    'uploaded_at', 'paid_at',
}
DECIMAL_FIELDS = {'amount_requested', 'processing_fee_amount', 'monthly_income_etb', 'amount'}


def _read(field_file):
    if not field_file:
        return None
    try:
        field_file.open('rb')
        try:
            return field_file.read()
        finally:
            field_file.close()
    except (FileNotFoundError, OSError, ValueError):
        return None


def _value(name, raw):
    if name in DATETIME_FIELDS:
        return to_datetime(raw)
    if name in DECIMAL_FIELDS:
        return to_decimal(raw)
    return raw


class Command(BaseCommand):
    help = 'Export Digital Apply data from this server, or import it on the new front.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['export', 'import'])
        parser.add_argument('path')

    def handle(self, *args, action, path, **options):
        if action == 'export':
            if roles.is_front():
                raise CommandError('Export runs on the Hub server, not on the front.')
            self._export(path)
        else:
            if not roles.is_front():
                raise CommandError('Import runs on the front (CREDITNEXA_ROLE=front).')
            self._import(path)

    # ------------------------------------------------------------------ export
    def _export(self, path):
        from applicant_portal.models import ApplicantAccount, ApplicantNotification, OnlineApplication
        from frontlink.reference import build_payload
        from frontlink.snapshot import message_payload
        from loans.models import ProcessingFeePayment

        manifest = {'reference': build_payload(), 'accounts': [], 'applications': [], 'notices': []}
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for acct in ApplicantAccount.objects.order_by('pk'):
                manifest['accounts'].append(fields_of(acct, ACCOUNT_FIELDS))
            apps = OnlineApplication.objects.select_related('applicant', 'loan_request').order_by('pk')
            for app in apps:
                row = fields_of(app, APP_FIELDS)
                row['account'] = str(app.applicant.public_id)
                row['documents'], row['guarantors'], row['payments'] = [], [], []
                if app.loan_request_id:
                    row['snapshot'] = message_payload(app)['snapshot']
                    row['queue_id'] = app.queue_id or app.loan_request.loan_request_id
                else:
                    for doc in app.documents.all():
                        raw = _read(doc.file)
                        name = f'files/doc-{doc.pk}'
                        if raw is not None:
                            zf.writestr(name, raw)
                        row['documents'].append({
                            **fields_of(doc, ('document_type_id', 'original_filename', 'file_size', 'uploaded_at')),
                            'zip_name': name if raw is not None else '',
                            'file_name': doc.file.name.rsplit('/', 1)[-1] if doc.file else '',
                        })
                    for g in app.guarantors.all():
                        raw = _read(g.guarantee_document)
                        name = f'files/guarantor-{g.pk}'
                        if raw is not None:
                            zf.writestr(name, raw)
                        row['guarantors'].append({
                            **fields_of(g, ('full_name', 'full_name_en', 'phone_number', 'relationship',
                                            'id_number', 'address', 'monthly_income_etb',
                                            'guarantee_document_name', 'created_at')),
                            'zip_name': name if raw is not None else '',
                        })
                    for p in ProcessingFeePayment.objects.filter(online_application=app):
                        row['payments'].append(fields_of(p, (
                            'provider', 'method', 'amount', 'currency', 'phone_number', 'tx_ref',
                            'provider_reference', 'status', 'message', 'raw_response', 'is_mock',
                            'paid_at')))
                manifest['applications'].append(row)
            for n in ApplicantNotification.objects.select_related('account', 'application').order_by('pk'):
                manifest['notices'].append({
                    'account': str(n.account.public_id),
                    'application': str(n.application.public_id) if n.application_id else '',
                    **fields_of(n, ('kind', 'title', 'message', 'is_read', 'created_at')),
                })
            zf.writestr('manifest.json', json.dumps(jsonable(manifest)))
        self.stdout.write(self.style.SUCCESS(
            f"Exported {len(manifest['accounts'])} accounts, {len(manifest['applications'])} applications "
            f"and {len(manifest['notices'])} notices to {path}. It holds personal data: "
            'move it securely and delete it after the import.'
        ))

    # ------------------------------------------------------------------ import
    @transaction.atomic
    def _import(self, path):
        from applicant_portal.models import (
            ApplicantAccount,
            ApplicantNotification,
            OnlineApplication,
            OnlineApplicationDocument,
            OnlineApplicationGuarantor,
        )
        from frontlink.reference import apply_payload
        from loans.models import ProcessingFeePayment

        with zipfile.ZipFile(path) as zf:
            manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
            apply_payload(manifest.get('reference') or {})
            accounts = {}
            for row in manifest.get('accounts') or []:
                acct = ApplicantAccount.objects.filter(public_id=row['public_id']).first() or ApplicantAccount()
                for name in ACCOUNT_FIELDS:
                    if name in row:
                        setattr(acct, name, _value(name, row[name]))
                acct.customer_number = row.get('customer_number') or ''
                acct.save()
                if row.get('created_at'):
                    ApplicantAccount.objects.filter(pk=acct.pk).update(created_at=to_datetime(row['created_at']))
                accounts[row['public_id']] = acct
            apps = {}
            for row in manifest.get('applications') or []:
                acct = accounts.get(row['account'])
                if acct is None:
                    continue
                app = OnlineApplication.objects.filter(public_id=row['public_id']).first() or OnlineApplication()
                for name in APP_FIELDS:
                    if name in row:
                        setattr(app, name, _value(name, row[name]))
                app.applicant = acct
                for name in ('applicant_name', 'applicant_name_en', 'phone_number', 'email', 'customer_number',
                             'reason', 'payment_reference', 'payment_method', 'withdraw_reason', 'queue_id'):
                    setattr(app, name, getattr(app, name) or '')
                if row.get('snapshot'):
                    app.front_state = OnlineApplication.FRONT_RECEIVED
                    app.core_snapshot = row['snapshot']
                    app.core_snapshot_at = to_datetime(row.get('submitted_at'))
                app.save()
                if row.get('created_at'):
                    OnlineApplication.objects.filter(pk=app.pk).update(created_at=to_datetime(row['created_at']))
                apps[row['public_id']] = app
                app.documents.all().delete()
                for d in row.get('documents') or []:
                    doc = OnlineApplicationDocument(
                        application=app, document_type_id=d.get('document_type_id'),
                        original_filename=d.get('original_filename') or '', file_size=d.get('file_size'),
                    )
                    if d.get('uploaded_at'):
                        doc.uploaded_at = to_datetime(d['uploaded_at'])
                    if d.get('zip_name'):
                        doc.file.save(d.get('file_name') or 'document', ContentFile(zf.read(d['zip_name'])), save=False)
                    doc.save()
                app.guarantors.all().delete()
                for g in row.get('guarantors') or []:
                    obj = OnlineApplicationGuarantor(application=app)
                    for name in ('full_name', 'full_name_en', 'phone_number', 'relationship', 'id_number',
                                 'address', 'guarantee_document_name'):
                        setattr(obj, name, g.get(name) or '')
                    obj.monthly_income_etb = to_decimal(g.get('monthly_income_etb'))
                    obj.created_at = to_datetime(g.get('created_at')) or obj.created_at
                    if g.get('zip_name'):
                        obj.guarantee_document.save(
                            g.get('guarantee_document_name') or 'guarantee',
                            ContentFile(zf.read(g['zip_name'])), save=False)
                    obj.save()
                for p in row.get('payments') or []:
                    ProcessingFeePayment.objects.update_or_create(tx_ref=p['tx_ref'], defaults={
                        'online_application': app,
                        **{k: _value(k, v) for k, v in p.items() if k != 'tx_ref'},
                    })
            ApplicantNotification.objects.filter(account__in=list(accounts.values())).delete()
            for n in manifest.get('notices') or []:
                acct = accounts.get(n['account'])
                if acct is None:
                    continue
                note = ApplicantNotification.objects.create(
                    account=acct, application=apps.get(n.get('application')),
                    kind=n.get('kind') or 'info', title=n.get('title') or '', message=n.get('message') or '',
                    is_read=bool(n.get('is_read')),
                )
                if n.get('created_at'):
                    ApplicantNotification.objects.filter(pk=note.pk).update(created_at=to_datetime(n['created_at']))
        self.stdout.write(self.style.SUCCESS(
            f'Imported {len(accounts)} accounts and {len(apps)} applications. Delete {path} now.'
        ))
