"""Fingerprint collateral photos uploaded before the reuse check existed.

Usage:
  python manage.py check_collateral_photos          # only photos without a fingerprint
  python manage.py check_collateral_photos --all    # recheck every photo

Two passes: first every photo gets its fingerprint, then each is compared with
the photos on other loans, so older uploads find each other too.
"""
from django.core.management.base import BaseCommand

from collateral.photo_integrity import IMAGE_KINDS, _model, find_reuse, loan_id_of, recheck_photo


class Command(BaseCommand):
    help = 'Fingerprint collateral photos and flag those that match a photo on another loan.'

    def add_arguments(self, parser):
        parser.add_argument('--all', action='store_true', help='Recheck photos that already have a fingerprint.')

    def handle(self, *args, **opts):
        done = 0
        for kind, label, loan_path in IMAGE_KINDS:
            qs = _model(label).objects.all()
            if not opts['all']:
                qs = qs.filter(image_sha256='')
            for img in qs.iterator():
                recheck_photo(img, loan_id_of(img), save=False, match=False)
                img.save(update_fields=['image_sha256', 'image_dhash', 'taken_at', 'taken_at_source'])
                done += 1
        flagged = 0
        for kind, label, loan_path in IMAGE_KINDS:
            for img in _model(label).objects.exclude(image_sha256='').iterator():
                matches = find_reuse(img.image_sha256, img.image_dhash, loan_id_of(img),
                                     exclude=(kind, img.pk))
                if matches != (img.reuse_matches or []):
                    img.reuse_matches = matches
                    img.save(update_fields=['reuse_matches'])
                flagged += bool(matches)
        self.stdout.write(self.style.SUCCESS(
            f'Fingerprinted {done} photo(s). {flagged} photo(s) match a photo on another loan.'
        ))
