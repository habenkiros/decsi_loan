"""WeasyPrint must actually render, not just import.

Appraisal packs and agreements fall back to ReportLab when WeasyPrint raises, so a broken
WeasyPrint/pydyf pair (pydyf 0.11 with WeasyPrint < 63) silently degrades every PDF.
"""

import unittest

from django.test import SimpleTestCase

from loans.appraisal_pack_pdf import pdf_engine_name


@unittest.skipUnless(pdf_engine_name() == 'weasyprint', 'WeasyPrint not installed')
class WeasyPrintRendersTests(SimpleTestCase):
    def test_html_renders_to_pdf(self):
        from weasyprint import HTML

        pdf = HTML(string='<h1>Appraisal</h1><table><tr><td>DSCR</td><td>1.50</td></tr></table>').write_pdf()
        self.assertTrue(pdf.startswith(b'%PDF'))
