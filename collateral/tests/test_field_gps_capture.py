"""Moved map pins, browser-read photo EXIF and the secure-page banner."""

import io
from decimal import Decimal

from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings

from collateral.exif_gps import apply_exif_gps_to_image, client_exif_gps
from collateral.field_utils import apply_site_gps_to_instance
from collateral.models import BuildingImage, GPS_SOURCE_ADJUSTED
from collateral.tests import test_governance as gov


def _jpeg(gps=None):
    from PIL import Image

    buf = io.BytesIO()
    img = Image.new('RGB', (8, 8), 'white')
    if gps is None:
        img.save(buf, 'JPEG')
    else:
        exif = Image.Exif()
        lat, lon = gps
        exif[0x8825] = {
            1: 'N' if lat >= 0 else 'S',
            2: (abs(lat), 0.0, 0.0),
            3: 'E' if lon >= 0 else 'W',
            4: (abs(lon), 0.0, 0.0),
        }
        img.save(buf, 'JPEG', exif=exif)
    buf.seek(0)
    return buf


class MovedPinTests(TestCase):
    setUp = gov.CollateralGovernanceTests.setUp

    def _save(self, **post):
        ok, err = apply_site_gps_to_instance(self.building, post, user=self.user)
        self.building.refresh_from_db()
        return ok, err

    def test_dragged_device_fix_records_distance(self):
        ok, err = self._save(
            site_gps_lat='9.01100000', site_gps_lon='38.75000000',
            site_gps_source='adjusted',
            site_gps_device_lat='9.01000000', site_gps_device_lon='38.75000000',
        )
        self.assertTrue(ok, err)
        b = self.building
        self.assertEqual(b.site_gps_source, GPS_SOURCE_ADJUSTED)
        self.assertEqual(b.site_gps_device_lat, Decimal('9.01000000'))
        self.assertAlmostEqual(float(b.site_gps_pin_moved_m), 111.2, delta=0.5)
        # A placed pin needs no weak-GPS attestation.
        self.assertFalse(b.site_gps_weak_acknowledged)
        log = b.loan_request.collateral_audit_logs.filter(event_type='site_gps_marked').last()
        self.assertEqual(log.payload['source'], 'adjusted')
        self.assertEqual(log.payload['pin_moved_m'], str(b.site_gps_pin_moved_m))
        self.assertEqual(log.payload['device_lat'], '9.01000000')

    def test_adjusted_without_device_fix_is_a_map_pin(self):
        ok, err = self._save(site_gps_lat='9.02', site_gps_lon='38.76', site_gps_source='adjusted')
        self.assertTrue(ok, err)
        self.assertEqual(self.building.site_gps_source, 'map')
        self.assertIsNone(self.building.site_gps_pin_moved_m)
        self.assertIsNone(self.building.site_gps_device_lat)

    def test_new_device_fix_clears_old_move(self):
        self._save(
            site_gps_lat='9.011', site_gps_lon='38.75', site_gps_source='adjusted',
            site_gps_device_lat='9.01', site_gps_device_lon='38.75',
        )
        ok, err = self._save(
            site_gps_lat='9.012', site_gps_lon='38.75', site_gps_source='device',
            site_gps_accuracy_m='12',
        )
        self.assertTrue(ok, err)
        self.assertEqual(self.building.site_gps_source, 'device')
        self.assertIsNone(self.building.site_gps_pin_moved_m)
        self.assertIsNone(self.building.site_gps_device_lon)


class BrowserExifTests(TestCase):
    setUp = gov.CollateralGovernanceTests.setUp

    def _img(self):
        return BuildingImage(
            building=self.building, photo_type='other',
            gps_lat=Decimal('9.01000000'), gps_lon=Decimal('38.75000000'),
        )

    def test_client_values_validated(self):
        self.assertEqual(client_exif_gps({'client_exif_gps_lat': '9.5', 'client_exif_gps_lon': '38.7'}), (9.5, 38.7))
        for bad in ({'client_exif_gps_lat': '95', 'client_exif_gps_lon': '38'},
                    {'client_exif_gps_lat': 'x', 'client_exif_gps_lon': '38'},
                    {'client_exif_gps_lat': '0', 'client_exif_gps_lon': '0'},
                    {}):
            self.assertIsNone(client_exif_gps(bad), bad)

    def test_resized_photo_uses_browser_read_location(self):
        img = self._img()
        warn = apply_exif_gps_to_image(
            img, _jpeg(), {'client_exif_gps_lat': '9.02000000', 'client_exif_gps_lon': '38.75000000'},
        )
        self.assertEqual(img._exif_gps_from, 'browser')
        self.assertEqual(img.exif_gps_lat, Decimal('9.02000000'))
        self.assertAlmostEqual(float(img.browser_vs_exif_distance_m), 1112, delta=3)
        self.assertIn('from browser GPS', warn)

    def test_file_exif_wins_over_browser_value(self):
        img = self._img()
        apply_exif_gps_to_image(
            img, _jpeg(gps=(9.0, 38.0)), {'client_exif_gps_lat': '1', 'client_exif_gps_lon': '1'},
        )
        self.assertEqual(img._exif_gps_from, 'file')
        self.assertAlmostEqual(float(img.exif_gps_lat), 9.0, places=4)

    def test_no_location_anywhere(self):
        img = self._img()
        self.assertIsNone(apply_exif_gps_to_image(img, _jpeg(), {}))
        self.assertIsNone(img.exif_gps_lat)


class SecureBannerTests(TestCase):
    def test_banner_points_to_the_field_app_and_carries_port(self):
        html = render_to_string('collateral/_field_capture_helpers.html', {'field_https_port': '443'})
        self.assertIn('data-https-port="443"', html)
        self.assertIn('/hub/field/devices/', html)
        self.assertIn('id="field-secure-open"', html)

    @override_settings(FIELD_HTTPS_PORT='9443')
    def test_context_processor(self):
        from collateral.context_processors import field_https

        self.assertEqual(field_https(RequestFactory().get('/')), {'field_https_port': '9443'})
