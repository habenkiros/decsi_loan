"""Personal guarantors: one form and file check shared by Digital Apply and staff.

Applicants name guarantors while applying (OnlineApplicationGuarantor); on submit
they are copied to the loan (LoanGuarantor) so staff and the committee see them
without retyping, and the agreement signing page can prefill the guarantor.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import List, Optional

from django import forms
from django.core.files.base import ContentFile

from loans.models import GUARANTOR_RELATIONSHIP_CHOICES, LoanGuarantor
from django.utils.translation import gettext_lazy as _

GUARANTOR_FILE_EXTENSIONS = ('pdf', 'jpg', 'jpeg', 'png', 'webp')
GUARANTOR_FILE_MAX_MB = 10


def check_guarantor_file(raw: bytes, filename: str) -> List[str]:
    """Same basic checks as application documents: type, size and real file content."""
    from loans.services.document_auth import _mime_magic_ok

    ext = (os.path.splitext(filename or '')[1] or '').lower().lstrip('.')
    if ext not in GUARANTOR_FILE_EXTENSIONS:
        return [_('Use a PDF or photo (%(types)s).') % {'types': ', '.join(GUARANTOR_FILE_EXTENSIONS)}]
    if not raw:
        return [_('File is empty.')]
    if len(raw) > GUARANTOR_FILE_MAX_MB * 1024 * 1024:
        return [_('File is too large. Maximum is %(mb)s MB.') % {'mb': GUARANTOR_FILE_MAX_MB}]
    if not _mime_magic_ok(ext, raw[:16]):
        return [_('File content does not match ".%(ext)s" (wrong type or renamed file).') % {'ext': ext}]
    return []


class GuarantorForm(forms.Form):
    full_name = forms.CharField(label=_('Full name'), max_length=255)
    phone_number = forms.CharField(label=_('Mobile number'), max_length=30)
    relationship = forms.ChoiceField(label=_('Relationship to applicant'), choices=[
        ('family', _('Family member')),
        ('spouse', _('Spouse')),
        ('friend', _('Friend / neighbour')),
        ('employer', _('Employer')),
        ('business', _('Business partner')),
        ('salary', _('Salaried guarantor (salary deduction)')),
        ('other', _('Other')),
    ])
    id_number = forms.CharField(
        label=_('ID number'), max_length=80, required=False,
        help_text=_('Fayda FIN, kebele ID or passport number.'),
    )
    address = forms.CharField(label=_('Address'), max_length=255, required=False)
    monthly_income_etb = forms.DecimalField(
        label=_('Monthly income (ETB)'), required=False, min_value=Decimal('0'),
        max_digits=12, decimal_places=2,
    )
    guarantee_document = forms.FileField(
        label=_('Guarantor ID or signed guarantee letter'), required=False,
        help_text=_('PDF or photo, up to 10 MB. Optional now; the branch can collect it later.'),
    )

    def __init__(self, *args, applicant_phone: str = '', input_class: str = 'form-control', **kwargs):
        self.applicant_phone = applicant_phone or ''
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', input_class)
        self.fields['phone_number'].widget.attrs.update({'inputmode': 'tel', 'autocomplete': 'off'})
        self.fields['guarantee_document'].widget.attrs['accept'] = '.pdf,.jpg,.jpeg,.png,.webp'

    def clean_full_name(self):
        name = ' '.join((self.cleaned_data.get('full_name') or '').split())
        if len(name) < 3:
            raise forms.ValidationError(_('Enter the guarantor’s full name.'))
        return name

    def clean_phone_number(self):
        from applicant_portal.security import normalize_phone, validate_phone_format

        phone = normalize_phone(self.cleaned_data.get('phone_number') or '')
        validate_phone_format(phone)
        if self.applicant_phone and phone == normalize_phone(self.applicant_phone):
            raise forms.ValidationError(_('A guarantor must be someone other than the applicant.'))
        return phone

    def clean_guarantee_document(self):
        f = self.cleaned_data.get('guarantee_document')
        if not f:
            return None
        from loans.services.document_auth import _read_upload_bytes

        raw = _read_upload_bytes(f)
        errors = check_guarantor_file(raw, f.name)
        if errors:
            raise forms.ValidationError(errors)
        self.guarantee_bytes = raw
        return f

    def apply_to(self, obj):
        """Copy cleaned values onto a guarantor model instance (not saved)."""
        d = self.cleaned_data
        for field in ('full_name', 'phone_number', 'relationship', 'id_number', 'address'):
            setattr(obj, field, (d.get(field) or '').strip())
        obj.monthly_income_etb = d.get('monthly_income_etb')
        f = d.get('guarantee_document')
        if f:
            obj.guarantee_document_name = f.name[:255]
            obj.guarantee_document.save(f.name, ContentFile(self.guarantee_bytes), save=False)
        obj.save()
        return obj


def missing_guarantors(category, have: int) -> int:
    needed = getattr(category, 'guarantors_required', 0) or 0
    return max(0, needed - have)


def copy_application_guarantors(application, loan) -> int:
    """Copy Digital Apply guarantors (and their files) onto the new loan."""
    copied = 0
    for g in application.guarantors.all():
        lg = LoanGuarantor(
            loan_request=loan,
            full_name=g.full_name,
            phone_number=g.phone_number,
            relationship=g.relationship or 'other',
            id_number=g.id_number,
            address=g.address,
            monthly_income_etb=g.monthly_income_etb,
            source=LoanGuarantor.SOURCE_DIGITAL_APPLY,
            guarantee_document_name=g.guarantee_document_name,
        )
        if g.guarantee_document:
            g.guarantee_document.open('rb')
            try:
                raw = g.guarantee_document.read()
            finally:
                g.guarantee_document.close()
            name = g.guarantee_document_name or os.path.basename(g.guarantee_document.name)
            lg.guarantee_document.save(name, ContentFile(raw), save=False)
        lg.save()
        copied += 1
    return copied


def first_unsigned_guarantor(loan, agreement=None) -> Optional[LoanGuarantor]:
    signed = set()
    if agreement is not None:
        signed = {
            ' '.join((s.signer_name or '').lower().split())
            for s in agreement.signatures.filter(role='guarantor')
        }
    for g in loan.guarantors.all():
        if ' '.join(g.full_name.lower().split()) not in signed:
            return g
    return None
