"""Second code-review round: legal queue completeness, schedule rounding and maturity,
group savings history, uncapped dashboard metrics, queue waiting time, valuation
comparables and price references."""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from branch_queue import services as queue_services
from branch_queue.models import QueueTicket
from branch_queue.tests.test_branch_queue import _next_open_day
from collateral.models import CollateralValuationRecord, LandValuation
from collateral.valuation_method import FORMULA_LAND, record_valuation, suggest_land_price
from group_lending import services as group_services
from group_lending.models import GroupLoanApplication
from group_lending.tests import test_group_lending as gl  # module import: its tests are not re-run here
from loans import dashboard_metrics
from loans.legal_desk import legal_queue_queryset
from loans.models import Branch, CollateralType, District, LoanCategory, LoanRequest
from loans.repayment_schedule import add_months, build_schedule

User = get_user_model()


def _loans(branch, category, collateral, n, prefix, **fields):
    return LoanRequest.objects.bulk_create([
        LoanRequest(
            loan_request_id=f'{prefix}-{i:04d}', applicant_name=f'Customer {i}', phone_number='0911000000',
            amount_requested=Decimal('10000'), reason='x', category=category, branch=branch,
            collateral=collateral, **fields,
        )
        for i in range(n)
    ])


class LegalQueueCompletenessTests(TestCase):
    def test_every_loan_needing_papers_is_listed(self):
        district = District.objects.create(name='Legal Dist')
        branch = Branch.objects.create(name='Legal Branch', district=district)
        cat = LoanCategory.objects.create(name='Legal cat')
        coll = CollateralType.objects.create(name='Legal coll')
        _loans(branch, cat, coll, 320, 'LG', committee_status=LoanRequest.COMMITTEE_APPROVED,
               require_collateral_restriction=True)
        lawyer = User.objects.create_user(username='lg_legal', password='x', role='legal_officer',
                                          phone_number='0911700001')
        qs, _label = legal_queue_queryset(lawyer, 'awaiting')
        self.assertEqual(qs.count(), 320)  # used to stop at 300


class ScheduleRoundingAndMaturityTests(TestCase):
    start = datetime.date(2027, 1, 15)

    def test_flat_interest_never_negative_and_sums_exactly(self):
        for amount, rate, term, ppy in ((Decimal('6'), Decimal('1.67'), 12, 12),
                                        (Decimal('100'), Decimal('0.5'), 12, 26),
                                        (Decimal('7'), Decimal('3'), 24, 12)):
            rows = build_schedule(amount, term, rate, start_date=self.start, payments_per_year=ppy,
                                  interest_basis='flat')
            total = (amount * rate / 100 * term / 12).quantize(Decimal('0.01'))
            self.assertTrue(all(r.interest >= 0 for r in rows), (amount, rate, term, ppy))
            self.assertEqual(sum(r.interest for r in rows), total)
            self.assertTrue(all(r.principal >= 0 for r in rows))
            self.assertEqual(sum(r.principal for r in rows), amount)

    def test_biweekly_last_payment_on_maturity_date(self):
        for term in (1, 5, 6, 12, 18):
            rows = build_schedule(10000, term, 18, start_date=self.start, payments_per_year=26)
            maturity = add_months(self.start, term)
            self.assertEqual(rows[-1].payment_date, maturity, term)
            self.assertLess(rows[-2].payment_date if len(rows) > 1 else self.start, maturity)
            self.assertEqual(sum(r.principal for r in rows), Decimal('10000.00'))


class GroupSavingsHistoryTests(TestCase):
    setUp = gl.GroupLendingFlowTests.setUp
    _open = gl.GroupLendingFlowTests._open
    _complete = gl.GroupLendingFlowTests._complete

    @override_settings(ADOPAY_FORCE_MOCK=True)
    def test_finished_cycle_keeps_its_savings(self):
        app = self._open(self.solidarity)
        self._complete(app, recommended=Decimal('5000'))
        self.assertEqual(group_services.finish_appraisal(app, self.lo), [])
        self.assertEqual(GroupLoanApplication.objects.get(pk=app.pk).total_savings(), Decimal('1500.00'))
        for m in self.members:
            m.savings_balance = Decimal('9000')
            m.save(update_fields=['savings_balance'])
        self.assertEqual(GroupLoanApplication.objects.get(pk=app.pk).total_savings(), Decimal('1500.00'))

    @override_settings(ADOPAY_FORCE_MOCK=True)
    def test_cycle_being_prepared_uses_current_savings(self):
        app = self._open(self.solidarity)
        self.members[0].savings_balance = Decimal('2000')
        self.members[0].save(update_fields=['savings_balance'])
        self.assertEqual(GroupLoanApplication.objects.get(pk=app.pk).total_savings(), Decimal('3000.00'))


