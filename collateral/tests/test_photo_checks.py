"""Reused photos across loans, photos taken long before the visit, and the backfill command."""
import io
import random
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from collateral.coverage import compute_coverage_adequacy
from collateral.field_utils import save_field_visit_photo
from collateral.models import Building, BuildingImage, CollateralPolicyConfig
from collateral.photo_integrity import dhash_hex, hamming, photo_age_days
from collateral.policy import get_collateral_policy
from collateral.tests import test_governance as gov
from loans.models import LoanRequest


def _picture(seed, size=(400, 300), quality=90):
    """A JPEG with real structure (a flat picture has no fingerprint)."""
    from PIL import Image, ImageDraw

    rnd = random.Random(seed)
    img = Image.new('RGB', size, (rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255)))
    d = ImageDraw.Draw(img)
    for _ in range(25):
        x0, y0 = rnd.randint(0, size[0]), rnd.randint(0, size[1])
        d.rectangle([x0, y0, x0 + rnd.randint(10, 160), y0 + rnd.randint(10, 120)],
                    fill=(rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255)))
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=quality)
    return buf.getvalue()


def _resized(data, size):
    from PIL import Image

    buf = io.BytesIO()
    Image.open(io.BytesIO(data)).resize(size).save(buf, 'JPEG', quality=70)
    return buf.getvalue()


