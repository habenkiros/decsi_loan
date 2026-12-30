"""Each guarantor signs the agreement in their own slot; guarantors are told when the loan falls into arrears."""

import shutil
import tempfile
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import collections_followup as cf
from loans.agreement_signing import (
    _missing_roles, generate_loan_agreement, parse_slot, record_signature, signature_slots,
)
from loans.models import (
    Branch, CbsLoanPosition, CollateralType, CollectionSms, District, LoanAgreement, LoanAgreementSignature,
    LoanCategory, LoanCollectionCase, LoanGuarantor, LoanNotification, LoanRequest,
)
from loans.remote_sign import complete_remote_sign, issue_remote_sign_challenge
from loans.tests.test_agreement_signing import _data_url

User = get_user_model()
G = LoanAgreementSignature.ROLE_GUARANTOR


class _Media(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp(prefix='guarantor-sign-test-')
        cls._override = override_settings(MEDIA_ROOT=cls._media, APPLICANT_SMS_URL='', MFA_REQUIRED=False)
        cls._override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        district = District.objects.create(name='GS Dist')
        self.branch = Branch.objects.create(name='GS Branch', district=district)
        self.officer = User.objects.create_user(
            username='gs_lo', password='pass', phone_number='0911700001', role='loan_officer',
            branch=self.branch, district=district)
        self.bm = User.objects.create_user(
            username='gs_bm', password='pass', phone_number='0911700002', role='branch_manager',
            branch=self.branch, district=district)
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-GS-1', applicant_name='Abeba Hailu', phone_number='0911700100',
            amount_requested=Decimal('60000'), reason='Trade', category=LoanCategory.objects.create(name='GS Cat'),
            branch=self.branch, district=district, collateral=CollateralType.objects.create(name='GS none'),
            queue_approved=True, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=90), cbs_loan_account='01LD900')
        self.g1 = LoanGuarantor.objects.create(loan_request=self.loan, full_name='Tsega Berhe',
                                               phone_number='0914000001', id_number='ID-1')
        self.g2 = LoanGuarantor.objects.create(loan_request=self.loan, full_name='Hagos Kahsay',
                                               phone_number='0914000002', id_number='ID-2')


