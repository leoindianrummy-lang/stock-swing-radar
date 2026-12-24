"""HK market adapter (board lot size & min_lot_cost calculation)."""

from __future__ import annotations

import math
from typing import Any

from core.models import BaseMarketAdapter, MarketConfig, StockSpec


class HKMarketAdapter(BaseMarketAdapter):
    """Adapter for HK equities: uses verified watchlist lot_size without guessing."""

    def build_market_meta(
        self,
        stock: StockSpec,
        price_raw: float | None,
        extra_meta: dict[str, Any] | None = None,
        offline: bool = False,
    ) -> dict[str, Any]:
        del offline  # HK lot_size is never guessed from external Yahoo endpoints.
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

        lot_size_verified = bool(
            meta.get("lot_size_verified", stock.extra.get("lot_size_verified", False))
        )

        min_lot_cost: float | None = None
        if (
            lot_size is not None
            and price_raw is not None
            and math.isfinite(float(price_raw))
        ):
            min_lot_cost = round(float(price_raw) * lot_size, 2)

        return {
            "lot_size": lot_size,
            "lot_size_verified": lot_size_verified,
            "min_lot_cost": min_lot_cost,
        }


def create_adapter(config: MarketConfig) -> HKMarketAdapter:
    return HKMarketAdapter(config=config)
