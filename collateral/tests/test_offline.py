"""Offline PWA scaffold: SW, bundle, sync API."""

import base64
import json
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from PIL import Image

from collateral.models import (
    Building, BuildingImage, BuildingValuation, LandValuation, MainWork,
    OtherCollateralItem, SubWork, SubWorkUnitPrice,
)
from collateral.policy import clear_policy_cache
from loans.models import (
    Branch, CollateralEstimationConfig, CollateralType, District, LoanCategory,
    LoanRequest, Region, Zone, City,
)


User = get_user_model()


def _tiny_jpeg_b64():
    buf = BytesIO()
    Image.new('RGB', (12, 12), color=(40, 120, 40)).save(buf, format='JPEG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


class CollateralOfflineTests(TestCase):
    def setUp(self):
        region = Region.objects.create(name='Tigray')
        zone = Zone.objects.create(name='Mekelle', region=region)
        self.city = City.objects.create(name='Hawelti', zone=zone)
        district = District.objects.create(name='Central')
        branch = Branch.objects.create(name='Main', district=district)
        collateral = CollateralType.objects.create(name='Building')
        category = LoanCategory.objects.create(name='MSME')
        self.officer = User.objects.create_user(
            username='officer_off', password='pass', phone_number='0911000099', role='loan_officer',
        )
        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-OFF-001',
            applicant_name='Offline Applicant',
            phone_number='0911000000',
            amount_requested=Decimal('200000'),
            reason='Working capital',
            category=category,
            branch=branch,
            collateral=collateral,
            operation_manager_approval=True,
            finance_approval=True,
            queue_approved=True,
            assigned_loan_officer=self.officer,
        )
        CollateralEstimationConfig.objects.all().delete()
        CollateralEstimationConfig.objects.create(mode=CollateralEstimationConfig.MODE_LOAN_OFFICER)
        clear_policy_cache()
        self.building = Building.objects.create(
            loan_request=self.loan,
            name='Site House',
            construction_type='RC',
            floors=1,
            city=self.city,
        )
        self.main_work = MainWork.objects.create(name='Concrete', order=1)
        self.sub_work = SubWork.objects.create(main_work=self.main_work, name='Columns', order=Decimal('1'))
        SubWorkUnitPrice.objects.create(
            sub_work=self.sub_work,
            city=self.city,
            unit_price=Decimal('1500'),
        )
        self.client = Client()
        self.client.login(username='officer_off', password='pass')

    def test_service_worker_served_under_collateral(self):
        url = reverse('collateral:offline_sw')
        self.assertEqual(url, '/collateral/sw.js')
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertIn('application/javascript', res['Content-Type'])
        self.assertEqual(res['Service-Worker-Allowed'], '/collateral/')
        self.assertIn(b'collateral-field-v18', res.content)

    def test_offline_manifest(self):
        res = self.client.get(reverse('collateral:offline_manifest'))
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Collateral Field', res.content)

    def test_offline_phone_setup_and_ca(self):
        setup = self.client.get(reverse('collateral:offline_setup'))
        self.assertEqual(setup.status_code, 200)
        self.assertContains(setup, 'Phone offline setup')
        self.assertContains(setup, 'Download CA certificate')
        ca = self.client.get(reverse('collateral:offline_ca'))
        # CA may be missing in CI without gen script; endpoint should still respond.
        self.assertIn(ca.status_code, (200, 404))
        if ca.status_code == 200:
            self.assertIn(b'BEGIN CERTIFICATE', ca.content)
            self.assertIn('ca-cert', ca['Content-Type'])

    def test_field_checklist_page(self):
        url = reverse('collateral:field_checklist')
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Tablet field checklist')
        self.assertContains(res, 'gen_field_https_certs')

    def test_loan_bundle(self):
        url = reverse('collateral:offline_bundle', args=[self.loan.pk])
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['bundle']['loan_request_code'], 'LR-OFF-001')
        self.assertEqual(len(data['bundle']['buildings']), 1)
        self.assertEqual(data['bundle']['buildings'][0]['name'], 'Site House')
        self.assertIn('precache_urls', data['bundle'])
        self.assertTrue(any('/field-visit/' in u for u in data['bundle']['precache_urls']))
        self.assertTrue(any('collateral_offline_estimate.js' in u for u in data['bundle']['precache_urls']))
        self.assertTrue(any('/estimation-summary/' in u for u in data['bundle']['precache_urls']))
        est = data['bundle']['estimation']
        self.assertEqual(Decimal(est['amount_requested']), Decimal('200000'))
        self.assertEqual(len(est['buildings']), 1)
        self.assertGreaterEqual(est['buildings'][0]['catalog_count'], 1)
        self.assertEqual(Decimal(est['buildings'][0]['boq_rows'][0]['unit_price']), Decimal('1500'))
        self.assertEqual(est['geo']['regions'][0]['name'], 'Tigray')
        self.assertIn(str(self.city.pk), est['unit_prices_by_city'])
        self.assertEqual(est['unit_prices_by_city'][str(self.city.pk)][0]['unit_price'], '1500.00')
        self.assertNotIn('market_bands', est)
        self.assertEqual(Decimal(data['bundle']['buildings'][0]['building_total'] or '0'), Decimal('0'))

    def test_sync_building_site_gps(self):
        url = reverse('collateral:offline_sync')
        payload = {
            'kind': 'building_site',
            'loan_request_id': self.loan.pk,
            'visit_kind': 'building',
            'subject_id': self.building.pk,
            'fields': {
                'name': 'Site House Updated',
                'construction_type': 'RC',
                'floors': '2',
                'city': str(self.city.pk),
                'site_gps_lat': '13.496900',
                'site_gps_lon': '39.476900',
                'site_gps_accuracy_m': '12',
            },
        }
        res = self.client.post(
            url,
            data=json.dumps(payload),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertTrue(data['ok'], data)
        self.building.refresh_from_db()
        self.assertEqual(self.building.name, 'Site House Updated')
        self.assertEqual(self.building.floors, 2)
        self.assertIsNotNone(self.building.site_gps_lat)

    def test_sync_photo(self):
        url = reverse('collateral:offline_sync')
        payload = {
            'kind': 'photo',
            'loan_request_id': self.loan.pk,
            'visit_kind': 'building',
            'subject_id': self.building.pk,
            'fields': {
                'photo_type': 'front',
                'caption': 'Offline photo',
                'gps_lat': '13.4969',
                'gps_lon': '39.4769',
                'gps_accuracy_m': '8',
            },
            'image': {
                'name': 'offline.jpg',
                'type': 'image/jpeg',
                'data_base64': _tiny_jpeg_b64(),
            },
        }
        res = self.client.post(
            url,
            data=json.dumps(payload),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['ok'])
        self.assertEqual(BuildingImage.objects.filter(building=self.building).count(), 1)

    def test_sync_land_asset_site(self):
        land, _ = LandValuation.objects.get_or_create(loan_request=self.loan)
        url = reverse('collateral:offline_sync')
        payload = {
            'kind': 'asset_site',
            'loan_request_id': self.loan.pk,
            'visit_kind': 'land',
            'subject_id': land.pk,
            'fields': {
                'land_size_sqm': '250',
                'unit_price_per_sqm': '1500',
                'notes': 'Offline land',
                'site_gps_lat': '13.5',
                'site_gps_lon': '39.5',
                'site_gps_accuracy_m': '15',
            },
        }
        res = self.client.post(
            url,
            data=json.dumps(payload),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['ok'])
        land.refresh_from_db()
        self.assertEqual(land.land_size_sqm, Decimal('250'))
        self.assertIsNotNone(land.site_gps_lat)

    def test_offline_ping(self):
        res = self.client.get(reverse('collateral:offline_ping'))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['ok'])
        # The phone uploads only this officer's captures (shared tablets).
        self.assertEqual(res.json()['username'], self.officer.get_username())

    def test_offline_photo_keeps_phone_capture_time(self):
        from datetime import timedelta
        from django.utils import timezone
        taken = timezone.now() - timedelta(hours=6)
        payload = {
            'kind': 'photo', 'loan_request_id': self.loan.pk, 'visit_kind': 'building',
            'subject_id': self.building.pk, 'client_uid': 'off-time-1',
            'fields': {
                'photo_type': 'front', 'gps_lat': '13.4969', 'gps_lon': '39.4769', 'gps_accuracy_m': '8',
                'client_captured_at': taken.isoformat(), 'offline_capture': '1',
            },
            'image': {'name': 'offline.jpg', 'type': 'image/jpeg', 'data_base64': _tiny_jpeg_b64()},
        }
        res = self.client.post(reverse('collateral:offline_sync'), data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        img = BuildingImage.objects.get(building=self.building)
        self.assertLess(abs((img.captured_at - taken).total_seconds()), 1)
        self.assertIsNotNone(img.uploaded_at)
        self.assertGreater(img.uploaded_at, img.captured_at)

    def test_implausible_phone_time_falls_back_to_upload_time(self):
        from datetime import timedelta
        from django.utils import timezone
        from collateral.governance import client_capture_time
        now = timezone.now()
        self.assertIsNone(client_capture_time({'client_captured_at': (now + timedelta(days=1)).isoformat()}))
        self.assertIsNone(client_capture_time({'client_captured_at': (now - timedelta(days=90)).isoformat()}))
        self.assertIsNone(client_capture_time({'client_captured_at': 'not a date'}))
        self.assertIsNone(client_capture_time({}))

    def test_offline_site_gps_keeps_phone_capture_time(self):
        from datetime import timedelta
        from django.utils import timezone
        taken = timezone.now() - timedelta(hours=3)
        payload = {
            'kind': 'building_site', 'loan_request_id': self.loan.pk, 'visit_kind': 'building',
            'subject_id': self.building.pk,
            'fields': {
                'name': 'Site House', 'construction_type': 'RC', 'floors': '1', 'city': str(self.city.pk),
                'site_gps_lat': '13.496900', 'site_gps_lon': '39.476900', 'site_gps_accuracy_m': '12',
                'client_captured_at': taken.isoformat(),
            },
        }
        res = self.client.post(reverse('collateral:offline_sync'), data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        self.building.refresh_from_db()
        self.assertLess(abs((self.building.site_captured_at - taken).total_seconds()), 1)

    def test_sync_photo_idempotent_by_client_uid(self):
        url = reverse('collateral:offline_sync')
        payload = {
            'kind': 'photo',
            'loan_request_id': self.loan.pk,
            'visit_kind': 'building',
            'subject_id': self.building.pk,
            'client_uid': 'off-test-uid-1',
            'fields': {
                'photo_type': 'front',
                'caption': 'First sync',
                'gps_lat': '13.4969',
                'gps_lon': '39.4769',
                'gps_accuracy_m': '8',
            },
            'image': {
                'name': 'offline.jpg',
                'type': 'image/jpeg',
                'data_base64': _tiny_jpeg_b64(),
            },
        }
        first = self.client.post(url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(first.status_code, 200, first.content)
        self.assertTrue(first.json()['ok'])
        second = self.client.post(url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(second.status_code, 200, second.content)
        self.assertTrue(second.json()['ok'])
        self.assertEqual(BuildingImage.objects.filter(building=self.building).count(), 1)

    def test_other_collateral_delete_requires_post(self):
        item = OtherCollateralItem.objects.create(
            loan_request=self.loan,
            name='Toyota Hilux',
            estimated_value=Decimal('500000'),
        )
        url = reverse('collateral:other_collateral_delete', args=[item.pk])
        get_res = self.client.get(url)
        self.assertEqual(get_res.status_code, 302)
        self.assertTrue(OtherCollateralItem.objects.filter(pk=item.pk).exists())
        post_res = self.client.post(url)
        self.assertEqual(post_res.status_code, 302)
        self.assertFalse(OtherCollateralItem.objects.filter(pk=item.pk).exists())

    def test_building_delete_post(self):
        url = reverse('collateral:building_delete', args=[self.building.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertTrue(Building.objects.filter(pk=self.building.pk).exists())
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(Building.objects.filter(pk=self.building.pk).exists())

    def test_sync_boq_quantities(self):
        url = reverse('collateral:offline_sync')
        payload = {
            'kind': 'boq',
            'loan_request_id': self.loan.pk,
            'visit_kind': 'building',
            'subject_id': self.building.pk,
            'fields': {
                'action': 'save',
                'quantity_0': '12',
            },
        }
        res = self.client.post(url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['ok'], res.json())
        row = BuildingValuation.objects.get(building=self.building)
        self.assertEqual(row.quantity, Decimal('12'))
        self.assertEqual(row.unit_price, Decimal('1500'))
        self.assertEqual(row.total, Decimal('18000'))

    def test_field_visit_boq_live_estimate_markup(self):
        url = reverse('collateral:field_visit_step', args=[self.building.pk, 2])
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'id="offline-building-total"')
        self.assertContains(res, 'id="boq-search"')
        self.assertContains(res, 'data-unit-price="1500')
        self.assertContains(res, 'collateral-estimation-data')
        self.assertContains(res, 'collateral_offline_estimate.js')
        review = self.client.get(reverse('collateral:field_visit_step', args=[self.building.pk, 4]))
        self.assertEqual(review.status_code, 200)
        self.assertContains(review, 'data-check-key="boq"')
        self.assertContains(review, 'id="offline-building-total"')
        summary = self.client.get(reverse('collateral:summary', args=[self.loan.pk]))
        self.assertEqual(summary.status_code, 200)
        self.assertContains(summary, 'id="offline-summary-grand"')
        self.assertContains(summary, f'data-live-building-total="{self.building.pk}"')

    def test_boq_step_without_city_still_has_form_and_pack_catalog(self):
        from collateral.field_utils import build_offline_estimation_pack

        bare = Building.objects.create(
            loan_request=self.loan,
            name='Rural site',
            construction_type='RC',
            floors=1,
        )
        pack = build_offline_estimation_pack(self.loan)
        self.assertIn(str(self.city.pk), pack['unit_prices_by_city'])
        self.assertGreaterEqual(len(pack['unit_prices_by_city'][str(self.city.pk)]), 1)
        res = self.client.get(reverse('collateral:field_visit_step', args=[bare.pk, 2]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'id="boq-form"')
        self.assertContains(res, 'id="boq-city"')
        self.assertContains(res, 'Pick a woreda to load the catalog')
        self.assertContains(res, 'unit_prices_by_city')

    def test_sync_boq_sets_city_then_saves_quantity(self):
        bare = Building.objects.create(
            loan_request=self.loan,
            name='No woreda yet',
            construction_type='RC',
            floors=1,
        )
        url = reverse('collateral:offline_sync')
        payload = {
            'kind': 'boq',
            'loan_request_id': self.loan.pk,
            'visit_kind': 'building',
            'subject_id': bare.pk,
            'fields': {
                'action': 'save',
                'city': str(self.city.pk),
                'quantity_0': '4',
            },
        }
        res = self.client.post(url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['ok'], res.json())
        bare.refresh_from_db()
        self.assertEqual(bare.city_id, self.city.pk)
        row = BuildingValuation.objects.get(building=bare)
        self.assertEqual(row.quantity, Decimal('4'))
        self.assertEqual(row.unit_price, Decimal('1500'))


class OfflineSyncRejectAndAttestTests(TestCase):
    """A photo without GPS is refused; the same capture with the officer's note is taken."""

    setUp = CollateralOfflineTests.setUp

    def _payload(self, **fields):
        base = {'photo_type': 'front', 'caption': 'No GPS photo'}
        base.update(fields)
        return {
            'kind': 'photo', 'loan_request_id': self.loan.pk, 'visit_kind': 'building',
            'subject_id': self.building.pk, 'client_uid': 'off-attest-1', 'fields': base,
            'image': {'name': 'p.jpg', 'type': 'image/jpeg', 'data_base64': _tiny_jpeg_b64()},
        }

    def test_missing_gps_is_permanent_then_note_is_accepted(self):
        url = reverse('collateral:offline_sync')
        res = self.client.post(url, data=json.dumps(self._payload()), content_type='application/json')
        self.assertEqual(res.status_code, 400)
        self.assertTrue(res.json()['permanent'])
        self.assertIn('GPS', res.json()['error'])
        fixed = self._payload(gps_weak_ack='1', gps_attestation_note='[added at upload] Checked with the owner on site.')
        res = self.client.post(url, data=json.dumps(fixed), content_type='application/json')
        self.assertEqual(res.status_code, 200, res.content)
        img = BuildingImage.objects.get(building=self.building)
        self.assertTrue(img.gps_weak_acknowledged)
        self.assertTrue(img.gps_attestation_note.startswith('[added at upload]'))


class OfflineSyncConcurrencyTests(TransactionTestCase):
    """Two copies of one queued photo arriving together must save one photo."""

    setUp = CollateralOfflineTests.setUp

    def test_parallel_retries_save_one_photo(self):
        import threading
        import time
        from unittest import mock

        from django.db import connection
        from collateral import offline_views

        payload = {
            'kind': 'photo', 'loan_request_id': self.loan.pk, 'visit_kind': 'building',
            'subject_id': self.building.pk, 'client_uid': 'off-race-1',
            'fields': {'photo_type': 'front', 'caption': 'Race', 'gps_lat': '13.4969',
                       'gps_lon': '39.4769', 'gps_accuracy_m': '8'},
            'image': {'name': 'r.jpg', 'type': 'image/jpeg', 'data_base64': _tiny_jpeg_b64()},
        }
        real_save = offline_views.save_field_visit_photo

        def slow_save(*args, **kwargs):
            time.sleep(0.4)  # widen the window between "already synced?" and saving
            return real_save(*args, **kwargs)

        statuses = []

        def post():
            try:
                client = Client()
                client.force_login(self.officer)
                res = client.post(reverse('collateral:offline_sync'), data=json.dumps(payload),
                                  content_type='application/json')
                statuses.append(res.status_code)
            finally:
                connection.close()

        with mock.patch.object(offline_views, 'save_field_visit_photo', slow_save):
            threads = [threading.Thread(target=post) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(statuses, [200, 200])
        self.assertEqual(BuildingImage.objects.filter(building=self.building).count(), 1)


class OfflineClientPiecesTests(TestCase):
    """The phone-side parts the offline app relies on (checked in a real browser too)."""

    def read(self, rel):
        from pathlib import Path

        from django.conf import settings
        return (Path(settings.BASE_DIR) / rel).read_text(encoding='utf-8')

    def test_location_is_checked_before_a_capture_is_kept(self):
        js = self.read('static/js/collateral_offline.js')
        self.assertIn('function gpsGate(', js)
        self.assertIn('return gpsGate(form, spec.kind)', js)
        self.assertIn('waitForFix', self.read('static/js/collateral_field.js'))

    def test_sync_is_claimed_before_the_reachability_check(self):
        js = self.read('static/js/collateral_offline.js')
        body = js[js.index('function runSync(opts)'):js.index('function runSyncBody(opts)')]
        self.assertLess(body.index('syncInFlight = true'), body.index('serverReachable('))

    def test_waiting_list_and_site_maps(self):
        self.assertIn('id="offline-queue"', self.read('templates/collateral/_offline_bar.html'))
        js = self.read('static/js/collateral_offline.js')
        self.assertIn('function renderQueue()', js)
        self.assertIn("type: 'CACHE_AREA'", js)
        sw = self.read('static/js/collateral_sw.js')
        self.assertIn("event.data.type === 'CACHE_AREA'", sw)
        self.assertIn('function areaTileUrls(', sw)