class GuarantorSigningTests(_Media):
    def setUp(self):
        super().setUp()
        LoanRequest.objects.filter(pk=self.loan.pk).update(
            disbursement_status=LoanRequest.DISBURSE_READY, disbursed_at=None)
        self.loan.refresh_from_db()
        self.agr = generate_loan_agreement(self.loan, self.officer, require_guarantor=True)
        self.req = RequestFactory().post('/x', HTTP_USER_AGENT='test')

    def sign(self, role, name, guarantor=None, id_number='ID-X'):
        return record_signature(self.agr, role=role, signer_name=name, data_url=_data_url(), request=self.req,
                                signer_id_number=id_number, declaration_accepted=True,
                                guarantor_id=guarantor.pk if guarantor else None)

    def test_agreement_lists_every_guarantor(self):
        self.assertEqual(self.agr.required_guarantor_ids, [self.g1.pk, self.g2.pk])
        keys = [s['key'] for s in signature_slots(self.agr)]
        self.assertEqual(keys, ['borrower', f'guarantor:{self.g1.pk}', f'guarantor:{self.g2.pk}', 'officer'])
        self.assertIn('Guarantor — Hagos Kahsay', _missing_roles(self.agr))

    def test_one_guarantor_does_not_complete_the_guarantor_part(self):
        self.sign('borrower', 'Abeba Hailu')
        self.sign(G, 'Tsega Berhe', self.g1)
        self.sign(LoanAgreementSignature.ROLE_OFFICER, 'Officer One', id_number='')
        self.agr.refresh_from_db()
        self.assertEqual(self.agr.status, LoanAgreement.STATUS_PARTIAL)
        self.assertEqual(_missing_roles(self.agr), ['Guarantor — Hagos Kahsay'])
        self.sign(G, 'Hagos Kahsay', self.g2)
        self.agr.refresh_from_db()
        self.assertEqual(self.agr.status, LoanAgreement.STATUS_SIGNED)
        # The second guarantor did not replace the first.
        self.assertEqual(self.agr.signatures.filter(role=G, is_valid=True).count(), 2)

    def test_guarantor_must_be_named(self):
        with self.assertRaisesMessage(ValueError, 'Choose which guarantor'):
            self.sign(G, 'Tsega Berhe')
        other = LoanGuarantor.objects.create(loan_request=self.loan, full_name='Late Comer', phone_number='0914000009')
        with self.assertRaisesMessage(ValueError, 'Choose which guarantor'):
            self.sign(G, 'Late Comer', other)  # added after the agreement was made

    def test_re_signing_replaces_only_that_guarantor(self):
        first = self.sign(G, 'Tsega Berhe', self.g1)
        self.sign(G, 'Hagos Kahsay', self.g2)
        again = self.sign(G, 'Tsega Berhe', self.g1)
        first.refresh_from_db()
        self.assertFalse(first.is_valid)
        self.assertEqual(set(self.agr.signatures.filter(role=G, is_valid=True).values_list('pk', flat=True)),
                         {again.pk, self.agr.signatures.get(guarantor=self.g2, is_valid=True).pk})

    def test_remote_otp_for_one_guarantor(self):
        challenge, code, _path = issue_remote_sign_challenge(
            self.agr, role=G, guarantor_id=self.g2.pk, signer_name='', signer_phone='', signer_id_number='ID-2')
        self.assertEqual((challenge.signer_name, challenge.signer_phone), ('Hagos Kahsay', '0914000002'))
        sig = complete_remote_sign(challenge, otp=code, declaration_accepted=True, request=self.req)
        self.assertEqual(sig.guarantor, self.g2)
        slots = {s['key']: s['signed'] for s in signature_slots(self.agr)}
        self.assertTrue(slots[f'guarantor:{self.g2.pk}'])
        self.assertFalse(slots[f'guarantor:{self.g1.pk}'])

    def test_older_agreement_keeps_one_guarantor_slot(self):
        self.agr.required_guarantor_ids = []
        self.agr.save(update_fields=['required_guarantor_ids'])
        self.assertEqual([s['key'] for s in signature_slots(self.agr)], ['borrower', 'guarantor', 'officer'])
        self.sign(G, 'Tsega Berhe')
        self.assertNotIn('Guarantor', _missing_roles(self.agr))

    def test_parse_slot(self):
        self.assertEqual(parse_slot('guarantor:12'), ('guarantor', 12))
        self.assertEqual(parse_slot('borrower'), ('borrower', None))
        self.assertEqual(parse_slot('guarantor:x'), ('guarantor', None))

    def test_signing_page_posts_a_guarantor_slot(self):
        c = Client()
        c.force_login(self.officer)
        url = reverse('post_approval_agreement_sign', args=[self.loan.pk, self.agr.pk])
        page = c.get(url)
        self.assertContains(page, f'value="guarantor:{self.g2.pk}"')
        c.post(url, {'role': f'guarantor:{self.g2.pk}', 'signer_name': 'Hagos Kahsay', 'typed_name': 'Hagos Kahsay',
                     'signer_id_number': 'ID-2', 'declaration_accepted': '1', 'signature_data': _data_url()})
        self.assertTrue(self.agr.signatures.filter(guarantor=self.g2, is_valid=True).exists())


