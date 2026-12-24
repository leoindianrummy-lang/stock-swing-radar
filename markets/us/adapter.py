"""US market adapter (ADR flag and best-effort earnings_date lookup)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import logging
import threading
from typing import Any

import pandas as pd

from core.models import BaseMarketAdapter, MarketConfig, StockSpec

logger = logging.getLogger(__name__)


def _parse_date_candidate(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None
        return val.date()
    if isinstance(val, str) and val.strip():
        try:
            return date.fromisoformat(val.strip()[:10])
        except ValueError:
            try:
                ts = pd.Timestamp(val.strip())
                return None if pd.isna(ts) else ts.date()
            except Exception:
                return None
    return None


def _extract_earnings_from_calendar(calendar_obj: Any, today_utc: date) -> str | None:
    if calendar_obj is None:
        return None

    candidates: list[date] = []
    if isinstance(calendar_obj, dict):
        raw = calendar_obj.get("Earnings Date")
        if isinstance(raw, (list, tuple)):
            for item in raw:
                parsed = _parse_date_candidate(item)
                if parsed is not None:
                    candidates.append(parsed)
        else:
            parsed = _parse_date_candidate(raw)
            if parsed is not None:
                candidates.append(parsed)
    elif isinstance(calendar_obj, pd.DataFrame) and not calendar_obj.empty:
        if "Earnings Date" in calendar_obj.index:
            for item in calendar_obj.loc["Earnings Date"].tolist():
                parsed = _parse_date_candidate(item)
                if parsed is not None:
                    candidates.append(parsed)
        elif "Earnings Date" in calendar_obj.columns:
            for item in calendar_obj["Earnings Date"].tolist():
                parsed = _parse_date_candidate(item)
                if parsed is not None:
                    candidates.append(parsed)

    if not candidates:
        return None

    upcoming = sorted(d for d in candidates if d >= today_utc)
    chosen = upcoming[0] if upcoming else sorted(candidates)[-1]
    return chosen.isoformat()


class USMarketAdapter(BaseMarketAdapter):
    """Adapter for US equities: ADR metadata and best-effort earnings date fetching."""

    def __init__(
        self,
        config: MarketConfig,
        download_timeout: float = 20.0,
        earnings_timeout: float = 6.0,
        max_consecutive_earnings_timeouts: int = 3,
    ) -> None:
        super().__init__(config=config, download_timeout=download_timeout)
        self.earnings_timeout = earnings_timeout
        self.max_consecutive_earnings_timeouts = max(1, int(max_consecutive_earnings_timeouts))
        self._consecutive_earnings_timeouts = 0

    def _fetch_earnings_date_sync(self, ticker: str) -> str | None:
        import yfinance as yf

        ticker_obj = yf.Ticker(ticker)
        cal = ticker_obj.calendar
        today_utc = datetime.now(timezone.utc).date()
        return _extract_earnings_from_calendar(cal, today_utc=today_utc)

    def fetch_earnings_date(self, ticker: str) -> str | None:
        """Best-effort earnings_date lookup using a daemon thread so timeouts never stall exit."""
        if self._consecutive_earnings_timeouts >= self.max_consecutive_earnings_timeouts:
            logger.debug(
                "Skipping earnings lookup for %s after %d consecutive timeouts",
                ticker,
                self._consecutive_earnings_timeouts,
            )
            return None

        result_box: list[str | None] = []
        error_box: list[Exception] = []

        def _worker() -> None:
            try:
                result_box.append(self._fetch_earnings_date_sync(ticker))
            except Exception as exc:
                error_box.append(exc)

        worker = threading.Thread(
            target=_worker,
            name=f"earnings-{ticker}",
            daemon=True,
        )
        worker.start()
        worker.join(timeout=self.earnings_timeout)

        if worker.is_alive():
            self._consecutive_earnings_timeouts += 1
            logger.warning("Earnings lookup timed out for %s; falling back to null", ticker)
            return None

        self._consecutive_earnings_timeouts = 0
        if error_box:
            logger.debug("Earnings lookup failed for %s (%s); falling back to null", ticker, error_box[0])
            return None
        return result_box[0] if result_box else None

    def build_market_meta(
        self,
        stock: StockSpec,
        price_raw: float | None,
        extra_meta: dict[str, Any] | None = None,
        offline: bool = False,
    ) -> dict[str, Any]:
        meta = extra_meta or {}
        adr = bool(meta.get("adr", stock.extra.get("adr", False)))

        earnings_date: str | None = None
        if "earnings_date" in meta:
            parsed = _parse_date_candidate(meta.get("earnings_date"))
            earnings_date = parsed.isoformat() if parsed is not None else None
        elif not offline:
            earnings_date = self.fetch_earnings_date(stock.ticker)

        return {
            "adr": adr,
            "earnings_date": earnings_date,
        }


def create_adapter(config: MarketConfig) -> USMarketAdapter:
    return USMarketAdapter(config=config)
