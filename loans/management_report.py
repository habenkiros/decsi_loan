"""Management (decision-level) report: portfolio quality, comparisons, outreach.

Built on the same scoped queryset as the Reports dashboard
(``filtered_reporting_queryset``) so nobody sees past their reporting scope.
Adds the filters and breakdowns MFI management reports normally carry:

* portfolio at risk (PAR) from each loan's arrears status,
* league tables by district, branch, product and loan officer,
* outreach / concentration by gender, economic sector, collateral and loan size,
* committee level outcomes (reuses ``approval_tat_by_level``),
* a monthly trend.

Amounts use the approved amount (committee final → appraisal → requested).
PAR uses each loan's outstanding balance from the latest applied CBS loan file
(``CbsLoanPosition``); loans with no CBS figures yet fall back to the approved
amount, and the page says how many did.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.db.models import Count, DecimalField, Q, QuerySet, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone

from loans.loan_stage_filter import STAGE_GROUPS, apply_stage_filter, normalize_stage
from loans.reporting import (
    REPORT_FILTER_KEYS,
    _autosize,
    _avg_days_db,
    _money,
    _person_name,
    _write_header,
    book_amount,
    filtered_reporting_queryset,
    is_org_wide_reporter,
)

# Loan size bands follow DECSI's approval limits (branch ≤ 1M, district ≤ 2M,
# head office ≤ 4M, management above), plus a micro band. Each band is
# "above the lower figure, up to and including the upper one".
SIZE_BANDS: Tuple[Tuple[str, str, Optional[int], Optional[int]], ...] = (
    ('micro', 'Up to 50,000', None, 50000),
    ('branch', '50,000 – 1 million (branch limit)', 50000, 1000000),
    ('district', '1 – 2 million (district)', 1000000, 2000000),
    ('head_office', '2 – 4 million (head office)', 2000000, 4000000),
    ('management', 'Over 4 million (management)', 4000000, None),
)

YES_NO = (('', 'Any'), ('yes', 'Yes'), ('no', 'No'))
DONE_PENDING = (('', 'Any'), ('done', 'Done'), ('pending', 'Not yet'))

MANAGEMENT_FILTER_KEYS = (
    'stage', 'amount_min', 'amount_max', 'size_band', 'officer_id', 'collateral_id',
    'level_id', 'arrears_status', 'watchlist', 'workout_status', 'writeoff_status',
    'risk_review', 'legal', 'cbs_booking_status', 'gender', 'sector',
)
ALL_FILTER_KEYS = tuple(REPORT_FILTER_KEYS) + MANAGEMENT_FILTER_KEYS

DISBURSED = ('disbursed', 'partially_disbursed')
PAR30 = ('dpd_60', 'dpd_90', 'npl')  # 31+ days past due
PAR90 = ('npl',)


def _decimal(value) -> Optional[Decimal]:
    try:
        v = Decimal(str(value).replace(',', '').strip())
    except Exception:
        return None
    return v if v >= 0 else None


def _id(value) -> Optional[int]:
    v = str(value or '').strip()
    return int(v) if v.isdigit() else None


def _booked():
    return Coalesce(
        Sum(book_amount()), Value(Decimal('0')),
        output_field=DecimalField(max_digits=22, decimal_places=2),
    )


def risk_amount():
    """Outstanding balance from the CBS file, else the approved amount."""
    return Coalesce(
        'cbs_position__total_outstanding', book_amount(),
        output_field=DecimalField(max_digits=20, decimal_places=2),
    )


def _outstanding(**filter_kw):
    kw = {'filter': Q(**filter_kw)} if filter_kw else {}
    return Coalesce(
        Sum(risk_amount(), **kw), Value(Decimal('0')),
        output_field=DecimalField(max_digits=22, decimal_places=2),
    )


def apply_management_filters(qs: QuerySet, params, user=None) -> QuerySet:
    """Narrow the scoped queryset further; never widens it."""
    get = lambda k: (params.get(k) or '').strip()  # noqa: E731

    stage = normalize_stage(get('stage'))
    if stage:
        qs = apply_stage_filter(qs, stage)
    amount_min, amount_max = _decimal(get('amount_min')), _decimal(get('amount_max'))
    if amount_min is not None:
        qs = qs.filter(amount_requested__gte=amount_min)
    if amount_max is not None:
        qs = qs.filter(amount_requested__lte=amount_max)
    band = next((b for b in SIZE_BANDS if b[0] == get('size_band')), None)
    if band:
        if band[2] is not None:
            qs = qs.filter(amount_requested__gt=band[2])
        if band[3] is not None:
            qs = qs.filter(amount_requested__lte=band[3])
    for key, field in (
        ('officer_id', 'assigned_loan_officer_id'),
        ('collateral_id', 'collateral_id'),
        ('level_id', 'current_approval_level_id'),
    ):
        val = _id(get(key))
        if val:
            qs = qs.filter(**{field: val})
    for key in ('arrears_status', 'workout_status', 'writeoff_status', 'cbs_booking_status'):
        if get(key):
            qs = qs.filter(**{key: get(key)})
    if get('watchlist') == 'yes':
        qs = qs.filter(watchlist=True)
    elif get('watchlist') == 'no':
        qs = qs.filter(watchlist=False)
    for key, field in (('risk_review', 'risk_reviewed_at'), ('legal', 'legal_cleared_at')):
        if get(key) == 'done':
            qs = qs.filter(**{f'{field}__isnull': False})
        elif get(key) == 'pending':
            qs = qs.filter(**{f'{field}__isnull': True})
    if get('gender'):
        if get('gender') == 'unknown':
            qs = qs.filter(Q(basic_info__isnull=True) | Q(basic_info__gender__isnull=True) | Q(basic_info__gender=''))
        else:
            qs = qs.filter(basic_info__gender=get('gender'))
    if get('sector'):
        qs = qs.filter(basic_info__economic_sector=get('sector'))
    return qs


def management_queryset(user, params) -> QuerySet:
    return apply_management_filters(filtered_reporting_queryset(user, params), params, user)


# --------------------------------------------------------------------------- choices
def management_filter_choices(user, base_qs: QuerySet) -> Dict[str, Any]:
    from django.contrib.auth import get_user_model

    from loans.models import ApprovalCommitteeLevel, CollateralType, LoanRequest, LoanRequestBasicInfo

    officer_ids = base_qs.order_by().exclude(assigned_loan_officer__isnull=True).values(
        'assigned_loan_officer_id',
    ).distinct()
    officers = get_user_model().objects.filter(pk__in=officer_ids).order_by('first_name', 'last_name', 'username')
    blank = [('', 'Any')]
    return {
        'stage_groups': STAGE_GROUPS,
        'size_band_choices': blank + [(code, label) for code, label, _, _ in SIZE_BANDS],
        'officer_choices': [(o.pk, _person_name(o.first_name, o.last_name, o.username)) for o in officers],
        'collateral_choices': list(CollateralType.objects.order_by('name').values_list('id', 'name')),
        'level_choices': list(
            ApprovalCommitteeLevel.objects.order_by('sequence_order', 'id').values_list('id', 'name'),
        ),
        'arrears_choices': blank + list(LoanRequest.ARREARS_CHOICES),
        'workout_choices': blank + [c for c in LoanRequest.WORKOUT_CHOICES if c[0]],
        'writeoff_choices': blank + [c for c in LoanRequest.WRITEOFF_CHOICES if c[0]],
        'cbs_choices': blank + list(LoanRequest.CBS_BOOKING_STATUS_CHOICES),
        'gender_choices': blank + [('Female', 'Female'), ('Male', 'Male'), ('unknown', 'Not recorded')],
        'sector_choices': blank + list(LoanRequestBasicInfo.SECTOR_CHOICES),
        'yes_no_choices': YES_NO,
        'done_pending_choices': DONE_PENDING,
    }


def management_filter_values(params) -> Dict[str, str]:
    return {key: (params.get(key) or '').strip() for key in ALL_FILTER_KEYS}


# --------------------------------------------------------------------------- stats
def _rate(part, whole) -> float:
    return round(part * 100.0 / whole, 1) if whole else 0.0


def _headline(qs: QuerySet) -> Dict[str, Any]:
    agg = qs.aggregate(
        applications=Count('id'),
        requested=Coalesce(Sum('amount_requested'), Value(Decimal('0'))),
        decided=Count('id', filter=Q(committee_status__in=('committee_approved', 'committee_declined'))),
        approved=Count('id', filter=Q(committee_status='committee_approved')),
        declined=Count('id', filter=Q(committee_status='committee_declined')),
        in_committee=Count('id', filter=Q(committee_status='pending_committee')),
        disbursed=Count('id', filter=Q(disbursement_status__in=DISBURSED)),
        intake_rejected=Count('id', filter=Q(status__iexact='rejected')),
    )
    approved_amt = qs.filter(committee_status='committee_approved').aggregate(v=_booked())['v']
    disbursed_qs = qs.filter(disbursement_status__in=DISBURSED)
    disbursed_amt = disbursed_qs.aggregate(v=_booked())['v']
    return {
        **agg,
        'requested': _money(agg['requested']),
        'approved_amount': _money(approved_amt),
        'disbursed_amount': _money(disbursed_amt),
        'approval_rate': _rate(agg['approved'], agg['decided']),
        'avg_disbursed': round(_money(disbursed_amt) / agg['disbursed'], 0) if agg['disbursed'] else 0,
        'days_to_decision': _avg_days_db(qs, 'date_requested', 'committee_decided_at'),
        'days_to_disbursement': _avg_days_db(qs, 'date_requested', 'disbursed_at'),
    }


def portfolio_quality(qs: QuerySet) -> Dict[str, Any]:
    from loans.models import LoanRequest

    book = qs.filter(disbursement_status__in=DISBURSED)
    total = book.aggregate(n=Count('id'), amt=_outstanding(),
                           with_cbs=Count('id', filter=Q(cbs_position__total_outstanding__isnull=False)))
    rows = []
    by_status: Dict[str, Dict[str, Any]] = {}
    for r in book.order_by().values('arrears_status').annotate(n=Count('id'), amt=_outstanding()):
        # Blank arrears status counts as current.
        slot = by_status.setdefault(r['arrears_status'] or 'current', {'n': 0, 'amt': Decimal('0')})
        slot['n'] += r['n']
        slot['amt'] += r['amt'] or Decimal('0')
    for code, label in LoanRequest.ARREARS_CHOICES:
        r = by_status.get(code, {'n': 0, 'amt': 0})
        rows.append({
            'code': code, 'label': label, 'count': r['n'], 'amount': _money(r['amt']),
            'share': _rate(_money(r['amt']), _money(total['amt'])),
        })

    def _bucket(codes):
        agg = book.filter(arrears_status__in=codes).aggregate(n=Count('id'), amt=_outstanding())
        return {
            'count': agg['n'], 'amount': _money(agg['amt']),
            'rate': _rate(_money(agg['amt']), _money(total['amt'])),
        }

    def _flag(**kw):
        agg = qs.filter(**kw).aggregate(n=Count('id'), amt=_booked())
        return {'count': agg['n'], 'amount': _money(agg['amt'])}

    from loans.cbs_import import latest_applied, stale_info

    latest = latest_applied()
    from loans.provisioning import class_table
    try:
        classes = class_table(qs)
    except Exception:
        classes = None
    return {
        'classes': classes,
        'loans': total['n'],
        'amount': _money(total['amt']),
        'with_cbs': total['with_cbs'],
        'without_cbs': total['n'] - total['with_cbs'],
        'cbs_as_of': latest.as_of_date if latest else None,
        'cbs_stale': stale_info(),
        'rows': rows,
        'par30': _bucket(PAR30),
        'par90': _bucket(PAR90),
        'watchlist': _flag(watchlist=True),
        # Requested or approved — a rejected reschedule / write-off is not open.
        'workout': _flag(workout_status__in=('requested', 'approved')),
        'writeoff': _flag(writeoff_status__in=('requested', 'approved')),
    }


def _group_rows(qs: QuerySet, key: str, label_of, order: Iterable = ()) -> List[Dict[str, Any]]:
    """One comparison row per value of ``key``: volume, approval, disbursement, PAR."""
    rows = []
    for r in (
        qs.order_by().values(key).annotate(
            applications=Count('id'),
            requested=Coalesce(Sum('amount_requested'), Value(Decimal('0'))),
            decided=Count('id', filter=Q(committee_status__in=('committee_approved', 'committee_declined'))),
            approved=Count('id', filter=Q(committee_status='committee_approved')),
            disbursed=Count('id', filter=Q(disbursement_status__in=DISBURSED)),
            disbursed_amt=Coalesce(
                Sum(book_amount(), filter=Q(disbursement_status__in=DISBURSED)), Value(Decimal('0')),
                output_field=DecimalField(max_digits=22, decimal_places=2),
            ),
            par30_amt=_outstanding(disbursement_status__in=DISBURSED, arrears_status__in=PAR30),
            book_out=_outstanding(disbursement_status__in=DISBURSED),
        )
    ):
        rows.append({
            'key': r[key],
            'label': label_of(r[key]),
            'applications': r['applications'],
            'requested': _money(r['requested']),
            'approved': r['approved'],
            'approval_rate': _rate(r['approved'], r['decided']),
            'disbursed': r['disbursed'],
            'disbursed_amount': _money(r['disbursed_amt']),
            'par30_rate': _rate(_money(r['par30_amt']), _money(r['book_out'])),
        })
    if order:
        rank = {k: i for i, k in enumerate(order)}
        rows.sort(key=lambda x: rank.get(x['key'], len(rank)))
    else:
        rows.sort(key=lambda x: (-x['disbursed_amount'], -x['applications'], str(x['label'])))
    total_apps = sum(r['applications'] for r in rows)
    for r in rows:
        r['share'] = _rate(r['applications'], total_apps)
    return rows


def _names(model, ids, attr='name') -> Dict[Any, str]:
    return {o.pk: getattr(o, attr) for o in model.objects.filter(pk__in=[i for i in ids if i])}


def comparisons(qs: QuerySet) -> Dict[str, List[Dict[str, Any]]]:
    from django.contrib.auth import get_user_model

    from loans.models import Branch, CollateralType, District, LoanCategory, LoanRequestBasicInfo

    def by_fk(key, model, none_label='Not set', attr='name'):
        ids = list(qs.order_by().values_list(key, flat=True).distinct())
        names = _names(model, ids, attr)
        return _group_rows(qs, key, lambda v: names.get(v, none_label))

    users = get_user_model()
    officer_ids = list(qs.order_by().values_list('assigned_loan_officer_id', flat=True).distinct())
    officer_names = {
        u.pk: _person_name(u.first_name, u.last_name, u.username)
        for u in users.objects.filter(pk__in=[i for i in officer_ids if i])
    }
    sectors = dict(LoanRequestBasicInfo.SECTOR_CHOICES)

    size_rows = []
    for code, label, lo, hi in SIZE_BANDS:
        part = qs
        if lo is not None:
            part = part.filter(amount_requested__gt=lo)
        if hi is not None:
            part = part.filter(amount_requested__lte=hi)
        row = _group_rows(part.annotate(_band=Value(code)), '_band', lambda _v, _l=label: _l)
        size_rows.append(row[0] if row else {
            'key': code, 'label': label, 'applications': 0, 'requested': 0, 'approved': 0,
            'approval_rate': 0, 'disbursed': 0, 'disbursed_amount': 0, 'par30_rate': 0,
        })
    total_apps = sum(r['applications'] for r in size_rows)
    for r in size_rows:
        r['share'] = _rate(r['applications'], total_apps)

    return {
        'district': by_fk('branch__district_id', District),
        'branch': by_fk('branch_id', Branch),
        'product': by_fk('category_id', LoanCategory),
        'officer': _group_rows(
            qs, 'assigned_loan_officer_id', lambda v: officer_names.get(v, 'Not assigned'),
        ),
        'collateral': by_fk('collateral_id', CollateralType),
        'gender': _group_rows(
            qs, 'basic_info__gender', lambda v: v or 'Not recorded', order=('Female', 'Male', None),
        ),
        'sector': _group_rows(qs, 'basic_info__economic_sector', lambda v: sectors.get(v, 'Not recorded')),
        'size': size_rows,
    }


def monthly_trend(qs: QuerySet, months: int = 12) -> List[Dict[str, Any]]:
    since = (timezone.now() - timedelta(days=31 * months)).replace(day=1)
    applied = {
        r['m']: r for r in qs.filter(date_requested__gte=since).annotate(m=TruncMonth('date_requested'))
        .order_by().values('m').annotate(n=Count('id'), amt=Coalesce(Sum('amount_requested'), Value(Decimal('0'))))
    }
    approved = {
        r['m']: r for r in qs.filter(committee_decided_at__gte=since, committee_status='committee_approved')
        .annotate(m=TruncMonth('committee_decided_at')).order_by().values('m').annotate(n=Count('id'), amt=_booked())
    }
    disbursed = {
        r['m']: r for r in qs.filter(disbursed_at__gte=since, disbursement_status__in=DISBURSED)
        .annotate(m=TruncMonth('disbursed_at')).order_by().values('m').annotate(n=Count('id'), amt=_booked())
    }

    def month_key(dt):
        return dt.strftime('%Y-%m') if dt else ''

    by_month: Dict[str, Dict[str, Any]] = {}
    for source, prefix in ((applied, 'applied'), (approved, 'approved'), (disbursed, 'disbursed')):
        for m, r in source.items():
            row = by_month.setdefault(month_key(m), {
                'month': m.strftime('%b %Y') if m else '—',
                'applied': 0, 'applied_amount': 0.0, 'approved': 0, 'approved_amount': 0.0,
                'disbursed': 0, 'disbursed_amount': 0.0,
            })
            row[prefix] = r['n']
            row[f'{prefix}_amount'] = _money(r['amt'])
    return [by_month[k] for k in sorted(by_month)]


def management_report(qs: QuerySet) -> Dict[str, Any]:
    from loans.dashboard_metrics import approval_tat_by_level

    return {
        'headline': _headline(qs),
        'quality': portfolio_quality(qs),
        'compare': comparisons(qs),
        'levels': approval_tat_by_level(qs),
        'trend': monthly_trend(qs),
    }


def active_management_filters(filters: Dict[str, str], choices: Dict[str, Any]) -> List[str]:
    """Readable "Label: value" chips for the filters in use."""
    from loans.loan_stage_filter import STAGES
    from loans.models import Branch, District, LoanCategory

    def lookup(pairs, value):
        return dict((str(k), v) for k, v in pairs).get(str(value), value)

    labels = {
        'stage': ('Stage', lambda v: STAGES.get(v, v)),
        'district_id': ('District', lambda v: lookup(District.objects.values_list('id', 'name'), v)),
        'branch_id': ('Branch', lambda v: lookup(Branch.objects.values_list('id', 'name'), v)),
        'category_id': ('Product', lambda v: lookup(LoanCategory.objects.values_list('id', 'name'), v)),
        'date_from': ('From', str),
        'date_to': ('To', str),
        'amount_min': ('Amount ≥', str),
        'amount_max': ('Amount ≤', str),
        'size_band': ('Loan size', lambda v: lookup(choices['size_band_choices'], v)),
        'officer_id': ('Officer', lambda v: lookup(choices['officer_choices'], v)),
        'collateral_id': ('Collateral', lambda v: lookup(choices['collateral_choices'], v)),
        'level_id': ('At committee level', lambda v: lookup(choices['level_choices'], v)),
        'arrears_status': ('Arrears', lambda v: lookup(choices['arrears_choices'], v)),
        'watchlist': ('Watchlist', lambda v: lookup(YES_NO, v)),
        'workout_status': ('Workout', lambda v: lookup(choices['workout_choices'], v)),
        'writeoff_status': ('Write-off', lambda v: lookup(choices['writeoff_choices'], v)),
        'risk_review': ('Risk sign-off', lambda v: lookup(DONE_PENDING, v)),
        'legal': ('Legal clearance', lambda v: lookup(DONE_PENDING, v)),
        'cbs_booking_status': ('CBS booking', lambda v: lookup(choices['cbs_choices'], v)),
        'gender': ('Gender', lambda v: lookup(choices['gender_choices'], v)),
        'sector': ('Sector', lambda v: lookup(choices['sector_choices'], v)),
        'origin_level': ('Origin', str),
        'source_channel': ('Channel', str),
        'score_band': ('Score band', str),
        'status': ('Intake status', str),
        'committee_status': ('Committee status', str),
        'disbursement_status': ('Disbursement', str),
    }
    out = []
    for key, value in filters.items():
        if value and key in labels:
            name, fmt = labels[key]
            out.append(f'{name}: {fmt(value)}')
    return out


# --------------------------------------------------------------------------- Excel
COMPARE_SHEETS = (
    ('district', 'By district'), ('branch', 'By branch'), ('product', 'By product'),
    ('officer', 'By loan officer'), ('collateral', 'By collateral'), ('gender', 'By gender'),
    ('sector', 'By sector'), ('size', 'By loan size'),
)
COMPARE_HEADERS = [
    'Group', 'Applications', 'Share of applications %', 'Requested (ETB)', 'Approved',
    'Approval rate %', 'Disbursed', 'Disbursed (ETB)', 'PAR>30 %',
]


def build_management_workbook(report: Dict[str, Any], scope_label: str, filter_chips: List[str]) -> BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = 'Summary'
    ws.append(['DECSI Loan Hub — management report'])
    ws['A1'].font = Font(bold=True, size=14)
    ws.append(['Generated', timezone.localtime().strftime('%d %b %Y %H:%M')])
    ws.append(['Scope', scope_label])
    ws.append(['Filters', '; '.join(filter_chips) or 'None'])
    ws.append([
        'Note', 'Amounts are approved amounts. PAR uses arrears status × approved amount '
        '(no live CBS balance yet).',
    ])
    ws.append([])
    h = report['headline']
    q = report['quality']
    for label, value in (
        ('Applications', h['applications']),
        ('Requested (ETB)', h['requested']),
        ('Committee decisions', h['decided']),
        ('Approved', h['approved']),
        ('Declined', h['declined']),
        ('Approval rate % (of decisions)', h['approval_rate']),
        ('Approved amount (ETB)', h['approved_amount']),
        ('Rejected at intake', h['intake_rejected']),
        ('In committee now', h['in_committee']),
        ('Disbursed loans', h['disbursed']),
        ('Disbursed amount (ETB)', h['disbursed_amount']),
        ('Average disbursed loan (ETB)', h['avg_disbursed']),
        ('Average days application → decision', h['days_to_decision']),
        ('Average days application → disbursement', h['days_to_disbursement']),
        ('PAR>30 % (by amount)', q['par30']['rate']),
        ('PAR>90 / NPL % (by amount)', q['par90']['rate']),
        ('Watchlist loans', q['watchlist']['count']),
        ('In workout', q['workout']['count']),
        ('Write-off', q['writeoff']['count']),
    ):
        ws.append([label, value])
    _autosize(ws, max_width=60)

    ws = wb.create_sheet('Portfolio quality')
    _write_header(ws, ['Arrears status', 'Loans', 'Amount (ETB)', 'Share of book %'])
    for r in q['rows']:
        ws.append([r['label'], r['count'], r['amount'], r['share']])
    ws.append(['Total disbursed book', q['loans'], q['amount'], 100 if q['amount'] else 0])
    _autosize(ws)

    if q.get('classes'):
        c = q['classes']
        ws = wb.create_sheet('Classification')
        _write_header(ws, ['Class', 'Loans', 'Balance (ETB)', 'Share %', 'Provision (ETB)'])
        for r in c['rows']:
            ws.append([r['label'], r['count'], float(r['balance']), r['share'], float(r['provision'])])
        ws.append(['Active book', c['count'], float(c['balance']), 100 if c['balance'] else 0, float(c['provision'])])
        ws.append(['NPL (Substandard or worse) %', c['npl_rate']])
        ws.append(['Provision coverage %', c['coverage']])
        ws.append(['Written off (not in the active book)', c['written_off_count'], float(c['written_off_balance'])])
        _autosize(ws)

    for key, title in COMPARE_SHEETS:
        ws = wb.create_sheet(title)
        _write_header(ws, COMPARE_HEADERS)
        for r in report['compare'][key]:
            ws.append([
                str(r['label']), r['applications'], r['share'], r['requested'], r['approved'],
                r['approval_rate'], r['disbursed'], r['disbursed_amount'], r['par30_rate'],
            ])
        _autosize(ws)

    ws = wb.create_sheet('Committee levels')
    _write_header(ws, [
        'Level', 'Decided', 'Approved', 'Declined', 'Average time', 'Median time',
        'Pending now', 'Oldest pending', 'Pending over 1 week',
    ])
    for r in report['levels'].get('rows', []):
        ws.append([
            r['name'], r['decided'], r['approved'], r['declined'], r['avg_label'], r['median_label'],
            r['pending'], r['oldest_pending_label'], r['pending_over_week'],
        ])
    _autosize(ws)

    ws = wb.create_sheet('Monthly trend')
    _write_header(ws, [
        'Month', 'Applied', 'Applied (ETB)', 'Approved', 'Approved (ETB)', 'Disbursed', 'Disbursed (ETB)',
    ])
    for r in report['trend']:
        ws.append([
            r['month'], r['applied'], r['applied_amount'], r['approved'], r['approved_amount'],
            r['disbursed'], r['disbursed_amount'],
        ])
    _autosize(ws)

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio


def user_sees_whole_org(user) -> bool:
    return is_org_wide_reporter(user)
