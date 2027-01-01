"""
What a phone may capture per collateral item, taken from the Hub's own models
(names, labels, choice lists), so the app and the importer always agree.
Buildings also carry their bill of quantities: the phone enters quantities only; unit prices
always come from CreditNexa's catalog for the building's woreda.
"""

from __future__ import annotations

from typing import Any, Dict, List

from django.db import models

SUBJECT_KINDS = ('building', 'land', 'other')

# A BOQ line is a catalog work item: "sub_work:<id>" or "sub_sub_work:<id>".
BOQ_KEY_RE = r'^(sub_work|sub_sub_work):[0-9]{1,9}$'
MAX_BOQ_LINES = 500

DETAIL_FIELDS = {
    'building': ('construction_type', 'floors', 'structure_class', 'age_years', 'condition',
                 'location_grade', 'kebele_or_site', 'owner_name', 'title_or_parcel_ref'),
    'land': ('land_size_sqm', 'kebele_or_site', 'owner_name', 'title_or_parcel_ref', 'notes'),
    'other': ('plate_number', 'chassis_vin', 'year_made', 'make_model', 'odometer_or_hours',
              'condition_grade', 'kebele_or_site', 'owner_name', 'title_or_parcel_ref', 'notes'),
}


def subject_model(kind: str):
    from collateral.models import Building, LandValuation, OtherCollateralItem

    return {'building': Building, 'land': LandValuation, 'other': OtherCollateralItem}[kind]


def image_model(kind: str):
    from collateral.models import BuildingImage, LandValuationImage, OtherCollateralItemImage

    return {'building': BuildingImage, 'land': LandValuationImage, 'other': OtherCollateralItemImage}[kind]


def _field_type(f) -> str:
    if f.choices:
        return 'choice'
    if isinstance(f, (models.IntegerField,)):
        return 'integer'
    if isinstance(f, models.DecimalField):
        return 'decimal'
    if isinstance(f, models.TextField):
        return 'longtext'
    return 'text'


def field_spec(kind: str) -> List[Dict[str, Any]]:
    model = subject_model(kind)
    out = []
    for name in DETAIL_FIELDS[kind]:
        f = model._meta.get_field(name)
        row = {'name': name, 'label': str(f.verbose_name).capitalize(), 'type': _field_type(f)}
        if f.choices:
            row['choices'] = [{'value': v, 'label': str(lbl)} for v, lbl in f.choices if v != '']
        if getattr(f, 'max_length', None):
            row['max_length'] = f.max_length
        out.append(row)
    return out


def photo_types(kind: str) -> List[Dict[str, str]]:
    return [{'value': v, 'label': str(lbl)} for v, lbl in image_model(kind).PHOTO_TYPE_CHOICES]


def forms_spec() -> Dict[str, Any]:
    return {k: {'fields': field_spec(k), 'photo_types': photo_types(k)} for k in SUBJECT_KINDS}
