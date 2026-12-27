"""Market-agnostic data models and base market adapter."""

from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from core.indicators import flatten_ohlcv_columns

logger = logging.getLogger(__name__)

DEFAULT_NOTIFY_STATES: tuple[str, ...] = (
    "RISK_EXIT",
    "TAKE_PROFIT",
    "RIGHT_BUY",
    "LEFT_BUY",
)


def _opt_round(value: float | None, ndigits: int) -> float | None:
    if value is None:
        return None
    try:
        fval = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fval):
        return None
    rounded = round(fval, ndigits)
    return 0.0 if rounded == 0.0 else rounded


@dataclass(frozen=True)
class SignalParams:
    ma200_exit_mult: float
    ma200_left_min_mult: float
    ma60_slope_lookback_days: int
    ma60_slope_min_pct: float
    right_buy_lookback_days: int
    right_buy_vol_ratio_min: float
    watch_rsi_max: float
    watch_dd60_max: float
    holding_atr_stop_mult: float
    risk_exit_consecutive_days: int = 2
    risk_exit_require_ma60_lt_ma200: bool = False
    risk_exit_require_ma20_lt_ma60: bool = False
    risk_exit_rearm_ma200_mult: float = 1.0
    risk_exit_rearm_require_ma60_gt_ma200: bool = False
    risk_exit_cooldown_trading_days: int | None = None
    buy_require_weekly_uptrend: bool = False
    buy_max_bias_ma200_pct: float | None = None
    buy_max_run_120_pct: float | None = None
    block_buy_on_earnings_soon: bool = False
    left_buy_ma60_floor_mult: float | None = None
    left_buy_require_ma20_ge_ma60: bool = False
    left_buy_anti_waterfall_drop_pct: float = -2.5
    left_buy_anti_waterfall_vol_drop_pct: float = -1.8
    left_buy_anti_waterfall_vol_min: float = 1.3
    left_buy_anti_waterfall_bar_pos_max: float = 0.35
    right_buy_reclaim_ma: str = "ma10"
    right_buy_require_ma20_up: bool = False
    right_buy_max_bias_ma20_pct: float = 4.5
    right_buy_max_daily_change_pct: float | None = None
    right_buy_min_rsi: float = 54.0
    right_buy_min_bar_pos: float = 0.55
    right_buy_ma60_floor_mult: float = 0.99
    right_buy_allow_shallow_ma20_bounce: bool = False
    right_buy_shallow_lookback_days: int = 5
    right_buy_shallow_vol_ratio_min: float = 1.15
    right_buy_shallow_max_bias_ma20_pct: float = 2.5
    right_buy_shallow_min_rsi: float = 49.0
    right_buy_shallow_max_rsi: float = 64.0
    take_profit_require_bull_trend: bool = False
    take_profit_break_ma: str = "ma10"
    take_profit_confirm_days: int = 1
    take_profit_require_ma5_lt_ma10: bool = False
    take_profit_confirm_lookback_days: int = 10
    take_profit_min_bias_ma60_mult: float = 1.5
    take_profit_cooldown_trading_days: int | None = None
    marker_cooldown_trading_days: int = 12

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SignalParams:
        raw_left_floor = data.get("left_buy_ma60_floor_mult")
        raw_rb_max_chg = data.get("right_buy_max_daily_change_pct")
        raw_max_bias200 = data.get("buy_max_bias_ma200_pct")
        raw_max_run120 = data.get("buy_max_run_120_pct")
        raw_tp_cd = data.get("take_profit_cooldown_trading_days")
        raw_re_cd = data.get("risk_exit_cooldown_trading_days")
        rearm_mult = float(data.get("risk_exit_rearm_ma200_mult", 1.0))
        if not (math.isfinite(rearm_mult) and rearm_mult > 0.0):
            raise ValueError(f"risk_exit_rearm_ma200_mult must be finite and > 0, got {rearm_mult!r}")
        max_bias200 = float(raw_max_bias200) if raw_max_bias200 is not None else None
        if max_bias200 is not None and not math.isfinite(max_bias200):
            raise ValueError(f"buy_max_bias_ma200_pct must be finite, got {max_bias200!r}")
        max_run120 = float(raw_max_run120) if raw_max_run120 is not None else None
        if max_run120 is not None and not math.isfinite(max_run120):
            raise ValueError(f"buy_max_run_120_pct must be finite, got {max_run120!r}")
        shallow_vol_min = float(data.get("right_buy_shallow_vol_ratio_min", 1.15))
        if not (math.isfinite(shallow_vol_min) and shallow_vol_min > 0.0):
            raise ValueError(
                f"right_buy_shallow_vol_ratio_min must be finite and > 0, got {shallow_vol_min!r}"
            )
        shallow_max_bias20 = float(data.get("right_buy_shallow_max_bias_ma20_pct", 2.5))
        if not (math.isfinite(shallow_max_bias20) and shallow_max_bias20 >= 0.0):
            raise ValueError(
                f"right_buy_shallow_max_bias_ma20_pct must be finite and >= 0, got {shallow_max_bias20!r}"
            )
        shallow_min_rsi = float(data.get("right_buy_shallow_min_rsi", 49.0))
        shallow_max_rsi = float(data.get("right_buy_shallow_max_rsi", 64.0))
        if not (
            math.isfinite(shallow_min_rsi)
            and math.isfinite(shallow_max_rsi)
            and 0.0 <= shallow_min_rsi <= shallow_max_rsi <= 100.0
        ):
            raise ValueError(
                "right_buy_shallow_min_rsi and right_buy_shallow_max_rsi must satisfy "
                f"0 <= min <= max <= 100, got ({shallow_min_rsi!r}, {shallow_max_rsi!r})"
            )
        return cls(
            ma200_exit_mult=float(data["ma200_exit_mult"]),
            ma200_left_min_mult=float(data["ma200_left_min_mult"]),
            ma60_slope_lookback_days=int(data.get("ma60_slope_lookback_days", 5)),
            ma60_slope_min_pct=float(data.get("ma60_slope_min_pct", 0.0)),
            right_buy_lookback_days=int(data["right_buy_lookback_days"]),
            right_buy_vol_ratio_min=float(data["right_buy_vol_ratio_min"]),
            watch_rsi_max=float(data["watch_rsi_max"]),
            watch_dd60_max=float(data["watch_dd60_max"]),
            holding_atr_stop_mult=float(data["holding_atr_stop_mult"]),
            risk_exit_consecutive_days=max(1, int(data.get("risk_exit_consecutive_days", 2))),
            risk_exit_require_ma60_lt_ma200=bool(
                data.get("risk_exit_require_ma60_lt_ma200", False)
            ),
            risk_exit_require_ma20_lt_ma60=bool(
                data.get("risk_exit_require_ma20_lt_ma60", False)
            ),
            risk_exit_rearm_ma200_mult=rearm_mult,
            risk_exit_rearm_require_ma60_gt_ma200=bool(
                data.get("risk_exit_rearm_require_ma60_gt_ma200", False)
            ),
            risk_exit_cooldown_trading_days=(
                max(1, int(raw_re_cd)) if raw_re_cd is not None else None
            ),
            buy_require_weekly_uptrend=bool(
                data.get("buy_require_weekly_uptrend", False)
            ),
            buy_max_bias_ma200_pct=max_bias200,
            buy_max_run_120_pct=max_run120,
            block_buy_on_earnings_soon=bool(
                data.get("block_buy_on_earnings_soon", False)
            ),
            left_buy_ma60_floor_mult=(
                float(raw_left_floor) if raw_left_floor is not None else None
            ),
            left_buy_require_ma20_ge_ma60=bool(
                data.get("left_buy_require_ma20_ge_ma60", False)
            ),
            left_buy_anti_waterfall_drop_pct=float(
                data.get("left_buy_anti_waterfall_drop_pct", -2.5)
            ),
            left_buy_anti_waterfall_vol_drop_pct=float(
                data.get("left_buy_anti_waterfall_vol_drop_pct", -1.8)
            ),
            left_buy_anti_waterfall_vol_min=float(
                data.get("left_buy_anti_waterfall_vol_min", 1.3)
            ),
            left_buy_anti_waterfall_bar_pos_max=float(
                data.get("left_buy_anti_waterfall_bar_pos_max", 0.35)
            ),
            right_buy_reclaim_ma=str(data.get("right_buy_reclaim_ma", "ma10")).lower(),
            right_buy_require_ma20_up=bool(data.get("right_buy_require_ma20_up", False)),
            right_buy_max_bias_ma20_pct=float(
                data.get("right_buy_max_bias_ma20_pct", 4.5)
            ),
            right_buy_max_daily_change_pct=(
                float(raw_rb_max_chg) if raw_rb_max_chg is not None else None
            ),
            right_buy_min_rsi=float(data.get("right_buy_min_rsi", 54.0)),
            right_buy_min_bar_pos=float(data.get("right_buy_min_bar_pos", 0.55)),
            right_buy_ma60_floor_mult=float(data.get("right_buy_ma60_floor_mult", 0.99)),
            right_buy_allow_shallow_ma20_bounce=bool(
                data.get("right_buy_allow_shallow_ma20_bounce", False)
            ),
            right_buy_shallow_lookback_days=max(
                1, int(data.get("right_buy_shallow_lookback_days", 5))
            ),
            right_buy_shallow_vol_ratio_min=shallow_vol_min,
            right_buy_shallow_max_bias_ma20_pct=shallow_max_bias20,
            right_buy_shallow_min_rsi=shallow_min_rsi,
            right_buy_shallow_max_rsi=shallow_max_rsi,
            take_profit_require_bull_trend=bool(
                data.get("take_profit_require_bull_trend", False)
            ),
            take_profit_break_ma=str(data.get("take_profit_break_ma", "ma10")).lower(),
            take_profit_confirm_days=max(
                1, int(data.get("take_profit_confirm_days", 1))
            ),
            take_profit_require_ma5_lt_ma10=bool(
                data.get("take_profit_require_ma5_lt_ma10", False)
            ),
            take_profit_confirm_lookback_days=max(
                0, int(data.get("take_profit_confirm_lookback_days", 10))
            ),
            take_profit_min_bias_ma60_mult=float(
                data.get("take_profit_min_bias_ma60_mult", 1.5)
            ),
            take_profit_cooldown_trading_days=(
                max(1, int(raw_tp_cd)) if raw_tp_cd is not None else None
            ),
            marker_cooldown_trading_days=max(
                1, int(data.get("marker_cooldown_trading_days", 12))
            ),
        )


