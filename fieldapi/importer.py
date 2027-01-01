"""
Core: import one field capture into CreditNexa.

Rules
  * The phone must still be valid and its owner may still edit this loan's
    collateral, which must not be submitted (locked). Otherwise: refused.
  * Blanks fill in automatically: site GPS when none is recorded, empty detail
    fields, every photo (through the Hub's own photo checks: GPS attestation,
    photo location/date, reuse across loans).
  * Real differences never overwrite: a detail that differs, or a site GPS more
    than FIELD_GPS_REVIEW_M (30 m) from the recorded one, waits in FieldReview
    for the engineer / officer to accept or keep.
  * Bill of quantities (buildings): a line CreditNexa does not have yet is added,
    priced from the catalog for the building's woreda (the phone never sets prices);
    a quantity that differs from CreditNexa's, or a removal, waits for review.
    A building with no woreda takes the one picked on the phone.

Returns the link's outcome tuple (ok, permanent, result, error);
result = {'status': 'imported' | 'review', 'detail': ...}.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Callable, Dict, List, Optional

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from fieldapi.models import CaptureImport, FieldDevice, FieldReview
from fieldapi.spec import DETAIL_FIELDS, VALUE_FIELDS, image_model, subject_model
from frontlink.serial import jsonable, to_datetime

logger = logging.getLogger(__name__)

Outcome = tuple


class Transient(Exception):
    pass


class Refused(Exception):
    pass


def gps_review_metres() -> float:
    return float(getattr(settings, 'FIELD_GPS_REVIEW_M', 30) or 30)


def _truthy(v) -> bool:
    return str(v or '').strip().lower() in ('1', 'true', 'on', 'yes')


def subject_label(kind, obj) -> str:
    if kind == 'land':
        return 'Land'
    return getattr(obj, 'name', '') or f'{kind.title()} {obj.pk}'


# --------------------------------------------------------------------------- entry points

def process_activation(payload: Dict[str, Any]) -> None:
    device = FieldDevice.objects.filter(pk=payload.get('device_id')).first()
    if device is None or device.status != FieldDevice.ST_PENDING:
        return
    device.status = FieldDevice.ST_ACTIVE
    device.activated_at = to_datetime(payload.get('at')) or timezone.now()
    device.save(update_fields=['status', 'activated_at'])
    from fieldapi.devices import publish_devices
    from fieldapi.worklist import publish_for

    publish_devices()
    publish_for(device.user)


def process_capture(item: Dict[str, Any], fetch: Callable[[str, str], bytes]) -> Outcome:
    p = item.get('payload') or {}
    if p.get('missing'):
        return False, True, {}, 'The capture is no longer on the front.'
    capture_id = p.get('id')
    done = CaptureImport.objects.filter(capture_id=capture_id).first()
    if done is not None:
        return _outcome_of(done)
    try:
        return _import(item, p, fetch)
    except Transient as exc:
        return False, False, {}, str(exc)
    except Refused as exc:
        _record(p, None, None, outcome='refused', detail=str(exc))
        return False, True, {}, str(exc)
    except Exception as exc:  # retried later
        logger.exception('Field capture %s failed', capture_id)
        return False, False, {}, f'{type(exc).__name__}: {exc}'


def _outcome_of(row: CaptureImport) -> Outcome:
    if row.outcome == 'refused':
        return False, True, {}, row.detail
    return True, False, {'status': row.outcome, 'detail': row.detail}, ''


def _record(p, device, loan, *, outcome, detail, applied=None, photo_id=None):
    return CaptureImport.objects.create(
        capture_id=p.get('id'), device=device, user=device.user if device else None, loan_request=loan,
        kind=(p.get('kind') or '')[:10], subject_kind=(p.get('subject_kind') or '')[:10],
        subject_id=p.get('subject_id') or None, outcome=outcome, detail=(detail or '')[:500],
        applied=applied or [], photo_id=photo_id,
    )


# --------------------------------------------------------------------------- checks

def _device_and_user(p):
    device = FieldDevice.objects.select_related('user').filter(pk=p.get('device_id')).first()
    if device is None:
        raise Refused('This phone is not known to CreditNexa.')
    if device.status == FieldDevice.ST_REVOKED:
        raise Refused('This phone was revoked; its captures are not accepted.')
    if not device.user.is_active:
        raise Refused('The phone’s owner is no longer active in CreditNexa.')
    if int(p.get('user_ref') or 0) != device.user_id:
        raise Refused('Capture does not belong to this phone’s owner.')
    return device, device.user


def _loan_and_subject(p, user):
    from collateral.governance import collateral_is_locked
    from collateral.views import _collateral_eligible_loans, _user_can_edit_loan_collateral

    loan = _collateral_eligible_loans(user).filter(pk=p.get('loan_id')).first()
    if loan is None or not _user_can_edit_loan_collateral(user, loan):
        raise Refused('You can no longer change this loan’s collateral (reassigned or not eligible).')
    if collateral_is_locked(loan):
        raise Refused('This loan’s collateral is already submitted; field data is no longer accepted.')
    kind = p.get('subject_kind')
    if kind not in DETAIL_FIELDS:
        raise Refused('Unknown collateral kind.')
    model = subject_model(kind)
    subject = model.objects.select_for_update().filter(pk=p.get('subject_id'), loan_request=loan).first()
    if subject is None:
        raise Refused('This collateral item no longer exists on the loan.')
    return loan, kind, subject


# --------------------------------------------------------------------------- import

def _import(item, p, fetch) -> Outcome:
    device, user = _device_and_user(p)
    photo_bytes = None
    if p.get('kind') == 'photo':
        # Download outside the transaction; damage means "send again", not refusal.
        entry = (p.get('files') or [None])[0]
        if not entry:
            raise Refused('The photo is missing.')
        photo_bytes = fetch(item['id'], entry['key'])
        if hashlib.sha256(photo_bytes).hexdigest() != entry.get('sha256'):
            raise Transient('The photo arrived damaged (checksum differs); trying again.')
    with transaction.atomic():
        loan, kind, subject = _loan_and_subject(p, user)
        handler = {'site': _site, 'details': _details, 'photo': _photo, 'note': _note,
                   'boq': _boq, 'value': _value}.get(p.get('kind'))
        if handler is None:
            raise Refused('Unknown capture kind.')
        status, detail, applied, reviews, photo_id = handler(p, kind, subject, user, photo_bytes)
        for review in reviews:
            review.loan_request = loan
            review.subject_kind = kind
            review.subject_id = subject.pk
            review.subject_label = subject_label(kind, subject)[:200]
            review.capture_id = p['id']
            review.captured_by = user
            review.captured_at = to_datetime(p.get('captured_at'))
            review.save()
        from collateral.governance import log_collateral_event

        log_collateral_event(
            loan, 'field_app_capture', user=user, subject_type=type(subject).__name__, subject_id=subject.pk,
            payload={'capture': str(p['id']), 'kind': p.get('kind'), 'device': str(device.pk),
                     'applied': applied, 'review': [r.field for r in reviews if not r.is_note],
                     'captured_at': p.get('captured_at')},
        )
        _record(p, device, loan, outcome=status, detail=detail, applied=applied, photo_id=photo_id)
    # After the import is saved: tell the reviewers, refresh the phone's list.
    if reviews:
        _notify_reviewers(loan, user, reviews)
    _refresh_list(user)
    return True, False, {'status': status, 'detail': detail}, ''


def _refresh_list(user):
    try:
        from fieldapi.worklist import publish_for

        publish_for(user)
    except Exception:
        logger.exception('Field visit list refresh failed for user %s', user.pk)


# --------------------------------------------------------------------------- kinds

def _site_post(fields, captured_at) -> Dict[str, str]:
    return {
        'site_gps_lat': str(fields.get('lat') or ''), 'site_gps_lon': str(fields.get('lon') or ''),
        'site_gps_accuracy_m': '' if fields.get('accuracy_m') in (None, '') else str(fields.get('accuracy_m')),
        'site_gps_source': 'device',
        'site_gps_weak_ack': '1' if _truthy(fields.get('weak_ack')) else '',
        'site_gps_attestation_note': str(fields.get('attestation_note') or '')[:1000],
        'client_captured_at': captured_at or '',
    }


def _check_weak_site(post):
    from collateral.governance import gps_is_weak
    from collateral.policy import get_collateral_policy

    acc = post['site_gps_accuracy_m']
    if not gps_is_weak(acc or None):
        return
    if not post['site_gps_weak_ack']:
        threshold = get_collateral_policy().gps_accuracy_weak_threshold_m
        raise Refused(f'GPS accuracy is weak (over {threshold} m or unknown): confirm and explain how the '
                      'location was checked, then send again.')
    if len(post['site_gps_attestation_note'].strip()) < 10:
        raise Refused('Explain how the weak GPS location was checked (at least 10 characters).')


def _site(p, kind, subject, user, _photo):
    from collateral.field_utils import apply_site_gps_to_instance
    from collateral.map_utils import haversine_m

    post = _site_post(p.get('fields') or {}, p.get('captured_at'))
    _check_weak_site(post)
    if subject.site_gps_lat is None or subject.site_gps_lon is None:
        ok, err = apply_site_gps_to_instance(subject, post, user=user)
        if err or not ok:
            raise Refused(err or 'Site GPS could not be saved.')
        return 'imported', 'Site GPS recorded.', ['site_gps'], [], None
    dist = haversine_m(float(subject.site_gps_lat), float(subject.site_gps_lon),
                       float(post['site_gps_lat']), float(post['site_gps_lon']))
    if dist is not None and dist <= gps_review_metres():
        return 'imported', f'Matches the recorded site ({dist:.0f} m away).', [], [], None
    review = FieldReview(
        field='site_gps', label='Site GPS',
        current_value=f'{subject.site_gps_lat}, {subject.site_gps_lon}',
        proposed_value=(f'{post["site_gps_lat"]}, {post["site_gps_lon"]}'
                        + (f' ({dist:.0f} m from the recorded site)' if dist is not None else '')),
        proposed={'post': post},
    )
    return 'review', f'Site GPS is {dist:.0f} m from the recorded one: waiting for review.', [], [review], None


def clean_detail(subject, name, raw):
    """Model-field validation; returns the Python value or raises Refused."""
    f = type(subject)._meta.get_field(name)
    try:
        value = f.clean(raw, subject)
    except ValidationError as exc:
        raise Refused(f'{f.verbose_name}: {"; ".join(exc.messages)}')
    return f, value


def _same(a, b) -> bool:
    if isinstance(a, str) or isinstance(b, str):
        return str(a or '').strip().lower() == str(b or '').strip().lower()
    return a == b


def _display(f, value) -> str:
    if value in (None, ''):
        return '—'
    if f.choices:
        return str(dict(f.flatchoices).get(value, value))
    return str(value)


def _details(p, kind, subject, user, _photo):
    applied: List[str] = []
    reviews: List[FieldReview] = []
    for name, raw in (p.get('fields') or {}).items():
        if name not in DETAIL_FIELDS[kind] or raw in (None, ''):
            continue
        f, value = clean_detail(subject, name, raw)
        current = getattr(subject, name)
        if current in (None, ''):
            setattr(subject, name, value)
            applied.append(name)
        elif not _same(current, value):
            reviews.append(FieldReview(
                field=name, label=str(f.verbose_name).capitalize()[:80],
                current_value=_display(f, current), proposed_value=_display(f, value),
                proposed={'value': jsonable(value)},
            ))
    if applied:
        subject.save()
        after_detail_change(kind, subject, user)
    parts = []
    if applied:
        parts.append(f'{len(applied)} filled in')
    if reviews:
        parts.append(f'{len(reviews)} differ from CreditNexa and wait for review')
    if not parts:
        parts.append('Same as CreditNexa already')
    return ('review' if reviews else 'imported'), '; '.join(parts) + '.', applied, reviews, None


def after_detail_change(kind, subject, user, reason: str = ''):
    """Keep the valuation method record in step, as the Hub's own forms do."""
    if kind == 'land':
        from collateral.valuation_method import record_land, suggest_land_price

        record_land(subject, user=user, suggestion=suggest_land_price(subject.loan_request),
                    override_reason=f'Field app: {reason}' if reason else 'Field app')
    elif kind == 'other':
        from collateral.valuation_method import record_movable

        record_movable(subject, user=user)


