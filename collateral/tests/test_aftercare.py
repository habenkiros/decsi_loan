"""Collateral after disbursement: insurance and expiry, revaluation, coverage watch, repaid, release, foreclosure."""
import io
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collateral import aftercare as ac
from collateral.models import (
    Building,
    BuildingImage,
    BuildingValuation,
    CollateralAftercare,
    CollateralAftercareAlert,
    CollateralInsurancePolicy,
    CollateralPolicyConfig,
    CollateralRevaluation,
    MainWork,
    SubWork,
)
from collateral.policy import clear_policy_cache
from loans.collateral_kind import KIND_BUILDING
from loans.models import (
    AppraisalAmortizationEntry,
    Branch,
    CollateralType,
    District,
    LoanAppraisal,
    LoanCategory,
    LoanCollateralLegalDocument,
    LoanNotification,
    LoanRequest,
)

User = get_user_model()


def jpeg(seed: int) -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new('RGB', (64, 64), (seed * 37 % 255, seed * 91 % 255, seed * 13 % 255))
    d = ImageDraw.Draw(im)
    for i in range(0, 64, 4 + seed % 5):
        d.line([(i, 0), (63 - i, 63)], fill=(255 - seed % 255, i * 3 % 255, seed * 7 % 255), width=2)
    d.rectangle([seed % 30, seed % 20, seed % 30 + 20, seed % 20 + 30], fill=(seed * 5 % 255, 10, 200))
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=90)
    return buf.getvalue()


class _Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # One folder per test class: parallel workers must not delete each other's files.
        cls._media = tempfile.mkdtemp(prefix='aftercare-test-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        clear_policy_cache()
        self.district = District.objects.create(name='AC Dist')
        self.branch = Branch.objects.create(name='AC Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='AC Other', district=District.objects.create(name='AC Far'))
        self.category = LoanCategory.objects.create(name='AC Cat')
        mk = lambda name, role, **kw: User.objects.create_user(  # noqa: E731
            username=name, password='pass', phone_number=f'09{abs(hash(name)) % 10**8:08d}', role=role, **kw)
        self.officer = mk('ac_lo', 'loan_officer', branch=self.branch)
        self.bm = mk('ac_bm', 'branch_manager', branch=self.branch)
        self.bm_other = mk('ac_bm2', 'branch_manager', branch=self.other_branch)
        self.finance = mk('ac_fin', 'finance_manager')
        self.head = mk('ac_eh', 'engineering_head')
        self.engineer = mk('ac_eng', 'engineer')
        self.engineer2 = mk('ac_eng2', 'engineer')
        self.credit_head = mk('ac_ch', 'credit_head')
        coll = CollateralType.objects.create(name='AC Building', kind=KIND_BUILDING)
        self.loan = LoanRequest.objects.create(
            applicant_name='Aftercare Borrower', phone_number='0911555001', category=self.category,
            collateral=coll, amount_requested=Decimal('100000'), reason='x',
            branch=self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED,
            disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=30),
            collateral_submitted_at=timezone.now() - timedelta(days=40),
        )
        self.building = Building.objects.create(
            loan_request=self.loan, name='Shop house', title_or_parcel_ref='T-77', kebele_or_site='Kebele 05',
            site_gps_lat=Decimal('13.49670000'), site_gps_lon=Decimal('39.47530000'),
        )
        sw = SubWork.objects.create(main_work=MainWork.objects.create(name='AC Civil'), name='Walls')
        BuildingValuation.objects.create(building=self.building, sub_work=sw,
                                         quantity=Decimal('100'), unit_price=Decimal('1500'))  # 150,000
        self.appraisal = LoanAppraisal.objects.create(loan_request=self.loan, created_by=self.officer,
                                                      amount_approved=Decimal('100000'))

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    def policy(self, **kw):
        cfg, _ = CollateralPolicyConfig.objects.get_or_create()
        for k, v in kw.items():
            setattr(cfg, k, v)
        cfg.save()
        clear_policy_cache()
        return cfg


class ValuesAndCoverageTests(_Base):
    def test_assets_and_coverage_from_loan_amount(self):
        assets = ac.current_assets(self.loan)
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0].current_value, Decimal('150000'))
        cov = ac.coverage(self.loan, assets)
        self.assertEqual(cov['balance']['source'], 'loan_amount')  # no CBS balance, no schedule rows
        self.assertEqual(cov['ratio_pct'], Decimal('150.0'))
        self.assertFalse(cov['below_min'])

    def test_schedule_balance_then_cbs_balance(self):
        today = timezone.localdate()
        AppraisalAmortizationEntry.objects.create(appraisal=self.appraisal, period_number=1,
                                                  payment_date=today - timedelta(days=10),
                                                  balance_after=Decimal('80000'))
        AppraisalAmortizationEntry.objects.create(appraisal=self.appraisal, period_number=2,
                                                  payment_date=today + timedelta(days=20),
                                                  balance_after=Decimal('60000'))
        bal = ac.outstanding_balance(self.loan)
        self.assertEqual((bal['source'], bal['amount']), ('schedule', Decimal('80000')))
        self.assertIn('not the CBS figure', bal['label'])
        ac.record_balance(self.loan, self.finance, amount=Decimal('90000'), as_of=today)
        self.loan.refresh_from_db()
        bal = ac.outstanding_balance(self.loan)
        self.assertEqual((bal['source'], bal['amount']), ('cbs', Decimal('90000')))

    def test_coverage_below_minimum_alerts_once_and_watchlists(self):
        self.policy(min_coverage_ratio=Decimal('2.0'))
        counts = ac.tick()
        self.assertEqual(counts['alerts'], 1)
        self.loan.refresh_from_db()
        self.assertTrue(self.loan.watchlist)
        self.assertIn('Collateral', self.loan.watchlist_reason)
        self.assertTrue(LoanNotification.objects.filter(
            loan_request=self.loan, kind=LoanNotification.KIND_COLLATERAL_COVERAGE, user=self.bm).exists())
        self.assertEqual(ac.tick()['alerts'], 0)  # not repeated within the month
        care = CollateralAftercare.objects.get(loan_request=self.loan)
        self.assertTrue(care.needs_attention)
        self.assertTrue(any('Coverage' in r for r in care.attention_reasons))


