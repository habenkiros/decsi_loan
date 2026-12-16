"""Regression tests for two decision bugs found in the Dec 2026 calculation review.

1. DSCR for non-monthly repayment compared monthly income with a quarterly/annual installment.
2. A committee level could approve a loan that most of its voters declined.
"""

from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from loans.cashflow_utils import monthly_equivalent_installment
from loans.committee import resolve_level_vote_decision
from loans.forms import AppraisalSheet3Form
from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanAppraisal,
    LoanCategory,
    LoanCommitteeVote,
    LoanRequest,
    LoanRequestBasicInfo,
)


class MonthlyEquivalentTests(SimpleTestCase):
    def test_conversion(self):
        self.assertEqual(monthly_equivalent_installment(Decimal('3000'), 4), Decimal('1000.00'))
        self.assertEqual(monthly_equivalent_installment(Decimal('12000'), 1), Decimal('1000.00'))
        self.assertEqual(monthly_equivalent_installment(Decimal('1000'), 12), Decimal('1000.00'))
        self.assertIsNone(monthly_equivalent_installment(None, 4))
        self.assertIsNone(monthly_equivalent_installment(Decimal('0'), 4))


class Sheet3DscrFrequencyTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='DSCR Dist')
        branch = Branch.objects.create(name='DSCR Branch', district=district)
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-DSCR-1', applicant_name='Farmer', phone_number='0911333444',
            category=LoanCategory.objects.create(name='DSCR Agri'),
            collateral=CollateralType.objects.create(name='DSCR Coll'),
            amount_requested=Decimal('20000'), reason='seeds', branch=branch,
        )
        self.bi = LoanRequestBasicInfo.objects.create(loan_request=self.loan)
        self.appraisal = LoanAppraisal.objects.create(loan_request=self.loan)

    def _run(self, frequency, installment):
        self.bi.repayment_frequency = frequency
        self.bi.save()
        form = AppraisalSheet3Form(data={
            'monthly_business_income': '10000',
            'monthly_business_expenses': '6000',
            'proposed_monthly_installment': str(installment),
            'stress_sales_drop_pct': '10',
            'stress_cost_increase_pct': '0',
        }, instance=self.appraisal, basic_info=self.bi)
        self.assertTrue(form.is_valid(), form.errors)
        return form

    def test_monthly_unchanged(self):
        f = self._run(LoanRequestBasicInfo.FREQ_MONTHLY, 2000)
        self.assertEqual(f._computed_dscr_monthly, Decimal('2.00'))
        self.assertEqual(f._computed_dscr_annual, Decimal('2.00'))
        self.assertEqual(f._computed_stressed_dscr, Decimal('1.50'))

    def test_quarterly_installment_uses_monthly_equivalent(self):
        # 6,000 a quarter = 2,000 a month: same affordability as the monthly case.
        f = self._run(LoanRequestBasicInfo.FREQ_QUARTERLY, 6000)
        self.assertEqual(f._computed_dscr_monthly, Decimal('2.00'))
        self.assertEqual(f._computed_dscr_annual, Decimal('2.00'))
        self.assertEqual(f._computed_stressed_dscr, Decimal('1.50'))

    def test_annual_agri_loan_not_falsely_blocked(self):
        # Before the fix: stressed DSCR = 3,000 / 24,000 = 0.13 → hard block.
        f = self._run(LoanRequestBasicInfo.FREQ_ANNUAL, 24000)
        self.assertEqual(f._computed_dscr_monthly, Decimal('2.00'))
        self.assertEqual(f._computed_stressed_dscr, Decimal('1.50'))
        f.save()
        self.appraisal.refresh_from_db()
        self.assertEqual(self.appraisal.stressed_dscr, Decimal('1.50'))

    def test_label_names_the_frequency(self):
        f = self._run(LoanRequestBasicInfo.FREQ_QUARTERLY, 6000)
        self.assertEqual(f.fields['proposed_monthly_installment'].label, 'Proposed installment per repayment')
        self.assertIn('Quarterly', f.fields['proposed_monthly_installment'].help_text)


def _tally(approve, decline, *, min_a, min_d, eligible):
    votes = (
        [SimpleNamespace(vote=LoanCommitteeVote.VOTE_APPROVE, member=None)] * approve
        + [SimpleNamespace(vote=LoanCommitteeVote.VOTE_DECLINE, member=None)] * decline
    )
    return {
        'approve_count': approve, 'decline_count': decline,
        'min_approvals': min_a, 'min_declines': min_d,
        'votes': votes, 'eligible_count': eligible,
    }


class CommitteeVoteOrderTests(SimpleTestCase):
    def decide(self, approve, decline, *, min_a=2, min_d=3, eligible=5):
        return resolve_level_vote_decision(
            None, None, _tally(approve, decline, min_a=min_a, min_d=min_d, eligible=eligible),
        )[0]

    def test_majority_decline_is_not_approved(self):
        # A, D, D, A (2–2 waits) then D: 2–3. Used to return 'approve'.
        self.assertEqual(self.decide(2, 3), 'decline')

    def test_approval_threshold_but_minority_waits(self):
        self.assertIsNone(self.decide(1, 2, min_a=1, min_d=3, eligible=5))

    def test_normal_outcomes_unchanged(self):
        self.assertEqual(self.decide(2, 0), 'approve')
        self.assertEqual(self.decide(2, 1), 'approve')
        self.assertEqual(self.decide(0, 3), 'decline')
        self.assertIsNone(self.decide(1, 0))
        self.assertIsNone(self.decide(1, 2))

    def test_everyone_voted_without_approval_declines(self):
        # Unanimity (3 of 3) not met: 2–1 must not pass.
        self.assertEqual(self.decide(2, 1, min_a=3, min_d=3, eligible=3), 'decline')
        # Approval threshold met but outvoted, nobody left to vote.
        self.assertEqual(self.decide(1, 2, min_a=1, min_d=3, eligible=3), 'decline')