def _photo(p, kind, subject, user, photo_bytes):
    from collateral.field_utils import save_field_visit_photo, save_land_field_photo, save_other_field_photo

    fields = p.get('fields') or {}
    marker = f'field:{p["id"]}'
    model = image_model(kind)
    fk = {'building': 'building', 'land': 'land_valuation', 'other': 'item'}[kind]
    existing = model.objects.filter(**{fk: subject, 'caption__contains': marker}).first()
    if existing is not None:
        return 'imported', 'Photo already in CreditNexa.', ['photo'], [], existing.pk
    caption = (str(fields.get('caption') or '').strip()[:200] + f' {marker}').strip()
    post = {
        'photo_type': str(fields.get('photo_type') or 'other'),
        'caption': caption[:255],
        'gps_lat': '' if fields.get('lat') in (None, '') else str(fields.get('lat')),
        'gps_lon': '' if fields.get('lon') in (None, '') else str(fields.get('lon')),
        'gps_accuracy_m': '' if fields.get('accuracy_m') in (None, '') else str(fields.get('accuracy_m')),
        'gps_weak_ack': '1' if _truthy(fields.get('weak_ack')) else '',
        'gps_attestation_note': str(fields.get('attestation_note') or '')[:1000],
        'client_captured_at': p.get('captured_at') or '',
        'offline_capture': '1',
    }
    name = (p.get('photo_name') or 'photo.jpg')[:100]
    upload = SimpleUploadedFile(name, photo_bytes, content_type=_content_type(photo_bytes))
    save = {'building': save_field_visit_photo, 'land': save_land_field_photo,
            'other': save_other_field_photo}[kind]
    ok, msg = save(subject, post, {'image': upload}, user)
    if not ok:
        raise Refused(msg or 'The photo was not accepted.')
    img = model.objects.filter(**{fk: subject, 'caption__contains': marker}).order_by('-pk').first()
    return 'imported', msg or 'Photo added.', ['photo'], [], img.pk if img else None


