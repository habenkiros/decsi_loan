"""Guarantor checks: identity, exposure, own arrears, capacity, consent and product rules."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans.guarantor_checks import (
    BLOCK, OK, WARN, guarantor_blockers, guarantor_findings, loan_guarantor_review, names_match,
)
from loans.models import (
    Branch, CbsImportBatch, CbsLoanPosition, CbsLoanSnapshot, CollateralType, District, LoanCategory,
    LoanGuarantor, LoanRequest,
)

User = get_user_model()


def _levels(result):
    return {f['key']: f['level'] for f in result['findings']}


@override_settings(MFA_REQUIRED=False, FAYDA_BASE_URL='', DECSI_BASE_URL='', DECSI_CBS_USE_MOCK_LEDGER=True)
class GuarantorChecksBase(TestCase):
    def setUp(self):
        district = District.objects.create(name='GC District')
        self.branch = Branch.objects.create(name='GC Branch', district=district)
        self.other_branch = Branch.objects.create(name='GC Other', district=district)
        self.collateral = CollateralType.objects.create(name='GC none')
        self.category = LoanCategory.objects.create(name='GC no-collateral', guarantors_required=1)
        self.officer = User.objects.create_user(
            username='gc_officer', password='pass', phone_number='0911500001', role='loan_officer',
            branch=self.branch, district=district,
        )
        self.loan = self._loan('LR-GC-1', amount='60000')

    def _loan(self, code, amount='10000', branch=None, **extra):
        return LoanRequest.objects.create(
            loan_request_id=code, applicant_name=f'Applicant {code}', phone_number='0911000111',
            amount_requested=Decimal(amount), reason='Trade', category=self.category,
            branch=branch or self.branch, collateral=self.collateral, queue_approved=True,
            assigned_loan_officer=self.officer, **extra,
        )

    def _g(self, loan=None, **fields):
        data = {'full_name': 'Tsega Berhe Gebru', 'phone_number': '0914222333'}
        data.update(fields)
        return LoanGuarantor.objects.create(loan_request=loan or self.loan, **data)

    def _check(self, g):
        g.refresh_from_db()
        return guarantor_findings(g, self.category, self.loan.guarantors.count())


class NameMatchTests(TestCase):
    def test_two_shared_words(self):
        self.assertTrue(names_match('Tsega Berhe Gebru', 'TSEGA BERHE'))
        self.assertFalse(names_match('Tsega Berhe', 'Hagos Kahsay'))
        self.assertIsNone(names_match('', 'Hagos'))


class IdentityTests(GuarantorChecksBase):
    def test_fayda_warns_until_rule_makes_it_block(self):
        g = self._g(fayda_fin='123456789012')
        self.assertEqual(_levels(self._check(g))['fayda_unverified'], WARN)
        self.category.guarantor_require_fayda = True
        self.category.save()
        self.assertEqual(_levels(self._check(g))['fayda_missing'], BLOCK)
        g.fayda_verified_at, g.fayda_name = timezone.now(), 'Tsega Berhe'
        g.save()
        self.assertEqual(_levels(self._check(g))['fayda_ok'], OK)

    def test_fayda_name_mismatch_warns(self):
        g = self._g(fayda_fin='123456789012', fayda_verified_at=timezone.now(), fayda_name='Hagos Kahsay')
        self.assertEqual(_levels(self._check(g))['fayda_name'], WARN)

    def test_applicant_cannot_guarantee_own_loan(self):
        self.loan.customer_number = 'C-100'
        self.loan.save()
        g = self._g(customer_number='c-100')
        self.assertEqual(_levels(self._check(g))['is_applicant'], BLOCK)


class ExposureTests(GuarantorChecksBase):
    def test_other_open_guarantee_found_across_branches(self):
        other = self._loan('LR-GC-2', branch=self.other_branch)
        self._g(loan=other, full_name='T. Berhe', phone_number='0919999999', fayda_fin='123456789012')
        g = self._g(fayda_fin='123456789012')
        result = self._check(g)
        self.assertEqual(_levels(result)['exposure'], WARN)
        self.assertEqual([o.loan_request_id for o in result['other_guarantees']], [other.pk])

    def test_limit_blocks_and_dead_loans_do_not_count(self):
        self.category.guarantor_max_open_guarantees = 0
        self.category.save()
        declined = self._loan('LR-GC-3', committee_status=LoanRequest.COMMITTEE_DECLINED)
        self._g(loan=declined)
        g = self._g()
        self.assertNotIn('exposure', _levels(self._check(g)))
        live = self._loan('LR-GC-4')
        self._g(loan=live)
        self.assertEqual(_levels(self._check(g))['exposure'], BLOCK)


class ArrearsTests(GuarantorChecksBase):
    def _own_loan_in_arrears(self, dpd):
        own = self._loan('LR-GC-OWN', customer_number='C-777')
        batch = CbsImportBatch.objects.create(original_name='x.csv', file_sha256='0' * 64)
        snap = CbsLoanSnapshot.objects.create(batch=batch, loan_request=own, account_number='A1',
                                              as_of_date=date.today(), days_past_due=dpd)
        CbsLoanPosition.objects.create(loan_request=own, snapshot=snap, as_of_date=date.today(), days_past_due=dpd)
        return own

    def test_arrears_warn_then_block_over_limit(self):
        self._own_loan_in_arrears(45)
        g = self._g(customer_number='C-777')
        self.assertEqual(_levels(self._check(g))['own_arrears'], WARN)
        self.category.guarantor_max_days_past_due = 30
        self.category.save()
        self.assertEqual(_levels(self._check(g))['own_arrears'], BLOCK)
        self.category.guarantor_max_days_past_due = 60
        self.category.save()
        self.assertEqual(_levels(self._check(g))['own_arrears'], WARN)

    def test_t24_npl_blocks_when_rule_on(self):
        g = self._g(customer_number='C-1', cbs_checked_at=timezone.now(), cbs_npl_amount=Decimal('5000'))
        self.assertEqual(_levels(self._check(g))['own_npl'], WARN)
        self.category.guarantor_max_days_past_due = 0
        self.category.save()
        self.assertEqual(_levels(self._check(g))['own_npl'], BLOCK)


class CapacityTests(GuarantorChecksBase):
    def test_income_multiple(self):
        self.category.guarantor_income_multiple = Decimal('10')
        self.category.save()
        g = self._g()
        self.assertEqual(_levels(self._check(g))['income_missing'], BLOCK)
        g.monthly_income_etb = Decimal('5000')  # limit 50,000; guarantees the whole 60,000
        g.save()
        self.assertEqual(_levels(self._check(g))['capacity'], BLOCK)
        g.guaranteed_amount = Decimal('40000')
        g.save()
        self.assertEqual(_levels(self._check(g))['capacity_ok'], OK)

    def test_amount_shared_between_guarantors(self):
        self.category.guarantor_income_multiple = Decimal('10')
        self.category.save()
        g1 = self._g(monthly_income_etb=Decimal('5000'))
        self._g(full_name='Abeba Kidane', phone_number='0914000444', monthly_income_etb=Decimal('5000'))
        self.assertEqual(self._check(g1)['amount'], Decimal('30000.00'))
        self.assertIn('capacity_ok', _levels(self._check(g1)))

    def test_verified_income_and_spouse_consent_rules(self):
        g = self._g(monthly_income_etb=Decimal('8000'), marital_status='married')
        self.assertEqual(_levels(self._check(g))['spouse_consent'], WARN)
        self.category.guarantor_require_verified_income = True
        self.category.guarantor_require_spouse_consent = True
        self.category.save()
        levels = _levels(self._check(g))
        self.assertEqual((levels['income_unverified'], levels['spouse_consent']), (BLOCK, BLOCK))


class LoanLevelTests(GuarantorChecksBase):
    def test_count_and_salaried_rules_and_committee_gate(self):
        from loans.committee import officer_can_submit_to_committee

        self.category.guarantors_required = 2
        self.category.guarantor_min_salaried = 1
        self.category.save()
        self._g(fayda_fin='123456789012', fayda_verified_at=timezone.now(), fayda_name='Tsega Berhe')
        review = loan_guarantor_review(self.loan)
        keys = {f['key'] for f in review['loan_findings']}
        self.assertEqual(keys, {'count', 'salaried'})
        self.assertIn('1 of 2 required guarantors.', guarantor_blockers(self.loan))
        errors = officer_can_submit_to_committee(self.loan)['errors']
        self.assertIn('0 of 1 salaried guarantor.', errors)

        self._g(full_name='Abeba Kidane', phone_number='0914000444', income_source='salary')
        self.assertEqual(loan_guarantor_review(self.loan)['loan_findings'], [])


class GuarantorPageTests(GuarantorChecksBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.officer)
        from loans.services.mock_fayda import SAMPLE_FIN

        self.g = self._g(fayda_fin=SAMPLE_FIN, customer_number='100200')

    def _url(self, name):
        return reverse(name, args=[self.loan.pk, self.g.pk])

    def test_loan_page_shows_checks_and_link(self):
        res = self.client.get(reverse('loan_request_detail', args=[self.loan.pk]))
        self.assertContains(res, self._url('loan_guarantor_edit'))
        self.assertContains(res, 'Fayda FIN not verified yet.')

    def test_save_details_records_income_verification(self):
        res = self.client.post(self._url('loan_guarantor_edit'), {
            'full_name': 'Tsega Berhe Gebru', 'phone_number': '0914222333', 'relationship': 'friend',
            'fayda_fin': self.g.fayda_fin, 'customer_number': '100200', 'monthly_income_etb': '9000',
            'income_source': 'salary', 'income_evidence': 'Pay slip Nov 2026', 'income_verified': 'on',
            'marital_status': 'married', 'spouse_name': 'Abeba', 'spouse_consent': 'on',
        })
        self.assertEqual(res.status_code, 302)
        self.g.refresh_from_db()
        self.assertEqual(self.g.income_verified_by, self.officer)
        self.assertIsNotNone(self.g.spouse_consent_at)
        self.assertTrue(self.g.is_salaried)

    def test_verified_income_needs_evidence(self):
        res = self.client.post(self._url('loan_guarantor_edit'), {
            'full_name': 'Tsega Berhe Gebru', 'phone_number': '0914222333', 'relationship': 'friend',
            'monthly_income_etb': '9000', 'income_verified': 'on',
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Say what the income was checked against.')

    def test_changing_fin_clears_verification(self):
        self.g.fayda_verified_at = timezone.now()
        self.g.save()
        self.client.post(self._url('loan_guarantor_edit'), {
            'full_name': 'Tsega Berhe Gebru', 'phone_number': '0914222333', 'relationship': 'friend',
            'fayda_fin': '999988887777',
        })
        self.g.refresh_from_db()
        self.assertIsNone(self.g.fayda_verified_at)

    def test_t24_lookup_stores_result(self):
        self.client.post(self._url('loan_guarantor_cbs_check'))
        self.g.refresh_from_db()
        self.assertIsNotNone(self.g.cbs_checked_at)
        self.assertTrue(self.g.cbs_name)
        self.assertTrue(self.g.cbs_provider.startswith('mock'))

    def test_fayda_otp_round_trip(self):
        res = self.client.post(self._url('loan_guarantor_fayda_verify'), {'otp': '123456'})
        self.g.refresh_from_db()
        self.assertIsNone(self.g.fayda_verified_at)  # no code sent yet
        self.client.post(self._url('loan_guarantor_fayda_send'))
        res = self.client.get(self._url('loan_guarantor_edit'))
        self.assertContains(res, 'name="otp"')
        self.client.post(self._url('loan_guarantor_fayda_verify'), {'otp': '123456'})
        self.g.refresh_from_db()
        self.assertIsNotNone(self.g.fayda_verified_at)

    def test_other_branch_officer_cannot_open(self):
        stranger = User.objects.create_user(username='gc_stranger', password='x', role='loan_officer',
                                            phone_number='0911500099', branch=self.other_branch)
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(self._url('loan_guarantor_edit')).status_code, 404)
        self.assertEqual(self.client.post(self._url('loan_guarantor_cbs_check')).status_code, 404)


class ProductRuleFormTests(TestCase):
    def test_salaried_cannot_exceed_needed(self):
        from loans.forms import LoanCategoryForm

        form = LoanCategoryForm(data={
            'name': 'P', 'appraisal_mode': 'msme', 'lending_model': 'individual', 'processing_fee_etb': '0',
            'guarantors_required': '1', 'guarantor_min_salaried': '2',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('guarantor_min_salaried', form.errors)
