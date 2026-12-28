"""Peer checks: compare each appraisal with similar loans and look for copied or edge-of-limit figures.

Read-only. Nothing here blocks a file or changes a score: findings are for the officer,
Risk & Compliance and the committee to look at. Each finding says what was compared with what.

* **Peers** — other appraised loans in the same sector, district and size band; the group widens
  (sector + size, then sector, then all) until it has ``MIN_PEERS`` files.
* **Outliers** — a figure at least ``OUTLIER_X`` times the peer median (income, margin, DSCR,
  collateral cover) is flagged, with its rank among the peers.
* **Copied figures** — another applicant's appraisal with the same cash-flow figures.
* **Limit edge** — DSCR and collateral cover both just above the policy minimum.
* **Officer patterns** — officers whose files sit at the limit, or show high income for their
  sector, far more often than other officers' files (``officer_patterns``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median
from typing import Dict, Iterable, List, Optional

MIN_PEERS = 8
OUTLIER_X = 3.0
EDGE_BAND = 0.10          # "just above" = within 0.10 of the minimum
COPY_MIN_FIELDS = 5       # at least this many non-zero figures must match ...
COPY_MIN_SHARE = 0.8      # ... and be this share of the figures both files have
OFFICER_MIN_FILES = 5
# Who sees the unusual-files report (scoped by the reporting rules) and officer patterns.
REVIEW_ROLES = {'risk_compliance', 'credit_head', 'admin', 'superadmin', 'ceo', 'vp', 'vp_operations',
                'district_manager', 'branch_manager', 'auditor'}
SEVERITY_ORDER = {'high': 0, 'medium': 1, 'low': 2}

COPY_FIELDS = (
    'monthly_business_income', 'monthly_business_expenses', 'other_monthly_income', 'other_monthly_expenses',
    'net_monthly_cashflow', 'cf_monthly_sales', 'cf_monthly_cogs', 'cf_monthly_salaries', 'cf_monthly_rent',
    'cf_monthly_utilities', 'cf_monthly_transport', 'cf_monthly_other_operating', 'cf_monthly_taxes',
    'cf_opening_inventory', 'collateral_total_value',
)
OTHER_FIELDS = ('dscr_annual', 'dscr', 'collateral_coverage_ratio', 'credit_score_total')


def user_can_see_peer_report(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'role', '') in REVIEW_ROLES))


@dataclass
class Finding:
    code: str
    severity: str           # high / medium / low
    title: str
    detail: str
    loan_ids: List[str] = field(default_factory=list)   # other files involved (copied figures)

    def as_dict(self):
        return {'code': self.code, 'severity': self.severity, 'title': self.title, 'detail': self.detail,
                'loan_ids': self.loan_ids}


def _f(v) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- the index
@dataclass
class Row:
    pk: int
    code: str
    phone: str
    applicant: str
    sector: str
    district_id: Optional[int]
    district: str
    branch_id: Optional[int]
    branch: str
    officer_id: Optional[int]
    officer: str
    amount: float
    figures: Dict[str, Optional[float]]

    @property
    def amount_text(self):
        return f'ETB {self.amount:,.0f}'

    @property
    def income(self):
        return self.figures.get('monthly_business_income')

    @property
    def margin(self):
        inc, net = self.income, self.figures.get('net_monthly_cashflow')
        return net / inc if inc and net is not None and inc > 0 else None

    @property
    def dscr(self):
        return self.figures.get('dscr_annual') if self.figures.get('dscr_annual') is not None else self.figures.get('dscr')

    @property
    def coverage(self):
        return self.figures.get('collateral_coverage_ratio')


class PeerIndex:
    """All appraisals with figures, loaded once (one query) for a page or a report."""

    def __init__(self, rows: List[Row]):
        self.rows = rows
        self.by_pk = {r.pk: r for r in rows}
        self._limits = None
        self._peers: Dict[int, tuple] = {}
        self._copies: Dict[int, List[Row]] = {}
        self._ratio: Dict[int, Optional[float]] = {}
        # (field, value) -> files with that figure, so copy checks don't compare every pair.
        self.by_figure: Dict[tuple, List[Row]] = {}
        for r in rows:
            for k in COPY_FIELDS:
                v = r.figures.get(k)
                if v:
                    self.by_figure.setdefault((k, round(v, 2)), []).append(r)
        self.by_sector: Dict[str, List[Row]] = {}
        for r in rows:
            self.by_sector.setdefault(r.sector, []).append(r)

    @classmethod
    def build(cls) -> 'PeerIndex':
        from loans.models import LoanAppraisal

        fields = COPY_FIELDS + OTHER_FIELDS
        qs = (LoanAppraisal.objects.exclude(monthly_business_income__isnull=True, net_monthly_cashflow__isnull=True)
              .values('loan_request_id', 'loan_request__loan_request_id', 'loan_request__phone_number',
                      'loan_request__applicant_name', 'loan_request__basic_info__economic_sector',
                      'loan_request__district_id', 'loan_request__district__name',
                      'loan_request__branch_id', 'loan_request__branch__name',
                      'loan_request__branch__district_id', 'loan_request__branch__district__name',
                      'loan_request__assigned_loan_officer_id',
                      'loan_request__assigned_loan_officer__first_name',
                      'loan_request__assigned_loan_officer__last_name',
                      'loan_request__assigned_loan_officer__username',
                      'loan_request__amount_requested', *fields))
        rows = []
        for v in qs:
            officer = ' '.join(x for x in (v['loan_request__assigned_loan_officer__first_name'],
                                           v['loan_request__assigned_loan_officer__last_name']) if x).strip()
            rows.append(Row(
                pk=v['loan_request_id'],
                code=v['loan_request__loan_request_id'] or '',
                phone=(v['loan_request__phone_number'] or '').strip(),
                applicant=(v['loan_request__applicant_name'] or '').strip().lower(),
                sector=v['loan_request__basic_info__economic_sector'] or '',
                district_id=v['loan_request__district_id'] or v['loan_request__branch__district_id'],
                district=v['loan_request__district__name'] or v['loan_request__branch__district__name'] or '',
                branch_id=v['loan_request__branch_id'],
                branch=v['loan_request__branch__name'] or 'Head office',
                officer_id=v['loan_request__assigned_loan_officer_id'],
                officer=officer or v['loan_request__assigned_loan_officer__username'] or '',
                amount=_f(v['loan_request__amount_requested']) or 0.0,
                figures={k: _f(v[k]) for k in fields},
            ))
        return cls(rows)

    # ---- limits from the analysis and collateral policies
    @property
    def limits(self):
        if self._limits is None:
            dscr_min, cover_min = 1.2, 1.0
            try:
                from loans.appraisal_policy import get_loan_analysis_policy
                p = get_loan_analysis_policy()
                dscr_min = _f(p.warn_annual_dscr_min) or dscr_min
                cover_min = _f(p.warn_collateral_coverage_min) or cover_min
            except Exception:
                pass
            self._limits = (dscr_min, cover_min)
        return self._limits

    # ---- peers
    def peers_for(self, row: Row):
        """(peer rows, plain description) — the narrowest group with enough files."""
        if row.pk in self._peers:
            return self._peers[row.pk]
        self._peers[row.pk] = found = self._find_peers(row)
        return found

    def _find_peers(self, row: Row):
        same_sector = [r for r in self.by_sector.get(row.sector, []) if r.pk != row.pk and not _same_borrower(r, row)]

        def similar_size(r):
            return row.amount > 0 and r.amount > 0 and row.amount / 3 <= r.amount <= row.amount * 3

        sector = row.sector or 'unknown sector'
        tries = []
        if row.sector:
            if row.district_id:
                tries.append(([r for r in same_sector if r.district_id == row.district_id and similar_size(r)],
                              f'{sector} loans of similar size in {row.district or "this district"}'))
            tries.append(([r for r in same_sector if similar_size(r)], f'{sector} loans of similar size'))
            tries.append((same_sector, f'{sector} loans'))
        for group, label in tries:
            if len(group) >= MIN_PEERS:
                return group, label
        everyone = [r for r in self.rows if r.pk != row.pk and not _same_borrower(r, row)]
        return everyone, 'all appraised loans'

    def edge(self, row: Row) -> bool:
        dscr_min, cover_min = self.limits
        d, c = row.dscr, row.coverage
        return (d is not None and dscr_min <= d < dscr_min + EDGE_BAND) or \
               (c is not None and cover_min <= c < cover_min + EDGE_BAND)

    def both_edge(self, row: Row) -> bool:
        dscr_min, cover_min = self.limits
        d, c = row.dscr, row.coverage
        return (d is not None and dscr_min <= d < dscr_min + EDGE_BAND) and \
               (c is not None and cover_min <= c < cover_min + EDGE_BAND)

    def income_ratio(self, row: Row) -> Optional[float]:
        """This file's income over the median income of its sector peers."""
        if row.pk not in self._ratio:
            ratio = None
            if row.income:
                peers, _ = self.peers_for(row)
                vals = [r.income for r in peers if r.income]
                if len(vals) >= MIN_PEERS and median(vals):
                    ratio = row.income / median(vals)
            self._ratio[row.pk] = ratio
        return self._ratio[row.pk]