def _content_type(raw: bytes) -> str:
    if raw.startswith(b'\x89PNG'):
        return 'image/png'
    if raw[:4] == b'RIFF':
        return 'image/webp'
    if raw[4:8] == b'ftyp':
        return 'image/heic'
    return 'image/jpeg'


def boq_line_label(key) -> str:
    """'Structure → Columns → RC column C25 (m³)' for a catalog key."""
    from collateral.models import SubSubWork, SubWork

    kind, _, pk = str(key).partition(':')
    obj = (SubSubWork if kind == 'sub_sub_work' else SubWork).objects.filter(pk=pk).first() if pk.isdigit() else None
    if obj is None:
        return str(key)
    parts = [obj.name]
    parent = getattr(obj, 'sub_work', None) or getattr(obj, 'main_work', None)
    while parent is not None:
        parts.insert(0, parent.name)
        parent = getattr(parent, 'sub_work', None) or getattr(parent, 'main_work', None)
    measure = getattr(obj, 'unit_measure', '') or ''
    return ' → '.join(parts) + (f' ({measure})' if measure else '')


def _boq_work(key):
    from collateral.models import SubSubWork, SubWork

    kind, _, pk = str(key).partition(':')
    if not pk.isdigit():
        return None, None
    if kind == 'sub_sub_work':
        return None, SubSubWork.objects.filter(pk=int(pk)).first()
    if kind == 'sub_work':
        return SubWork.objects.filter(pk=int(pk)).first(), None
    return None, None