class InsuranceAndPapersTests(_Base):
    def test_record_insurance_view_and_expiry_alerts(self):
        c = self.client_for(self.officer)
        end = timezone.localdate() + timedelta(days=10)
        resp = c.post(reverse('collateral:aftercare_insurance_add', args=[self.loan.pk]), {
            'asset': f'building:{self.building.pk}', 'insurer': 'Nyala Insurance', 'policy_number': 'P-1',
            'end_date': end.isoformat(), 'insured_amount': '150,000',
            'file': SimpleUploadedFile('policy.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
        })
        self.assertEqual(resp.status_code, 302)
        pol = CollateralInsurancePolicy.objects.get(loan_request=self.loan)
        self.assertEqual(pol.insured_amount, Decimal('150000.00'))
        self.assertEqual(ac.tick()['alerts'], 1)  # ends within 30 days
        self.assertEqual(ac.tick()['alerts'], 0)
        self.loan.refresh_from_db()
        self.assertFalse(self.loan.watchlist)  # "soon" does not watchlist
        pol.end_date = timezone.localdate() - timedelta(days=1)
        pol.save()
        self.assertEqual(ac.tick()['alerts'], 1)  # expired is a new alert
        self.loan.refresh_from_db()
        self.assertTrue(self.loan.watchlist)
        # The file is served to the loan's officer only.
        url = pol.file.url
        self.assertEqual(c.get(url).status_code, 200)
        self.assertEqual(self.client_for(self.bm_other).get(url).status_code, 404)

    def test_missing_insurance_is_flagged_when_required(self):
        reasons = ac.attention_reasons(self.loan)
        self.assertTrue(any('No insurance recorded' in r for r in reasons))
        self.policy(insurance_required_for=[])
        self.assertFalse(any('insurance' in r.lower() for r in ac.attention_reasons(self.loan)))

    def test_insurance_for_an_asset_of_another_loan_is_refused(self):
        other = Building.objects.create(loan_request=LoanRequest.objects.create(
            loan_request_id='AC-OTHER-2', applicant_name='X', phone_number='0911555002', category=self.category, amount_requested=1, reason='x',
            branch=self.branch, collateral=self.loan.collateral),
            name='Not ours')
        with self.assertRaises(ValueError):
            ac.record_insurance(self.loan, self.officer, asset_type='building', asset_id=other.pk,
                                insurer='I', policy_number='P', end_date=timezone.localdate())

    def test_restriction_paper_expiry_alert(self):
        LoanCollateralLegalDocument.objects.create(
            loan_request=self.loan, kind=LoanCollateralLegalDocument.KIND_RESTRICTION,
            status=LoanCollateralLegalDocument.STATUS_VERIFIED, reference_number='R-9',
            expiry_date=timezone.localdate() + timedelta(days=5),
        )
        self.assertEqual(ac.tick()['alerts'], 1)
        self.assertTrue(CollateralAftercareAlert.objects.filter(key__startswith='legal:').exists())
        self.assertTrue(LoanNotification.objects.filter(
            loan_request=self.loan, kind=LoanNotification.KIND_COLLATERAL_EXPIRY, user=self.officer).exists())


class RevaluationTests(_Base):
    def _photo_post(self, seed, **extra):
        data = {'action': 'upload_photo', 'photo_type': 'front', 'gps_lat': '13.49671', 'gps_lon': '39.47531',
                'gps_accuracy_m': '8',
                'image': SimpleUploadedFile(f'p{seed}.jpg', jpeg(seed), content_type='image/jpeg')}
        data.update(extra)
        return data

    def test_full_revaluation_flow_changes_coverage_not_the_first_valuation(self):
        reval = ac.request_revaluation(self.loan, self.bm, note='Flood damage reported')
        self.assertTrue(LoanNotification.objects.filter(user=self.head,
                                                        kind=LoanNotification.KIND_COLLATERAL_REVALUATION).exists())
        with self.assertRaises(ValueError):
            ac.request_revaluation(self.loan, self.bm, note='again')  # one open at a time
        head = self.client_for(self.head)
        head.post(reverse('collateral:revaluation_detail', args=[reval.pk]),
                  {'action': 'assign', 'engineer': self.engineer.pk})
        reval.refresh_from_db()
        self.assertEqual((reval.status, reval.assigned_engineer_id), ('assigned', self.engineer.pk))
        line = reval.lines.get()
        # Another engineer cannot open it.
        self.assertEqual(self.client_for(self.engineer2).get(
            reverse('collateral:revaluation_line', args=[line.pk])).status_code, 404)
        eng = self.client_for(self.engineer)
        self.assertEqual(eng.get(reverse('collateral:revaluation_line', args=[line.pk])).status_code, 200)
        eng.post(reverse('collateral:revaluation_line', args=[line.pk]),
                 {'action': 'save_value', 'new_value': '90000', 'method': 'site_visit',
                  'note': 'Ground floor walls damaged by the flood.'})
        line.refresh_from_db()
        self.assertEqual(line.new_value, Decimal('90000.00'))
        self.assertIn('photo', ' '.join(ac.submit_blockers(reval)))
        eng.post(reverse('collateral:revaluation_line', args=[line.pk]), self._photo_post(3))
        self.assertEqual(line.photos.count(), 1)
        self.assertEqual(ac.submit_blockers(reval), [])
        eng.post(reverse('collateral:revaluation_detail', args=[reval.pk]), {'action': 'submit'})
        reval.refresh_from_db()
        self.assertEqual((reval.status, reval.value_after), ('submitted', Decimal('90000.00')))
        # Return needs a note; approve sets the value used for coverage.
        head.post(reverse('collateral:revaluation_detail', args=[reval.pk]), {'action': 'return', 'note': ''})
        reval.refresh_from_db()
        self.assertEqual(reval.status, 'submitted')
        head.post(reverse('collateral:revaluation_detail', args=[reval.pk]), {'action': 'approve'})
        reval.refresh_from_db()
        self.assertEqual(reval.status, 'approved')
        assets = ac.current_assets(self.loan)
        self.assertEqual(assets[0].current_value, Decimal('90000.00'))
        self.assertTrue(assets[0].revalued)
        self.assertEqual(assets[0].original_value, Decimal('150000'))
        self.assertEqual(sum(v.total for v in BuildingValuation.objects.filter(building=self.building)),
                         Decimal('150000'))
        self.assertTrue(self.loan.collateral_audit_logs.filter(event_type='revaluation_approved').exists())

    def test_first_visit_photo_sent_again_does_not_count(self):
        data = jpeg(7)
        BuildingImage.objects.create(building=self.building, image=SimpleUploadedFile('old.jpg', data),
                                     image_sha256=__import__('hashlib').sha256(data).hexdigest())
        reval = ac.request_revaluation(self.loan, self.bm, note='Check')
        ac.assign_revaluation(reval, self.head, self.engineer)
        line = reval.lines.get()
        ac.save_line(line, new_value=Decimal('140000'), method='site_visit', note='Looks the same as before.')
        eng = self.client_for(self.engineer)
        resp = eng.post(reverse('collateral:revaluation_line', args=[line.pk]),
                        {**self._photo_post(0), 'image': SimpleUploadedFile('again.jpg', data, content_type='image/jpeg')},
                        follow=True)
        self.assertContains(resp, 'first visit')
        photo = line.photos.get()
        self.assertTrue(photo.earlier_visit_matches)
        self.assertTrue(ac.submit_blockers(reval))

    def test_weak_gps_needs_attestation(self):
        reval = ac.request_revaluation(self.loan, self.bm, note='Check')
        ac.assign_revaluation(reval, self.head, self.engineer)
        line = reval.lines.get()
        eng = self.client_for(self.engineer)
        eng.post(reverse('collateral:revaluation_line', args=[line.pk]),
                 self._photo_post(11, gps_lat='', gps_lon='', gps_accuracy_m=''))
        self.assertEqual(line.photos.count(), 0)
        eng.post(reverse('collateral:revaluation_line', args=[line.pk]),
                 self._photo_post(12, gps_lat='', gps_lon='', gps_accuracy_m='', gps_weak_ack='1',
                                  gps_attestation_note='Inside a concrete market, no signal.'))
        self.assertEqual(line.photos.count(), 1)

    def test_timer_opens_a_revaluation(self):
        self.policy(revaluation_years_building=1, insurance_required_for=[])
        self.loan.collateral_submitted_at = timezone.now() - timedelta(days=400)
        self.loan.save(update_fields=['collateral_submitted_at'])
        self.assertEqual(ac.tick()['revaluations'], 1)
        reval = CollateralRevaluation.objects.get(loan_request=self.loan)
        self.assertEqual((reval.reason, reval.requested_by_id), ('scheduled', None))
        self.assertEqual(ac.tick()['revaluations'], 0)  # one open at a time

    def test_approved_workout_opens_a_revaluation(self):
        self.loan.workout_status = LoanRequest.WORKOUT_APPROVED
        self.loan.workout_decided_at = timezone.now()
        self.loan.save(update_fields=['workout_status', 'workout_decided_at'])
        ac.tick()
        self.assertEqual(CollateralRevaluation.objects.get(loan_request=self.loan).reason, 'workout')


class RepaidAndReleaseTests(_Base):
    def test_release_flow_with_four_eyes_and_letter(self):
        page = reverse('collateral:aftercare_loan', args=[self.loan.pk])
        officer = self.client_for(self.officer)
        # Not repaid yet: officer cannot ask, finance can confirm, officer cannot confirm.
        officer.post(reverse('collateral:aftercare_release_request', args=[self.loan.pk]), {})
        self.assertEqual(ac.aftercare_for(self.loan).status, 'pledged')
        self.assertEqual(officer.post(reverse('collateral:aftercare_repaid', args=[self.loan.pk]),
                                      {'repaid_on': timezone.localdate().isoformat(),
                                       'cbs_reference': 'CBS-1'}).status_code, 404)
        fin = self.client_for(self.finance)
        fin.post(reverse('collateral:aftercare_repaid', args=[self.loan.pk]),
                 {'repaid_on': timezone.localdate().isoformat(), 'cbs_reference': 'LD2612345'})
        care = ac.aftercare_for(self.loan)
        self.assertTrue(care.is_repaid)
        self.assertEqual(care.cbs_balance, Decimal('0'))
        self.assertIn('Repaid: release the collateral', care.attention_reasons)
        # The BM asks; the same BM cannot approve; the officer cannot approve.
        bm = self.client_for(self.bm)
        bm.post(reverse('collateral:aftercare_release_request', args=[self.loan.pk]), {'note': 'Borrower asked'})
        care.refresh_from_db()
        self.assertEqual(care.status, 'release_requested')
        bm.post(reverse('collateral:aftercare_release_decide', args=[self.loan.pk]), {'decision': 'approve'})
        officer.post(reverse('collateral:aftercare_release_decide', args=[self.loan.pk]), {'decision': 'approve'})
        care.refresh_from_db()
        self.assertEqual(care.status, 'release_requested')
        # Another manager refuses (a note is required), then the officer asks again and the BM approves.
        district = User.objects.create_user(username='ac_dm', password='pass', phone_number='0911555098',
                                            role='district_manager', district=self.district)
        dm = self.client_for(district)
        dm.post(reverse('collateral:aftercare_release_decide', args=[self.loan.pk]), {'decision': 'reject'})
        care.refresh_from_db()
        self.assertEqual(care.status, 'release_requested')
        dm.post(reverse('collateral:aftercare_release_decide', args=[self.loan.pk]),
                {'decision': 'reject', 'note': 'Restriction paper missing from the file'})
        care.refresh_from_db()
        self.assertEqual(care.status, 'pledged')
        officer.post(reverse('collateral:aftercare_release_request', args=[self.loan.pk]),
                     {'recipient': 'Mekelle Land Office'})
        bm.post(reverse('collateral:aftercare_release_decide', args=[self.loan.pk]), {'decision': 'approve'})
        care.refresh_from_db()
        self.assertEqual(care.status, 'released')
        self.assertTrue(care.release_letter.name.endswith('.pdf'))
        self.assertTrue(care.release_letter_ref.endswith('/RL-1'))
        with care.release_letter.open('rb') as fh:
            self.assertTrue(fh.read(5).startswith(b'%PDF'))
        self.assertEqual(officer.get(care.release_letter.url).status_code, 200)
        self.assertEqual(self.client_for(self.bm_other).get(care.release_letter.url).status_code, 404)
        self.assertContains(officer.get(page), 'Download release letter')
        self.assertEqual(ac.attention_reasons(self.loan), [])
        events = set(self.loan.collateral_audit_logs.values_list('event_type', flat=True))
        self.assertTrue({'loan_repaid_confirmed', 'release_requested', 'release_approved'} <= events)

    def test_release_blocked_by_open_writeoff(self):
        ac.confirm_repaid(self.loan, self.finance, repaid_on=timezone.localdate(), cbs_reference='CBS-2')
        self.loan.writeoff_status = LoanRequest.WRITEOFF_REQUESTED
        self.loan.save(update_fields=['writeoff_status'])
        with self.assertRaises(ValueError):
            ac.request_release(self.loan, self.officer)

    def test_foreclosure_only_for_bad_loans(self):
        with self.assertRaises(ValueError):
            ac.foreclose(self.loan, self.credit_head, on=timezone.localdate(), note='Court order 12/2026 handed over')
        self.loan.arrears_status = LoanRequest.ARREARS_NPL
        self.loan.save(update_fields=['arrears_status'])
        c = self.client_for(self.credit_head)
        c.post(reverse('collateral:aftercare_foreclose', args=[self.loan.pk]),
               {'foreclosed_on': timezone.localdate().isoformat(), 'note': 'Court order 12/2026 handed over'})
        self.assertEqual(ac.aftercare_for(self.loan).status, 'foreclosed')
        with self.assertRaises(ValueError):
            ac.confirm_repaid(self.loan, self.finance, repaid_on=timezone.localdate(), cbs_reference='CBS-3')


class PagesTests(_Base):
    def test_pages_and_desk_filter(self):
        officer = self.client_for(self.officer)
        self.assertEqual(officer.get(reverse('collateral:aftercare_loan', args=[self.loan.pk])).status_code, 200)
        resp = officer.get(reverse('monitoring_loan', args=[self.loan.pk]))
        self.assertContains(resp, 'Insurance, papers, revaluation and release')
        resp = officer.get(reverse('monitoring_desk') + '?collateral=1')
        self.assertContains(resp, 'Aftercare Borrower')  # no insurance recorded → needs attention
        self.policy(insurance_required_for=[])
        ac.refresh_attention(self.loan)
        resp = officer.get(reverse('monitoring_desk') + '?collateral=1')
        self.assertNotContains(resp, 'Aftercare Borrower')
        self.assertEqual(self.client_for(self.head).get(reverse('collateral:revaluation_queue')).status_code, 200)

    def test_other_branch_and_unbooked_loans_are_hidden(self):
        self.assertEqual(self.client_for(self.bm_other).get(
            reverse('collateral:aftercare_loan', args=[self.loan.pk])).status_code, 404)
        self.loan.disbursement_status = LoanRequest.DISBURSE_READY
        self.loan.save(update_fields=['disbursement_status'])
        self.assertEqual(self.client_for(self.officer).get(
            reverse('collateral:aftercare_loan', args=[self.loan.pk])).status_code, 404)

    def test_policy_page_saves_after_disbursement_settings(self):
        admin = User.objects.create_user(username='ac_sa', password='pass', phone_number='0911555099',
                                         role='superadmin', is_superuser=True, is_staff=True)
        c = self.client_for(admin)
        from collateral.forms import CollateralPolicyConfigForm
        cfg, _ = CollateralPolicyConfig.objects.get_or_create()
        data = {k: v for k, v in CollateralPolicyConfigForm(instance=cfg).initial.items() if v is not None}
        data = {k: ('on' if v is True else v) for k, v in data.items() if v is not False}
        data.update({'expiry_alert_days': '45', 'insurance_required_for': ['building', 'land'],
                     'revaluation_years_building': '2', 'revaluation_years_land': '3',
                     'revaluation_years_movable': '1', 'revaluation_years_livestock': '1'})
        data.pop('id', None)
        resp = c.post(reverse('collateral:collateral_policy_config'), data)
        self.assertEqual(resp.status_code, 302, getattr(resp, 'context', {}) and resp.context['form'].errors)
        cfg.refresh_from_db()
        self.assertEqual((cfg.expiry_alert_days, cfg.insurance_required_for), (45, ['building', 'land']))
