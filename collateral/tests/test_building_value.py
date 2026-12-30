"""Building current market value: depreciation, location, evidence, forced sale and the value counted."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from collateral import building_value as bv
from collateral.coverage import compute_coverage_adequacy
from collateral.models import (
    Building, BuildingValuation, CollateralPolicyConfig, CollateralValuationRecord, MainWork, SubWork,
)
from collateral.policy import clear_policy_cache
from loans.collateral_kind import KIND_BUILDING, compute_engine_totals
from loans.models import Branch, CollateralEstimationConfig, CollateralType, District, LoanCategory, LoanRequest

User = get_user_model()


class BuildingValueBase(TestCase):
    def setUp(self):
        district = District.objects.create(name='BV Dist')
        branch = Branch.objects.create(name='BV Branch', district=district)
        self.officer = User.objects.create_user(
            username='bv_lo', password='pass', phone_number='0911800001', role='loan_officer', branch=branch)
        self.viewer = User.objects.create_user(
            username='bv_ceo', password='pass', phone_number='0911800002', role='ceo')
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-BV-1', applicant_name='Building Owner', phone_number='0911800100',
            amount_requested=Decimal('100000'), reason='Trade', category=LoanCategory.objects.create(name='BV'),
            branch=branch, district=district,
            collateral=CollateralType.objects.create(name='BV Building', kind=KIND_BUILDING),
            queue_approved=True, operation_manager_approval=True, assigned_loan_officer=self.officer)
        CollateralEstimationConfig.objects.all().delete()
        CollateralEstimationConfig.objects.create(mode=CollateralEstimationConfig.MODE_LOAN_OFFICER)
        clear_policy_cache()
        self.policy = CollateralPolicyConfig.objects.first() or CollateralPolicyConfig.objects.create()
        self.building = Building.objects.create(loan_request=self.loan, name='Shop house')
        sw = SubWork.objects.create(main_work=MainWork.objects.create(name='BV Civil'), name='Walls')
        BuildingValuation.objects.create(building=self.building, sub_work=sw,
                                         quantity=Decimal('100'), unit_price=Decimal('2000'))  # 200,000 new

    def assess(self, **fields):
        data = {'structure_class': 'rc_frame', 'age_years': 12, 'condition': 'fair', 'location_grade': 'remote'}
        data.update(fields)
        Building.objects.filter(pk=self.building.pk).update(**data)
        self.building.refresh_from_db()
        return bv.calculate(self.building)


class CalculationTests(BuildingValueBase):
    def test_not_assessed_counts_cost_new(self):
        v = bv.calculate(self.building)
        self.assertFalse(v['assessed'])
        self.assertEqual(v['counted'], Decimal('200000.00'))
        self.assertEqual(v['market_source'], 'cost_new')
        self.assertEqual(compute_engine_totals(self.loan)['total_buildings'], Decimal('200000.00'))
        keys = [f['key'] for f in compute_coverage_adequacy(self.loan)['flags']]
        self.assertIn('building_not_assessed', keys)

    def test_depreciation_condition_and_location(self):
        # RC frame 60 years: 12 / 60 = 20% + fair 10 = 30%; remote × 0.85
        v = self.assess()
        self.assertEqual(v['depreciation_pct'], Decimal('30.0'))
        self.assertEqual(v['depreciated_cost'], Decimal('140000.00'))
        self.assertEqual(v['calculated_market'], Decimal('119000.00'))
        self.assertEqual(v['market_value'], Decimal('119000.00'))
        self.assertEqual(v['forced_sale'], Decimal('83300.00'))  # 70%
        self.assertEqual(v['counted'], Decimal('119000.00'))
        self.assertEqual(compute_engine_totals(self.loan)['total_buildings'], Decimal('119000.00'))
        keys = [f['key'] for f in compute_coverage_adequacy(self.loan)['flags']]
        self.assertNotIn('building_not_assessed', keys)

    def test_depreciation_is_capped(self):
        v = self.assess(structure_class='wood_mud', age_years=40, condition='poor', location_grade='average')
        self.assertEqual(v['depreciation_pct'], Decimal('70.0'))
        self.assertEqual(v['market_value'], Decimal('60000.00'))

    def test_policy_basis_forced_sale_and_cost_new(self):
        self.assess()
        self.policy.building_value_basis = CollateralPolicyConfig.BASIS_FORCED_SALE
        self.policy.save()
        self.assertEqual(bv.counted_value(self.building), Decimal('83300.00'))
        self.policy.building_value_basis = CollateralPolicyConfig.BASIS_COST_NEW
        self.policy.save()
        self.assertEqual(bv.counted_value(self.building), Decimal('200000.00'))

    def test_policy_factors_change_the_result(self):
        self.policy.building_location_factors = {'prime': '1.30', 'good': '1.05', 'average': '1.00', 'remote': '0.85'}
        self.policy.building_forced_sale_pct = 60
        self.policy.save()
        v = self.assess(condition='good', location_grade='prime')  # 20% → 160,000 × 1.30
        self.assertEqual(v['market_value'], Decimal('208000.00'))
        self.assertEqual(v['forced_sale'], Decimal('124800.00'))

    def test_evidence_value_and_rent(self):
        v = self.assess(market_value_entered=Decimal('150000'), market_evidence='sales')
        self.assertEqual((v['market_value'], v['market_source']), (Decimal('150000.00'), 'entered'))
        self.assertTrue(bv.needs_reason(v))  # 150,000 vs 119,000 is beyond 15%
        v = self.assess(market_value_entered=None, market_evidence='rent', annual_rent=Decimal('12000'))
        self.assertEqual((v['market_value'], v['market_source']), (Decimal('120000.00'), 'rent'))
        self.assertFalse(bv.needs_reason(v))

    def test_aftercare_uses_counted_value(self):
        from collateral.aftercare import original_assets

        self.assess()
        row = next(r for r in original_assets(self.loan) if r['asset_type'] == 'building')
        self.assertEqual(row['value'], Decimal('119000.00'))


class PageTests(BuildingValueBase):
    def url(self):
        return reverse('collateral:building_market_value', args=[self.building.pk])

    def post(self, **extra):
        data = {'structure_class': 'rc_frame', 'age_years': '12', 'condition': 'fair', 'location_grade': 'remote',
                'market_evidence': '', 'annual_rent': '', 'market_value_entered': '', 'market_evidence_note': ''}
        data.update(extra)
        c = Client()
        c.force_login(self.officer)
        return c.post(self.url(), data)

    def test_officer_saves_assessment_and_record(self):
        resp = self.post()
        self.assertEqual(resp.status_code, 302)
        self.building.refresh_from_db()
        self.assertEqual(self.building.age_years, 12)
        self.assertEqual(self.building.market_valued_by, self.officer)
        rec = CollateralValuationRecord.objects.get(asset_type=CollateralValuationRecord.ASSET_BUILDING_VALUE)
        self.assertEqual(rec.final_value, Decimal('119000.00'))
        self.assertEqual(rec.suggestion_source, CollateralValuationRecord.SOURCE_COST)
        self.assertEqual(rec.inputs['depreciation_pct'], '30.0')

    def test_far_evidence_value_needs_a_reason(self):
        resp = self.post(market_value_entered='150000', market_evidence='sales',
                         market_evidence_note='Two shop houses sold on the same road in 2026')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'give the reason')
        resp = self.post(market_value_entered='150000', market_evidence='sales',
                         market_evidence_note='Two shop houses sold on the same road in 2026',
                         override_reason='Road was paved last year; prices went up')
        self.assertEqual(resp.status_code, 302)
        rec = CollateralValuationRecord.objects.get(asset_type=CollateralValuationRecord.ASSET_BUILDING_VALUE)
        self.assertEqual(rec.final_value, Decimal('150000.00'))
        self.assertIn('paved', rec.override_reason)

    def test_evidence_needs_a_source_and_note(self):
        resp = self.post(market_value_entered='120000')
        self.assertContains(resp, 'Say what the market value is based on')
        resp = self.post(market_evidence='rent')
        self.assertContains(resp, 'Enter the rent per year')

    def test_read_only_roles_see_but_cannot_save(self):
        c = Client()
        c.force_login(self.viewer)
        resp = c.get(self.url())
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'View only')
        resp = c.post(self.url(), {'structure_class': 'rc_frame', 'age_years': '1', 'condition': 'good',
                                   'location_grade': 'prime'})
        self.assertEqual(resp.status_code, 403)

    def test_locked_collateral_is_not_changed(self):
        from django.utils import timezone

        LoanRequest.objects.filter(pk=self.loan.pk).update(collateral_submitted_at=timezone.now())
        self.post()
        self.building.refresh_from_db()
        self.assertIsNone(self.building.age_years)

    def test_lists_show_values(self):
        self.assess()
        c = Client()
        c.force_login(self.officer)
        self.assertContains(c.get(reverse('collateral:building_list', args=[self.loan.pk])), 'Forced sale 83,300')
        self.assertContains(c.get(reverse('collateral:building_estimation_summary', args=[self.building.pk])),
                            'Current market value')

    def test_policy_form_round_trip(self):
        admin = User.objects.create_user(username='bv_sa', password='pass', phone_number='0911800009',
                                         role='superadmin')
        c = Client()
        c.force_login(admin)
        page = c.get(reverse('collateral:collateral_policy_config'))
        self.assertContains(page, 'name="life_rc_frame"')
        from collateral.forms import CollateralPolicyConfigForm

        form = CollateralPolicyConfigForm(instance=self.policy)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None or value is False:
                continue
            data[name] = value
        data.update({'life_rc_frame': 80, 'loc_remote': '0.75', 'building_forced_sale_pct': 65})
        resp = c.post(reverse('collateral:collateral_policy_config'), data)
        self.assertEqual(resp.status_code, 302, getattr(resp, 'context', {}) and resp.context['form'].errors)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.building_useful_life['rc_frame'], 80)
        self.assertEqual(self.policy.building_location_factors['remote'], '0.75')
        self.assertEqual(self.policy.building_forced_sale_pct, 65)