def boq_rows_by_key(building):
    from collateral.models import BuildingValuation

    out = {}
    for row in BuildingValuation.objects.filter(building=building):
        if row.sub_sub_work_id:
            out[f'sub_sub_work:{row.sub_sub_work_id}'] = row
        elif row.sub_work_id:
            out[f'sub_work:{row.sub_work_id}'] = row
    return out


def set_boq_line(building, key, qty, user) -> None:
    """Add, change or (qty 0) remove one BOQ line, priced from the catalog. Raises Refused."""
    from collateral.field_utils import get_unit_price_for_building
    from collateral.models import BuildingValuation

    existing = boq_rows_by_key(building).get(key)
    if qty <= 0:
        if existing is not None:
            existing.delete()
        return
    sub_work, sub_sub_work = _boq_work(key)
    if sub_work is None and sub_sub_work is None:
        raise Refused(f'{key}: this work item no longer exists.')
    unit_price = get_unit_price_for_building(building, sub_work=sub_work, sub_sub_work=sub_sub_work)
    if unit_price is None:
        raise Refused(f'{boq_line_label(key)}: no unit price for this woreda in CreditNexa.')
    row = existing or BuildingValuation(building=building, sub_work=sub_work, sub_sub_work=sub_sub_work)
    row.quantity = qty
    row.unit_price = unit_price
    row.quantity_entered_by = user
    row.save()