def _same_borrower(a: Row, b: Row) -> bool:
    """Repeat loans to the same person are not 'copies'."""
    return bool((a.phone and a.phone == b.phone) or (a.applicant and a.applicant == b.applicant))


def _rank(value: float, vals: List[float]) -> int:
    """Share of peers below this value, in percent."""
    if not vals:
        return 0
    return round(100 * sum(1 for v in vals if v < value) / len(vals))


def _fmt(v: float, kind: str) -> str:
    if kind == 'money':
        return f'ETB {v:,.0f}'
    if kind == 'pct':
        return f'{v * 100:.0f}%'
    if kind == 'x':
        return f'{v:.2f}×'
    return f'{v:.2f}'


# --------------------------------------------------------------------------- findings for one file
METRICS = (
    # attribute, label, format, severity when high, what it may mean
    ('income', 'Monthly business income', 'money', 'medium', 'check the sales evidence'),
    ('margin', 'Profit margin', 'pct', 'medium', 'check the costs were all counted'),
    ('dscr', 'DSCR', 'ratio', 'low', 'usually follows from high income or low costs'),
    ('coverage', 'Collateral cover', 'x', 'low', 'check the valuation'),
)


def findings_for_row(row: Row, index: PeerIndex) -> Dict:
    out: List[Finding] = []
    peers, label = index.peers_for(row)

    for attr, name, kind, sev, hint in METRICS:
        value = getattr(row, attr)
        vals = [getattr(r, attr) for r in peers if getattr(r, attr) is not None]
        if value is None or len(vals) < MIN_PEERS:
            continue
        m = median(vals)
        if m <= 0:
            continue
        ratio = value / m
        if kind == 'pct':
            unusual = value >= 0.25 and value - m >= 0.25        # margin 25 points above the usual
        else:
            unusual = ratio >= OUTLIER_X
        if unusual:
            out.append(Finding(
                f'high_{attr}', sev, f'{name} far above similar loans',
                f'{_fmt(value, kind)} against a median of {_fmt(m, kind)} for {len(vals)} {label} '
                f'(higher than {_rank(value, vals)}% of them) — {hint}.'))
        elif attr == 'income' and ratio <= 1 / OUTLIER_X:
            out.append(Finding(
                'low_income', 'low', 'Monthly business income far below similar loans',
                f'{_fmt(value, kind)} against a median of {_fmt(m, kind)} for {len(vals)} {label} — '
                'check the loan size suits the business.'))

    copies = copied_from(row, index)
    if copies:
        codes = [r.code for r in copies[:3]]
        out.append(Finding(
            'copied_figures', 'high', 'Same cash-flow figures as another applicant',
            f'{len(copies)} other file{"s have" if len(copies) != 1 else " has"} the same figures: {", ".join(codes)}'
            f'{f" and {len(copies) - 3} more" if len(copies) > 3 else ""}. Check the figures were collected for this business.',
            loan_ids=codes))

    if index.both_edge(row):
        dscr_min, cover_min = index.limits
        out.append(Finding(
            'limit_edge', 'medium', 'DSCR and collateral cover both just above the minimum',
            f'DSCR {row.dscr:.2f} (minimum {dscr_min:.2f}) and cover {row.coverage:.2f}× (minimum {cover_min:.2f}×). '
            'Check the figures were not adjusted to pass.'))

    out.sort(key=lambda f: SEVERITY_ORDER.get(f.severity, 9))
    return {'findings': out, 'peer_group': label, 'peer_count': len(peers), 'enough_peers': len(peers) >= MIN_PEERS}


