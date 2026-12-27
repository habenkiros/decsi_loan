"""DECSI escalation: every loan starts at branch; above each level's limit it goes up a level."""

import importlib
from decimal import Decimal

from django.test import TestCase

from loans import committee, models

LEVEL = models.ApprovalCommitteeLevel
DECSI_LIMITS = importlib.import_module('loans.migrations.0101_decsi_committee_limits').LIMITS


class CommitteeEscalationTests(TestCase):
    def setUp(self):
        # DECSI limits (migration 0101): minimum only, no maximum.
        self.levels = {}
        for order, (key, scope) in enumerate([
            (LEVEL.LEVEL_BRANCH, LEVEL.SCOPE_BRANCH),
            (LEVEL.LEVEL_DISTRICT, LEVEL.SCOPE_DISTRICT),
            (LEVEL.LEVEL_HEAD_OFFICE, LEVEL.SCOPE_ORGANIZATION),
            (LEVEL.LEVEL_MANAGEMENT, LEVEL.SCOPE_ORGANIZATION),
        ], start=1):
            minimum = DECSI_LIMITS[key]
            self.levels[key], _ = LEVEL.objects.update_or_create(
                key=key,
                defaults={
                    'name': key, 'voter_scope': scope, 'sequence_order': order,
                    'is_active': True, 'min_loan_amount': minimum,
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
        # Branch ≤ 1M, district ≤ 2M, head office ≤ 4M, management above.
        self.assertEqual(self._chain('300000'), ['branch'])
        self.assertEqual(self._chain('1000000'), ['branch'])
        self.assertEqual(self._chain('1000000.01'), ['branch', 'district'])
        self.assertEqual(self._chain('2000000'), ['branch', 'district'])
        self.assertEqual(self._chain('2000000.01'), ['branch', 'district', 'head_office'])
        self.assertEqual(self._chain('4000000'), ['branch', 'district', 'head_office'])
        self.assertEqual(
            self._chain('4000000.01'), ['branch', 'district', 'head_office', 'management'],
        )

    def test_migration_sets_decsi_limits_on_standard_levels(self):
        from django.apps import apps as django_apps
        migration = importlib.import_module('loans.migrations.0101_decsi_committee_limits')
        LEVEL.objects.filter(key='district').update(min_loan_amount=Decimal('5'), max_loan_amount=Decimal('9'))
        migration.apply_limits(django_apps, None)
        got = {l.key: (l.min_loan_amount, l.max_loan_amount) for l in LEVEL.objects.filter(key__in=DECSI_LIMITS)}
        self.assertEqual(got, {
            'branch': (None, None),
            'district': (Decimal('1000000.01'), None),
            'head_office': (Decimal('2000000.01'), None),
            'management': (Decimal('4000000.01'), None),
        })

    def test_management_only_after_head_office(self):
        loan = self._loan('6000000')
        seen = self._approve_through(loan)
        self.assertLess(seen.index('head_office'), seen.index('management'))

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
        loan = self._loan('1500000')
        committee.start_approval_workflow(loan)
        committee._advance_after_level_decision(loan, self.levels['branch'], 'decline')
        loan.refresh_from_db()
        self.assertEqual(loan.committee_status, loan.COMMITTEE_DECLINED)

    def test_level_form_explains_escalation(self):
        from loans.forms import ApprovalCommitteeLevelForm
        form = ApprovalCommitteeLevelForm(instance=self.levels['district'])
        self.assertIn('Escalate', form.fields['min_loan_amount'].label)
        self.assertIn('skip', form.fields['max_loan_amount'].help_text)