def _boq_qty(raw):
    from decimal import Decimal, InvalidOperation

    try:
        qty = Decimal(str(raw)).quantize(Decimal('0.0001'))
    except (InvalidOperation, TypeError, ValueError):
        raise Refused('Quantities must be numbers.')
    if qty < 0:
        raise Refused('Quantities cannot be negative.')
    return qty


def _plain(d) -> str:
    """12.5000 → '12.5', 100 → '100'."""
    return format(d.normalize(), 'f') if d else '0'


def _boq(p, kind, subject, user, _photo):
    from collateral.field_utils import apply_building_city
    from collateral.governance import log_collateral_event

    if kind != 'building':
        raise Refused('A bill of quantities is for buildings only.')
    fields = p.get('fields') or {}
    city = fields.get('city')
    applied: List[str] = []
    if not subject.city_id:
        if city in (None, ''):
            raise Refused('Pick the woreda first: unit prices depend on it.')
        if not apply_building_city(subject, city):
            raise Refused('That woreda is not in CreditNexa.')
        applied.append('city')
    elif city not in (None, '') and str(city) != str(subject.city_id):
        raise Refused(f'The woreda of this building is now {subject.city.name} in CreditNexa: '
                      'refresh the list and enter the quantities again.')
    existing = boq_rows_by_key(subject)
    reviews: List[FieldReview] = []
    added = 0
    for key, raw in (fields.get('lines') or {}).items():
        qty = _boq_qty(raw)
        row = existing.get(key)
        if row is None:
            if qty > 0:
                set_boq_line(subject, key, qty, user)
                added += 1
            continue
        if row.quantity == qty:
            continue
        reviews.append(FieldReview(
            field=f'boq:{key}'[:40], label=('BOQ · ' + boq_line_label(key))[:80],
            current_value=_plain(row.quantity), proposed_value=_plain(qty) if qty > 0 else 'Remove line',
            proposed={'key': key, 'quantity': _plain(qty)},
        ))
    if added:
        applied.append(f'boq:{added}')
        log_collateral_event(subject.loan_request, 'boq_saved', user=user, subject_type='Building',
                             subject_id=subject.pk, payload={'rows_saved': added, 'source': 'field_app'})
    parts = []
    if 'city' in applied:
        parts.append(f'woreda set to {subject.city.name}')
    if added:
        parts.append(f'{added} BOQ line(s) added')
    if reviews:
        parts.append(f'{len(reviews)} quantity(ies) differ from CreditNexa and wait for review')
    if not parts:
        parts.append('Same as CreditNexa already')
    text = '; '.join(parts) + '.'
    return ('review' if reviews else 'imported'), text[0].upper() + text[1:], applied, reviews, None