class DashboardNoCapTests(TestCase):
    def test_document_stats_count_every_loan(self):
        district = District.objects.create(name='Dash Dist')
        branch = Branch.objects.create(name='Dash Branch', district=district)
        cat = LoanCategory.objects.create(name='Dash cat')
        coll = CollateralType.objects.create(name='Dash coll')
        from loans.models import LoanApplicationDocumentType, LoanCategoryDocumentRequirement

        doc = LoanApplicationDocumentType.objects.create(name='Dash ID', order=1)
        LoanCategoryDocumentRequirement.objects.create(category=cat, document_type=doc, is_required=True)
        _loans(branch, cat, coll, 30, 'DB')
        old = dashboard_metrics.CHUNK
        dashboard_metrics.CHUNK = 7  # several batches, as with tens of thousands of loans
        try:
            stats = dashboard_metrics.document_fulfillment_stats(LoanRequest.objects.all())
        finally:
            dashboard_metrics.CHUNK = old
        self.assertEqual(sum(b['total'] for b in stats['by_branch']), 30)
        self.assertFalse(stats['truncated'])
        self.assertEqual(dashboard_metrics.approval_tat_by_level(LoanRequest.objects.all())['loans'], 30)


class QueueWaitTimeTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='QW Dist')
        self.branch = Branch.objects.create(name='QW Branch', district=district)

    def test_late_arrival_waits_from_arrival_but_keeps_place(self):
        day = _next_open_day()
        booked, err = queue_services.join_queue(
            branch=self.branch, customer_name='Late', phone_number='0911800001',
            appointment_at=timezone.make_aware(datetime.datetime.combine(day, datetime.time(10, 0))),
            channel=QueueTicket.CHANNEL_ONLINE,
        )
        self.assertEqual(err, '')
        now = timezone.now()
        QueueTicket.objects.filter(pk=booked.pk).update(
            service_date=timezone.localdate(), appointment_at=now - datetime.timedelta(minutes=40), number=99,
        )
        walk_in, _ = queue_services.join_queue(branch=self.branch, customer_name='Walk', phone_number='0911800002')
        QueueTicket.objects.filter(pk=walk_in.pk).update(checked_in_at=now - datetime.timedelta(minutes=20))
        booked.refresh_from_db()
        ok, _msg = queue_services.check_in(booked)
        self.assertTrue(ok)
        booked.refresh_from_db()
        self.assertGreaterEqual(booked.checked_in_at, now)  # real arrival, not the appointment time
        self.assertLessEqual(booked.wait_minutes(), 1)
        line = list(queue_services.waiting_line(self.branch))
        self.assertEqual(line[0].pk, booked.pk)  # still ahead of the later walk-in


class ValuationComparablesAndReferencesTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Val Dist')
        self.branch = Branch.objects.create(name='Val Branch', district=district)
        self.cat = LoanCategory.objects.create(name='Val cat')
        self.coll = CollateralType.objects.create(name='Val coll')
        self.loan = _loans(self.branch, self.cat, self.coll, 1, 'VL')[0]

    def _past(self, price, **fields):
        loan = _loans(self.branch, self.cat, self.coll, 1, f'VP{price}', **fields)[0]
        return LandValuation.objects.create(loan_request=loan, land_size_sqm=100, unit_price_per_sqm=price)

    def test_only_accepted_past_valuations_feed_suggestions(self):
        ok = self._past(100, collateral_engineering_status=LoanRequest.ENG_COLLATERAL_APPROVED)
        self._past(900, collateral_engineering_status=LoanRequest.ENG_COLLATERAL_RETURNED)
        self._past(800, collateral_engineering_status=LoanRequest.ENG_COLLATERAL_PENDING)
        self._past(700)  # draft, no review, no committee decision
        self._past(600, collateral_engineering_status=LoanRequest.ENG_COLLATERAL_APPROVED,
                   committee_status=LoanRequest.COMMITTEE_DECLINED)
        unreviewed = self._past(120, committee_status=LoanRequest.COMMITTEE_APPROVED)
        s = suggest_land_price(self.loan)
        self.assertEqual(sorted(s['comparable_ids']), sorted([ok.pk, unreviewed.pk]))
        self.assertEqual(s['comparable_median'], Decimal('110.00'))

    def test_record_keeps_price_references_after_refresh(self):
        from loans.models import City, Region, Zone
        from partners.market_bands import recompute_all_bands
        from partners.models import MarketActor, MarketObservation, MarketPriceBand

        region = Region.objects.create(name='Val Region')
        zone = Zone.objects.create(name='Val Zone', region=region)
        city = City.objects.create(name='Val Branch', zone=zone)
        actor = MarketActor.objects.create(name='Val dealer')
        for p in (200, 210, 220, 230, 240):
            MarketObservation.objects.create(
                market_actor=actor, city=city, asset_class=MarketObservation.ASSET_LAND, item_label='Residential land', unit='m2',
                unit_price_etb=p, observed_at=timezone.localdate(), status=MarketObservation.STATUS_ACTIVE,
            )
        recompute_all_bands()
        s = suggest_land_price(self.loan)
        self.assertEqual(s['source'], 'band')
        rec = record_valuation(self.loan, asset_type=CollateralValuationRecord.ASSET_LAND, asset_id=None,
                               asset_label='Plot', formula_version=FORMULA_LAND, inputs={}, final_value=22000,
                               suggestion=s)
        old_band = s['band_id']
        recompute_all_bands()  # market prices refreshed: bands rebuilt with new ids
        self.assertFalse(MarketPriceBand.objects.filter(pk=old_band).exists())
        rec.refresh_from_db()
        band = rec.price_references['band']
        self.assertEqual(band['median'], '220.00')
        self.assertEqual(band['samples'], 5)
        self.assertEqual(band['place'], 'Val Branch')