class GuarantorArrearsTests(_Media):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.policy = cf.get_policy()

    def at(self, hour, day=None):
        return timezone.make_aware(datetime.combine(day or self.today, time(hour, 0)))

    def overdue(self, dpd):
        CbsLoanPosition.objects.update_or_create(
            loan_request=self.loan,
            defaults={'as_of_date': self.today, 'days_past_due': dpd,
                      'total_outstanding': Decimal('40000'), 'overdue_amount': Decimal('5200'),
                      'cbs_status': CbsLoanPosition.STATUS_ACTIVE})
        self.loan.refresh_from_db()
        return cf.refresh_case(self.loan, notify=False)

    def guarantor_sms(self):
        return CollectionSms.objects.filter(kind=CollectionSms.KIND_GUARANTOR_ARREARS)

    def test_not_before_the_policy_limit(self):
        self.overdue(10)
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 0)
        self.assertFalse(self.guarantor_sms().exists())

    def test_each_guarantor_told_once_per_episode(self):
        case = self.overdue(35)
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 2)
        msgs = {m.guarantor_id: m for m in self.guarantor_sms()}
        self.assertEqual(set(msgs), {self.g1.pk, self.g2.pk})
        body = msgs[self.g1.pk].body
        self.assertIn('Abeba Hailu', body)
        self.assertIn('35', body)
        case.refresh_from_db()
        self.assertEqual(case.guarantors_notified_on, self.today)
        self.assertTrue(LoanNotification.objects.filter(title__startswith='Guarantors told').exists())
        # Next run, same episode: nothing more.
        self.overdue(40)
        self.assertEqual(cf.notify_guarantors(now=self.at(10, self.today + timedelta(days=1))), 0)
        rows = cf.guarantor_notice_rows(self.loan)
        self.assertTrue(all(r['told'] for r in rows))

    def test_new_episode_after_the_loan_is_current_again(self):
        self.overdue(35)
        cf.notify_guarantors(now=self.at(10))
        case = self.overdue(0)
        self.assertIsNone(case.overdue_since)
        self.assertIsNone(case.guarantors_notified_on)
        self.assertFalse(any(r['told'] for r in cf.guarantor_notice_rows(self.loan)))
        later = self.today + timedelta(days=2)
        LoanCollectionCase.objects.filter(pk=case.pk).update(stage_since=None)
        CbsLoanPosition.objects.filter(loan_request=self.loan).update(days_past_due=31)
        self.loan.refresh_from_db()
        case = cf.refresh_case(self.loan, today=later, notify=False)
        self.assertEqual(case.overdue_since, later)
        self.assertEqual(cf.notify_guarantors(now=self.at(10, later)), 2)
        self.assertEqual(self.guarantor_sms().count(), 4)

    def test_quiet_hours_and_switches(self):
        self.overdue(35)
        self.assertEqual(cf.notify_guarantors(now=self.at(6)), 0)
        self.policy.guarantor_sms_enabled = False
        self.policy.save()
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 0)
        self.policy.guarantor_sms_enabled = True
        self.policy.save()
        LoanCollectionCase.objects.filter(loan_request=self.loan).update(sms_off=True)
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 0)
        LoanCollectionCase.objects.filter(loan_request=self.loan).update(sms_off=False)
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 2)

    def test_guarantor_without_phone_is_skipped(self):
        LoanGuarantor.objects.filter(pk=self.g2.pk).update(phone_number='')
        case = self.overdue(35)
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 1)
        case.refresh_from_db()
        self.assertIsNotNone(case.guarantors_notified_on)

    def test_one_per_day_waits_for_the_next_day(self):
        self.overdue(35)
        CollectionSms.objects.create(loan_request=self.loan, kind='overdue', key='x', phone='0914000001',
                                     body='x', sent=True, created_at=self.at(9))
        self.assertEqual(cf.notify_guarantors(now=self.at(10)), 1)  # g2 only
        case = LoanCollectionCase.objects.get(loan_request=self.loan)
        self.assertIsNone(case.guarantors_notified_on)
        self.assertEqual(cf.notify_guarantors(now=self.at(10, self.today + timedelta(days=1))), 1)  # g1 now
        case.refresh_from_db()
        self.assertIsNotNone(case.guarantors_notified_on)

    def test_send_due_sms_includes_guarantors_and_page_shows_them(self):
        self.overdue(35)
        got = cf.send_due_sms(now=self.at(10))
        self.assertGreaterEqual(got['sent'], 2)
        c = Client()
        c.force_login(self.bm)
        page = c.get(reverse('collections_loan', args=[self.loan.pk]))
        self.assertContains(page, 'Hagos Kahsay')
        self.assertContains(page, 'Told')

    def test_policy_form_saves_guarantor_settings(self):
        admin = User.objects.create_user(username='gs_admin', password='pass', phone_number='0911700009', role='admin')
        c = Client()
        c.force_login(admin)
        page = c.get(reverse('collections_policy'))
        self.assertContains(page, 'guarantor_sms_after_days')
        data = {f: getattr(self.policy, f) for f in (
            'reminder_max_days', 'demand_max_days', 'escalated_max_days', 'reminder_action_days', 'demand_action_days',
            'escalated_action_days', 'recovery_action_days', 'promise_tolerance_percent', 'broken_promises_flag',
            'demand_pay_days', 'sms_days_before_due', 'sms_quiet_start_hour', 'sms_quiet_end_hour')}
        data.update({'guarantor_sms_after_days': 45, 'sms_enabled': '1', 'sms_default_language': 'en'})
        c.post(reverse('collections_policy'), data)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.guarantor_sms_after_days, 45)
        self.assertFalse(self.policy.guarantor_sms_enabled)
