"""Photo checks at upload: reused photos and old photos.

* Reused: the same picture already sits on another loan. Exact copies share a
  SHA-256; resized or re-saved copies share (nearly) the same 64-bit
  difference hash, so both are compared. Matches are stored on the new photo.
* Old: the camera's own date (EXIF DateTimeOriginal, read by the browser before
  it resizes the photo, else the file time) is well before the site visit — a
  picture from the phone gallery, not taken at the visit.

Both only flag; collateral policy decides whether they block submit.
"""
from __future__ import annotations

import hashlib
import io
import logging
from datetime import timedelta
from datetime import timezone as dt_timezone
from typing import Any, Dict, List, Optional, Tuple

from django.utils import timezone

logger = logging.getLogger(__name__)

# Up to this many differing bits (of 64) counts as the same picture.
DHASH_MAX_DISTANCE = 6
# Photo kinds and how to reach their loan.
IMAGE_KINDS = (
    ('building', 'collateral.BuildingImage', 'building__loan_request'),
    ('land', 'collateral.LandValuationImage', 'land_valuation__loan_request'),
    ('other', 'collateral.OtherCollateralItemImage', 'item__loan_request'),
    ('revaluation', 'collateral.CollateralRevaluationPhoto', 'line__revaluation__loan_request'),
)


def _read(upload) -> bytes:
    f = upload
    try:
        if hasattr(f, 'open') and getattr(f, 'closed', False):
            f.open('rb')
        pos = f.tell() if hasattr(f, 'tell') else None
        if hasattr(f, 'seek'):
            f.seek(0)
        data = f.read()
        if hasattr(f, 'seek'):
            f.seek(pos or 0)
        return data or b''
    except Exception:
        logger.debug('could not read photo for fingerprint', exc_info=True)
        return b''


def dhash_hex(data: bytes) -> str:
    """64-bit difference hash as 16 hex characters; '' for unreadable or blank pictures."""
    try:
        from PIL import Image, ImageOps, ImageStat
    except ImportError:
        return ''
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im).convert('L')
            if ImageStat.Stat(im).stddev[0] < 4:  # nearly one colour: no useful fingerprint
                return ''
            small = im.resize((9, 8), Image.LANCZOS)
            px = list(small.getdata())
    except Exception:
        return ''
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return f'{bits:016x}'


def fingerprint(upload) -> Tuple[str, str]:
    data = _read(upload)
    if not data:
        return '', ''
    return hashlib.sha256(data).hexdigest(), dhash_hex(data)


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count('1')


def _model(label):
    from django.apps import apps
    return apps.get_model(label)


def find_reuse(sha: str, dhash: str, loan_request_id, *, exclude: Optional[Tuple[str, int]] = None) -> List[Dict[str, Any]]:
    """Photos on other loans that are the same file or look the same."""
    from loans.models import LoanRequest

    matches: List[Dict[str, Any]] = []
    for kind, label, loan_path in IMAGE_KINDS:
        qs = _model(label).objects.exclude(**{f'{loan_path}_id': loan_request_id})
        if exclude and exclude[0] == kind:
            qs = qs.exclude(pk=exclude[1])
        found = {}
        if sha:
            for pk, loan_id in qs.filter(image_sha256=sha).values_list('pk', f'{loan_path}_id')[:20]:
                found[pk] = (loan_id, 0, 'same file')
        if dhash:
            for pk, loan_id, other in qs.exclude(image_dhash='').values_list('pk', f'{loan_path}_id', 'image_dhash').iterator():
                if pk in found:
                    continue
                d = hamming(dhash, other)
                if d <= DHASH_MAX_DISTANCE:
                    found[pk] = (loan_id, d, 'same picture' if d == 0 else 'looks the same')
        for pk, (loan_id, d, how) in found.items():
            matches.append({'kind': kind, 'image_id': pk, 'loan_request_id': loan_id, 'distance': d, 'match': how})
    if matches:
        codes = dict(LoanRequest.objects.filter(pk__in={m['loan_request_id'] for m in matches})
                     .values_list('pk', 'loan_request_id'))
        for m in matches:
            m['loan_code'] = codes.get(m['loan_request_id']) or str(m['loan_request_id'])
    matches.sort(key=lambda m: (m['distance'], m['loan_code']))
    return matches[:10]


def loan_id_of(img):
    """Loan request id of any collateral photo."""
    line = getattr(img, 'line', None)
    if line is not None:
        return line.revaluation.loan_request_id
    parent = getattr(img, 'building', None) or getattr(img, 'land_valuation', None) or getattr(img, 'item', None)
    return getattr(parent, 'loan_request_id', None)


