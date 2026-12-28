"""Portfolio ledger adapter — CBS outstanding / NPL / disbursement booking."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from django.conf import settings
from django.utils.translation import gettext_noop

if TYPE_CHECKING:
    from loans.services.cbs_client import BookDisbursementResult, OutstandingResult

logger = logging.getLogger(__name__)


class PortfolioLedgerAdapter(ABC):
    """Interface for core-banking outstanding / NPL / booking."""

    @abstractmethod
    def is_connected(self) -> bool:
        ...

    @abstractmethod
    def total_outstanding(self, user) -> Optional[Decimal]:
        """Portfolio outstanding balance in ETB for the user's loan scope, or None."""

    @abstractmethod
    def npl_ratio(self, user) -> Optional[float]:
        """NPL ratio 0..1 for scoped customers, or None."""

    @abstractmethod
    def active_borrowers(self, user) -> Optional[int]:
        ...

    def customer_outstanding(self, customer_number: str) -> Optional['OutstandingResult']:
        return None

    def book_disbursement(self, loan_request, user, *, notes: str = '') -> 'BookDisbursementResult':
        from loans.services.cbs_client import BookDisbursementResult
        return BookDisbursementResult(
            ok=False,
            status='skipped',
            message='Ledger adapter does not support booking.',
            provider='stub',
        )

    def connection_label(self) -> str:
        return self.__class__.__name__


class StubPortfolioLedgerAdapter(PortfolioLedgerAdapter):
    """No CBS — Credit Intelligence uses origination proxies."""

    def is_connected(self) -> bool:
        return False

    def total_outstanding(self, user) -> Optional[Decimal]:
        return None

    def npl_ratio(self, user) -> Optional[float]:
        return None

    def active_borrowers(self, user) -> Optional[int]:
        return None

    def connection_label(self) -> str:
        return 'stub (origination proxies only)'


