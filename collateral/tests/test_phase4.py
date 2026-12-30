"""Gap plan Phase 4: livestock collateral, valuation records, market suggestions, group cover, prohibition letter."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from collateral.field_utils import collateral_submit_blockers, get_loan_collateral_readiness
from collateral.models import (
    Building, BuildingValuation, CollateralPolicyConfig, CollateralValuationRecord, LandValuation,
    LivestockCollateral, MainWork, OtherCollateralItem, SubWork, SubWorkUnitPrice, livestock_age_factor,
)
from collateral.policy import clear_policy_cache
from collateral.valuation_method import (
    override_needed, record_land, suggest_land_price, suggest_livestock_price,
)
from loans.collateral_kind import compute_engine_totals, infer_kind_from_name
from loans.models import (
    Branch, City, CollateralEstimationConfig, CollateralType, District, LoanCategory,
    LoanCollateralLegalDocument, LoanRequest, Region, Zone,
)

User = get_user_model()


class Phase4Base(TestCase):
    def setUp(self):
        region = Region.objects.create(name='Tigray P4')
        zone = Zone.objects.create(name='Mekelle P4', region=region)
        self.city = City.objects.create(name='Hawelti P4', zone=zone)
        district = District.objects.create(name='P4 Dist')
        self.branch = Branch.objects.create(name='Hawelti P4', district=district)
        self.category = LoanCategory.objects.create(name='Agri P4')
        self.livestock_type = CollateralType.objects.create(name='Livestock', kind='livestock')
        self.officer = User.objects.create_user(
            username='p4_lo', password='x', phone_number='0911440001', role='loan_officer', branch=self.branch,
        )
        CollateralEstimationConfig.objects.all().delete()
        CollateralEstimationConfig.objects.create(mode=CollateralEstimationConfig.MODE_LOAN_OFFICER)
        clear_policy_cache()
        self.loan = self._loan('LR-P4-1', self.livestock_type)
        self.client.login(username='p4_lo', password='x')

    def tearDown(self):
        clear_policy_cache()

    def _loan(self, code, ctype, **extra):
        return LoanRequest.objects.create(
            loan_request_id=code, applicant_name='Hagos Tesfay', phone_number='0911440002',
            amount_requested=Decimal('100000'), reason='Fattening', category=self.category,
            branch=self.branch, collateral=ctype, queue_approved=True, assigned_loan_officer=self.officer,
            operation_manager_approval=True, finance_approval=True,
            **extra,
        )


class LivestockTests(Phase4Base):
    def test_age_factor_curve(self):
        self.assertEqual(livestock_age_factor('ox', Decimal('5')), Decimal('1.00'))
        young = livestock_age_factor('ox', Decimal('1'))
        self.assertTrue(Decimal('0.6') < young < Decimal('1'))
        old = livestock_age_factor('ox', Decimal('20'))
        self.assertEqual(old, Decimal('0.30'))  # floor
        self.assertEqual(livestock_age_factor('ox', None), Decimal('1.00'))

    def test_compute_uses_age_and_condition(self):
        row = LivestockCollateral(species='ox', head_count=4, average_age_years=Decimal('5'),
                                  condition='fair', unit_price_etb=Decimal('40000'))
        self.assertEqual(row.compute(), Decimal('136000.00'))  # 4 × 40000 × 1.00 × 0.85

    def test_kind_inference_and_engine_total(self):
        self.assertEqual(infer_kind_from_name('Cattle and goats'), 'livestock')
        self.assertNotEqual(infer_kind_from_name('Box truck'), 'livestock')
        LivestockCollateral.objects.create(
            loan_request=self.loan, species='goat', head_count=10, unit_price_etb=Decimal('5000'),
            computed_value=Decimal('50000'), estimated_value=Decimal('48000'),
        )
        totals = compute_engine_totals(self.loan)
        self.assertEqual(Decimal(totals['grand_total']), Decimal('48000'))

    def test_readiness_requires_livestock_for_livestock_kind(self):
        self.assertFalse(get_loan_collateral_readiness(self.loan)['all_ready'])
        LivestockCollateral.objects.create(
            loan_request=self.loan, species='cow', head_count=2, unit_price_etb=Decimal('30000'),
            computed_value=Decimal('60000'), estimated_value=Decimal('60000'),
        )
        r = get_loan_collateral_readiness(self.loan)
        self.assertTrue(r['all_ready'])
        self.assertEqual(len(r['livestock_items']), 1)
        self.assertFalse(any('Livestock' in b for b in collateral_submit_blockers(self.loan)))

    def test_add_livestock_records_method(self):
        res = self.client.post(reverse('collateral:livestock_add', args=[self.loan.pk]), {
            'species': 'ox', 'head_count': '2', 'average_age_years': '4', 'condition': 'good',
            'unit_price_etb': '45000', 'estimated_value': '', 'override_reason': '',
        })
        self.assertRedirects(res, reverse('collateral:livestock_list', args=[self.loan.pk]))
        item = LivestockCollateral.objects.get(loan_request=self.loan)
        self.assertEqual(item.estimated_value, Decimal('90000.00'))
        rec = CollateralValuationRecord.objects.get(loan_request=self.loan, asset_type='livestock')
        self.assertEqual(rec.asset_id, item.pk)
        self.assertEqual(rec.final_value, Decimal('90000.00'))
        self.assertTrue(rec.formula_version.startswith('livestock-v1'))
        self.assertEqual(rec.inputs['head_count'], 2)
        self.assertEqual(rec.recorded_by, self.officer)

    def test_big_override_needs_reason(self):
        url = reverse('collateral:livestock_add', args=[self.loan.pk])
        data = {'species': 'ox', 'head_count': '1', 'average_age_years': '5', 'condition': 'good',
                'unit_price_etb': '40000', 'estimated_value': '80000', 'override_reason': ''}
        res = self.client.post(url, data)
        self.assertEqual(res.status_code, 200)
        self.assertFalse(LivestockCollateral.objects.exists())
        data['override_reason'] = 'Prize breeding ox, two buyer quotes'
        res = self.client.post(url, data)
        self.assertEqual(res.status_code, 302)
        rec = CollateralValuationRecord.objects.get(loan_request=self.loan)
        self.assertEqual(rec.final_value, Decimal('80000.00'))
        self.assertIn('Prize', rec.override_reason)

    def test_pages_render(self):
        item = LivestockCollateral.objects.create(
            loan_request=self.loan, species='sheep', head_count=5, unit_price_etb=Decimal('6000'),
            computed_value=Decimal('30000'), estimated_value=Decimal('30000'),
        )
        for url in (reverse('collateral:livestock_list', args=[self.loan.pk]),
                    reverse('collateral:livestock_add', args=[self.loan.pk]),
                    reverse('collateral:livestock_edit', args=[item.pk]),
                    reverse('collateral:summary', args=[self.loan.pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        res = self.client.get(reverse('collateral:livestock_suggest', args=[self.loan.pk]), {'species': 'sheep'})
        self.assertEqual(res.json()['confidence'], 'none')


class SuggestionTests(Phase4Base):
    def _accepted_land(self, n, price):
        for i in range(n):
            other = self._loan(f'LR-P4-A{price}-{i}', self.livestock_type,
                               collateral_engineering_status=LoanRequest.ENG_COLLATERAL_APPROVED)
            LandValuation.objects.create(loan_request=other, land_size_sqm=Decimal('200'),
                                         unit_price_per_sqm=Decimal(price))

    def test_livestock_comparables_confidence(self):
        def past_ox(i):
            other = self._loan(f'LR-P4-OX{i}', self.livestock_type,
                               collateral_engineering_status=LoanRequest.ENG_COLLATERAL_APPROVED)
            LivestockCollateral.objects.create(loan_request=other, species='ox', head_count=1,
                                               unit_price_etb=Decimal('42000'), computed_value=Decimal('42000'),
                                               estimated_value=Decimal('42000'))
        past_ox(0)
        s = suggest_livestock_price(self.loan, 'ox')
        self.assertEqual((s['source'], s['confidence']), ('comps', 'low'))
        self.assertIn('Few prices', s['note'])
        for i in range(1, 5):
            past_ox(i)
        s = suggest_livestock_price(self.loan, 'ox')
        self.assertEqual((s['confidence'], s['value']), ('good', Decimal('42000.00')))

    def test_land_comparables_when_no_band(self):
        for i in range(5):
            other = self._loan(f'LR-P4-C{i}', self.livestock_type)
            LandValuation.objects.create(loan_request=other, land_size_sqm=Decimal('200'),
                                         unit_price_per_sqm=Decimal(2000 + i * 100))
        # Only accepted valuations count: none yet, then Engineering approves them.
        self.assertEqual(suggest_land_price(self.loan)['comparable_count'], 0)
        LoanRequest.objects.filter(loan_request_id__startswith='LR-P4-C').update(
            collateral_engineering_status=LoanRequest.ENG_COLLATERAL_APPROVED,
        )
        s = suggest_land_price(self.loan)
        self.assertEqual((s['source'], s['confidence']), ('comps', 'good'))
        self.assertEqual(s['value'], Decimal('2200.00'))
        self.assertEqual(len(s['comparable_ids']), 5)

    def test_land_record_and_override_rule(self):
        land = LandValuation.objects.create(loan_request=self.loan, land_size_sqm=Decimal('100'),
                                            unit_price_per_sqm=Decimal('2500'))
        land.refresh_from_db()
        s = {'value': Decimal('2400'), 'source': 'comps', 'comparable_ids': [], 'note': 'n'}
        rec = record_land(land, user=self.officer, suggestion=s)
        self.assertEqual(rec.suggested_value, Decimal('240000.00'))
        self.assertEqual(rec.market_band_ids, [])
        # same inputs again → no duplicate record
        record_land(land, user=self.officer, suggestion=s)
        self.assertEqual(CollateralValuationRecord.objects.filter(asset_type='land').count(), 1)
        self.assertFalse(override_needed(Decimal('100'), Decimal('110'), 15))
        self.assertTrue(override_needed(Decimal('100'), Decimal('130'), 15))

    def test_land_page_needs_reason_when_far_from_suggestion(self):
        self._accepted_land(6, 2000)
        land_type = CollateralType.objects.create(name='Land plot', kind='land')
        loan = self._loan('LR-P4-L', land_type)
        url = reverse('collateral:land_valuation', args=[loan.pk])
        res = self.client.get(url)
        self.assertContains(res, 'Use suggestion')
        res = self.client.post(url, {'land_size_sqm': '100', 'unit_price_per_sqm': '5000'})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(CollateralValuationRecord.objects.filter(loan_request=loan).exists())
        res = self.client.post(url, {'land_size_sqm': '100', 'unit_price_per_sqm': '5000',
                                     'override_reason': 'Main road frontage'})
        self.assertEqual(res.status_code, 302)
        rec = CollateralValuationRecord.objects.get(loan_request=loan)
        self.assertEqual((rec.suggestion_source, rec.final_value), ('comps', Decimal('500000.00')))
        self.assertContains(self.client.get(url), 'How this value was reached')

    def test_building_row_records_catalog_source(self):
        btype = CollateralType.objects.create(name='Building', kind='building')
        loan = self._loan('LR-P4-B', btype)
        building = Building.objects.create(loan_request=loan, name='Shop', city=self.city)
        sub = SubWork.objects.create(main_work=MainWork.objects.create(name='Walls', order=1),
                                     name='Blockwork', order=Decimal('1'))
        SubWorkUnitPrice.objects.create(sub_work=sub, city=self.city, unit_price=Decimal('900'))
        res = self.client.post(reverse('collateral:valuation_add', args=[building.pk]),
                               {'work_item': f'sub_work:{sub.pk}', 'quantity': '10'})
        self.assertIn(res.status_code, (200, 302))
        row = BuildingValuation.objects.get(building=building)
        rec = CollateralValuationRecord.objects.get(asset_type='building', asset_id=row.pk)
        self.assertEqual(rec.suggestion_source, 'catalog')
        self.assertEqual(rec.final_value, Decimal('9000.00'))

    def test_movable_record_on_edit(self):
        vtype = CollateralType.objects.create(name='Vehicle', kind='movable')
        loan = self._loan('LR-P4-V', vtype)
        item = OtherCollateralItem.objects.create(loan_request=loan, name='Isuzu truck', estimated_value=0)
        res = self.client.post(reverse('collateral:other_collateral_edit', args=[item.pk]), {
            'name': 'Isuzu truck', 'estimated_value': '850000', 'make_model': 'NPR', 'plate_number': 'TG-3-1234',
        })
        self.assertEqual(res.status_code, 302)
        rec = CollateralValuationRecord.objects.get(asset_type='movable', asset_id=item.pk)
        self.assertEqual(rec.final_value, Decimal('850000.00'))


class GroupCoverTests(TestCase):
    def setUp(self):
        from group_lending import services
        from group_lending.models import GroupMember, LoanGroup

        district = District.objects.create(name='GC Dist')
        self.branch = Branch.objects.create(name='GC Branch', district=district)
        self.cat = LoanCategory.objects.create(name='Solidarity GC', lending_model=LoanCategory.LENDING_SOLIDARITY)
        self.lo = User.objects.create_user(username='gc_lo', password='x', role='loan_officer',
                                           phone_number='0911660001', branch=self.branch, district=district)
        User.objects.create_user(username='gc_bm', password='x', role='branch_manager',
                                 phone_number='0911660002', branch=self.branch, district=district)
        group = LoanGroup.objects.create(name='Mekdes', branch=self.branch, kebele='K1')
        members = [
            GroupMember.objects.create(group=group, full_name=n, phone_number=f'09116601{i:02d}',
                                       role=GroupMember.ROLE_LEADER if i == 0 else GroupMember.ROLE_MEMBER,
                                       savings_balance=Decimal('1000'))
            for i, n in enumerate(['A', 'B', 'C'])
        ]
        self.app = services.create_application(
            group=group, category=self.cat, purpose='Trade', term_months=12, annual_rate_pct=Decimal('18'),
            officer=self.lo, user=self.lo, member_amounts={m.id: Decimal('10000') for m in members},
        )
        clear_policy_cache()

    def tearDown(self):
        clear_policy_cache()

    def test_cover_flags_low_and_breaks_down(self):
        from group_lending.coverage import group_collateral_cover

        cover = group_collateral_cover(self.app)
        self.assertEqual(len(cover['rows']), 3)
        self.assertEqual(cover['total_amount'], Decimal('30000.00'))
        self.assertEqual(cover['total_savings'], Decimal('3000.00'))
        self.assertEqual(cover['status'], 'low')
        self.assertEqual(cover['members_below'], 3)

        first = self.app.loan_requests()[0]
        LivestockCollateral.objects.create(loan_request=first, species='cow', head_count=1,
                                           unit_price_etb=Decimal('30000'), computed_value=Decimal('30000'),
                                           estimated_value=Decimal('30000'))
        first.collateral = CollateralType.objects.create(name='Livestock GC', kind='livestock')
        first.save(update_fields=['collateral'])
        cover = group_collateral_cover(self.app)
        self.assertEqual(cover['total_collateral'], Decimal('30000.00'))
        self.assertEqual(cover['status'], 'ok')  # 33 000 / 30 000

        cfg = CollateralPolicyConfig.objects.first() or CollateralPolicyConfig.objects.create()
        cfg.group_count_savings = False
        cfg.group_min_coverage_ratio = Decimal('1.20')
        cfg.save()
        clear_policy_cache()
        cover = group_collateral_cover(self.app)
        self.assertEqual(cover['total_cover'], Decimal('30000.00'))
        self.assertEqual(cover['status'], 'low')

    def test_detail_page_shows_cover(self):
        self.client.login(username='gc_bm', password='x')  # group requests: branch and district managers
        res = self.client.get(reverse('group_lending:application_detail', args=[self.app.pk]))
        self.assertContains(res, 'Group collateral cover')
        self.assertContains(res, 'Cover too low')


class ProhibitionLetterTests(Phase4Base):
    def setUp(self):
        super().setUp()
        btype = CollateralType.objects.create(name='Building and land', kind='mixed')
        self.loan = self._loan(
            'LR-P4-PL', btype, appraisal_completed_at=timezone.now(),
            committee_status=LoanRequest.COMMITTEE_APPROVED, committee_final_amount=Decimal('90000'),
            require_collateral_restriction=True,
        )
        LandValuation.objects.create(loan_request=self.loan, land_size_sqm=Decimal('250'),
                                     unit_price_per_sqm=Decimal('2000'), title_or_parcel_ref='PLOT-77',
                                     kebele_or_site='Kebele 05', owner_name='Hagos Tesfay')
        OtherCollateralItem.objects.create(loan_request=self.loan, name='Pickup', plate_number='TG-3-55',
                                           estimated_value=Decimal('600000'))
        self.legal = User.objects.create_user(username='p4_legal', password='x', role='legal_officer',
                                              phone_number='0911440009')

    def test_registrable_assets(self):
        from loans.prohibition_letter import registrable_assets

        kinds = [a['kind'] for a in registrable_assets(self.loan)]
        self.assertEqual(kinds, ['Land', 'Vehicle / machinery'])

    def test_generate_attaches_pdf_without_satisfying_gate(self):
        from loans.collateral_legal import restriction_satisfied

        self.client.logout()
        self.client.login(username='p4_legal', password='x')
        res = self.client.post(reverse('prohibition_letter_generate', args=[self.loan.pk]),
                               {'back': 'legal', 'recipient': 'Hawelti Land Office'})
        self.assertRedirects(res, reverse('legal_loan_detail', args=[self.loan.pk]), fetch_redirect_response=False)
        doc = LoanCollateralLegalDocument.objects.get(loan_request=self.loan)
        self.assertEqual(doc.kind, LoanCollateralLegalDocument.KIND_PROHIBITION_LETTER)
        self.assertTrue(doc.reference_number.endswith('/PL-1'))
        doc.file.open('rb')
        self.assertTrue(doc.file.read(5).startswith(b'%PDF'))
        doc.file.close()
        self.assertFalse(restriction_satisfied(self.loan))
        page = self.client.get(reverse('legal_loan_detail', args=[self.loan.pk]))
        self.assertContains(page, 'Download PDF')
        self.assertContains(page, 'PLOT-77')

    def test_outsider_cannot_generate(self):
        User.objects.create_user(username='p4_teller', password='x', role='teller', phone_number='0911440010')
        self.client.logout()
        self.client.login(username='p4_teller', password='x')
        self.client.post(reverse('prohibition_letter_generate', args=[self.loan.pk]))
        self.assertFalse(LoanCollateralLegalDocument.objects.exists())

    def test_manual_upload_of_letter_kind_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.post(reverse('post_approval_collateral_legal_upload', args=[self.loan.pk]), {
            'kind': 'prohibition_letter', 'file': SimpleUploadedFile('x.pdf', b'%PDF-1.4'),
        })
        self.assertFalse(LoanCollateralLegalDocument.objects.exists())