@dataclass(frozen=True)
class RiskGroupParams:
    dd_60_min: float
    dd_60_max: float
    rsi_left_buy_max: float
    rsi_take_profit: float
    bias_ma20_take_profit_pct: float
    ma60_touch_pct: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RiskGroupParams:
        return cls(
            dd_60_min=float(data["dd_60_min"]),
            dd_60_max=float(data["dd_60_max"]),
            rsi_left_buy_max=float(data["rsi_left_buy_max"]),
            rsi_take_profit=float(data["rsi_take_profit"]),
            bias_ma20_take_profit_pct=float(data["bias_ma20_take_profit_pct"]),
            ma60_touch_pct=float(data["ma60_touch_pct"]),
        )


@dataclass(frozen=True)
class MarketConfig:
    market: str
    currency: str
    exchange_calendar: str
    timezone: str
    close_buffer_minutes: int
    market_weak_rule: str
    lookback_period: str
    chart_days: int
    stale_after_trading_days: int
    notify_cooldown_trading_days: int
    earnings_soon_trading_days: int
    signal_params: SignalParams
    risk_groups: dict[str, RiskGroupParams]
    notify_states: tuple[str, ...] = DEFAULT_NOTIFY_STATES

    @property
    def market_slug(self) -> str:
        return self.market.lower()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MarketConfig:
        raw_notify_states = data.get("notify_states", DEFAULT_NOTIFY_STATES)
        return cls(
            market=str(data["market"]),
            currency=str(data["currency"]),
            exchange_calendar=str(data["exchange_calendar"]),
            timezone=str(data["timezone"]),
            close_buffer_minutes=int(data["close_buffer_minutes"]),
            market_weak_rule=str(data.get("market_weak_rule", "any")).lower(),
            lookback_period=str(data.get("lookback_period", "2y")),
            chart_days=int(data.get("chart_days", 180)),
            stale_after_trading_days=int(data.get("stale_after_trading_days", 1)),
            notify_cooldown_trading_days=int(data.get("notify_cooldown_trading_days", 3)),
            earnings_soon_trading_days=int(data.get("earnings_soon_trading_days", 5)),
            signal_params=SignalParams.from_dict(data["signal_params"]),
            risk_groups={
                str(k): RiskGroupParams.from_dict(v)
                for k, v in data["risk_groups"].items()
            },
            notify_states=tuple(str(s) for s in raw_notify_states),
        )


