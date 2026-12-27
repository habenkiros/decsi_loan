"""Compact loan detail tabs and folded appraisal sheets."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanAppraisal,
    LoanApplicationDocumentType,
    LoanCategory,
    LoanRequest,
)


User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class CompactLoanWorkbenchTests(TestCase):
    def setUp(self):
        from loans.tests.test_appraisal_lock import sheets_any_order
        sheets_any_order()
        district = District.objects.create(name='Compact Dist')
        self.branch = Branch.objects.create(name='Compact Branch', district=district)
        collateral = CollateralType.objects.create(name='Compact Coll')
        category = LoanCategory.objects.create(name='Compact MSME')
        self.officer = User.objects.create_user(
            username='compact_lo', password='pass', phone_number='0911222555', role='loan_officer',
            branch=self.branch, district=district,
        )
        self.bm = User.objects.create_user(
            username='compact_bm', password='pass', phone_number='0911222556', role='branch_manager',
            branch=self.branch, district=district,
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-COMPACT-1',
            applicant_name='Compact Applicant',
            phone_number='0911000444',
            amount_requested=Decimal('75000'),
            reason='Working capital',
            category=category,
            branch=self.branch,
            collateral=collateral,
            operation_manager_approval=True,
            finance_approval=True,
            queue_approved=True,
            assigned_loan_officer=self.officer,
        )
        LoanAppraisal.objects.create(loan_request=self.loan, created_by=self.officer)

    def test_officer_detail_uses_tabs(self):
        client = Client()
        client.force_login(self.officer)
        res = client.get(reverse('loan_request_detail', args=[self.loan.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'class="lw-tabs"')
        self.assertContains(res, 'data-tab="overview"')
        self.assertContains(res, 'data-tab="documents"')
        self.assertContains(res, 'data-tab="appraisal"')
        self.assertContains(res, 'data-tab="committee"')
        self.assertContains(res, 'data-default-tab="documents"')
        self.assertContains(res, 'Applicant &amp; request')
        self.assertContains(res, 'Application documents')
        self.assertContains(res, 'Open loan appraisal')

    def test_manager_detail_defaults_to_overview(self):
        client = Client()
        client.force_login(self.bm)
        res = client.get(reverse('loan_request_detail', args=[self.loan.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'data-default-tab="overview"')
        self.assertNotContains(res, 'data-tab="appraisal"')

    def test_appraisal_step1_folds_secondary_sections(self):
        client = Client()
        client.force_login(self.officer)
        res = client.get(reverse('loan_appraisal_step', args=[self.loan.id, 1]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'class="appraisal-stepper"')
        self.assertContains(res, 'class="appraisal-jump"')
        self.assertContains(res, 'id="s1-personal"')
        self.assertContains(res, 'id="s1-personal" open')
        self.assertContains(res, 'id="s1-purpose"')
        self.assertContains(res, 'id="s1-business"')
        self.assertNotContains(res, 'id="s1-business" open')
        self.assertNotContains(res, 'id="s1-terms" open')
        self.assertContains(res, 'Personal (client)')
        self.assertNotContains(res, 'View steps guide')

    def test_appraisal_step4_folds_es_groups(self):
        client = Client()
        client.force_login(self.officer)
        res = client.get(reverse('loan_appraisal_step', args=[self.loan.id, 4]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'class="lw-fold"')
        self.assertContains(res, 'Risk category, eligibility')

    def test_appraisal_step2_folds_secondary_blocks(self):
        client = Client()
        client.force_login(self.officer)
        res = client.get(reverse('loan_appraisal_step', args=[self.loan.id, 2]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Existing loans / leases')
        self.assertContains(res, 'Live account transactions')
        self.assertContains(res, 'Business &amp; character notes')
        self.assertContains(res, '9 qualitative factors + credit history = 100')

    def test_other_appraisal_sheets_render(self):
        client = Client()
        client.force_login(self.officer)
        for step in (2, 3, 5, 6, 7):
            res = client.get(reverse('loan_appraisal_step', args=[self.loan.id, step]))
            self.assertEqual(res.status_code, 200, 'sheet %s failed: %s' % (step, res.content[:300]))
            self.assertContains(res, 'class="appraisal-stepper"')

    def test_appraisal_inputs_use_form_control(self):
        from loans.forms import DistrictForm, LoanRequestBasicInfoForm, LoanRequestForm

        basic = LoanRequestBasicInfoForm()
        self.assertIn('form-control', basic.fields['tin_number'].widget.attrs.get('class', ''))
        self.assertIn('form-control', basic.fields['term_months'].widget.attrs.get('class', ''))
        self.assertIn('form-control', basic.fields['date_business_started'].widget.attrs.get('class', ''))
        district = DistrictForm()
        self.assertIn('form-control', district.fields['name'].widget.attrs.get('class', ''))
        req = LoanRequestForm()
        self.assertIn('form-control', req.fields['applicant_name'].widget.attrs.get('class', ''))

        client = Client()
        client.force_login(self.officer)
        res = client.get(reverse('loan_appraisal_step', args=[self.loan.id, 1]))
        self.assertContains(res, 'class="form-control"')
        self.assertContains(res, 'id="s1-personal" open')
        self.assertNotContains(res, 'id="s1-business" open')

    def test_documents_tab_is_a_request_checklist(self):
        LoanApplicationDocumentType.objects.create(name='National ID', order=1, is_required=True)
        LoanApplicationDocumentType.objects.create(name='Trade licence', order=2, is_required=False)
        client = Client()
        client.force_login(self.officer)
        res = client.get(reverse('loan_request_detail', args=[self.loan.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'class="doc-check"')
        self.assertContains(res, 'National ID')
        self.assertContains(res, 'Trade licence')
        self.assertContains(res, 'Not on file')
        self.assertContains(res, '>Request<')
        self.assertContains(res, 'Upload / replace files')
        self.assertNotContains(res, 'Document review')
        self.assertNotContains(res, 'Request a document:')

    def test_upload_page_uses_compact_desk(self):
        LoanApplicationDocumentType.objects.create(name='National ID', order=1, is_required=True)
        client = Client()
        client.force_login(self.bm)
        res = client.get(reverse('upload_loan_request_documents', args=[self.loan.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Files to send')
        self.assertContains(res, 'class="doc-check"')
        self.assertContains(res, 'loan-doc-file-input')
        self.assertContains(res, 'class="btn btn-green"')
        self.assertContains(res, 'Upload selected files')
        self.assertContains(res, 'National ID')
        self.assertContains(res, 'Not on file')

    def test_loan_registration_is_compact_lookup_desk(self):
        client = Client()
        client.force_login(self.bm)
        res = client.get(reverse('create_loan_request'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Register loan request')
        self.assertContains(res, 'class="reg-grid"')
        self.assertContains(res, 'staff-customer-lookup-btn')
        self.assertContains(res, 'Look up')
        self.assertNotContains(res, '1 · Customer number')
        self.assertNotContains(res, '2 · Confirm identity')
