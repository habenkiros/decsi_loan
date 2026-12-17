"""Collateral prohibition request letter: DECSI asks the registering office to bar transfer of pledged assets.

The letter is generated from loan and collateral records, saved as a LoanCollateralLegalDocument
(kind prohibition_letter) and attached in the legal flow. It does not satisfy the restriction gate:
the government's own restriction paper is still uploaded and verified as before.
"""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from typing import Any, Dict, List, Optional

from django.core.files.base import ContentFile
from django.utils import timezone


def registrable_assets(loan) -> List[Dict[str, str]]:
    """Assets a government office can register a prohibition on: land, buildings, vehicles/machinery."""
    from collateral.models import Building, LandValuation, OtherCollateralItem

    rows: List[Dict[str, str]] = []
    for land in LandValuation.objects.filter(loan_request=loan):
        if not (land.title_or_parcel_ref or land.land_size_sqm):
            continue
        size = f'{land.land_size_sqm:,.0f} m²' if land.land_size_sqm else ''
        rows.append({
            'kind': 'Land',
            'description': ', '.join(x for x in ('Land plot', size) if x),
            'reference': land.title_or_parcel_ref or '—',
            'location': land.kebele_or_site or '—',
            'owner': land.owner_name or loan.applicant_name,
        })
    for b in Building.objects.filter(loan_request=loan).select_related('city'):
        loc = ', '.join(x for x in (b.kebele_or_site, b.city.name if b.city_id else '') if x)
        rows.append({
            'kind': 'Building',
            'description': ', '.join(x for x in (b.name, b.construction_type,
                                                 f'{b.floors} floor(s)' if b.floors else '') if x),
            'reference': b.title_or_parcel_ref or '—',
            'location': loc or '—',
            'owner': b.owner_name or loan.applicant_name,
        })
    for item in OtherCollateralItem.objects.filter(loan_request=loan):
        if not (item.plate_number or item.chassis_vin or item.title_or_parcel_ref):
            continue
        ref = ' / '.join(x for x in (
            f'Plate {item.plate_number}' if item.plate_number else '',
            f'Chassis {item.chassis_vin}' if item.chassis_vin else '',
            item.title_or_parcel_ref,
        ) if x)
        rows.append({
            'kind': 'Vehicle / machinery',
            'description': ', '.join(x for x in (item.name, item.make_model,
                                                 str(item.year_made) if item.year_made else '') if x),
            'reference': ref,
            'location': item.kebele_or_site or '—',
            'owner': item.owner_name or loan.applicant_name,
        })
    return rows


def default_recipient(loan, assets: List[Dict[str, str]]) -> str:
    kinds = {a['kind'] for a in assets}
    if kinds == {'Vehicle / machinery'}:
        return 'Transport Authority (vehicle registration office)'
    return 'Land Administration and Use Office'


def letter_reference(loan, seq: int) -> str:
    branch = (getattr(loan.branch, 'name', '') or 'BR')[:12].upper().replace(' ', '')
    return f'DECSI/{branch}/{loan.loan_request_id}/PL-{seq}'


def build_letter_context(loan, *, recipient: str = '', signer=None, seq: int = 1) -> Dict[str, Any]:
    assets = registrable_assets(loan)
    amount = loan.amount_approved_display or loan.amount_requested or Decimal('0')
    # The letter is signed by the branch manager, whoever generates it.
    manager = branch_manager_for(loan)
    if manager is None and signer is not None and getattr(signer, 'role', '') == 'branch_manager':
        manager = signer
    signer_name = (manager.get_full_name() or manager.username).strip() if manager is not None else ''
    branch = getattr(loan.branch, 'name', '') or ''
    return {
        'reference': letter_reference(loan, seq),
        'date': timezone.localdate(),
        'recipient': recipient.strip() or default_recipient(loan, assets),
        'branch': branch,
        'branch_title': branch if branch.lower().endswith('branch') else f'{branch} Branch'.strip(),
        'borrower': loan.applicant_name,
        'loan_id': loan.loan_request_id,
        'amount': amount,
        'assets': assets,
        'signer_name': signer_name,
        'signer_role': 'Branch Manager',
        'prepared_by': (signer.get_full_name() or signer.username).strip() if signer is not None else '',
    }


def branch_manager_for(loan):
    from django.contrib.auth import get_user_model

    if not loan.branch_id:
        return None
    return (
        get_user_model().objects.filter(role='branch_manager', branch_id=loan.branch_id, is_active=True)
        .order_by('id').first()
    )