@dataclass(frozen=True)
class BenchmarkSpec:
    ticker: str
    name: str


@dataclass(frozen=True)
class StockSpec:
    ticker: str
    name: str
    sector: str
    risk_group: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Watchlist:
    benchmarks: list[BenchmarkSpec]
    stocks: list[StockSpec]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Watchlist:
        benchmarks: list[BenchmarkSpec] = []
        for entry in data.get("benchmarks", []):
            if isinstance(entry, str):
                benchmarks.append(BenchmarkSpec(ticker=entry, name=entry))
            else:
                benchmarks.append(
                    BenchmarkSpec(
                        ticker=str(entry["ticker"]),
                        name=str(entry.get("name", entry["ticker"])),
                    )
                )

        stocks: list[StockSpec] = []
        core_keys = {"ticker", "name", "sector", "risk_group"}
        for entry in data.get("stocks", []):
            extra = {k: v for k, v in entry.items() if k not in core_keys}
            stocks.append(
                StockSpec(
                    ticker=str(entry["ticker"]),
                    name=str(entry["name"]),
                    sector=str(entry["sector"]),
                    risk_group=str(entry["risk_group"]),
                    extra=extra,
                )
            )
        return cls(benchmarks=benchmarks, stocks=stocks)


@dataclass
class HoldingInfo:
    avg_cost: float
    shares: float
    custom_stop: float | None = None
    dividend_adjusted: bool | None = None
    atr_stop: float | None = None
    unrealized_pnl_pct: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HoldingInfo:
        custom_stop_raw = data.get("custom_stop")
        custom_stop = float(custom_stop_raw) if custom_stop_raw is not None else None
        div_adj = data.get("dividend_adjusted")
        return cls(
            avg_cost=float(data["avg_cost"]),
            shares=float(data["shares"]),
            custom_stop=custom_stop,
            dividend_adjusted=bool(div_adj) if div_adj is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "avg_cost": _opt_round(self.avg_cost, 4),
            "shares": _opt_round(self.shares, 4),
            "custom_stop": _opt_round(self.custom_stop, 4),
            "atr_stop": _opt_round(self.atr_stop, 4),
            "unrealized_pnl_pct": _opt_round(self.unrealized_pnl_pct, 2),
        }
        if self.dividend_adjusted is not None:
            payload["dividend_adjusted"] = self.dividend_adjusted
        return payload


