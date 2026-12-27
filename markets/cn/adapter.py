"""CN A-share market adapter (SSE/SZSE board classification & min lot cost)."""

from __future__ import annotations

import math
from typing import Any

from core.models import BaseMarketAdapter, MarketConfig, StockSpec


def _infer_cn_board(ticker: str) -> str:
    code = ticker.strip().upper().split(".")[0]
    if code.startswith("688"):
        return "科创板"
    if code.startswith(("300", "301")):
        return "创业板"
    if code.startswith(("000", "001", "002", "003")):
        return "深市主板"
    if code.startswith(("600", "601", "603", "605")):
        return "沪市主板"
    return "A股"


def _default_lot_size(ticker: str) -> int:
    code = ticker.strip().upper().split(".")[0]
    # SSE STAR Market (科创板, 688xxx) enforces a 200-share minimum initial buy order;
    # SSE/SZSE Main & ChiNext boards use a standard 100-share board lot.
    return 200 if code.startswith("688") else 100


class CNMarketAdapter(BaseMarketAdapter):
    """Adapter for China A-share equities (SSE/SZSE)."""

    def build_market_meta(
        self,
        stock: StockSpec,
        price_raw: float | None,
        extra_meta: dict[str, Any] | None = None,
        offline: bool = False,
    ) -> dict[str, Any]:
        del offline
        meta = extra_meta or {}

        raw_lot = meta.get("lot_size", stock.extra.get("lot_size"))
        lot_size: int | None = None
        if raw_lot is not None and not isinstance(raw_lot, bool):
            try:
                parsed_lot = int(raw_lot)
                if parsed_lot > 0:
                    lot_size = parsed_lot
            except (TypeError, ValueError):
                lot_size = None
        if lot_size is None:
            lot_size = _default_lot_size(stock.ticker)

        lot_size_verified = bool(
            meta.get("lot_size_verified", stock.extra.get("lot_size_verified", True))
        )
        board = str(meta.get("board") or stock.extra.get("board") or _infer_cn_board(stock.ticker))

        min_lot_cost: float | None = None
        if (
            lot_size is not None
            and price_raw is not None
            and math.isfinite(float(price_raw))
            and float(price_raw) > 0
        ):
            min_lot_cost = round(float(price_raw) * lot_size, 2)

        return {
            "board": board,
            "lot_size": lot_size,
            "lot_size_verified": lot_size_verified,
            "min_lot_cost": min_lot_cost,
        }


def create_adapter(config: MarketConfig) -> CNMarketAdapter:
    return CNMarketAdapter(config=config)
