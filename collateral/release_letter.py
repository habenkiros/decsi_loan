"""Collateral release letter: DECSI tells the registering office the loan is repaid and the
prohibition on the pledged property can be lifted. Built from the loan and collateral records
when the release is approved; stored on the loan's CollateralAftercare row.
"""
from __future__ import annotations

from io import BytesIO
from typing import Any, Dict

from django.core.files.base import ContentFile
from django.utils import timezone


def letter_reference(loan) -> str:
    branch = (getattr(loan.branch, 'name', '') or 'BR')[:12].upper().replace(' ', '')
    return f'DECSI/{branch}/{loan.loan_request_id}/RL-1'


def build_context(care, user) -> Dict[str, Any]:
    from loans.prohibition_letter import branch_manager_for, default_recipient, registrable_assets

    loan = care.loan_request
    assets = registrable_assets(loan)
    manager = branch_manager_for(loan)
    if getattr(user, 'role', '') == 'branch_manager':
        manager = user
    branch = getattr(loan.branch, 'name', '') or ''
    restriction = (loan.collateral_legal_documents
                   .filter(kind='collateral_restriction', status='verified')
                   .order_by('-created_at').first())
    return {
        'reference': letter_reference(loan),
        'date': timezone.localdate(),
        'recipient': care.release_recipient or default_recipient(loan, assets),
        'branch_title': branch if branch.lower().endswith('branch') else f'{branch} Branch'.strip(),
        'borrower': loan.applicant_name,
        'loan_id': loan.loan_request_id,
        'repaid_on': care.repaid_on,
        'cbs_reference': care.repaid_cbs_reference,
        'restriction_ref': getattr(restriction, 'reference_number', '') or '',
        'restriction_office': getattr(restriction, 'issuing_office', '') or '',
        'assets': assets,
        'signer_name': ((manager.get_full_name() or manager.username).strip() if manager is not None else ''),
        'approved_by': (user.get_full_name() or user.username).strip() if user is not None else '',
    }


def render_pdf(ctx: Dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape as esc

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.2 * cm, rightMargin=2.2 * cm,
                            topMargin=2 * cm, bottomMargin=2 * cm,
                            title=f'Collateral release {ctx["reference"]}', author='DECSI')
    ss = getSampleStyleSheet()
    body = ParagraphStyle('body', parent=ss['BodyText'], fontSize=10.5, leading=15)
    small = ParagraphStyle('small', parent=body, fontSize=9, leading=12)
    head = ParagraphStyle('head', parent=ss['Title'], fontSize=14, leading=18, spaceAfter=2)
    cell = ParagraphStyle('cell', parent=body, fontSize=9, leading=11.5)

    repaid = f'{ctx["repaid_on"]:%d %B %Y}' if ctx['repaid_on'] else '—'
    earlier = ''
    if ctx['restriction_ref']:
        earlier = (f' The prohibition was registered under reference <b>{esc(ctx["restriction_ref"])}</b>'
                   + (f' by {esc(ctx["restriction_office"])}' if ctx['restriction_office'] else '') + '.')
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
        Paragraph('<b>Subject: Release of collateral — request to lift the prohibition on transfer</b>', body),
        Spacer(1, 0.3 * cm),
        Paragraph(
            f'The loan of <b>{esc(ctx["borrower"])}</b> (loan file {esc(ctx["loan_id"])}) was fully repaid on '
            f'<b>{repaid}</b> (DECSI core banking reference {esc(ctx["cbs_reference"] or "—")}).{earlier}',
            body,
        ),
        Spacer(1, 0.2 * cm),
        Paragraph(
            'DECSI no longer holds any claim on the property listed below. We kindly request your office to '
            'lift the prohibition on its sale, transfer or mortgage and return full rights to the registered owner.',
            body,
        ),
        Spacer(1, 0.4 * cm),
    ]
    data = [[Paragraph(f'<b>{h}</b>', cell) for h in
             ('#', 'Type', 'Description', 'Title / plate ref.', 'Location', 'Registered owner')]]
    for i, a in enumerate(ctx['assets'], 1):
        data.append([Paragraph(str(i), cell)] + [Paragraph(esc(a[k]), cell) for k in
                                                ('kind', 'description', 'reference', 'location', 'owner')])
    if len(data) == 1:
        data.append([Paragraph('—', cell), Paragraph('No registrable asset recorded.', cell), '', '', '', ''])
    t = Table(data, colWidths=[0.8 * cm, 2.6 * cm, 4.2 * cm, 3.2 * cm, 3 * cm, 2.8 * cm], repeatRows=1)
    t.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#9aa5a0')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8efe9')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    story += [
        t,
        Spacer(1, 1.4 * cm),
        Paragraph('______________________________', body),
        Paragraph(esc(ctx['signer_name'] or 'Name: ______________________'), body),
        Paragraph(esc(f'Branch Manager, DECSI {ctx["branch_title"]}'), small),
        Paragraph('Signature and official stamp', small),
        Spacer(1, 0.6 * cm),
        Paragraph('cc: Borrower · Borrower file' + (esc(f' · Release approved by {ctx["approved_by"]}')
                                                    if ctx['approved_by'] else ''), small),
    ]
    doc.build(story)
    return buf.getvalue()


def attach_release_letter(care, user) -> None:
    """Build the PDF and put it on the aftercare row (caller saves the row)."""
    ctx = build_context(care, user)
    pdf = render_pdf(ctx)
    loan = care.loan_request
    safe_id = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in str(loan.loan_request_id))
    care.release_letter_ref = ctx['reference'][:120]
    care.release_letter.save(f'collateral-release-{safe_id}.pdf', ContentFile(pdf), save=False)