class DecsiCbsLedgerAdapter(PortfolioLedgerAdapter):
    """
    DECSI / Temenos-style party outstanding + disbursement booking.

    Uses DECSI_BASE_URL when set; otherwise mock outstanding/booking so demos
    and CI stay offline-capable (DECSI_CBS_USE_MOCK_LEDGER=True by default).
    """

    def is_connected(self) -> bool:
        from loans.services.cbs_client import cbs_enabled
        return cbs_enabled()

    def connection_label(self) -> str:
        from loans.services.cbs_client import LEDGER_LIVE, LEDGER_MANUAL, cbs_ledger_mode
        mode = cbs_ledger_mode()
        if mode == LEDGER_MANUAL:
            return gettext_noop('DECSI CBS (manual booking, no ledger API)')
        if mode == LEDGER_LIVE:
            return gettext_noop('DECSI CBS (live)')
        return gettext_noop('DECSI CBS (mock ledger)')

    def customer_outstanding(self, customer_number: str) -> Optional['OutstandingResult']:
        from loans.services.cbs_client import fetch_customer_outstanding
        return fetch_customer_outstanding(customer_number)

    def book_disbursement(self, loan_request, user, *, notes: str = '') -> 'BookDisbursementResult':
        from loans.services.cbs_client import book_disbursement, build_disbursement_payload
        payload = build_disbursement_payload(loan_request, user, notes=notes)
        if not payload.get('customer_number'):
            from loans.services.cbs_client import BookDisbursementResult
            return BookDisbursementResult(
                ok=False,
                status='failed',
                message='Customer number required before CBS disbursement booking.',
                provider='decsi_cbs',
            )
        return book_disbursement(payload)

    def _scoped_customer_numbers(self, user) -> List[str]:
        """Every customer number in the user's scope (no cap: totals must be complete)."""
        from loans.credit_intelligence import scoped_loans

        qs, _ = scoped_loans(user)
        nums = (
            qs.exclude(customer_number__isnull=True)
            .exclude(customer_number='')
            .values_list('customer_number', flat=True)
            .distinct()
        )
        seen = []
        unique = set()
        for n in nums.iterator(chunk_size=2000):
            n = str(n).strip()
            if n and n not in unique:
                unique.add(n)
                seen.append(n)
        return seen

    def portfolio_snapshot(self, user) -> Dict[str, Any]:
        """Outstanding, NPL and active borrowers over every scoped customer, in one pass.

        Customers are looked up in parallel (``DECSI_PORTFOLIO_WORKERS``, default 8) and the
        result is cached for ``DECSI_PORTFOLIO_CACHE_SECONDS`` (default 300) so the three
        totals on one page do not call the CBS three times. ``unanswered`` counts customers
        the CBS gave no figure for, so a partial total can be shown as partial.
        """
        from concurrent.futures import ThreadPoolExecutor

        from django.core.cache import cache

        import hashlib

        numbers = self._scoped_customer_numbers(user)
        # The customer list is part of the key, so a new customer in scope is never missed.
        digest = hashlib.sha256('\n'.join(sorted(numbers)).encode('utf-8')).hexdigest()[:24]
        key = f'portfolio_snapshot:{type(self).__name__}:{getattr(user, "pk", None)}:{digest}'
        ttl = int(getattr(settings, 'DECSI_PORTFOLIO_CACHE_SECONDS', 300) or 0)
        if ttl:
            cached = cache.get(key)
            if cached is not None:
                return cached
        workers = max(1, int(getattr(settings, 'DECSI_PORTFOLIO_WORKERS', 8) or 1))

        def lookup(cid):
            try:
                return self.customer_outstanding(cid)
            except Exception:  # one bad answer must not drop the whole portfolio
                logger.exception('CBS outstanding lookup failed for %s', cid)
                return None

        if workers > 1 and len(numbers) > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(numbers))) as pool:
                rows = list(pool.map(lookup, numbers))
        else:
            rows = [lookup(cid) for cid in numbers]
        outstanding = Decimal('0')
        npl = Decimal('0')
        borrowers = 0
        answered = 0
        for row in rows:
            if not row:
                continue
            answered += 1
            outstanding += row.total_outstanding or Decimal('0')
            npl += row.npl_amount or Decimal('0')
            if (row.active_loans or 0) > 0:
                borrowers += 1
        snap = {
            'customers': len(numbers),
            'answered': answered,
            'unanswered': len(numbers) - answered,
            'total_outstanding': outstanding if answered or not numbers else None,
            'npl_amount': npl,
            'npl_ratio': (
                float((npl / outstanding).quantize(Decimal('0.0001'))) if outstanding > 0
                else (0.0 if answered or not numbers else None)
            ),
            'active_borrowers': borrowers,
        }
        if ttl:
            cache.set(key, snap, ttl)
        return snap

    def total_outstanding(self, user) -> Optional[Decimal]:
        return self.portfolio_snapshot(user)['total_outstanding']

    def npl_ratio(self, user) -> Optional[float]:
        return self.portfolio_snapshot(user)['npl_ratio']

    def active_borrowers(self, user) -> Optional[int]:
        return self.portfolio_snapshot(user)['active_borrowers']


_ADAPTER: Optional[PortfolioLedgerAdapter] = None


def resolve_default_adapter() -> PortfolioLedgerAdapter:
    """Pick stub vs CBS adapter from settings."""
    mode = (getattr(settings, 'DECSI_LEDGER_ADAPTER', 'auto') or 'auto').strip().lower()
    if mode == 'stub':
        return StubPortfolioLedgerAdapter()
    if mode in ('cbs', 'decsi', 'temenos', 'auto'):
        from loans.services.cbs_client import LEDGER_MANUAL, cbs_enabled, cbs_ledger_mode
        if cbs_ledger_mode() == LEDGER_MANUAL:
            return StubPortfolioLedgerAdapter()
        if mode != 'auto' or cbs_enabled():
            return DecsiCbsLedgerAdapter()
    return StubPortfolioLedgerAdapter()


def get_ledger_adapter() -> PortfolioLedgerAdapter:
    global _ADAPTER
    if _ADAPTER is None:
        _ADAPTER = resolve_default_adapter()
    return _ADAPTER


def set_ledger_adapter(adapter: Optional[PortfolioLedgerAdapter]) -> None:
    """Inject adapter for tests; pass None to reset to settings default."""
    global _ADAPTER
    _ADAPTER = adapter