def copied_from(row: Row, index: PeerIndex) -> List[Row]:
    if row.pk in index._copies:
        return index._copies[row.pk]
    mine = {k: round(row.figures[k], 2) for k in COPY_FIELDS if row.figures.get(k)}
    hits: List[Row] = []
    if len(mine) >= COPY_MIN_FIELDS:
        same: Dict[int, int] = {}
        for k, v in mine.items():
            for r in index.by_figure.get((k, v), ()):
                same[r.pk] = same.get(r.pk, 0) + 1
        for pk, n in same.items():
            r = index.by_pk[pk]
            if pk == row.pk or n < COPY_MIN_FIELDS or _same_borrower(r, row):
                continue
            theirs = sum(1 for k in COPY_FIELDS if r.figures.get(k))
            if n >= COPY_MIN_SHARE * max(len(mine), theirs):
                hits.append(r)
    index._copies[row.pk] = hits
    return hits


def peer_context(loan) -> Optional[Dict]:
    """For templates: findings as dicts plus counts; None if the check fails (never breaks a page)."""
    import logging
    try:
        d = peer_findings(loan)
    except Exception:
        logging.getLogger(__name__).exception('peer checks failed for loan %s', loan.pk)
        return None
    d['findings'] = [f.as_dict() for f in d['findings']]
    d['high_count'] = sum(1 for f in d['findings'] if f['severity'] == 'high')
    return d


