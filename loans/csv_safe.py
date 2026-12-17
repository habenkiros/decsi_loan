"""CSV cells that are safe to open in Excel / LibreOffice.

Names and notes typed by the public (Digital Apply, consultation booking) can
start with = + - @ and would run as a formula when staff open the export.
"""
from __future__ import annotations

FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def safe_cell(value):
    if value is None:
        return ''
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def safe_row(values):
    return [safe_cell(v) for v in values]