def _parse_client_time(raw: str):
    from django.utils.dateparse import parse_datetime

    raw = (raw or '').strip()
    if not raw:
        return None
    try:
        when = parse_datetime(raw.replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if timezone.is_naive(when):
        when = timezone.make_aware(when, timezone.get_current_timezone())
    if when > timezone.now() + timedelta(days=1) or when.year < 2000:
        return None
    return when


def server_exif_taken_at(data: bytes):
    """EXIF DateTimeOriginal from the file itself (only when it still carries EXIF)."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            exif = im.getexif()
            raw = exif.get_ifd(0x8769).get(36867) if hasattr(exif, 'get_ifd') else None
            raw = raw or exif.get(306)
    except Exception:
        return None
    if not raw:
        return None
    try:
        from datetime import datetime
        when = datetime.strptime(str(raw).strip()[:19], '%Y:%m:%d %H:%M:%S')
    except ValueError:
        return None
    return _parse_client_time(when.isoformat())


def photo_taken_at(post, data: bytes):
    """(when, source): EXIF date (browser read, then file), else the file's own time."""
    post = post or {}
    when = _parse_client_time(post.get('client_exif_taken_at') or '')
    if when:
        return when, 'exif'
    when = server_exif_taken_at(data) if data else None
    if when:
        return when, 'exif'
    when = _parse_client_time(post.get('client_file_modified') or '')
    if when:
        return when, 'file'
    return None, ''


def apply_photo_checks(img, upload, post, loan_request_id) -> List[str]:
    """Fill fingerprint, camera date and reuse matches on an unsaved photo. Returns warnings."""
    data = _read(upload)
    img.image_sha256 = hashlib.sha256(data).hexdigest() if data else ''
    img.image_dhash = dhash_hex(data) if data else ''
    img.taken_at, img.taken_at_source = photo_taken_at(post, data)
    img.reuse_matches = find_reuse(img.image_sha256, img.image_dhash, loan_request_id)
    warnings = []
    if img.reuse_matches:
        m = img.reuse_matches[0]
        warnings.append(f'this photo matches one already on loan {m["loan_code"]}')
    age = photo_age_days(img)
    from collateral.policy import get_collateral_policy
    if age is not None and age > get_collateral_policy().photo_max_age_days:
        warnings.append(f'the camera took this photo {age} days before the visit')
    return warnings


def visit_reference_time(img):
    """When the visit happened: the site GPS time of the parent, else the upload time."""
    parent = getattr(img, 'building', None) or getattr(img, 'land_valuation', None) or getattr(img, 'item', None)
    ref = getattr(parent, 'site_captured_at', None) if parent is not None else None
    return ref or getattr(img, 'uploaded_at', None) or timezone.now()


def photo_age_days(img) -> Optional[int]:
    """Whole days between the camera's date and the visit; None when unknown or not older."""
    taken = getattr(img, 'taken_at', None)
    if not taken:
        return None
    delta = visit_reference_time(img) - taken
    days = int(delta.total_seconds() // 86400)
    return days if days > 0 else None


def recheck_photo(img, loan_request_id, *, save=True, match=True) -> None:
    """Fingerprint an already stored photo (backfill) and look for matches."""
    if not img.image:
        return
    try:
        img.image.open('rb')
        data = img.image.read()
        img.image.close()
    except Exception:
        return
    img.image_sha256 = hashlib.sha256(data).hexdigest()
    img.image_dhash = dhash_hex(data)
    if not img.taken_at:
        when = server_exif_taken_at(data)
        if when:
            img.taken_at, img.taken_at_source = when, 'exif'
    kind = KIND_OF_MODEL[type(img).__name__]
    if match:
        img.reuse_matches = find_reuse(img.image_sha256, img.image_dhash, loan_request_id, exclude=(kind, img.pk))
    if save:
        img.save(update_fields=['image_sha256', 'image_dhash', 'taken_at', 'taken_at_source', 'reuse_matches'])


KIND_OF_MODEL = {
    'BuildingImage': 'building', 'LandValuationImage': 'land', 'OtherCollateralItemImage': 'other',
    'CollateralRevaluationPhoto': 'revaluation',
}


def _label_for(kind):
    return next(label for k, label, _ in IMAGE_KINDS if k == kind)


def link_matches_back(img) -> int:
    """Put the new photo on each earlier photo it matches, so both loans show the flag.

    Returns how many earlier photos were updated.
    """
    from loans.models import LoanRequest

    matches = img.reuse_matches or []
    if not matches or not img.pk:
        return 0
    kind = KIND_OF_MODEL[type(img).__name__]
    loan_id = loan_id_of(img)
    code = LoanRequest.objects.filter(pk=loan_id).values_list('loan_request_id', flat=True).first() or str(loan_id)
    updated = 0
    for m in matches:
        other = _model(_label_for(m['kind'])).objects.filter(pk=m['image_id']).first()
        if other is None:
            continue
        existing = [x for x in (other.reuse_matches or [])
                    if not (x.get('kind') == kind and x.get('image_id') == img.pk)]
        existing.append({'kind': kind, 'image_id': img.pk, 'loan_request_id': loan_id, 'loan_code': code,
                         'distance': m['distance'], 'match': m['match']})
        existing.sort(key=lambda x: (x.get('distance', 0), x.get('loan_code', '')))
        other.reuse_matches = existing[:10]
        other.save(update_fields=['reuse_matches'])
        updated += 1
    return updated


def forget_photo(kind: str, pk: int) -> None:
    """A photo was deleted: drop it from the matches of the photos it matched."""
    for k, label, _ in IMAGE_KINDS:
        model = _model(label)
        # JSON containment is not portable across databases; the matches lists are short.
        for other in model.objects.exclude(reuse_matches=[]).only('pk', 'reuse_matches').iterator():
            kept = [x for x in other.reuse_matches if not (x.get('kind') == kind and x.get('image_id') == pk)]
            if len(kept) != len(other.reuse_matches):
                other.reuse_matches = kept
                other.save(update_fields=['reuse_matches'])


def _on_photo_deleted(sender, instance, **kwargs):
    kind = KIND_OF_MODEL.get(sender.__name__)
    if kind and instance.pk:
        try:
            forget_photo(kind, instance.pk)
        except Exception:
            logger.warning('could not clear reuse matches for deleted photo', exc_info=True)


def connect_signals():
    from django.db.models.signals import post_delete

    for _, label, _ in IMAGE_KINDS:
        post_delete.connect(_on_photo_deleted, sender=_model(label), dispatch_uid=f'photo_reuse_forget_{label}')