class PhotoChecksTests(TestCase):
    def setUp(self):
        gov.CollateralGovernanceTests.setUp(self)
        get_collateral_policy(refresh=True)
        self.loan2 = LoanRequest.objects.create(
            loan_request_id='LR-GOV-002', applicant_name='Other Applicant', phone_number='0911000001',
            amount_requested=Decimal('8000'), reason='Shop', category=self.loan.category,
            branch=self.loan.branch, collateral=self.loan.collateral, queue_approved=True,
        )
        self.building2 = Building.objects.create(
            loan_request=self.loan2, name='Other shop', city=self.building.city,
            site_gps_lat=Decimal('9.01000000'), site_gps_lon=Decimal('38.75000000'),
            site_gps_accuracy_m=Decimal('15'), site_captured_at=timezone.now(),
        )

    def set_policy(self, **values):
        row = CollateralPolicyConfig.objects.first() or CollateralPolicyConfig()
        for k, v in values.items():
            setattr(row, k, v)
        row.save()
        get_collateral_policy(refresh=True)

    def upload(self, building, data, **post):
        post = {'photo_type': 'front', 'gps_lat': '9.01', 'gps_lon': '38.75', 'gps_accuracy_m': '10', **post}
        ok, msg = save_field_visit_photo(building, post, {'image': SimpleUploadedFile('p.jpg', data, 'image/jpeg')}, self.user)
        self.assertTrue(ok, msg)
        return BuildingImage.objects.filter(building=building).latest('pk'), msg

    def flag_keys(self, loan):
        return [f['key'] for f in compute_coverage_adequacy(loan)['flags']]

    def test_same_file_on_another_loan_is_flagged_and_can_block_submit(self):
        self.set_policy(block_submit_on_reused_photos=True)
        data = _picture(1)
        first, _ = self.upload(self.building, data)
        self.assertEqual(first.reuse_matches, [])
        self.assertEqual(len(first.image_sha256), 64)
        second, msg = self.upload(self.building2, data)
        self.assertEqual(second.reuse_matches[0]['loan_code'], 'LR-GOV-001')
        self.assertEqual(second.reuse_matches[0]['match'], 'same file')
        self.assertIn('matches one already on loan LR-GOV-001', msg)
        cov = compute_coverage_adequacy(self.loan2)
        self.assertIn('photo_reused', [f['key'] for f in cov['flags']])
        self.assertTrue(any('LR-GOV-001' in b for b in cov['blockers']))
        self.assertTrue(self.loan2.collateral_audit_logs.filter(event_type='photo_reuse_detected').exists())

    def test_resized_copy_is_caught_by_its_fingerprint(self):
        data = _picture(2)
        self.upload(self.building, data)
        copy, _ = self.upload(self.building2, _resized(data, (200, 150)))
        self.assertTrue(copy.reuse_matches)
        self.assertNotEqual(copy.reuse_matches[0]['match'], 'same file')

    def test_different_photos_and_same_loan_are_not_flagged(self):
        self.upload(self.building, _picture(3))
        other, _ = self.upload(self.building2, _picture(4))
        self.assertEqual(other.reuse_matches, [])
        again, _ = self.upload(self.building, _picture(3))  # same loan: not "reused"
        self.assertEqual(again.reuse_matches, [])

    def test_reuse_is_a_warning_by_default(self):
        data = _picture(5)
        self.upload(self.building, data)
        self.upload(self.building2, data)
        cov = compute_coverage_adequacy(self.loan2)
        self.assertIn('photo_reused', [f['key'] for f in cov['flags']])
        self.assertEqual(cov['blockers'], [])

    def test_flat_pictures_get_no_fingerprint(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new('RGB', (64, 64), 'white').save(buf, 'JPEG')
        self.assertEqual(dhash_hex(buf.getvalue()), '')

    def test_old_camera_date_is_flagged(self):
        old = (timezone.localtime() - timedelta(days=40)).strftime('%Y-%m-%dT%H:%M:%S')
        img, msg = self.upload(self.building2, _picture(6), client_exif_taken_at=old)
        self.assertEqual(img.taken_at_source, 'exif')
        self.assertGreaterEqual(photo_age_days(img), 39)
        self.assertIn('days before the visit', msg)
        self.assertIn('photo_old', self.flag_keys(self.loan2))
        self.assertEqual(compute_coverage_adequacy(self.loan2)['blockers'], [])  # warning by default

    def test_old_file_time_is_used_without_exif_and_can_block(self):
        self.set_policy(block_submit_on_old_photos=True)
        old = (timezone.now() - timedelta(days=10)).isoformat()
        img, _ = self.upload(self.building2, _picture(7), client_file_modified=old)
        self.assertEqual(img.taken_at_source, 'file')
        self.assertTrue(compute_coverage_adequacy(self.loan2)['blockers'])

    def test_fresh_photo_is_not_flagged(self):
        now = timezone.localtime().strftime('%Y-%m-%dT%H:%M:%S')
        img, msg = self.upload(self.building2, _picture(8), client_exif_taken_at=now)
        self.assertIsNone(photo_age_days(img))
        self.assertEqual(msg, 'Photo saved.')
        self.assertNotIn('photo_old', self.flag_keys(self.loan2))

    def test_backfill_command_finds_older_copies(self):
        data = _picture(9)
        a, _ = self.upload(self.building, data)
        b, _ = self.upload(self.building2, data)
        BuildingImage.objects.update(image_sha256='', image_dhash='', reuse_matches=[])
        call_command('check_collateral_photos', stdout=io.StringIO())
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual(a.reuse_matches[0]['loan_code'], 'LR-GOV-002')
        self.assertEqual(b.reuse_matches[0]['loan_code'], 'LR-GOV-001')

    def test_earlier_loan_is_flagged_too(self):
        data = _picture(10)
        first, _ = self.upload(self.building, data)
        second, _ = self.upload(self.building2, data)
        first.refresh_from_db()
        self.assertEqual(first.reuse_matches[0]['loan_code'], 'LR-GOV-002')
        self.assertEqual(first.reuse_matches[0]['image_id'], second.pk)
        self.assertIn('photo_reused', self.flag_keys(self.loan))

    def test_deleting_a_photo_clears_the_match_on_the_other_loan(self):
        data = _picture(11)
        first, _ = self.upload(self.building, data)
        second, _ = self.upload(self.building2, data)
        second.delete()
        first.refresh_from_db()
        self.assertEqual(first.reuse_matches, [])
        self.assertNotIn('photo_reused', self.flag_keys(self.loan))

    def test_hamming(self):
        self.assertEqual(hamming('0' * 16, 'f' * 16), 64)
        self.assertEqual(hamming('00000000000000ff', '000000000000000f'), 4)
