"""Excel template and import for Sheet 3 (cash flow analysis, MSME / Excel workbook mode).

The template is generated from the app's own line lists, so it always matches Sheet 3. Each value sheet
has a hidden code column (A), a label (B) and the value (C); item sheets have one item per row. The
import fills the Sheet 3 form with the file's values and saves it through the same form as the page,
so every check and calculation (totals, COGS, taxes, balance sheet, projection) runs as on a save.

Blank cells keep what Sheet 3 already has. Rows on an item sheet replace that sheet's items; an empty
item sheet keeps the current items.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .cashflow_buildup import EXPENSE_LINES, GROWTH_LINES
from .cashflow_projection import (
    BS_CURRENT_ASSETS, BS_CURRENT_LIABILITIES, BS_FIXED_ASSETS, BS_LONG_TERM, OTHER_SOURCES,
)
from .models import AppraisalTradeItem, LoanAppraisal

MAX_ITEMS = 200
MAX_BYTES = 2 * 1024 * 1024

ITEM_SHEETS = (
    (AppraisalTradeItem.KIND_SALE, 'Sales items', 'Products or services sold'),
    (AppraisalTradeItem.KIND_PURCHASE, 'Purchase items', 'Raw materials or goods bought'),
)
ITEM_COLUMNS = ('Description', 'Units per period', 'Unit price', 'Stock (units)')

_SETTING_CHOICES = {
    'cf_sales_period': [c for c, _l in LoanAppraisal.PERIOD_CHOICES],
    'cf_purchase_period': [c for c, _l in LoanAppraisal.PERIOD_CHOICES],
    'cf_tax_regime': [c for c, _l in LoanAppraisal.TAX_REGIME_CHOICES],
    'bs_record_type': [c for c, _l in LoanAppraisal.RECORD_TYPE_CHOICES],
}

SETTINGS = [
    ('cf_sales_period', 'Sales entered per (day / week / month)'),
    ('cf_purchase_period', 'Purchases entered per (day / week / month)'),
    ('cf_sales_cash_pct', 'Cash sales % (rest on credit)'),
    ('cf_purchase_cash_pct', 'Cash purchases % (rest on credit)'),
    ('cf_opening_inventory', 'Opening inventory (value)'),
    ('cf_wip_stock_value', 'Work in progress (value)'),
    ('cf_tax_regime', 'VAT / TOT (auto / vat / tot / none)'),
    ('cf_tot_rate_pct', 'TOT rate %'),
]


BS_ROWS = list(BS_CURRENT_ASSETS + BS_FIXED_ASSETS + BS_CURRENT_LIABILITIES + BS_LONG_TERM) + [
    ('bs_record_type', 'Balance sheet source (estimation / partial / complete / audited)'),
    ('bs_lease_value', 'Off-balance-sheet lease: value'),
    ('bs_lease_term_years', 'Off-balance-sheet lease: term (years)'),
    ('bs_lease_rate_pct', 'Off-balance-sheet lease: rate %'),
]

# (sheet title, intro, rows [(form field, label)], extra text column header or None)
VALUE_SHEETS = [
    ('Settings', 'How the items are counted, and taxes.', SETTINGS, None),
    ('Monthly expenses', 'Operating expenses per month (not cost of goods).',
     [(field, label) for _k, label, field in EXPENSE_LINES], None),
    ('Growth', 'Expected growth for the next year, with the reason (both needed).',
     [(f'growth_{key}_pct', f'{label} growth %') for key, label in GROWTH_LINES], 'Reason'),
    ('Other sources', 'Annual amounts outside the business: inflows positive, outflows negative.',
     [(f'other_{key}', label) for key, label in OTHER_SOURCES], None),
    ('Seasonality', 'Each month as % of an average month (100 = average).',
     [(f'season_{i}', f'Month {i}') for i in range(1, 13)], None),
    ('Balance sheet', 'Amounts on the application date. Equity is worked out on import.', BS_ROWS, None),
]

_HEAD = Font(bold=True, color='FFFFFF')
_FILL = PatternFill('solid', fgColor='064420')


def _decimal(value) -> Optional[Decimal]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return Decimal(str(value).replace(',', '').strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f'"{value}" is not a number')


def _current_values(form) -> Dict[str, Any]:
    """What Sheet 3 shows now, keyed like a POST of the page."""
    values = {}
    for name in form.fields:
        value = form[name].value()
        values[name] = '' if value is None else value
    return values


# --- Template -----------------------------------------------------------------------------

def build_sheet3_template(appraisal=None, basic_info=None) -> BytesIO:
    """The template, pre-filled with what Sheet 3 has when an appraisal is given."""
    from .forms import AppraisalSheet3Form

    current: Dict[str, Any] = {}
    items: Dict[str, List[AppraisalTradeItem]] = {}
    if appraisal is not None:
        current = _current_values(AppraisalSheet3Form(instance=appraisal, basic_info=basic_info))
        for kind, _t, _i in ITEM_SHEETS:
            items[kind] = list(appraisal.trade_items.filter(kind=kind).order_by('display_order', 'id'))

    wb = Workbook()
    intro = wb.active
    intro.title = 'Instructions'
    for line in (
        'DECSI Loan Hub — Sheet 3 cash flow import template',
        '',
        'Fill the sheets from the applicant\'s records or audited accounts, then upload the file on Sheet 3.',
        'Blank cells keep what Sheet 3 already has. Rows on an item sheet replace that sheet\'s items;',
        'leave an item sheet empty to keep the current items.',
        'Do not change column A (hidden codes) or rename the sheets.',
        'Amounts in birr, without currency signs. Percentages as numbers (30 for 30%).',
        'After the upload, check Sheet 3: totals, cost of goods, taxes, equity and the projection are worked out.',
    ):
        intro.append([line])
    intro['A1'].font = Font(bold=True, size=13, color='064420')
    intro.column_dimensions['A'].width = 110

    for kind, title, hint in ITEM_SHEETS:
        ws = wb.create_sheet(title)
        ws.append(list(ITEM_COLUMNS))
        for cell in ws[1]:
            cell.font, cell.fill = _HEAD, _FILL
        for it in items.get(kind, []):
            ws.append([it.description, it.quantity, it.unit_price, it.stock_units])
        for col, width in zip('ABCD', (40, 18, 16, 16)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = 'A2'
        ws['F1'] = hint + '. Units per period follow the Settings sheet (day / week / month).'

    for title, note, rows, extra in VALUE_SHEETS:
        ws = wb.create_sheet(title)
        ws.append(['code', 'Line', 'Value'] + ([extra] if extra else []))
        for cell in ws[1]:
            cell.font, cell.fill = _HEAD, _FILL
        for field, label in rows:
            row = [field, label, current.get(field, '')]
            if extra:
                row.append(current.get(field.replace('_pct', '_why'), ''))
            ws.append(row)
        ws.column_dimensions['A'].hidden = True
        ws.column_dimensions['B'].width = 62
        ws.column_dimensions['C'].width = 18
        if extra:
            ws.column_dimensions['D'].width = 60
        ws.cell(row=1, column=6, value=note).alignment = Alignment(wrap_text=False)
        for r, (field, _label) in enumerate(rows, start=2):
            choices = _SETTING_CHOICES.get(field)
            if choices:
                dv = DataValidation(type='list', formula1='"' + ','.join(choices) + '"', allow_blank=True)
                ws.add_data_validation(dv)
                dv.add(ws.cell(row=r, column=3))
        ws.freeze_panes = 'A2'

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


# --- Import -------------------------------------------------------------------------------

def read_sheet3_file(upload) -> Tuple[Dict[str, Any], Dict[str, List[Dict[str, Any]]], List[str]]:
    """Parse the uploaded template → (field values, items by kind, problems)."""
    problems: List[str] = []
    values: Dict[str, Any] = {}
    items: Dict[str, List[Dict[str, Any]]] = {}
    if getattr(upload, 'size', 0) > MAX_BYTES:
        return values, items, ['The file is larger than 2 MB.']
    try:
        wb = load_workbook(upload, data_only=True, read_only=True)
    except Exception:
        return values, items, ['This is not an Excel (.xlsx) file made from the Sheet 3 template.']

    known = {title for title, *_rest in VALUE_SHEETS} | {title for _k, title, _h in ITEM_SHEETS}
    if not known & set(wb.sheetnames):
        return values, items, ['No Sheet 3 template sheets found. Download the template and fill that.']

    text_fields = {'cf_sales_period', 'cf_purchase_period', 'cf_tax_regime', 'bs_record_type'}
    for title, _note, rows, extra in VALUE_SHEETS:
        if title not in wb.sheetnames:
            continue
        allowed = {field for field, _l in rows}
        for n, row in enumerate(wb[title].iter_rows(min_row=2, values_only=True), start=2):
            if not row or not row[0]:
                continue
            code = str(row[0]).strip()
            if code not in allowed:
                continue
            raw = row[2] if len(row) > 2 else None
            if code in text_fields:
                if raw not in (None, ''):
                    value = str(raw).strip().lower()
                    if value not in _SETTING_CHOICES[code]:
                        problems.append(
                            f'{title} row {n}: "{raw}" is not one of {", ".join(_SETTING_CHOICES[code])}.'
                        )
                    else:
                        values[code] = value
            else:
                try:
                    number = _decimal(raw)
                except ValueError as exc:
                    problems.append(f'{title} row {n}: {exc}.')
                    number = None
                if number is not None:
                    values[code] = number
            if extra and len(row) > 3 and row[3] not in (None, ''):
                values[code.replace('_pct', '_why')] = str(row[3]).strip()[:500]

    for kind, title, _hint in ITEM_SHEETS:
        if title not in wb.sheetnames:
            continue
        rows = []
        for n, row in enumerate(wb[title].iter_rows(min_row=2, max_col=4, values_only=True), start=2):
            row = list(row or ()) + [None] * 4
            desc, qty, price, stock = row[:4]
            if all(v in (None, '') for v in (desc, qty, price, stock)):
                continue
            try:
                parsed = {
                    'description': str(desc or '').strip()[:255],
                    'quantity': _decimal(qty), 'unit_price': _decimal(price), 'stock_units': _decimal(stock),
                }
            except ValueError as exc:
                problems.append(f'{title} row {n}: {exc}.')
                continue
            rows.append(parsed)
        if len(rows) > MAX_ITEMS:
            problems.append(f'{title}: more than {MAX_ITEMS} rows.')
            rows = rows[:MAX_ITEMS]
        if rows:
            items[kind] = rows
    wb.close()
    return values, items, problems


def _formset_data(prefix: str, existing: List[AppraisalTradeItem], new_rows: Optional[List[Dict[str, Any]]]):
    """POST data for one item table: keep the existing items, or delete them and add the new rows."""
    data = {}
    rows = []
    for item in existing:
        rows.append({
            'id': item.pk, 'description': item.description, 'quantity': item.quantity,
            'unit_price': item.unit_price, 'stock_units': item.stock_units,
            'display_order': item.display_order, 'DELETE': new_rows is not None,
        })
    for order, row in enumerate(new_rows or []):
        rows.append({**row, 'display_order': order})
    for i, row in enumerate(rows):
        for key, value in row.items():
            if key == 'DELETE':
                if value:
                    data[f'{prefix}-{i}-DELETE'] = 'on'
                continue
            data[f'{prefix}-{i}-{key}'] = '' if value is None else str(value)
    data.update({
        f'{prefix}-TOTAL_FORMS': str(len(rows)), f'{prefix}-INITIAL_FORMS': str(len(existing)),
        f'{prefix}-MIN_NUM_FORMS': '0', f'{prefix}-MAX_NUM_FORMS': '1000',
    })
    return data


def apply_sheet3_import(appraisal, basic_info, values, items) -> Tuple[bool, List[str], Dict[str, int]]:
    """Fill Sheet 3 with the imported values and save it through the page's form. Nothing is saved
    when the form finds a problem."""
    from .forms import AppraisalSheet3Form, get_trade_item_formset

    data = {k: ('' if v is None else str(v)) for k, v in _current_values(
        AppraisalSheet3Form(instance=appraisal, basic_info=basic_info)).items()}
    data.update({k: str(v) for k, v in values.items()})

    FormSet = get_trade_item_formset()
    formsets = []
    for kind, _title, _hint in ITEM_SHEETS:
        existing = list(AppraisalTradeItem.objects.filter(appraisal=appraisal, kind=kind).order_by('display_order', 'id'))
        data.update(_formset_data(kind, existing, items.get(kind)))
    for kind, _title, _hint in ITEM_SHEETS:
        formsets.append((kind, FormSet(
            data, instance=appraisal, prefix=kind,
            queryset=AppraisalTradeItem.objects.filter(appraisal=appraisal, kind=kind),
        )))

    errors: List[str] = []
    for kind, fs in formsets:
        if not fs.is_valid():
            title = dict((k, t) for k, t, _h in ITEM_SHEETS)[kind]
            for i, form_errors in enumerate(fs.errors):
                for field, msgs in form_errors.items():
                    errors.append(f'{title} item {i + 1} ({field}): {" ".join(msgs)}')
            errors.extend(f'{kind}: {e}' for e in fs.non_form_errors())
    if errors:
        return False, errors, {}

    kept = [
        [f.cleaned_data for f in fs.forms if f.cleaned_data and not f.cleaned_data.get('DELETE')]
        for _kind, fs in formsets
    ]
    form = AppraisalSheet3Form(data, instance=appraisal, basic_info=basic_info, trade_items=tuple(kept))
    if not form.is_valid():
        for field, msgs in form.errors.items():
            label = form.fields[field].label if field in form.fields else 'Sheet 3'
            errors.append(f'{label}: {" ".join(msgs)}')
        return False, errors, {}

    with transaction.atomic():
        for kind, fs in formsets:
            for item in fs.save(commit=False):
                item.kind = kind
                item.save()
            for item in fs.deleted_objects:
                item.delete()
        obj = form.save(commit=False)
        obj.save()
    counts = {
        'values': len(values),
        'sales': len(items.get(AppraisalTradeItem.KIND_SALE, [])),
        'purchases': len(items.get(AppraisalTradeItem.KIND_PURCHASE, [])),
    }
    return True, [], counts