def peer_findings(loan, index: Optional[PeerIndex] = None) -> Dict:
    """Findings for one loan. Empty when the loan has no appraisal figures yet."""
    index = index or PeerIndex.build()
    row = index.by_pk.get(loan.pk)
    if row is None:
        return {'findings': [], 'peer_group': '', 'peer_count': 0, 'enough_peers': False, 'no_figures': True}
    return findings_for_row(row, index)


# --------------------------------------------------------------------------- officers
def officer_patterns(index: PeerIndex, rows: Optional[Iterable[Row]] = None) -> List[Dict]:
    """Officers whose files stand out against other officers' files. ``rows``: the officers' files in scope."""
    rows = list(rows if rows is not None else index.rows)
    by_officer: Dict[int, List[Row]] = {}
    for r in rows:
        if r.officer_id:
            by_officer.setdefault(r.officer_id, []).append(r)
    all_rows = [r for r in index.rows if r.officer_id]
    edge_total = sum(1 for r in all_rows if index.edge(r))
    out = []
    for oid, files in by_officer.items():
        if len(files) < OFFICER_MIN_FILES:
            continue
        notes = []
        mine_edge = sum(1 for r in files if index.edge(r))
        own_total = sum(1 for r in all_rows if r.officer_id == oid)
        edge_share = mine_edge / len(files)
        others_n = len(all_rows) - own_total
        own_edge_all = sum(1 for r in all_rows if r.officer_id == oid and index.edge(r))
        other_edge = (edge_total - own_edge_all) / others_n if others_n else 0
        if edge_share >= 0.4 and edge_share >= 2 * other_edge:
            notes.append(f'{edge_share * 100:.0f}% of their files sit just above the DSCR or cover minimum '
                         f'(other officers {other_edge * 100:.0f}%)')
        ratios = [x for x in (index.income_ratio(r) for r in files) if x]
        if len(ratios) >= OFFICER_MIN_FILES and median(ratios) >= 1.5:
            notes.append(f'their files show income {median(ratios):.1f}× the usual for the sector')
        copied = sum(1 for r in files if copied_from(r, index))
        if copied >= 2:
            notes.append(f'{copied} of their files share figures with another applicant\'s file')
        if notes:
            first = files[0]
            out.append({'officer_id': oid, 'officer': first.officer, 'branch': first.branch, 'files': len(files),
                        'notes': notes, 'severity': 'high' if copied >= 2 else 'medium'})
    out.sort(key=lambda o: (SEVERITY_ORDER[o['severity']], -len(o['notes']), -o['files']))
    return out