def render_letter_pdf(ctx: Dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape as esc

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.2 * cm, rightMargin=2.2 * cm,
                            topMargin=2 * cm, bottomMargin=2 * cm,
                            title=f'Prohibition request {ctx["reference"]}', author='DECSI')
    ss = getSampleStyleSheet()
    body = ParagraphStyle('body', parent=ss['BodyText'], fontSize=10.5, leading=15)
    small = ParagraphStyle('small', parent=body, fontSize=9, leading=12)
    head = ParagraphStyle('head', parent=ss['Title'], fontSize=14, leading=18, spaceAfter=2)
    cell = ParagraphStyle('cell', parent=body, fontSize=9, leading=11.5)

    story = [
        Paragraph('Dedebit Credit and Saving Institution (DECSI)', head),
        Paragraph(esc(ctx['branch_title']), ParagraphStyle('c', parent=small, alignment=1)),
        Spacer(1, 0.5 * cm),
        Table(
            [[Paragraph(f'<b>Ref:</b> {esc(ctx["reference"])}', small),
              Paragraph(f'<b>Date:</b> {ctx["date"]:%d %B %Y}', ParagraphStyle('r', parent=small, alignment=2))]],
            colWidths=[9 * cm, 7.6 * cm],
        ),
        Spacer(1, 0.4 * cm),
        Paragraph(f'To: <b>{esc(ctx["recipient"])}</b>', body),
        Spacer(1, 0.4 * cm),
        Paragraph('<b>Subject: Request to register a prohibition on transfer of collateral</b>', body),
        Spacer(1, 0.3 * cm),
        Paragraph(
            f'DECSI has approved a loan of <b>ETB {ctx["amount"]:,.2f}</b> to <b>{esc(ctx["borrower"])}</b> '
            f'(loan file {esc(ctx["loan_id"])}). The property listed below is pledged as collateral for this loan.',
            body,
        ),
        Spacer(1, 0.2 * cm),
        Paragraph(
            'We kindly request your office to register a prohibition on the sale, transfer, gift, mortgage or any '
            'other encumbrance of this property until DECSI notifies you in writing that the loan has been fully repaid.',
            body,
        ),
        Spacer(1, 0.4 * cm),
    ]
    data = [[Paragraph(f'<b>{h}</b>', cell) for h in ('#', 'Type', 'Description', 'Title / plate ref.', 'Location', 'Registered owner')]]
    for i, a in enumerate(ctx['assets'], 1):
        data.append([Paragraph(str(i), cell)] + [Paragraph(esc(a[k]), cell) for k in
                                                ('kind', 'description', 'reference', 'location', 'owner')])
    if len(data) == 1:
        data.append([Paragraph('—', cell), Paragraph('No registrable asset recorded yet.', cell), '', '', '', ''])
    t = Table(data, colWidths=[0.8 * cm, 2.6 * cm, 4.2 * cm, 3.2 * cm, 3 * cm, 2.8 * cm], repeatRows=1)
    t.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#9aa5a0')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8efe9')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    story += [
        t,
        Spacer(1, 0.5 * cm),
        Paragraph('Please confirm the registration by returning the prohibition certificate or a stamped copy '
                  'of this letter to the branch.', body),
        Spacer(1, 1.4 * cm),
        Paragraph('______________________________', body),
        Paragraph(esc(ctx['signer_name'] or 'Name: ______________________'), body),
        Paragraph(esc(f'{ctx["signer_role"]}, DECSI {ctx["branch_title"]}'.strip()), small),
        Paragraph('Signature and official stamp', small),
        Spacer(1, 0.6 * cm),
        Paragraph('cc: Borrower file' + (esc(f' · Prepared by {ctx["prepared_by"]}') if ctx['prepared_by'] else ''), small),
    ]
    doc.build(story)
    return buf.getvalue()


def generate_prohibition_letter(loan, user, *, recipient: str = ''):
    """Build the PDF and attach it to the loan's legal papers. Returns the LoanCollateralLegalDocument."""
    from loans.models import LoanCollateralLegalDocument

    seq = loan.collateral_legal_documents.filter(kind=LoanCollateralLegalDocument.KIND_PROHIBITION_LETTER).count() + 1
    ctx = build_letter_context(loan, recipient=recipient, signer=user, seq=seq)
    pdf = render_letter_pdf(ctx)
    doc = LoanCollateralLegalDocument(
        loan_request=loan,
        kind=LoanCollateralLegalDocument.KIND_PROHIBITION_LETTER,
        status=LoanCollateralLegalDocument.STATUS_UPLOADED,
        reference_number=ctx['reference'][:120],
        issuing_office=f'DECSI {ctx["branch"]}'.strip()[:255],
        issue_date=ctx['date'],
        parcel_reference='; '.join(a['reference'] for a in ctx['assets'] if a['reference'] != '—')[:160],
        property_location=ctx['recipient'][:255],
        notes=f'Generated letter to {ctx["recipient"]} covering {len(ctx["assets"])} asset(s).',
        uploaded_by=user,
    )
    safe_id = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in str(loan.loan_request_id))
    doc.file.save(f'prohibition-letter-{safe_id}-{seq}.pdf', ContentFile(pdf), save=False)
    doc.save()
    return doc
