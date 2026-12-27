"""DECSI escalation: every loan starts at branch; above each level's limit it goes up a level."""

from decimal import Decimal

from django.test import TestCase

from loans import committee, models

LEVEL = models.ApprovalCommitteeLevel


class CommitteeEscalationTests(TestCase):
    def setUp(self):
        # Same shape as the sample data: minimum only, no maximum.
        self.levels = {}
        for order, (key, scope, minimum) in enumerate([
            (LEVEL.LEVEL_BRANCH, LEVEL.SCOPE_BRANCH, None),
            (LEVEL.LEVEL_DISTRICT, LEVEL.SCOPE_DISTRICT, '500000.01'),
            (LEVEL.LEVEL_HEAD_OFFICE, LEVEL.SCOPE_ORGANIZATION, '2000000.01'),
            (LEVEL.LEVEL_MANAGEMENT, LEVEL.SCOPE_ORGANIZATION, '10000000.01'),
        ], start=1):
            self.levels[key], _ = LEVEL.objects.update_or_create(
                key=key,
                defaults={
                    'name': key, 'voter_scope': scope, 'sequence_order': order,
                    'is_active': True, 'min_loan_amount': Decimal(minimum) if minimum else None,
                    'max_loan_amount': None,
                },
            )
        LEVEL.objects.exclude(key__in=self.levels).update(is_active=False)
        district = models.District.objects.create(name='Esc District')
        self.branch = models.Branch.objects.create(name='Esc Branch', district=district)
        self.category = models.LoanCategory.objects.create(name='Esc Cat')
        self.collateral = models.CollateralType.objects.create(name='Esc Coll')
        self.n = 0

    def _loan(self, amount):
        self.n += 1
        return models.LoanRequest.objects.create(
            loan_request_id=f'ESC-{self.n}', applicant_name='Esc', phone_number='0915000001',
            amount_requested=Decimal(amount), reason='WC', category=self.category,
            collateral=self.collateral, branch=self.branch, district=self.branch.district,
        )

    def _chain(self, amount):
        return [lvl.key for lvl in committee.get_levels_for_loan(self._loan(amount))]

    def test_levels_by_amount(self):
        self.assertEqual(self._chain('300000'), ['branch'])
        self.assertEqual(self._chain('500000'), ['branch'])
        self.assertEqual(self._chain('1000000'), ['branch', 'district'])
        self.assertEqual(self._chain('5000000'), ['branch', 'district', 'head_office'])
        self.assertEqual(
            self._chain('15000000'), ['branch', 'district', 'head_office', 'management'],
        )

    def _approve_through(self, loan):
        committee.start_approval_workflow(loan)
        seen = []
        while loan.committee_status == loan.COMMITTEE_PENDING and loan.current_approval_level_id:
            level = loan.current_approval_level
            seen.append(level.key)
            committee._advance_after_level_decision(loan, level, 'approve')
            loan.refresh_from_db()
        return seen

    def test_small_loan_final_at_branch(self):
        loan = self._loan('300000')
        self.assertEqual(self._approve_through(loan), ['branch'])
        self.assertEqual(loan.committee_status, loan.COMMITTEE_APPROVED)

    def test_large_loan_escalates_branch_to_management(self):
        loan = self._loan('15000000')
        self.assertEqual(
            self._approve_through(loan), ['branch', 'district', 'head_office', 'management'],
        )
        self.assertEqual(loan.committee_status, loan.COMMITTEE_APPROVED)

    def test_decline_at_branch_stops_escalation(self):
        loan = self._loan('1000000')
        committee.start_approval_workflow(loan)
        committee._advance_after_level_decision(loan, self.levels['branch'], 'decline')
        loan.refresh_from_db()
        self.assertEqual(loan.committee_status, loan.COMMITTEE_DECLINED)

    def test_level_form_explains_escalation(self):
        from loans.forms import ApprovalCommitteeLevelForm
        form = ApprovalCommitteeLevelForm(instance=self.levels['district'])
        self.assertIn('Escalate', form.fields['min_loan_amount'].label)
        self.assertIn('skip', form.fields['max_loan_amount'].help_text)
