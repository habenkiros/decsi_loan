"""
Field API: phones pair through the Hub, send captures, and the core imports them.

FieldApiSingleServerTests run as CREDITNEXA_ROLE=all (one server, imports at once).
FieldApiSplitTests play both servers as in the front link tests: the phone talks to
the front, the core collects over the signed link.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from collateral.models import Building, BuildingImage
from collateral.policy import clear_policy_cache
from fieldapi import devices as dev
from fieldapi.models import CaptureImport, DeviceKey, FieldCapture, FieldDevice, FieldReview
from frontlink.tests.test_frontlink import LinkTestBase

User = get_user_model()
API = '/field/api/v1/'
SITE = {'lat': '13.496700', 'lon': '39.475300', 'accuracy_m': '5'}
FAR = {'lat': '13.501700', 'lon': '39.475300', 'accuracy_m': '5'}   # ~550 m north
NEAR = {'lat': '13.496750', 'lon': '39.475300', 'accuracy_m': '5'}  # ~6 m


def jpeg(color=(40, 120, 40)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', (16, 16), color=color).save(buf, format='JPEG')
    return buf.getvalue()


def make_loan(officer, branch, code='LR-FLD-001'):
    from loans.models import CollateralEstimationConfig, CollateralType, LoanCategory, LoanRequest

    loan = LoanRequest.objects.create(
        loan_request_id=code, applicant_name='Field Applicant', phone_number='0911000000',
        amount_requested=Decimal('200000'), reason='Working capital',
        category=LoanCategory.objects.create(name=f'MSME {code}'), branch=branch,
        collateral=CollateralType.objects.create(name=f'Building {code}'),
        operation_manager_approval=True, finance_approval=True, queue_approved=True,
        assigned_loan_officer=officer,
    )
    CollateralEstimationConfig.objects.all().delete()
    CollateralEstimationConfig.objects.create(mode=CollateralEstimationConfig.MODE_LOAN_OFFICER)
    clear_policy_cache()
    building = Building.objects.create(loan_request=loan, name='Site House', construction_type='RC', floors=1)
    return loan, building


class PhoneMixin:
    def phone(self, method, path, key, body=None, *, raw=None, query=''):
        c = Client()
        url = API + path + (('?' + query) if query else '')
        headers = {'HTTP_AUTHORIZATION': f'Device {key}'}
        if raw is not None:
            return c.generic(method, url, raw, content_type='application/octet-stream', **headers)
        data = json.dumps(body) if body is not None else ''
        return c.generic(method, url, data, content_type='application/json', **headers)

    def capture(self, key, loan, building, kind, fields, uid, **extra):
        body = {'client_uid': uid, 'loan_id': loan.pk, 'subject_kind': 'building', 'subject_id': building.pk,
                'kind': kind, 'fields': fields, 'captured_at': timezone.now().isoformat(), **extra}
        return self.phone('POST', 'captures/', key, body)


class FieldApiSingleServerTests(PhoneMixin, TestCase):
    def setUp(self):
        from loans.models import Branch, District

        self.media = tempfile.mkdtemp(prefix='fieldapi-media-')
        self.addCleanup(shutil.rmtree, self.media, True)
        media = self.settings(MEDIA_ROOT=self.media)
        media.enable()
        self.addCleanup(media.disable)
        self.branch = Branch.objects.create(name='Field Branch', district=District.objects.create(name='FD'))
        self.officer = User.objects.create_user(username='fld_officer', password='pass',
                                                phone_number='0911000088', role='loan_officer')
        self.loan, self.building = make_loan(self.officer, self.branch)
        self.hub = Client()
        self.hub.force_login(self.officer)

    def pair(self):
        res = self.hub.post(reverse('field_hub:devices'), {'action': 'add', 'name': 'Work phone'})
        self.assertEqual(res.status_code, 200)
        key = res.context['new']['key']
        self.assertIn('<svg', res.context['new']['qr'])
        self.assertEqual(self.phone('POST', 'pair/', key).status_code, 200)
        return key

    # ------------------------------------------------------------------ devices
    def test_localhost_hub_gets_a_phone_address_typed_or_learned(self):
        from fieldapi.models import FieldSetting

        hub = Client(HTTP_HOST='localhost:8000')
        hub.force_login(self.officer)
        with self.settings(SITE_URL='http://localhost:8000'):
            page = hub.get(reverse('field_hub:devices'))
            self.assertContains(page, 'Phones cannot reach')
            self.assertContains(hub.post(reverse('field_hub:devices'), {'action': 'address', 'address': '127.0.0.1:8000'},
                                         follow=True), 'only works on the computer itself')
            hub.post(reverse('field_hub:devices'), {'action': 'address', 'address': '192.168.7.20:8000'})
            self.assertEqual(dev.api_base_url(hub.get('/').wsgi_request), 'http://192.168.7.20:8000')
            res = hub.post(reverse('field_hub:devices'), {'action': 'add', 'name': 'Tablet'})
            self.assertEqual(res.context['new']['url'], 'http://192.168.7.20:8000/field/api/v1/')
            # A phone later reaches the Hub on a new address: QR codes follow it.
            FieldSetting.objects.filter(key='phone_address').update(updated_at=timezone.now() - timedelta(hours=1))
            Client(HTTP_HOST='10.5.5.9:8000').get(API + 'hello/')
            self.assertEqual(dev.api_base_url(hub.get('/').wsgi_request), 'http://10.5.5.9:8000')
        with self.settings(SITE_URL='https://loans.example.org'):
            self.assertNotContains(hub.get(reverse('field_hub:devices')), 'Address for phones')
            self.assertEqual(hub.post(reverse('field_hub:devices'), {'action': 'address', 'address': '1.2.3.4'}).status_code, 404)

    def test_hello_names_this_server_without_a_key_and_me_repeats_it(self):
        res = Client().get(API + 'hello/')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['app'], 'creditnexa-field')
        self.assertEqual(len(data['server_id']), 20)
        self.assertNotIn(data['server_id'], self.settings_secret())  # derived, never the secret itself
        key = self.pair()
        self.assertEqual(self.phone('GET', 'me/', key).json()['server_id'], data['server_id'])
        with self.settings(SECRET_KEY='another-server-secret-key-for-test'):
            self.assertNotEqual(Client().get(API + 'hello/').json()['server_id'], data['server_id'])

    def settings_secret(self):
        from django.conf import settings
        return settings.SECRET_KEY

    def test_pair_then_visits_list_the_open_field_work(self):
        res = self.hub.post(reverse('field_hub:devices'), {'action': 'add', 'name': 'Work phone'})
        key = res.context['new']['key']
        device = FieldDevice.objects.get(user=self.officer)
        self.assertNotIn(key.split('.')[1], device.key_hash)  # only the hash is kept
        self.assertEqual(self.phone('GET', 'visits/', key).status_code, 403)  # not paired yet
        self.assertEqual(self.phone('POST', 'pair/', key).status_code, 200)
        device.refresh_from_db()
        self.assertEqual(device.status, FieldDevice.ST_ACTIVE)
        me = self.phone('GET', 'me/', key).json()
        self.assertEqual(me['user']['role'], 'loan_officer')
        data = self.phone('GET', 'visits/', key).json()
        visit = data['visits'][0]
        self.assertEqual(visit['loan_code'], 'LR-FLD-001')
        item = visit['items'][0]
        self.assertEqual((item['kind'], item['id'], item['photos']), ('building', self.building.pk, 0))
        self.assertEqual(item['values']['floors'], 1)
        names = {f['name'] for f in data['forms']['building']['fields']}
        self.assertIn('construction_type', names)
        self.assertTrue(data['forms']['building']['photo_types'])

    def test_pairing_code_runs_out_after_15_minutes(self):
        res = self.hub.post(reverse('field_hub:devices'), {'action': 'add', 'name': 'Late phone'})
        key = res.context['new']['key']
        past = timezone.now() - timedelta(minutes=1)
        FieldDevice.objects.update(activate_by=past)
        DeviceKey.objects.update(activate_by=past)
        self.assertEqual(self.phone('POST', 'pair/', key).status_code, 403)

    def test_bad_revoked_and_expired_keys_are_refused(self):
        key = self.pair()
        self.assertEqual(self.phone('GET', 'me/', key[:-2] + 'xx').status_code, 401)
        self.assertEqual(self.phone('GET', 'me/', 'not-a-key').status_code, 401)
        device = FieldDevice.objects.get(user=self.officer)
        self.hub.post(reverse('field_hub:revoke', args=[device.pk]), {'reason': 'Lost'})
        self.assertEqual(self.phone('GET', 'me/', key).status_code, 401)

        key2 = self.pair()
        DeviceKey.objects.filter(revoked=False).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.phone('GET', 'me/', key2).status_code, 401)

    def test_deactivated_user_loses_the_phone(self):
        key = self.pair()
        User.objects.filter(pk=self.officer.pk).update(is_active=False)
        self.assertEqual(self.phone('GET', 'me/', key).status_code, 401)

    def test_only_field_roles_can_pair(self):
        other = User.objects.create_user(username='fld_acct', password='pass', phone_number='0911000077',
                                         role='accountant')
        c = Client()
        c.force_login(other)
        self.assertEqual(c.get(reverse('field_hub:devices')).status_code, 404)

    # ------------------------------------------------------------------ site GPS
    def test_site_gps_fills_blank_then_a_far_reading_waits_for_review(self):
        from loans.models import LoanNotification

        key = self.pair()
        res = self.capture(key, self.loan, self.building, 'site', SITE, 'site-1')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['capture']['status'], 'imported')
        self.building.refresh_from_db()
        self.assertEqual(self.building.site_gps_lat, Decimal('13.4967'))

        again = self.capture(key, self.loan, self.building, 'site', SITE, 'site-1')  # phone retried
        self.assertEqual(again.status_code, 200)
        self.assertEqual(FieldCapture.objects.count(), 1)

        near = self.capture(key, self.loan, self.building, 'site', NEAR, 'site-2').json()['capture']
        self.assertEqual(near['status'], 'imported')
        self.assertIn('Matches', near['detail'])

        far = self.capture(key, self.loan, self.building, 'site', FAR, 'site-3').json()['capture']
        self.assertEqual(far['status'], 'review')
        self.building.refresh_from_db()
        self.assertEqual(self.building.site_gps_lat, Decimal('13.4967'))  # not overwritten
        review = FieldReview.objects.get(field='site_gps')
        self.assertTrue(LoanNotification.objects.filter(
            user=self.officer, kind=LoanNotification.KIND_COLLATERAL_FIELD_REVIEW).exists())

        page = self.hub.get(reverse('collateral:summary', args=[self.loan.pk]))
        self.assertContains(page, 'Field data waiting for review')
        res = self.hub.post(reverse('field_hub:review', args=[self.loan.pk]),
                            {'review': [review.pk], 'decision': 'accept'})
        self.assertEqual(res.status_code, 302)
        self.building.refresh_from_db()
        self.assertEqual(self.building.site_gps_lat, Decimal('13.5017'))
        state = self.phone('GET', f'captures/{far["id"]}/', key).json()['capture']
        self.assertEqual(state['status'], 'imported')
        self.assertIn('1 accepted', state['detail'])

    def test_weak_site_gps_needs_an_explanation(self):
        key = self.pair()
        weak = {**SITE, 'accuracy_m': '400'}
        bad = self.capture(key, self.loan, self.building, 'site', weak, 'weak-1').json()['capture']
        self.assertEqual(bad['status'], 'refused')
        self.assertIn('weak', bad['detail'].lower())
        ok = self.capture(key, self.loan, self.building, 'site',
                          {**weak, 'weak_ack': True, 'attestation_note': 'Checked against title deed map'},
                          'weak-2').json()['capture']
        self.assertEqual(ok['status'], 'imported')
        self.building.refresh_from_db()
        self.assertTrue(self.building.site_gps_weak_acknowledged)

    # ------------------------------------------------------------------ details
    def test_details_fill_blanks_and_hold_differences(self):
        key = self.pair()
        res = self.capture(key, self.loan, self.building, 'details',
                           {'floors': 3, 'kebele_or_site': 'Kebele 05', 'construction_type': 'RC'}, 'det-1')
        cap = res.json()['capture']
        self.assertEqual(cap['status'], 'review')
        self.building.refresh_from_db()
        self.assertEqual(self.building.kebele_or_site, 'Kebele 05')   # blank: filled
        self.assertEqual(self.building.floors, 1)                     # differs: waits
        review = FieldReview.objects.get(field='floors')
        self.assertEqual((review.current_value, review.proposed_value), ('1', '3'))
        self.hub.post(reverse('field_hub:review', args=[self.loan.pk]), {'review': [review.pk], 'decision': 'keep'})
        self.building.refresh_from_db()
        self.assertEqual(self.building.floors, 1)
        review.refresh_from_db()
        self.assertEqual(review.status, FieldReview.ST_KEPT)

    def test_unknown_or_invalid_details_are_refused(self):
        key = self.pair()
        res = self.capture(key, self.loan, self.building, 'details', {'unit_price': 1}, 'det-x')
        self.assertEqual(res.status_code, 400)
        cap = self.capture(key, self.loan, self.building, 'details', {'condition': 'nonsense'},
                           'det-y').json()['capture']
        self.assertEqual(cap['status'], 'refused')

    # ------------------------------------------------------------------ BOQ
    def boq_catalog(self):
        from collateral.models import MainWork, SubSubWork, SubWork, SubWorkUnitPrice
        from loans.models import City, Region, Zone

        zone = Zone.objects.create(region=Region.objects.create(name='BOQ Region'), name='BOQ Zone')
        self.woreda = City.objects.create(zone=zone, name='BOQ Woreda')
        self.other_woreda = City.objects.create(zone=zone, name='No Price Woreda')
        sw = SubWork.objects.create(main_work=MainWork.objects.create(name='Structure'), name='Columns')
        self.column = SubSubWork.objects.create(sub_work=sw, name='RC column', unit_measure='m3')
        self.slab = SubSubWork.objects.create(sub_work=sw, name='RC slab', unit_measure='m3')
        SubWorkUnitPrice.objects.create(sub_sub_work=self.column, city=self.woreda, unit_price=Decimal('9200'))
        SubWorkUnitPrice.objects.create(sub_sub_work=self.slab, city=self.woreda, unit_price=Decimal('8800'))
        return f'sub_sub_work:{self.column.pk}', f'sub_sub_work:{self.slab.pk}'

    def test_boq_in_the_list_then_new_lines_priced_from_the_catalog(self):
        from collateral.models import BuildingValuation

        col, slab = self.boq_catalog()
        key = self.pair()
        data = self.phone('GET', 'visits/', key).json()
        house = data['visits'][0]['items'][0]
        self.assertEqual(house['boq'], {'city_id': None, 'city_name': '', 'lines': {}, 'total': '0'})
        self.assertEqual([r['key'] for r in data['boq_catalog'][str(self.woreda.pk)]], [col, slab])
        self.assertNotIn(str(self.other_woreda.pk), data['boq_catalog'])           # no prices, not sent
        self.assertEqual([c['id'] for c in data['boq_geo']['cities']], [self.woreda.pk])

        res = self.capture(key, self.loan, self.building, 'boq',
                           {'city': self.woreda.pk, 'lines': {col: '2.5', slab: '0'}}, 'boq-1')
        cap = res.json()['capture']
        self.assertEqual(cap['status'], 'imported', cap['detail'])
        self.building.refresh_from_db()
        self.assertEqual(self.building.city_id, self.woreda.pk)
        row = BuildingValuation.objects.get(building=self.building)
        self.assertEqual((row.sub_sub_work_id, row.quantity, row.unit_price, row.quantity_entered_by),
                         (self.column.pk, Decimal('2.5'), Decimal('9200'), self.officer))
        house = self.phone('GET', 'visits/', key).json()['visits'][0]['items'][0]
        self.assertEqual(house['boq']['lines'], {col: '2.5000'})
        self.assertEqual(house['boq']['city_name'], 'BOQ Woreda')

    def test_boq_changed_quantity_waits_for_review_and_accept_applies_it(self):
        from collateral.models import BuildingValuation

        col, slab = self.boq_catalog()
        self.building.city = self.woreda
        self.building.save()
        BuildingValuation.objects.create(building=self.building, sub_sub_work=self.column,
                                         quantity=Decimal('2'), unit_price=Decimal('9200'))
        key = self.pair()
        cap = self.capture(key, self.loan, self.building, 'boq',
                           {'city': '', 'lines': {col: '3', slab: '1'}}, 'boq-2').json()['capture']
        self.assertEqual(cap['status'], 'review')
        self.assertEqual(BuildingValuation.objects.get(sub_sub_work=self.column).quantity, Decimal('2'))
        self.assertEqual(BuildingValuation.objects.get(sub_sub_work=self.slab).quantity, Decimal('1'))  # new: added
        review = FieldReview.objects.get(field=f'boq:{col}')
        self.assertEqual((review.current_value, review.proposed_value), ('2', '3'))
        self.assertIn('RC column', review.label)
        self.hub.post(reverse('field_hub:review', args=[self.loan.pk]), {'review': [review.pk], 'decision': 'accept'})
        self.assertEqual(BuildingValuation.objects.get(sub_sub_work=self.column).quantity, Decimal('3'))

        # A removal also waits, and accepting it deletes the line.
        self.capture(key, self.loan, self.building, 'boq', {'lines': {slab: '0'}}, 'boq-3')
        review = FieldReview.objects.get(field=f'boq:{slab}', status=FieldReview.ST_PENDING)
        self.assertEqual(review.proposed_value, 'Remove line')
        self.hub.post(reverse('field_hub:review', args=[self.loan.pk]), {'review': [review.pk], 'decision': 'accept'})
        self.assertFalse(BuildingValuation.objects.filter(sub_sub_work=self.slab).exists())

    # ------------------------------------------------------------------ values
    def value_items(self):
        """Make this loan mixed collateral with a plot and a pickup; returns (land, pickup)."""
        from collateral.models import LandValuation, OtherCollateralItem

        self.loan.collateral.kind = 'mixed'
        self.loan.collateral.save()
        land = LandValuation.objects.create(loan_request=self.loan)
        pickup = OtherCollateralItem.objects.create(loan_request=self.loan, name='Pickup')
        return land, pickup

    def send_value(self, key, subject_kind, subject, fields, uid):
        body = {'client_uid': uid, 'loan_id': self.loan.pk, 'subject_kind': subject_kind,
                'subject_id': subject.pk, 'kind': 'value', 'fields': fields,
                'captured_at': timezone.now().isoformat()}
        return self.phone('POST', 'captures/', key, body)

    def test_land_and_vehicle_values_then_coverage_in_the_list(self):
        from collateral.models import CollateralValuationRecord

        land, pickup = self.value_items()
        key = self.pair()
        visit = self.phone('GET', 'visits/', key).json()['visits'][0]
        by_kind = {i['kind']: i for i in visit['items']}
        self.assertEqual(by_kind['land']['value']['price_per_sqm'], '')
        self.assertEqual(by_kind['land']['value']['suggested']['confidence'], 'none')
        self.assertEqual(by_kind['other']['value'], {'estimated': ''})
        self.assertEqual((visit['coverage']['amount'], visit['coverage']['total'], visit['coverage']['min_pct']),
                         ('200000.00', '0.00', '100.0'))

        cap = self.send_value(key, 'land', land, {'land_size_sqm': '200', 'unit_price_per_sqm': '900'},
                              'val-1').json()['capture']
        self.assertEqual(cap['status'], 'imported', cap['detail'])
        self.assertIn('180,000.00', cap['detail'])
        cap = self.send_value(key, 'other', pickup, {'estimated_value': '150000'}, 'val-2').json()['capture']
        self.assertEqual(cap['status'], 'imported', cap['detail'])
        land.refresh_from_db()
        pickup.refresh_from_db()
        self.assertEqual((land.total_value, pickup.estimated_value), (Decimal('180000'), Decimal('150000')))
        self.assertEqual(CollateralValuationRecord.objects.filter(loan_request=self.loan).count(), 2)

        visit = self.phone('GET', 'visits/', key).json()['visits'][0]
        cov = visit['coverage']
        self.assertEqual((cov['land'], cov['other'], cov['total'], cov['pct']),
                         ('180000.00', '150000.00', '330000.00', '165.0'))
        land_item = next(i for i in visit['items'] if i['kind'] == 'land')
        self.assertEqual(land_item['value']['total'], '180000.00')

    def test_changed_value_waits_for_review_and_a_far_price_needs_a_reason(self):
        from collateral.models import LandValuation

        land, pickup = self.value_items()
        land.land_size_sqm, land.unit_price_per_sqm = Decimal('200'), Decimal('900')
        land.save()
        pickup.estimated_value = Decimal('150000')
        pickup.save()
        key = self.pair()
        cap = self.send_value(key, 'other', pickup, {'estimated_value': '120000'}, 'val-3').json()['capture']
        self.assertEqual(cap['status'], 'review')
        review = FieldReview.objects.get(field='estimated_value')
        self.assertEqual((review.current_value, review.proposed_value), ('150,000.00', '120,000.00'))
        self.hub.post(reverse('field_hub:review', args=[self.loan.pk]), {'review': [review.pk], 'decision': 'accept'})
        pickup.refresh_from_db()
        self.assertEqual(pickup.estimated_value, Decimal('120000'))

        # With a suggested price from past accepted valuations, a price far from it needs a reason.
        suggestion = {'value': Decimal('1000'), 'comparable_count': 5, 'confidence': 'good', 'note': ''}
        with mock.patch('collateral.valuation_method.suggest_land_price', return_value=suggestion):
            cap = self.send_value(key, 'land', land, {'unit_price_per_sqm': '2000'}, 'val-4').json()['capture']
            self.assertEqual(cap['status'], 'refused')
            self.assertIn('say why', cap['detail'])
            cap = self.send_value(key, 'land', land, {'unit_price_per_sqm': '2000', 'reason': 'Main road plot'},
                                  'val-5').json()['capture']
        self.assertEqual(cap['status'], 'review')
        review = FieldReview.objects.get(field='unit_price_per_sqm')
        self.assertEqual(review.proposed_value, '2,000.00 (reason: Main road plot)')
        self.hub.post(reverse('field_hub:review', args=[self.loan.pk]), {'review': [review.pk], 'decision': 'accept'})
        self.assertEqual(LandValuation.objects.get(pk=land.pk).unit_price_per_sqm, Decimal('2000'))

    def test_value_refusals(self):
        land, _pickup = self.value_items()
        key = self.pair()
        self.assertEqual(self.capture(key, self.loan, self.building, 'value', {'estimated_value': '5'},
                                      'val-b').status_code, 400)                      # buildings: BOQ
        self.assertEqual(self.send_value(key, 'land', land, {'estimated_value': '5'}, 'val-c').status_code, 400)
        self.assertEqual(self.send_value(key, 'land', land, {'unit_price_per_sqm': '-3'}, 'val-d').status_code, 400)
        self.assertEqual(self.send_value(key, 'land', land, {}, 'val-e').status_code, 400)

    def test_boq_refusals(self):
        col, _slab = self.boq_catalog()
        key = self.pair()
        # Front checks the shape.
        self.assertEqual(self.capture(key, self.loan, self.building, 'boq', {'lines': {'unit_price': '5'}},
                                      'boq-x').status_code, 400)
        self.assertEqual(self.capture(key, self.loan, self.building, 'boq', {'lines': {col: '-1'}},
                                      'boq-y').status_code, 400)
        # No woreda anywhere: refused (prices depend on it).
        cap = self.capture(key, self.loan, self.building, 'boq', {'lines': {col: '1'}}, 'boq-z').json()['capture']
        self.assertEqual(cap['status'], 'refused')
        self.assertIn('woreda', cap['detail'])
        # A woreda with no price for the line: refused, and the woreda is not kept either.
        cap = self.capture(key, self.loan, self.building, 'boq', {'city': self.other_woreda.pk, 'lines': {col: '1'}},
                           'boq-w').json()['capture']
        self.assertEqual(cap['status'], 'refused')
        self.building.refresh_from_db()
        self.assertIsNone(self.building.city_id)
        # The woreda changed in CreditNexa since the phone's list: refused.
        self.building.city = self.woreda
        self.building.save()
        cap = self.capture(key, self.loan, self.building, 'boq', {'city': self.other_woreda.pk, 'lines': {col: '1'}},
                           'boq-v').json()['capture']
        self.assertEqual(cap['status'], 'refused')

    # ------------------------------------------------------------------ photos
    def start_photo(self, key, raw, uid, fields=None):
        body = {'photo': {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'name': 'IMG_1.jpg'}}
        res = self.capture(key, self.loan, self.building, 'photo',
                           fields or {'photo_type': 'front', **SITE}, uid, **body)
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()['capture']

    def test_photo_upload_resumes_and_runs_the_hub_photo_checks(self):
        key = self.pair()
        raw = jpeg()
        cap = self.start_photo(key, raw, 'ph-1')
        self.assertEqual(cap['status'], 'receiving')
        half = len(raw) // 2
        r1 = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw[:half], query='offset=0').json()
        self.assertEqual(r1['capture']['received'], half)
        wrong = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw[half:], query='offset=0')
        self.assertEqual(wrong.status_code, 409)  # resume from `received`
        r2 = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw[half:], query=f'offset={half}').json()
        self.assertEqual(r2['capture']['status'], 'imported', r2)
        img = BuildingImage.objects.get(building=self.building)
        self.assertEqual(img.uploaded_by, self.officer)
        self.assertEqual(img.gps_lat, Decimal('13.4967'))
        self.assertEqual(img.image_sha256, hashlib.sha256(raw).hexdigest())
        self.assertFalse(FieldCapture.objects.get(pk=cap['id']).photo)  # no copy kept on the front side
        # Repeat upload of a finished photo changes nothing.
        self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw, query='offset=0')
        self.assertEqual(BuildingImage.objects.filter(building=self.building).count(), 1)
        data = self.phone('GET', 'visits/', key).json()
        self.assertEqual(data['visits'][0]['items'][0]['photos'], 1)

    def test_damaged_photo_starts_again(self):
        key = self.pair()
        raw = jpeg()
        cap = self.start_photo(key, raw, 'ph-2')
        broken = bytes([raw[0] ^ 1]) + raw[1:]
        res = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=broken, query='offset=0')
        self.assertEqual(res.status_code, 422)
        self.assertEqual(res.json()['capture']['received'], 0)
        ok = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw, query='offset=0').json()
        self.assertEqual(ok['capture']['status'], 'imported')

    def test_photo_with_missing_gps_needs_attestation(self):
        key = self.pair()
        raw = jpeg()
        cap = self.start_photo(key, raw, 'ph-3', fields={'photo_type': 'front'})
        res = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw, query='offset=0').json()
        self.assertEqual(res['capture']['status'], 'refused')
        self.assertFalse(BuildingImage.objects.exists())

    # ------------------------------------------------------------------ refusals and notes
    def test_submitted_collateral_refuses_field_data(self):
        key = self.pair()
        type(self.loan).objects.filter(pk=self.loan.pk).update(collateral_submitted_at=timezone.now())
        cap = self.capture(key, self.loan, self.building, 'site', SITE, 'late-1').json()['capture']
        self.assertEqual(cap['status'], 'refused')
        self.assertIn('submitted', cap['detail'])
        self.assertEqual(self.phone('GET', 'visits/', key).json()['visits'], [])

    def test_note_reaches_the_review_page(self):
        key = self.pair()
        cap = self.capture(key, self.loan, self.building, 'note', {'text': 'Back wall has cracks'},
                           'note-1').json()['capture']
        self.assertEqual(cap['status'], 'imported')
        page = self.hub.get(reverse('field_hub:review', args=[self.loan.pk]))
        self.assertContains(page, 'Back wall has cracks')

    def test_vehicle_items_list_the_required_photo_types(self):
        from collateral.models import OtherCollateralItem

        item = OtherCollateralItem.objects.create(loan_request=self.loan, name='Isuzu truck')
        key = self.pair()
        items = self.phone('GET', 'visits/', key).json()['visits'][0]['items']
        other = next(i for i in items if i['kind'] == 'other')
        self.assertEqual(other['id'], item.pk)
        self.assertEqual(other['required_photo_types'], ['plate', 'asset', 'serial_label'])
        self.assertEqual(other['photo_types_present'], [])

    def test_app_update_check_and_download(self):
        import os

        folder = tempfile.mkdtemp(prefix='fieldapp-')
        self.addCleanup(shutil.rmtree, folder, True)
        with self.settings(FIELD_APP_DIR=folder):
            self.assertFalse(Client().get(API + 'app/').json()['available'])
            with open(os.path.join(folder, 'cn-field-1.0.1.apk'), 'wb') as fh:
                fh.write(b'PK-fake-apk')
            with open(os.path.join(folder, 'latest.json'), 'w') as fh:
                json.dump({'version_code': 2, 'version_name': '1.0.1', 'file': '../cn-field-1.0.1.apk'}, fh)
            info = Client().get(API + 'app/').json()
            self.assertEqual((info['available'], info['version_code']), (True, 2))
            res = Client().get(API + 'app/download/')
            self.assertEqual(b''.join(res.streaming_content), b'PK-fake-apk')

    def test_32_bit_build_and_setup_page(self):
        import os

        folder = tempfile.mkdtemp(prefix='fieldapp-')
        self.addCleanup(shutil.rmtree, folder, True)
        for name, body in (('a64.apk', b'PK-64'), ('a32.apk', b'PK-32')):
            with open(os.path.join(folder, name), 'wb') as fh:
                fh.write(body)
        with open(os.path.join(folder, 'latest.json'), 'w') as fh:
            json.dump({'version_code': 3, 'version_name': '1.1.0', 'file': 'a64.apk', 'file_arm32': 'a32.apk'}, fh)
        with self.settings(FIELD_APP_DIR=folder):
            info = Client().get(API + 'app/').json()
            self.assertTrue(info['download_url_arm32'].endswith('app/download/?abi=arm32'))
            res = Client().get(API + 'app/download/?abi=arm32')
            self.assertEqual(b''.join(res.streaming_content), b'PK-32')
            self.assertEqual(Client().get(API + 'app/download/?abi=x86').status_code, 404)
            page = Client().get(API + 'setup/')
            self.assertContains(page, 'Download CreditNexa Field 1.1.0')
            self.assertContains(page, 'older phones')
            self.assertContains(page, 'creditnexa-field://pair?u=')
            self.assertContains(page, 'creditnexa-field://address?u=http%3A%2F%2Ftestserver%2Ffield%2Fapi%2Fv1%2F')

    def test_pairing_qr_is_the_setup_link_on_a_reachable_address(self):
        from fieldapi import devices

        with self.settings(SITE_URL='http://localhost:8000', ALLOWED_HOSTS=['*']):
            res = self.hub.post(reverse('field_hub:devices'), {'action': 'add', 'name': 'Phone 2'},
                                HTTP_HOST='10.1.2.3:8000')
            self.assertEqual(res.context['new']['url'], 'http://10.1.2.3:8000/field/api/v1/')
        with self.settings(SITE_URL='https://hub.decsi.test'):
            link = devices.setup_url('abc.def')
            self.assertEqual(link, 'https://hub.decsi.test/field/api/v1/setup/#k=abc.def')

    def test_review_page_is_not_open_to_unrelated_officers(self):
        other = User.objects.create_user(username='fld_other', password='pass', phone_number='0911000066',
                                         role='loan_officer')
        c = Client()
        c.force_login(other)
        self.assertEqual(c.get(reverse('field_hub:review', args=[self.loan.pk])).status_code, 404)


class FieldApiSplitTests(PhoneMixin, LinkTestBase):
    def setUp(self):
        super().setUp()
        self.officer = User.objects.create_user(username='fld_split', password='pass',
                                                phone_number='0911000055', role='loan_officer')
        self.loan, self.building = make_loan(self.officer, self.branch, code='LR-FLD-SPL')

    def test_phone_on_the_front_and_import_on_the_core(self):
        from frontlink.client import FrontClient  # noqa: F401  (transport set in LinkTestBase)

        with self.core():
            device, key = dev.create_device(self.officer, name='Split phone')
        self.cycle()  # phone list → front
        with self.front():
            self.assertTrue(DeviceKey.objects.filter(device_id=device.pk).exists())
            self.assertEqual(self.phone('POST', 'pair/', key).status_code, 200)
        self.cycle()  # activation → core, which queues the visit list
        device.refresh_from_db()
        self.assertEqual(device.status, FieldDevice.ST_ACTIVE)
        self.cycle()  # visit list → front
        with self.front():
            visits = self.phone('GET', 'visits/', key).json()['visits']
            self.assertEqual(visits[0]['loan_code'], 'LR-FLD-SPL')
            raw = jpeg()
            body = {'photo': {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'name': 'a.jpg'}}
            cap = self.capture(key, self.loan, self.building, 'photo', {'photo_type': 'front', **SITE}, 'p1',
                               **body).json()['capture']
            done = self.phone('PUT', f'captures/{cap["id"]}/photo/', key, raw=raw, query='offset=0').json()
            self.assertEqual(done['capture']['status'], 'queued')  # waits for the core
            site = self.capture(key, self.loan, self.building, 'site', SITE, 's1').json()['capture']
        self.cycle()  # core collects and imports
        self.assertEqual(BuildingImage.objects.filter(building=self.building).count(), 1)
        self.building.refresh_from_db()
        self.assertIsNotNone(self.building.site_gps_lat)
        with self.front():
            states = self.phone('GET', 'captures/', key, query=f'ids={cap["id"]},{site["id"]}').json()['captures']
            self.assertEqual({s['status'] for s in states}, {'imported'})
            self.assertFalse(FieldCapture.objects.get(pk=cap['id']).photo)  # front copy gone
            far = self.capture(key, self.loan, self.building, 'site', FAR, 's2').json()['capture']
        self.cycle()
        review = FieldReview.objects.get(field='site_gps')
        with self.front():
            self.assertEqual(self.phone('GET', f'captures/{far["id"]}/', key).json()['capture']['status'], 'review')
        from fieldapi.importer import decide

        with self.core():
            self.assertIsNone(decide(review, accept=False, user=self.officer))
        self.cycle()
        with self.front():
            state = self.phone('GET', f'captures/{far["id"]}/', key).json()['capture']
            self.assertEqual(state['status'], 'imported')
            self.assertIn('1 kept', state['detail'])
        self.assertEqual(CaptureImport.objects.count(), 3)

        with self.core():
            dev.revoke(device, by=self.officer, reason='Lost')
        self.cycle()
        with self.front():
            self.assertEqual(self.phone('GET', 'me/', key).status_code, 401)

    def test_core_has_no_phone_api_and_front_has_no_hub_pages(self):
        with self.core():
            self.assertEqual(Client().get(API + 'me/').status_code, 404)
        with self.front():
            self.assertEqual(Client().get('/hub/field/devices/').status_code, 404)