@dataclass(frozen=True)
class MetricsSnapshot:
    ma5: float | None = None
    ma10: float | None = None
    ma20: float | None = None
    ma30: float | None = None
    ma60: float | None = None
    ma120: float | None = None
    ma200: float | None = None
    rsi_14: float | None = None
    atr_14: float | None = None
    dd_60_pct: float | None = None
    vol_ratio: float | None = None
    bias_ma20_pct: float | None = None
    rs_20_pct: float | None = None
    rs_60_pct: float | None = None
    weekly_ma20: float | None = None

    def to_dict(self) -> dict[str, float | None]:
        return {
            "ma5": _opt_round(self.ma5, 4),
            "ma10": _opt_round(self.ma10, 4),
            "ma20": _opt_round(self.ma20, 4),
            "ma30": _opt_round(self.ma30, 4),
            "ma60": _opt_round(self.ma60, 4),
            "ma120": _opt_round(self.ma120, 4),
            "ma200": _opt_round(self.ma200, 4),
            "rsi_14": _opt_round(self.rsi_14, 2),
            "atr_14": _opt_round(self.atr_14, 4),
            "dd_60_pct": _opt_round(self.dd_60_pct, 2),
            "vol_ratio": _opt_round(self.vol_ratio, 2),
            "bias_ma20_pct": _opt_round(self.bias_ma20_pct, 2),
            "rs_20_pct": _opt_round(self.rs_20_pct, 2),
            "rs_60_pct": _opt_round(self.rs_60_pct, 2),
            "weekly_ma20": _opt_round(self.weekly_ma20, 4),
        }


