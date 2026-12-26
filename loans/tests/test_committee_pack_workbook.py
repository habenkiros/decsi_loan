"""The committee pack (page, PDF, Excel) carries the workbook results the officer saw."""

from decimal import Decimal

from django.template.loader import render_to_string
from django.test import TestCase
from openpyxl import load_workbook

from loans.appraisal_pack import build_committee_appraisal_pack
from loans.appraisal_pack_pdf import _pdf_via_reportlab
from loans.models import AppraisalQualitativeFactor, LoanCategory
from loans.reporting import build_appraisal_pack_workbook
from loans.tests import test_sheet3_projection as s3


class CommitteePackWorkbookTests(TestCase):
    setUp = s3.Sheet3ProjectionViewTests.setUp
    _post = s3.Sheet3ProjectionViewTests._post

    def _filled(self):
        self._post(bs_lease_value='40000', bs_lease_term_years='3', bs_lease_rate_pct='12')
        a = self.appraisal
        a.refresh_from_db()
        a.grace_approved_months = 1
        a.interest_basis_approved = 'Flat'
        a.es_risk_justification = 'Small bakery, no hazardous inputs.'
        a.save()
        AppraisalQualitativeFactor.objects.update_or_create(
            appraisal=a, factor_key='years_operation',
            defaults={'rating': '> 24 months', 'weight': 10, 'earned_score': 10, 'notes': 'Five years licensed.'},
        )
        self.basic.cash_contribution = Decimal('20000')
        self.basic.save()
        return build_committee_appraisal_pack(self.loan)

    def test_pack_has_workbook_results(self):
        pack = self._filled()
        self.assertIn(pack['excel_decision']['decision'], ('ACCEPT', 'REJECT'))
        self.assertEqual(pack['excel_decision']['capacity']['source'], 'the 12-month projection')
        self.assertTrue(pack['projection_ctx']['buildup']['active'])
        self.assertEqual(pack['sheet1_checks']['contribution'], Decimal('20000'))
        self.assertIsNotNone(pack['collateral_ws'])
        self.assertIsNotNone(pack['es_shares'])
        self.assertIsInstance(pack['analysis_warnings'], list)

    def test_page_shows_them(self):
        pack = self._filled()
        html = render_to_string('loans/_committee_appraisal_pack_content.html', {**pack, 'for_pdf': False})
        for text in (
            'Excel decision (Sheet 6)', 'Proposed credit decision (Excel)', 'Key financial indicators',
            'Repayment capacity', 'Max loan capacity', 'Income statement (from the sales and purchase items)',
            '12-month projection', 'Months with negative cash flow', 'Off-balance-sheet lease',
            'Lending value (Excel Sheet 5)', 'Loan plus interest', 'Owners, staff and loan use',
            'Cash contribution', 'Small bakery, no hazardous inputs.', 'Five years licensed.',
            'Flat', '1 months grace',
        ):
            self.assertIn(text, html, text)
        # Factor label, not the raw key.
        self.assertNotIn('<td>years_operation</td>', html)
        if pack['analysis_warnings']:
            self.assertIn('Checks raised during the appraisal', html)

    def test_pdf_template_renders(self):
        pack = self._filled()
        html = render_to_string('loans/committee_appraisal_pack_pdf.html', pack)
        self.assertIn('Proposed credit decision (Excel)', html)

    def test_reportlab_fallback_and_excel_pack(self):
        pack = self._filled()
        self.assertTrue(_pdf_via_reportlab(pack).startswith(b'%PDF'))
        wb = load_workbook(build_appraisal_pack_workbook(self.loan))
        self.assertIn('Excel decision', wb.sheetnames)
        labels = [r[0].value for r in wb['Summary'].iter_rows(min_row=2)]
        self.assertIn('Excel max loan capacity', labels)

    def test_corporate_pack_has_no_excel_results(self):
        self.loan.category = LoanCategory.objects.create(name='Corporate term', appraisal_mode='corporate')
        self.loan.save()
        self.appraisal.appraisal_mode = 'corporate'
        self.appraisal.save()
        pack = build_committee_appraisal_pack(self.loan)
        self.assertNotIn('excel_decision', pack)
        html = render_to_string('loans/_committee_appraisal_pack_content.html', {**pack, 'for_pdf': False})
        self.assertNotIn('Proposed credit decision (Excel)', html)
