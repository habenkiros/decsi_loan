"""Repayment schedule follows Sheet 1 frequency, interest basis, grace and interest-only months."""

import datetime
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from loans.models import (
    Branch,
    CollateralType,
    District,
    LoanAppraisal,
    LoanCategory,
    LoanRequest,
    LoanRequestBasicInfo,
)
from loans.repayment_schedule import (
    build_schedule,
    generate_schedule,
    payments_per_year_for,
    redate_schedule_from_disbursement,
)

JAN31 = datetime.date(2027, 1, 31)


def build(**kw):
    kw.setdefault('start_date', JAN31)
    return build_schedule(**kw)


class BuildScheduleTests(SimpleTestCase):
    def assertPrincipalRepaid(self, rows, amount):
        self.assertEqual(sum(r.principal for r in rows), Decimal(amount))
        self.assertEqual(rows[-1].balance_after, Decimal('0.00'))
        for r in rows:
            self.assertEqual(r.payment_amount, r.principal + r.interest)

    def test_monthly_unchanged_from_before(self):
        rows = build(amount=12000, term_months=12, annual_rate_pct=24)
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[0].principal, Decimal('1000.00'))
        self.assertEqual(rows[0].interest, Decimal('240.00'))
        self.assertEqual(rows[0].payment_date, datetime.date(2027, 2, 28))
        self.assertEqual(rows[2].payment_date, datetime.date(2027, 4, 30))
        self.assertEqual(rows[-1].payment_date, datetime.date(2028, 1, 31))
        self.assertPrincipalRepaid(rows, 12000)

    def test_quarterly_has_four_quarterly_payments(self):
        rows = build(amount=12000, term_months=12, annual_rate_pct=24, payments_per_year=4)
        self.assertEqual(len(rows), 4)
        self.assertEqual([r.payment_date for r in rows], [
            datetime.date(2027, 4, 30), datetime.date(2027, 7, 31),
            datetime.date(2027, 10, 31), datetime.date(2028, 1, 31),
        ])
        self.assertEqual(rows[0].interest, Decimal('720.00'))  # 12,000 x 24% / 4
        self.assertPrincipalRepaid(rows, 12000)

    def test_annual_is_one_bullet_payment(self):
        rows = build(amount=12000, term_months=12, annual_rate_pct=24, payments_per_year=1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].payment_amount, Decimal('14880.00'))
        self.assertEqual(rows[0].payment_date, datetime.date(2028, 1, 31))

    def test_biweekly_every_14_days(self):
        rows = build(amount=1300, term_months=6, annual_rate_pct=0, payments_per_year=26)
        self.assertEqual(len(rows), 13)
        self.assertEqual(rows[1].payment_date - rows[0].payment_date, datetime.timedelta(days=14))
        self.assertPrincipalRepaid(rows, 1300)

    def test_grace_delays_first_payment_and_collects_accrued_interest(self):
        rows = build(amount=12000, term_months=12, annual_rate_pct=24, grace_months=3)
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows[0].payment_date, datetime.date(2027, 5, 31))
        # 3 months' grace interest (720) + first month (240)
        self.assertEqual(rows[0].interest, Decimal('960.00'))
        self.assertEqual(rows[-1].payment_date, datetime.date(2028, 1, 31))
        self.assertPrincipalRepaid(rows, 12000)

    def test_interest_only_periods_pay_no_principal(self):
        rows = build(amount=12000, term_months=12, annual_rate_pct=24, interest_only_months=3)
        self.assertEqual([r.principal for r in rows[:3]], [Decimal('0.00')] * 3)
        self.assertEqual(rows[3].principal, Decimal('1333.33'))
        self.assertPrincipalRepaid(rows, 12000)

    def test_flat_interest_on_original_amount(self):
        rows = build(amount=10000, term_months=12, annual_rate_pct=20, payments_per_year=4, interest_basis='Flat')
        self.assertEqual({r.payment_amount for r in rows}, {Decimal('3000.00')})
        self.assertEqual(sum(r.interest for r in rows), Decimal('2000.00'))
        self.assertPrincipalRepaid(rows, 10000)

    def test_flat_rounding_lands_on_last_payment(self):
        rows = build(amount=1000, term_months=7, annual_rate_pct=17, interest_basis='Flat')
        self.assertEqual(sum(r.interest for r in rows), Decimal('99.17'))
        self.assertPrincipalRepaid(rows, 1000)

    def test_grace_cannot_swallow_the_term(self):
        from loans.repayment_schedule import ScheduleTermError

        # Refused, not silently shortened: the maturity date would no longer match the term.
        with self.assertRaisesMessage(ScheduleTermError, 'Grace period must be shorter than the loan term'):
            build(amount=1200, term_months=12, annual_rate_pct=12, payments_per_year=4, grace_months=24)
        rows = build(amount=1200, term_months=12, annual_rate_pct=12, payments_per_year=4, grace_months=9)
        self.assertEqual(len(rows), 1)
        self.assertPrincipalRepaid(rows, 1200)

    def test_invalid_terms_give_no_rows(self):
        self.assertEqual(build(amount=0, term_months=12, annual_rate_pct=10), [])
        self.assertEqual(build(amount=100, term_months=0, annual_rate_pct=10), [])

    def test_payments_per_year_source(self):
        class BI:
            repayment_frequency = None
            instalments_per_year = 4
        self.assertEqual(payments_per_year_for(BI()), 4)
        BI.repayment_frequency = 'Semi-annual'
        self.assertEqual(payments_per_year_for(BI()), 2)
        BI.repayment_frequency, BI.instalments_per_year = None, 7
        self.assertEqual(payments_per_year_for(BI()), 12)
        self.assertEqual(payments_per_year_for(None), 12)


class GenerateScheduleTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Sched Dist')
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-SCHED-1', applicant_name='Farmer', phone_number='0911444555',
            category=LoanCategory.objects.create(name='Sched Agri'),
            collateral=CollateralType.objects.create(name='Sched Coll'),
            amount_requested=Decimal('12000'), reason='seeds',
            branch=Branch.objects.create(name='Sched Br', district=district),
        )
        self.appraisal = LoanAppraisal.objects.create(
            loan_request=self.loan, amount_approved=Decimal('12000'),
            term_approved_months=12, rate_approved=Decimal('24'),
        )
        self.bi = LoanRequestBasicInfo.objects.create(
            loan_request=self.loan, term_months=12, interest_rate=Decimal('24'),
            repayment_frequency=LoanRequestBasicInfo.FREQ_QUARTERLY, grace_period_months=3,
        )

    def test_uses_sheet1_settings(self):
        generate_schedule(self.appraisal, self.bi, self.loan)
        rows = list(self.appraisal.amortization_entries.order_by('period_number'))
        self.assertEqual(len(rows), 3)  # 9 months after grace, quarterly
        self.assertEqual(sum(r.principal for r in rows), Decimal('12000.00'))
        today = timezone.localdate()
        self.assertGreater(rows[0].payment_date, today + datetime.timedelta(days=170))

    def test_regenerating_replaces_rows(self):
        generate_schedule(self.appraisal, self.bi, self.loan)
        generate_schedule(self.appraisal, self.bi, self.loan)
        self.assertEqual(self.appraisal.amortization_entries.count(), 3)

    def test_redate_counts_from_disbursement_and_keeps_amounts(self):
        generate_schedule(self.appraisal, self.bi, self.loan)
        before = list(self.appraisal.amortization_entries.order_by('period_number')
                      .values_list('payment_amount', flat=True))
        self.loan.disbursed_at = timezone.make_aware(datetime.datetime(2027, 1, 31, 10, 0))
        self.loan.save(update_fields=['disbursed_at'])
        self.assertEqual(redate_schedule_from_disbursement(self.loan), 3)
        rows = list(self.appraisal.amortization_entries.order_by('period_number'))
        self.assertEqual([r.payment_date for r in rows], [
            datetime.date(2027, 7, 31), datetime.date(2027, 10, 31), datetime.date(2028, 1, 31),
        ])
        self.assertEqual([r.payment_amount for r in rows], before)