@dataclass
class SignalEvaluation:
    state: str
    previous_state: str | None
    state_changed: bool
    reasons: list[str]
    unmet_checks: list[str]
    flags: list[str]
    state_history: list[tuple[str, str]] = field(default_factory=list)
    chart_markers: list[dict[str, Any]] = field(default_factory=list)
    backtest: dict[str, Any] = field(default_factory=dict)
    signal_subtype: str | None = None


@dataclass
class FetchedHistory:
    ticker: str
    df: pd.DataFrame | None
    error: str | None = None
    extra_meta: dict[str, Any] = field(default_factory=dict)


class BaseMarketAdapter(ABC):
    """Market adapter interface. Market-specific rules live solely in subclasses."""

    def __init__(self, config: MarketConfig, download_timeout: float = 20.0) -> None:
        self.config = config
        self.download_timeout = download_timeout

    def fetch_histories(self, tickers: list[str]) -> dict[str, FetchedHistory]:
        """Batch-fetch OHLCV with auto_adjust=False, with single-ticker retry fallback."""
        unique_tickers = list(dict.fromkeys(tickers))
        results: dict[str, FetchedHistory] = {}
        if not unique_tickers:
            return results

        import yfinance as yf

        missing_or_failed: list[str] = []
        try:
            raw_batch = yf.download(
                tickers=unique_tickers if len(unique_tickers) > 1 else unique_tickers[0],
                period=self.config.lookback_period,
                auto_adjust=False,
                group_by="ticker" if len(unique_tickers) > 1 else "column",
                progress=False,
                threads=False,
                timeout=self.download_timeout,
            )
            if raw_batch is None or raw_batch.empty:
                missing_or_failed = list(unique_tickers)
            else:
                for ticker in unique_tickers:
                    try:
                        sub_df = flatten_ohlcv_columns(raw_batch, ticker=ticker)
                        if sub_df.empty or sub_df.dropna(how="all").empty:
                            missing_or_failed.append(ticker)
                        else:
                            results[ticker] = FetchedHistory(ticker=ticker, df=sub_df)
                    except Exception as exc:
                        logger.warning("Batch extract failed for %s: %s", ticker, exc)
                        missing_or_failed.append(ticker)
        except Exception as exc:
            logger.warning(
                "Batch yf.download failed for market %s (%s); falling back to single-ticker retries",
                self.config.market,
                exc,
            )
            missing_or_failed = list(unique_tickers)

        for ticker in missing_or_failed:
            results[ticker] = self._fetch_single_history(yf, ticker)

        return results

    def _fetch_single_history(self, yf_module: Any, ticker: str) -> FetchedHistory:
        try:
            raw_df = yf_module.download(
                tickers=ticker,
                period=self.config.lookback_period,
                auto_adjust=False,
                progress=False,
                threads=False,
                timeout=self.download_timeout,
            )
            if raw_df is None or raw_df.empty:
                return FetchedHistory(
                    ticker=ticker,
                    df=None,
                    error="empty_dataframe",
                )
            flat_df = flatten_ohlcv_columns(raw_df, ticker=ticker)
            if flat_df.empty or flat_df.dropna(how="all").empty:
                return FetchedHistory(
                    ticker=ticker,
                    df=None,
                    error="empty_after_flatten",
                )
            return FetchedHistory(ticker=ticker, df=flat_df)
        except Exception as exc:
            logger.warning("Single-ticker fetch failed for %s: %s", ticker, exc)
            return FetchedHistory(ticker=ticker, df=None, error=str(exc))

    def prefetch_market_meta(
        self,
        stocks: list[StockSpec],
        offline: bool = False,
    ) -> None:
        """Optional hook allowing adapters to prefetch per-stock metadata concurrently."""
        return None

    @abstractmethod
    def build_market_meta(
        self,
        stock: StockSpec,
        price_raw: float | None,
        extra_meta: dict[str, Any] | None = None,
        offline: bool = False,
    ) -> dict[str, Any]:
        """Return market-specific metadata dictionary for a stock."""

    def extract_earnings_date(self, market_meta: dict[str, Any]) -> str | None:
        val = market_meta.get("earnings_date")
        if isinstance(val, str) and val.strip():
            return val.strip()[:10]
        return None
