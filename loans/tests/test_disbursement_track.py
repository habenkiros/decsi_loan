"""Post-approval / disbursement track: CPs, schedule, status transitions."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans.disbursement import (
    can_mark_disbursed,
    confirm_schedule,
    disbursement_readiness,
    mark_disbursed,
    mark_ready_for_disbursement,
    open_required_cps,
    start_disbursement_track,
)
from loans.models import (
    AppraisalAmortizationEntry,
    AppraisalCondition,
    Branch,
    CollateralType,
    District,
    LoanAppraisal,
    LoanCategory,
    LoanRequest,
    LoanRequestBasicInfo,
)
from loans.views import _generate_amortization_schedule


User = get_user_model()


class DisbursementTrackTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Disb Dist')
        self.branch = Branch.objects.create(name='Disb Branch', district=district)
        collateral = CollateralType.objects.create(name='Disb Coll')
        category = LoanCategory.objects.create(name='Disb MSME')
        self.officer = User.objects.create_user(
            username='disb_officer', password='pass', phone_number='0911000111', role='loan_officer',
        )
        self.accountant = User.objects.create_user(
            username='disb_acct', password='pass', phone_number='0911000222', role='accountant',
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-DISB-1',
            applicant_name='Disb Applicant',
            phone_number='0911000333',
            amount_requested=Decimal('120000'),
            reason='WC',
            category=category,
            branch=self.branch,
            collateral=collateral,
            operation_manager_approval=True,
            finance_approval=True,
            queue_approved=True,
            assigned_loan_officer=self.officer,
            appraisal_completed_at=timezone.now(),
            committee_status=LoanRequest.COMMITTEE_APPROVED,
            committee_final_decision='approve',
            committee_final_amount=Decimal('100000'),
            committee_decided_at=timezone.now(),
            customer_number='1001',
            require_collateral_restriction=False,
            collateral_held_via_poa=False,
            require_agreement_signatures=False,
        )
        self.appraisal = LoanAppraisal.objects.create(
            loan_request=self.loan,
            created_by=self.officer,
            recommendation='approve',
            amount_approved=Decimal('100000'),
            term_approved_months=12,
            rate_approved=Decimal('15'),
        )
        self.basic = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan,
            term_months=12,
            interest_rate=Decimal('15'),
        )
        self.cp = AppraisalCondition.objects.create(
            appraisal=self.appraisal,
            condition_type=AppraisalCondition.TYPE_CP,
            description='Provide tax clearance.',
            required_before_disbursement=True,
            fulfilled=False,
            display_order=1,
        )
        AppraisalCondition.objects.create(
            appraisal=self.appraisal,
            condition_type=AppraisalCondition.TYPE_COVENANT,
            description='Keep insurance current.',
            required_before_disbursement=False,
            fulfilled=False,
            display_order=2,
        )
        start_disbursement_track(self.loan)
        self.loan.refresh_from_db()

    def test_start_sets_awaiting_conditions(self):
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_AWAITING_CONDITIONS)

    def test_open_cp_blocks_readiness(self):
        readiness = disbursement_readiness(self.loan)
        self.assertFalse(readiness['ok'])
        self.assertEqual(len(open_required_cps(self.loan)), 1)
        self.assertTrue(any('condition' in b.lower() for b in readiness['blockers']))

    def test_covenant_not_required_for_gate(self):
        self.cp.fulfilled = True
        self.cp.save(update_fields=['fulfilled'])
        self.assertEqual(len(open_required_cps(self.loan)), 0)

    def test_schedule_must_match_final_amount(self):
        self.cp.fulfilled = True
        self.cp.save(update_fields=['fulfilled'])
        # Stale schedule based on requested amount
        AppraisalAmortizationEntry.objects.create(
            appraisal=self.appraisal,
            period_number=1,
            payment_amount=Decimal('10000'),
            principal=Decimal('120000'),
            interest=Decimal('0'),
            balance_after=Decimal('0'),
        )
        readiness = disbursement_readiness(self.loan)
        self.assertFalse(readiness['schedule']['amount_matches'])
        self.assertTrue(any('match' in b.lower() for b in readiness['blockers']))

        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)
        readiness = disbursement_readiness(self.loan)
        self.assertTrue(readiness['schedule']['amount_matches'])
        self.assertEqual(readiness['schedule']['amount'], Decimal('100000'))

    def test_confirm_ready_disburse_flow(self):
        self.cp.fulfilled = True
        self.cp.save(update_fields=['fulfilled'])
        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)

        ok, blockers = confirm_schedule(self.loan, self.officer)
        self.assertTrue(ok, blockers)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_SCHEDULE_CONFIRMED)

        ok, blockers = mark_ready_for_disbursement(self.loan, self.officer)
        self.assertTrue(ok, blockers)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_READY)

        # Finance gate required before officer can confirm disbursement
        self.assertFalse(can_mark_disbursed(self.officer, self.loan))
        self.loan.finance_disbursement_approval = True
        self.loan.save(update_fields=['finance_disbursement_approval'])

        self.assertTrue(can_mark_disbursed(self.officer, self.loan))
        self.assertFalse(can_mark_disbursed(self.accountant, self.loan))

        ok, blockers = mark_disbursed(self.loan, self.officer, notes='CBS ref 99')
        self.assertTrue(ok, blockers)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_DISBURSED)
        self.assertEqual(self.loan.disbursed_by_id, self.officer.id)
        self.assertIn('CBS ref 99', self.loan.disbursement_notes)
        self.assertTrue(self.loan.cbs_booking_ref)
        self.assertIn(self.loan.cbs_booking_status, (
            LoanRequest.CBS_BOOK_MOCK, LoanRequest.CBS_BOOK_BOOKED,
        ))

    def test_admin_cannot_mark_disbursed(self):
        self.cp.fulfilled = True
        self.cp.save(update_fields=['fulfilled'])
        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)
        confirm_schedule(self.loan, self.officer)
        mark_ready_for_disbursement(self.loan, self.officer)
        self.loan.finance_disbursement_approval = True
        self.loan.save(update_fields=['finance_disbursement_approval'])
        self.loan.refresh_from_db()

        admin = User.objects.create_user(
            username='disb_admin', password='pass', phone_number='0911000444', role='admin',
        )
        self.assertFalse(can_mark_disbursed(admin, self.loan))
        client = Client()
        client.force_login(admin)
        resp = client.post(reverse('post_approval_mark_disbursed', args=[self.loan.pk]))
        self.assertIn(resp.status_code, (302, 403))
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.disbursement_status, LoanRequest.DISBURSE_READY)

    def test_cannot_confirm_with_open_cp(self):
        _generate_amortization_schedule(self.appraisal, self.basic, self.loan)
        ok, blockers = confirm_schedule(self.loan, self.officer)
        self.assertFalse(ok)
        self.assertTrue(blockers)

    def test_officer_post_approval_pages(self):
        client = Client()
        client.force_login(self.officer)
        queue = client.get(reverse('post_approval_queue'))
        self.assertEqual(queue.status_code, 200)
        self.assertContains(queue, 'LR-DISB-1')
        detail = client.get(reverse('post_approval_detail', args=[self.loan.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'Conditions precedent')
        self.assertContains(detail, 'class="lw-fold"')
        self.assertContains(detail, 'Closing pack')
        self.assertContains(detail, 'id="pa-disburse"')


class PostApprovalAfterDisbursementTests(TestCase):
    """The file's officer and branch manager can still open the track (read-only) once disbursed."""

    def test_officer_keeps_read_only_view(self):
        from decimal import Decimal
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.urls import reverse
        from loans.models import Branch, CollateralType, District, LoanCategory, LoanRequest

        User = get_user_model()
        branch = Branch.objects.create(name='PA Branch', district=District.objects.create(name='PA District'))
        other = Branch.objects.create(name='PA Other', district=branch.district)
        lo = User.objects.create_user(username='pa_lo', password='x', phone_number='0919000001', role='loan_officer', branch=branch)
        lo2 = User.objects.create_user(username='pa_lo2', password='x', phone_number='0919000002', role='loan_officer', branch=branch)
        bm = User.objects.create_user(username='pa_bm', password='x', phone_number='0919000003', role='branch_manager', branch=branch)
        bm2 = User.objects.create_user(username='pa_bm2', password='x', phone_number='0919000004', role='branch_manager', branch=other)
        loan = LoanRequest.objects.create(
            loan_request_id='PA-0001', applicant_name='PA Applicant', phone_number='0915000099',
            amount_requested=Decimal('100000'), reason='WC', category=LoanCategory.objects.create(name='PA Cat'),
            collateral=CollateralType.objects.create(name='PA Coll'), branch=branch, assigned_loan_officer=lo,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
        )
        url = reverse('post_approval_detail', args=[loan.pk])
        c = Client()
        with self.settings(MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[]):
            for user, ok in ((lo, True), (bm, True), (lo2, False), (bm2, False)):
                c.force_login(user)
                res = c.get(url)
                self.assertEqual(res.status_code, 200 if ok else 302, user.username)
                if ok:
                    self.assertNotContains(res, 'name="disbursement_notes"')  # no disburse form