def _check_land_price(subject, price, reason) -> None:
    """The Hub's own rule: a price per m² far from the suggested one needs a reason."""
    from collateral.valuation_method import override_needed, suggest_land_price

    suggested = suggest_land_price(subject.loan_request).get('value')
    if override_needed(suggested, price) and len(reason) < 5:
        raise Refused(f'The price per m² differs from the suggested {suggested:,.2f} ETB by more than policy '
                      'allows: say why and send it again.')


def _value(p, kind, subject, user, _photo):
    if kind not in VALUE_FIELDS:
        raise Refused('Buildings get their value from the bill of quantities.')
    fields = p.get('fields') or {}
    reason = str(fields.get('reason') or '').strip()[:300]
    applied: List[str] = []
    reviews: List[FieldReview] = []
    for name in VALUE_FIELDS[kind]:
        raw = fields.get(name)
        if raw in (None, ''):
            continue
        f, value = clean_detail(subject, name, raw)
        if name == 'unit_price_per_sqm':
            _check_land_price(subject, value, reason)
        current = getattr(subject, name)
        # A movable item starts at 0: that is "not valued yet", not a value to protect.
        if current in (None, '') or (name == 'estimated_value' and not current):
            setattr(subject, name, value)
            applied.append(name)
        elif current != value:
            show = (lambda v: _plain(v)) if name == 'land_size_sqm' else (lambda v: f'{v:,.2f}')
            shown = show(value)
            if reason and name == 'unit_price_per_sqm':
                shown = f'{shown} (reason: {reason})'
            reviews.append(FieldReview(
                field=name, label=('Value · ' + str(f.verbose_name).capitalize())[:80],
                current_value=show(current), proposed_value=shown,
                proposed={'value': jsonable(value), 'reason': reason},
            ))
    if applied:
        subject.save()
        after_detail_change(kind, subject, user, reason=reason)
    parts = []
    if applied:
        total = subject.total_value if kind == 'land' else subject.estimated_value
        parts.append(f'value set ({total:,.2f} ETB)' if total else f'{len(applied)} filled in')
    if reviews:
        parts.append(f'{len(reviews)} differ from CreditNexa and wait for review')
    if not parts:
        parts.append('Same as CreditNexa already')
    text = '; '.join(parts) + '.'
    return ('review' if reviews else 'imported'), text[0].upper() + text[1:], applied, reviews, None


def _note(p, kind, subject, user, _photo):
    text = str((p.get('fields') or {}).get('text') or '').strip()[:4000]
    if not text:
        raise Refused('A note needs text.')
    review = FieldReview(field='note', label='Field note', proposed_value=text)
    return 'imported', 'Note added for the engineer.', [], [review], None


# --------------------------------------------------------------------------- notices

def reviewers(loan) -> list:
    """Who hears about field data waiting: the loan's officer and engineer (and the branch manager)."""
    from collateral.views import _user_can_edit_loan_collateral
    from django.contrib.auth import get_user_model

    User = get_user_model()
    ids = {loan.assigned_loan_officer_id, getattr(loan, 'assigned_engineer_id', None)}
    people = [u for u in User.objects.filter(pk__in=[i for i in ids if i], is_active=True)
              if _user_can_edit_loan_collateral(u, loan)]
    if not people:
        people = list(User.objects.filter(role='branch_manager', branch_id=loan.branch_id, is_active=True))
    return people


