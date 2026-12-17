"""Proposal gap plan, Phase 3: guarantors on apply, live completeness, KYC/AML chips."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from applicant_portal import services
from applicant_portal.models import ApplicantAccount, OnlineApplication, OnlineApplicationGuarantor
from applicant_portal.tests.test_phase1_intake import _PortalFixture
from loans.kyc_status import chips_for_application, chips_for_loan
from loans.models import (
    ComplianceCase,
    LoanAgreement,
    LoanAgreementSignature,
    LoanGuarantor,
    LoanRequest,
    LoanRequestDocument,
)

User = get_user_model()


def _states(chips):
    return {c['key']: (c['state'], c['text']) for c in chips}


@override_settings(MFA_REQUIRED=False)
class _Phase3Base(_PortalFixture):
    def setUp(self):
        super().setUp()
        self.category.guarantors_required = 1
        self.category.save(update_fields=['guarantors_required'])

    def _ready_app(self):
        app = self._start_app()
        app.collateral = self.collateral
        app.phone_number = '0911222333'
        app.amount_requested = Decimal('15000')
        app.reason = 'Working capital'
        app.save()
        return app

    def _docs_url(self, app):
        return reverse('applicant_portal:apply_documents', args=[app.public_id])

    def _upload_id(self, app):
        return self.client.post(self._docs_url(app), {
            'action': 'upload',
            f'doc_type_{self.dt_id.id}': SimpleUploadedFile('id.png', self.png_bytes, content_type='image/png'),
        })

    def _add_guarantor(self, app, **extra):
        data = {
            'action': 'add_guarantor',
            'g-full_name': 'Tesfay Gebru',
            'g-phone_number': '0914555666',
            'g-relationship': 'family',
            'g-id_number': 'FIN-1234',
            'g-monthly_income_etb': '9000',
        }
        data.update(extra)
        return self.client.post(self._docs_url(app), data)


class GuarantorApplyTests(_Phase3Base):
    def test_completeness_moves_as_items_are_added_and_removed(self):
        app = self._ready_app()
        c = services.completeness(app)
        self.assertEqual((c['percent'], c['done'], c['total']), (0, 0, 2))
        page = self.client.get(self._docs_url(app))
        self.assertContains(page, 'id="ap-progress"')
        self.assertContains(page, '0</span>% complete', html=False)
        self.assertContains(page, 'data-required="1"')

        self._upload_id(app)
        self.assertEqual(services.completeness(app)['percent'], 50)
        self._add_guarantor(app)
        self.assertEqual(services.completeness(app)['percent'], 100)

        doc = app.documents.get()
        self.client.post(self._docs_url(app), {'action': 'remove_document', 'document_id': doc.pk})
        self.assertFalse(app.documents.exists())
        self.assertEqual(services.completeness(app)['percent'], 50)

    def test_no_requirements_is_complete(self):
        app = self._ready_app()
        self.category.guarantors_required = 0
        self.category.save()
        self.category.document_requirements.all().delete()
        # No product list falls back to the catalogue: make every type optional there too.
        type(self.dt_id).objects.update(is_required=False)
        app.refresh_from_db()
        c = services.completeness(app)
        self.assertEqual((c['percent'], c['total']), (100, 0))
        self.assertContains(self.client.get(self._docs_url(app)), 'Nothing required for this loan type')

    def test_required_guarantor_blocks_payment(self):
        app = self._ready_app()
        self._upload_id(app)
        ok, reason = services.can_proceed_to_payment(app)
        self.assertFalse(ok)
        self.assertIn('guarantor', reason)
        page = self.client.get(self._docs_url(app))
        self.assertContains(page, 'Add 1 more guarantor')
        self.assertNotContains(page, 'Continue to processing fee')
        self._add_guarantor(app)
        self.assertEqual(services.can_proceed_to_payment(app), (True, ''))

    def test_guarantor_validation(self):
        app = self._ready_app()
        res = self._add_guarantor(app, **{'g-phone_number': '0911222333'})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'someone other than the applicant')
        res = self._add_guarantor(app, **{
            'g-guarantee_document': SimpleUploadedFile('letter.png', b'not really an image', content_type='image/png'),
        })
        self.assertContains(res, 'does not match')
        self.assertFalse(app.guarantors.exists())
        self._add_guarantor(app)
        res = self._add_guarantor(app)
        self.assertContains(res, 'already on your application')
        self.assertEqual(app.guarantors.count(), 1)

    def test_guarantor_with_file_and_removal(self):
        app = self._ready_app()
        res = self._add_guarantor(app, **{
            'g-guarantee_document': SimpleUploadedFile('letter.png', self.png_bytes, content_type='image/png'),
        })
        self.assertEqual(res.status_code, 302)
        g = app.guarantors.get()
        self.assertEqual((g.full_name, g.relationship, g.guarantee_document_name), ('Tesfay Gebru', 'family', 'letter.png'))
        self.assertTrue(g.guarantee_document)
        self.client.post(self._docs_url(app), {'action': 'remove_guarantor', 'guarantor_id': g.pk})
        self.assertFalse(app.guarantors.exists())

    def test_cannot_remove_another_applicants_guarantor(self):
        app = self._ready_app()
        other_acct = ApplicantAccount.objects.create(full_name='Other', phone_number='0911999888', password_hash='x')
        other_app = OnlineApplication.objects.create(applicant=other_acct, category=self.category)
        g = OnlineApplicationGuarantor.objects.create(application=other_app, full_name='X Y', phone_number='0911000111')
        self.client.post(self._docs_url(app), {'action': 'remove_guarantor', 'guarantor_id': g.pk})
        self.assertTrue(OnlineApplicationGuarantor.objects.filter(pk=g.pk).exists())

    def test_submit_copies_guarantors_to_the_loan(self):
        app = self._ready_app()
        self._upload_id(app)
        self._add_guarantor(app, **{
            'g-guarantee_document': SimpleUploadedFile('letter.png', self.png_bytes, content_type='image/png'),
        })
        app.refresh_from_db()
        services.mark_fee_paid(app, waive=True)
        app.refresh_from_db()
        loan = LoanRequest.objects.get(pk=app.loan_request_id)
        g = loan.guarantors.get()
        self.assertEqual(
            (g.full_name, g.phone_number, g.id_number, g.monthly_income_etb, g.source),
            ('Tesfay Gebru', '0914555666', 'FIN-1234', Decimal('9000.00'), LoanGuarantor.SOURCE_DIGITAL_APPLY),
        )
        g.guarantee_document.open('rb')
        try:
            self.assertEqual(g.guarantee_document.read(), self.png_bytes)
        finally:
            g.guarantee_document.close()

        submit_page = self.client.get(reverse('applicant_portal:apply_status', args=[app.public_id]))
        self.assertContains(submit_page, 'ap-kyc-chips')


class KycChipTests(_Phase3Base):
    def test_application_chips_before_submit(self):
        app = self._ready_app()
        chips = _states(chips_for_application(app))
        self.assertEqual(chips['fayda'], ('neutral', 'Not done'))
        self.assertEqual(chips['documents'], ('neutral', 'No files yet'))
        self.assertEqual(chips['aml'], ('neutral', 'Checked after submit'))
        self._upload_id(app)
        acct = app.applicant
        acct.fayda_status = 'verified'
        acct.save()
        app.refresh_from_db()
        chips = _states(chips_for_application(app))
        self.assertEqual(chips['fayda'], ('ok', 'Verified'))
        self.assertEqual(chips['documents'], ('ok', 'Files accepted'))
        page = self.client.get(self._docs_url(app))
        self.assertContains(page, 'Fayda KYC')
        self.assertContains(page, 'AML / sanctions')

    def _loan(self, **kw):
        defaults = dict(
            loan_request_id=f'KYC-{LoanRequest.objects.count() + 1}', applicant_name='Kyc Person',
            phone_number='0911333444', category=self.category, collateral=self.collateral,
            amount_requested=Decimal('1000'), reason='x', branch=self.branch, district=self.district,
        )
        defaults.update(kw)
        return LoanRequest.objects.create(**defaults)

    def test_loan_chips_reflect_existing_checks(self):
        loan = self._loan(fayda_status='verified')
        chips = _states(chips_for_loan(loan))
        self.assertEqual(chips['fayda'], ('ok', 'Verified'))
        self.assertEqual(chips['documents'], ('neutral', 'No files'))
        self.assertEqual(chips['aml'], ('neutral', 'Not screened'))

        doc = LoanRequestDocument(loan_request=loan, document_type=self.dt_id, original_filename='id.png')
        doc.file.save('id.png', SimpleUploadedFile('id.png', self.png_bytes), save=False)
        doc.auth_status = LoanRequestDocument.AUTH_NEEDS_REVIEW
        doc.save()
        self.assertEqual(_states(chips_for_loan(loan))['documents'], ('warn', '1 to review'))
        LoanRequestDocument.objects.filter(pk=doc.pk).update(auth_status=LoanRequestDocument.AUTH_VERIFIED)
        self.assertEqual(_states(chips_for_loan(loan))['documents'], ('ok', 'Verified'))

        ComplianceCase.objects.create(
            case_number='CC-KYC-1', case_type='sanctions', source='manual', summary='Possible match',
            loan_request=loan,
        )
        self.assertEqual(_states(chips_for_loan(loan))['aml'], ('bad', '1 open case'))

    def test_applicant_never_sees_aml_case(self):
        app = self._ready_app()
        loan = self._loan(fayda_status='verified')
        ComplianceCase.objects.create(
            case_number='CC-KYC-2', case_type='aml', source='manual', summary='Check', loan_request=loan,
        )
        OnlineApplication.objects.filter(pk=app.pk).update(
            loan_request=loan, status=OnlineApplication.STATUS_SUBMITTED, queue_id=loan.loan_request_id,
        )
        app.refresh_from_db()
        chips = _states(chips_for_application(app))
        self.assertEqual(chips['aml'], ('neutral', 'Part of branch review'))
        page = self.client.get(reverse('applicant_portal:apply_status', args=[app.public_id]))
        self.assertContains(page, 'Part of branch review')
        self.assertNotContains(page, 'open case')


class StaffGuarantorTests(_Phase3Base):
    def setUp(self):
        super().setUp()
        self.bm = User.objects.create_user(
            username='p3_bm', password='x', role='branch_manager', phone_number='0911700031',
            branch=self.branch, district=self.district,
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='P3-0001', applicant_name='Staff Loan', phone_number='0911333555',
            category=self.category, collateral=self.collateral, amount_requested=Decimal('5000'),
            reason='x', branch=self.branch, district=self.district,
        )

    def test_staff_add_view_and_remove_guarantor(self):
        self.client.force_login(self.bm)
        detail = self.client.get(reverse('loan_request_detail', args=[self.loan.pk]))
        self.assertContains(detail, 'id="guarantors"')
        self.assertContains(detail, 'Fayda KYC')
        self.assertContains(detail, 'Add guarantor')
        res = self.client.post(reverse('loan_guarantor_add', args=[self.loan.pk]), {
            'g-full_name': 'Hagos Berhe', 'g-phone_number': '0914777888', 'g-relationship': 'friend',
            'g-guarantee_document': SimpleUploadedFile('g.png', self.png_bytes, content_type='image/png'),
        })
        self.assertEqual(res.status_code, 302)
        g = self.loan.guarantors.get()
        self.assertEqual((g.source, g.added_by), (LoanGuarantor.SOURCE_STAFF, self.bm))
        f = self.client.get(reverse('loan_guarantor_file', args=[self.loan.pk, g.pk]))
        self.assertEqual(f.status_code, 200)
        self.assertEqual(b''.join(f.streaming_content), self.png_bytes)
        detail = self.client.get(reverse('loan_request_detail', args=[self.loan.pk]))
        self.assertContains(detail, 'Hagos Berhe')
        self.assertNotContains(detail, 'lw-warn">0 of 1')
        self.client.post(reverse('loan_guarantor_remove', args=[self.loan.pk, g.pk]))
        self.assertFalse(self.loan.guarantors.exists())

    def test_staff_cannot_add_applicant_as_guarantor_or_edit_other_branch(self):
        self.client.force_login(self.bm)
        self.client.post(reverse('loan_guarantor_add', args=[self.loan.pk]), {
            'g-full_name': 'Same Person', 'g-phone_number': '0911333555', 'g-relationship': 'other',
        })
        self.assertFalse(self.loan.guarantors.exists())

        other_bm = User.objects.create_user(
            username='p3_bm2', password='x', role='branch_manager', phone_number='0911700032',
            branch=self.branch_other, district=self.district_other,
        )
        g = LoanGuarantor.objects.create(loan_request=self.loan, full_name='Kept Guarantor', phone_number='0914000111')
        self.client.force_login(other_bm)
        self.client.post(reverse('loan_guarantor_add', args=[self.loan.pk]), {
            'g-full_name': 'Not Allowed', 'g-phone_number': '0914000222', 'g-relationship': 'other',
        })
        self.client.post(reverse('loan_guarantor_remove', args=[self.loan.pk, g.pk]))
        self.assertEqual(list(self.loan.guarantors.values_list('full_name', flat=True)), ['Kept Guarantor'])

    def test_no_edits_after_committee_decision(self):
        self.loan.committee_status = 'committee_approved'
        self.loan.save(update_fields=['committee_status'])
        self.client.force_login(self.bm)
        self.client.post(reverse('loan_guarantor_add', args=[self.loan.pk]), {
            'g-full_name': 'Too Late', 'g-phone_number': '0914000333', 'g-relationship': 'other',
        })
        self.assertFalse(self.loan.guarantors.exists())

    def test_agreement_prefills_next_unsigned_guarantor(self):
        from loans.views import _guarantor_prefill

        a = LoanGuarantor.objects.create(loan_request=self.loan, full_name='First Guarantor',
                                         phone_number='0914000444', id_number='ID-1')
        LoanGuarantor.objects.create(loan_request=self.loan, full_name='Second Guarantor',
                                     phone_number='0914000555', id_number='ID-2')
        agreement = LoanAgreement.objects.create(loan_request=self.loan, title='T', body_text='B')
        self.assertEqual(_guarantor_prefill(self.loan, agreement)['name'], 'First Guarantor')
        LoanAgreementSignature.objects.create(
            agreement=agreement, role=LoanAgreementSignature.ROLE_GUARANTOR, signer_name=a.full_name,
        )
        self.assertEqual(_guarantor_prefill(self.loan, agreement)['id_number'], 'ID-2')

    def test_intake_page_shows_chips_guarantors_and_draft_percent(self):
        self.loan.source_channel = LoanRequest.SOURCE_ONLINE
        self.loan.save(update_fields=['source_channel'])
        LoanGuarantor.objects.create(loan_request=self.loan, full_name='G One', phone_number='0914000666')
        app = self._ready_app()
        self.client.force_login(self.bm)
        page = self.client.get(reverse('online_loan_intake'))
        self.assertContains(page, 'Guarantors: 1')
        self.assertContains(page, 'Document check')
        self.assertContains(page, '<th>Complete</th>', html=False)
        self.assertEqual(page.context['draft_page'].object_list[0].completeness['total'], 2)
        self.assertIsNotNone(app)
