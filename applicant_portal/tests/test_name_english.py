"""Optional name in English letters next to a Tigrinya / Amharic name."""
from decimal import Decimal
from types import SimpleNamespace

from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from applicant_portal import services
from applicant_portal.forms import ApplicationDetailsForm
from applicant_portal.tests.test_phase3_apply import _Phase3Base
from loans.ai_privacy import Masker
from loans.forms import LoanRequestForm
from loans.guarantors import GuarantorDetailsForm, GuarantorForm
from loans.models import LoanGuarantor, LoanRequest
from loans.name_latin import clean_latin_name, has_ethiopic, with_english
from loans.repeat_loans import LOAN_COPY_FIELDS
from loans.services.document_auth import _loan_identity_match

TIGRINYA = 'ሓጎስ ተስፋይ'


class HelperTests(SimpleTestCase):
    def test_clean_accepts_latin_and_rejects_other_scripts(self):
        self.assertEqual(clean_latin_name("  Hagos   Tesfay-Gebre O'Neil "), "Hagos Tesfay-Gebre O'Neil")
        self.assertEqual(clean_latin_name(''), '')
        for bad in (TIGRINYA, 'Hagos 2', 'Hagos@x', '-Hagos'):
            with self.assertRaises(forms.ValidationError):
                clean_latin_name(bad)

    def test_with_english(self):
        self.assertEqual(with_english(TIGRINYA, 'Hagos Tesfay'), f'{TIGRINYA} (Hagos Tesfay)')
        self.assertEqual(with_english('Hagos Tesfay', 'hagos tesfay'), 'Hagos Tesfay')
        self.assertEqual(with_english(TIGRINYA, ''), TIGRINYA)
        self.assertTrue(has_ethiopic(TIGRINYA))
        self.assertFalse(has_ethiopic('Hagos'))

    def test_guarantor_form_validates_and_applies(self):
        form = GuarantorForm(data={
            'full_name': TIGRINYA, 'full_name_en': 'Hagos  Tesfay', 'phone_number': '0914555666',
            'relationship': 'family',
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['full_name_en'], 'Hagos Tesfay')
        bad = GuarantorForm(data={
            'full_name': TIGRINYA, 'full_name_en': TIGRINYA, 'phone_number': '0914555666', 'relationship': 'family',
        })
        self.assertFalse(bad.is_valid())
        self.assertIn('full_name_en', bad.errors)

    def test_repeat_loan_copies_english_name(self):
        self.assertIn('applicant_name_en', LOAN_COPY_FIELDS)


@override_settings(MFA_REQUIRED=False)
class PortalEnglishNameTests(_Phase3Base):
    def test_details_form_rejects_non_latin(self):
        app = self._ready_app()
        form = ApplicationDetailsForm(instance=app, data={'applicant_name_en': TIGRINYA})
        form.is_valid()
        self.assertIn('applicant_name_en', form.errors)
        self.assertEqual(list(form.fields)[:2], ['applicant_name', 'applicant_name_en'])

    def test_details_page_shows_field(self):
        app = self._ready_app()
        page = self.client.get(reverse('applicant_portal:apply_details', args=[app.public_id]))
        self.assertContains(page, 'name="applicant_name_en"')

    def test_submit_copies_english_names_to_the_loan(self):
        app = self._ready_app()
        app.applicant_name, app.applicant_name_en = TIGRINYA, 'Hagos Tesfay'
        app.save()
        self.client.post(self._docs_url(app), {
            'action': 'upload',
            f'doc_type_{self.dt_id.id}': SimpleUploadedFile('id.png', self.png_bytes, content_type='image/png'),
        })
        self._add_guarantor(app, **{'g-full_name': 'ተስፋይ ገብሩ', 'g-full_name_en': 'Tesfay Gebru'})
        app.refresh_from_db()
        services.mark_fee_paid(app, waive=True)
        app.refresh_from_db()
        loan = LoanRequest.objects.get(pk=app.loan_request_id)
        self.assertEqual(loan.applicant_name_en, 'Hagos Tesfay')
        self.assertEqual(loan.applicant_name_display, f'{TIGRINYA} (Hagos Tesfay)')
        self.assertEqual(loan.guarantors.get().full_name_en, 'Tesfay Gebru')


@override_settings(MFA_REQUIRED=False)
class StaffEnglishNameTests(_Phase3Base):
    def setUp(self):
        super().setUp()
        self.bm = get_user_model().objects.create_user(
            username='en_bm', password='x', role='branch_manager', phone_number='0911700041',
            branch=self.branch, district=self.district,
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='EN-0001', applicant_name='Staff Loan', phone_number='0911333555',
            category=self.category, collateral=self.collateral, amount_requested=Decimal('5000'),
            reason='x', branch=self.branch, district=self.district,
        )

    def test_staff_add_guarantor_and_search_by_english_name(self):
        self.client.force_login(self.bm)
        res = self.client.post(reverse('loan_guarantor_add', args=[self.loan.pk]), {
            'g-full_name': 'ሃይለ በርሀ', 'g-full_name_en': 'Haile Berhe', 'g-phone_number': '0914777888',
            'g-relationship': 'friend',
        })
        self.assertEqual(res.status_code, 302)
        g = self.loan.guarantors.get()
        self.assertEqual(g.full_name_display, 'ሃይለ በርሀ (Haile Berhe)')
        self.loan.applicant_name, self.loan.applicant_name_en = TIGRINYA, 'Hagos Tesfay'
        self.loan.save()
        detail = self.client.get(reverse('loan_request_detail', args=[self.loan.pk]))
        self.assertContains(detail, 'Haile Berhe')
        self.assertContains(detail, f'{TIGRINYA} (Hagos Tesfay)')

    def test_guarantor_details_form_has_field(self):
        g = LoanGuarantor.objects.create(loan_request=self.loan, full_name=TIGRINYA, phone_number='0914000111')
        form = GuarantorDetailsForm(instance=g)
        self.assertIn('full_name_en', form.fields)
        self.assertEqual(str(form.fields['full_name_en'].label), 'Name in English letters')

    def test_staff_create_form_validates_english_name(self):
        form = LoanRequestForm(data={'customer_number': '2000050042', 'applicant_name_en': TIGRINYA})
        form.is_valid()
        self.assertIn('applicant_name_en', form.errors)


class DocumentAndMaskingTests(TestCase):
    def _loan(self):
        return SimpleNamespace(applicant_name=TIGRINYA, applicant_name_en='Hagos Tesfay', phone_number='',
                               basic_info=None)

    def test_identity_match_uses_english_spelling(self):
        res = _loan_identity_match(self._loan(), 'Account holder: HAGOS TESFAY  Balance 12,000', ['applicant_name'])
        check = res['checks']['applicant_name']
        self.assertTrue(check['matched'])
        self.assertIn('English spelling', check['detail'])

    def test_identity_match_fails_when_neither_spelling_found(self):
        res = _loan_identity_match(self._loan(), 'Account holder: KAHSAY BERHE', ['applicant_name'])
        self.assertFalse(res['checks']['applicant_name']['matched'])

    def test_masker_hides_english_name_key(self):
        m = Masker(enabled=True)
        m.learn({'applicant_name': TIGRINYA, 'applicant_name_en': 'Hagos Tesfay'})
        out = m.mask(f'{TIGRINYA} also written Hagos Tesfay')
        self.assertNotIn('Hagos Tesfay', out)
        self.assertNotIn(TIGRINYA, out)