def _notify_reviewers(loan, captured_by, reviews):
    from django.urls import reverse
    from loans.models import LoanNotification
    from loans.services.notifications import notify_users

    waiting = [r for r in reviews if not r.is_note]
    who = captured_by.get_full_name() or captured_by.username
    if waiting:
        title = f'Field data waiting for review – {loan.loan_request_id}'
        message = (f'{who} sent field data for {reviews[0].subject_label} that differs from CreditNexa: '
                   + ', '.join(r.label for r in waiting) + '. Accept it or keep the current values.')
    else:
        title = f'Field note – {loan.loan_request_id}'
        message = f'{who} added a field note for {reviews[0].subject_label}.'
    try:
        notify_users(reviewers(loan), loan_request=loan, kind=LoanNotification.KIND_COLLATERAL_FIELD_REVIEW,
                     title=title, message=message, url=reverse('field_hub:review', args=[loan.pk]))
    except Exception:
        logger.exception('Could not notify reviewers for loan %s', loan.pk)


# --------------------------------------------------------------------------- decisions

def decide(review: FieldReview, *, accept: bool, user) -> Optional[str]:
    """Apply a reviewer's decision. Returns an error message, or None."""
    from collateral.governance import collateral_is_locked, log_collateral_event

    with transaction.atomic():
        review = FieldReview.objects.select_for_update().get(pk=review.pk)
        if review.status != FieldReview.ST_PENDING:
            return None
        loan = review.loan_request
        if collateral_is_locked(loan):
            return 'Collateral is already submitted.'
        if review.is_note:
            review.status = FieldReview.ST_SEEN
        elif not accept:
            review.status = FieldReview.ST_KEPT
        else:
            model = subject_model(review.subject_kind)
            subject = model.objects.select_for_update().filter(pk=review.subject_id, loan_request=loan).first()
            if subject is None:
                return 'The collateral item no longer exists.'
            if review.field == 'site_gps':
                from collateral.field_utils import apply_site_gps_to_instance

                ok, err = apply_site_gps_to_instance(subject, review.proposed.get('post') or {}, user=user)
                if err or not ok:
                    return err or 'Site GPS could not be saved.'
            elif review.field.startswith('boq:'):
                try:
                    set_boq_line(subject, review.proposed.get('key'),
                                 _boq_qty(review.proposed.get('quantity')), user)
                except Refused as exc:
                    return str(exc)
                log_collateral_event(loan, 'boq_saved', user=user, subject_type='Building',
                                     subject_id=subject.pk, payload={'rows_saved': 1, 'source': 'field_review'})
            else:
                try:
                    _f, value = clean_detail(subject, review.field, review.proposed.get('value'))
                except Refused as exc:
                    return str(exc)
                setattr(subject, review.field, value)
                subject.save()
                after_detail_change(review.subject_kind, subject, user,
                                    reason=str(review.proposed.get('reason') or ''))
            review.status = FieldReview.ST_ACCEPTED
        review.decided_by = user
        review.decided_at = timezone.now()
        review.save(update_fields=['status', 'decided_by', 'decided_at'])
        log_collateral_event(
            loan, 'field_app_review', user=user, subject_type=review.subject_kind, subject_id=review.subject_id,
            payload={'field': review.field, 'decision': review.status, 'capture': str(review.capture_id),
                     'from': review.current_value[:200], 'to': review.proposed_value[:200]},
        )
    _publish_capture_status(review.capture_id)
    return None


def _publish_capture_status(capture_id):
    """Once every value of a capture is decided, tell the phone."""
    rows = list(FieldReview.objects.filter(capture_id=capture_id).exclude(field='note'))
    if not rows or any(r.status == FieldReview.ST_PENDING for r in rows):
        return
    accepted = sum(1 for r in rows if r.status == FieldReview.ST_ACCEPTED)
    kept = len(rows) - accepted
    detail = f'Reviewed: {accepted} accepted, {kept} kept as in CreditNexa.'
    CaptureImport.objects.filter(capture_id=capture_id).update(outcome='imported', detail=detail)
    from fieldapi.bridge import MSG_STATUS, publish

    publish(MSG_STATUS, {'capture_id': str(capture_id), 'status': 'imported', 'detail': detail},
            dedupe_key=f'field.status:{capture_id}')
    row = CaptureImport.objects.select_related('user').filter(capture_id=capture_id).first()
    if row is not None and row.user is not None:
        _refresh_list(row.user)
