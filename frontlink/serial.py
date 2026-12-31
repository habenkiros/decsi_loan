"""JSON-safe values for the link (Decimal, dates and UUIDs travel as strings)."""

from __future__ import annotations

import datetime
import decimal
import hashlib
import uuid
from typing import Any, Iterable

from django.utils.dateparse import parse_date, parse_datetime


def jsonable(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value


def fields_of(obj, names: Iterable[str]) -> dict:
    return {name: jsonable(getattr(obj, name)) for name in names}


def to_decimal(value):
    if value in (None, ''):
        return None
    return decimal.Decimal(str(value))


def to_datetime(value):
    if not value:
        return None
    if isinstance(value, datetime.datetime):
        return value
    return parse_datetime(str(value))


def to_date(value):
    if not value:
        return None
    return parse_date(str(value)[:10])


def sha256_of(field_file) -> tuple:
    """(hex digest, size) of a stored file, or ('', 0) when missing."""
    if not field_file or not getattr(field_file, 'name', ''):
        return '', 0
    digest = hashlib.sha256()
    size = 0
    try:
        field_file.open('rb')
        try:
            for chunk in field_file.chunks():
                digest.update(chunk)
                size += len(chunk)
        finally:
            field_file.close()
    except (FileNotFoundError, OSError, ValueError):
        return '', 0
    return digest.hexdigest(), size
