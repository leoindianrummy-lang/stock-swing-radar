"""Unified CLI entry point for US/HK swing pullback scanning."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import importlib
import json
import logging
import math
from pathlib import Path
import sys
from typing import Any, Sequence

import pandas as pd

from core.calendar_guard import check_market_close_guard
from core.indicators import (
    build_chart_series,
    compute_indicators,
    prepare_adjusted_ohlcv,
)
from core.models import (
    BaseMarketAdapter,
    FetchedHistory,
    HoldingInfo,
    MarketConfig,
    MetricsSnapshot,
    StockSpec,
    Watchlist,
)
from core.notify import (
    dispatch_notifications,
    evaluate_notifications,
    format_console_report,
)
from core.signals import (
    FLAG_FETCH_FAILED,
    FLAG_MARKET_WEAK,
    STATE_NEUTRAL,
    evaluate_benchmarks,
    evaluate_stock_signals,
)
from core.storage import (
    BatchFetchFailedError,
    atomic_write_json,
    load_json_if_exists,
    write_market_snapshot,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "0.1"
SUPPORTED_MARKETS = ("us", "hk")


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _load_holdings(path: Path) -> dict[str, HoldingInfo]:
    raw = load_json_if_exists(path, default=None)
    if not isinstance(raw, dict):
        return {}
    mapping = raw.get("holdings") if isinstance(raw.get("holdings"), dict) else raw
    holdings: dict[str, HoldingInfo] = {}
    for ticker, entry in mapping.items():
        if isinstance(entry, dict) and "avg_cost" in entry and "shares" in entry:
            holdings[str(ticker)] = HoldingInfo.from_dict(entry)
    return holdings


def _load_offline_fixture(
    fixture_path: Path,
    tickers: list[str],
) -> tuple[dict[str, FetchedHistory], datetime | None]:
    raw = _load_json(fixture_path)
    fixture_now_utc: datetime | None = None
    if isinstance(raw, dict) and isinstance(raw.get("as_of_utc"), str):
        parsed = datetime.fromisoformat(raw["as_of_utc"].replace("Z", "+00:00"))
        fixture_now_utc = (
            parsed.replace(tzinfo=timezone.utc)
            if parsed.tzinfo is None
            else parsed.astimezone(timezone.utc)
        )

    ticker_map = raw.get("tickers", raw) if isinstance(raw, dict) else {}
    histories: dict[str, FetchedHistory] = {}

    for ticker in tickers:
        entry = ticker_map.get(ticker)
        if entry is None:
            histories[ticker] = FetchedHistory(
                ticker=ticker,
                df=None,
                error="missing_in_offline_fixture",
            )
            continue

        if isinstance(entry, dict) and entry.get("error"):
            histories[ticker] = FetchedHistory(
                ticker=ticker,
                df=None,
                error=str(entry["error"]),
            )
            continue

        if isinstance(entry, dict):
            bars = entry.get("bars", [])
            extra_meta = {
                k: v for k, v in entry.items() if k not in ("bars", "error")
            }
        elif isinstance(entry, list):
            bars = entry
            extra_meta = {}
        else:
            histories[ticker] = FetchedHistory(
                ticker=ticker,
                df=None,
                error="invalid_fixture_entry",
            )
            continue

        if not bars:
            histories[ticker] = FetchedHistory(
                ticker=ticker,
                df=None,
                error="empty_bars_in_fixture",
                extra_meta=extra_meta,
            )
            continue

        df = pd.DataFrame(bars)
        histories[ticker] = FetchedHistory(
            ticker=ticker,
            df=df,
            error=None,
            extra_meta=extra_meta,
        )

    return histories, fixture_now_utc


def _load_adapter(market_slug: str, config: MarketConfig) -> BaseMarketAdapter:
    module = importlib.import_module(f"markets.{market_slug}.adapter")
    return module.create_adapter(config)


def _opt_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _build_holding_output(
    base_holding: HoldingInfo | None,
    price_raw: float | None,
    atr_14: float | None,
    config: MarketConfig,
) -> dict[str, Any] | None:
    if base_holding is None:
        return None

    atr_stop: float | None = None
    if atr_14 is not None:
        atr_stop = base_holding.avg_cost - config.signal_params.holding_atr_stop_mult * atr_14

    pnl_pct: float | None = None
    if price_raw is not None and base_holding.avg_cost > 0:
        pnl_pct = (price_raw / base_holding.avg_cost - 1.0) * 100.0

    enriched = HoldingInfo(
        avg_cost=base_holding.avg_cost,
        shares=base_holding.shares,
        custom_stop=base_holding.custom_stop,
        dividend_adjusted=base_holding.dividend_adjusted,
        atr_stop=atr_stop,
        unrealized_pnl_pct=pnl_pct,
    )
    return enriched.to_dict()


def _build_failed_item(
    stock: StockSpec,
    market_slug: str,
    error: str,
    prev_item: dict[str, Any] | None,
    market_weak: bool,
    adapter: BaseMarketAdapter,
    base_holding: HoldingInfo | None,
    config: MarketConfig,
) -> dict[str, Any]:
    flags = [FLAG_FETCH_FAILED]
    if market_weak:
        flags.append(FLAG_MARKET_WEAK)

    if prev_item is not None:
        carried_metrics = prev_item.get("metrics") or MetricsSnapshot().to_dict()
        carried_price = prev_item.get("price_raw")
        carried_meta = prev_item.get("market_meta") or adapter.build_market_meta(
            stock=stock,
            price_raw=_opt_float(carried_price),
            offline=True,
        )
        return {
            "ticker": stock.ticker,
            "name": stock.name,
            "sector": stock.sector,
            "risk_group": stock.risk_group,
            "price_raw": carried_price,
            "daily_change_pct": prev_item.get("daily_change_pct"),
            "state": prev_item.get("state", STATE_NEUTRAL),
            "state_changed": False,
            "reasons": [f"行情抓取失败 ({error})，已保留上次快照数据"],
            "unmet_checks": [],
            "flags": flags,
            "metrics": carried_metrics,
            "market_meta": carried_meta,
            "holding": _build_holding_output(
                base_holding,
                _opt_float(carried_price),
                _opt_float(carried_metrics.get("atr_14")),
                config,
            ),
            "chart_path": prev_item.get(
                "chart_path", f"charts/{market_slug}/{stock.ticker}.json"
            ),
            "chart_markers": prev_item.get("chart_markers", []),
            "backtest": prev_item.get("backtest", {}),
        }

    return {
        "ticker": stock.ticker,
        "name": stock.name,
        "sector": stock.sector,
        "risk_group": stock.risk_group,
        "price_raw": None,
        "daily_change_pct": None,
        "state": STATE_NEUTRAL,
        "state_changed": False,
        "reasons": [f"行情抓取失败 ({error})，且无上次快照可复用"],
        "unmet_checks": [],
        "flags": flags,
        "metrics": MetricsSnapshot().to_dict(),
        "market_meta": adapter.build_market_meta(
            stock=stock,
            price_raw=None,
            offline=True,
        ),
        "holding": _build_holding_output(base_holding, None, None, config),
        "chart_path": None,
        "chart_markers": [],
        "backtest": {},
    }


def run_scan(
    market: str,
    dry_run: bool = False,
    no_write: bool = False,
    force: bool = False,
    offline_fixture: Path | None = None,
    repo_root: Path | None = None,
    now_utc: datetime | None = None,
    adapter_override: BaseMarketAdapter | None = None,
) -> int:
    """Execute one full market scan. Returns process exit code (0 on success/safe-skip)."""
    market_slug = market.strip().lower()
    if market_slug not in SUPPORTED_MARKETS:
        raise ValueError(f"Unsupported market: {market}")

    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parent.parent
    market_dir = root / "markets" / market_slug
    config = MarketConfig.from_dict(_load_json(market_dir / "config.json"))
    watchlist = Watchlist.from_dict(_load_json(market_dir / "watchlist.json"))
    holdings = _load_holdings(market_dir / "holdings.local.json")

    all_tickers = [b.ticker for b in watchlist.benchmarks] + [
        s.ticker for s in watchlist.stocks
    ]

    fixture_histories: dict[str, FetchedHistory] | None = None
    fixture_now_utc: datetime | None = None
    if offline_fixture is not None:
        fixture_histories, fixture_now_utc = _load_offline_fixture(
            Path(offline_fixture), all_tickers
        )

    effective_now_utc = now_utc or fixture_now_utc or datetime.now(timezone.utc)
    if effective_now_utc.tzinfo is None:
        effective_now_utc = effective_now_utc.replace(tzinfo=timezone.utc)
    else:
        effective_now_utc = effective_now_utc.astimezone(timezone.utc)

    # 1. Exchange calendar & post-close buffer guard.
    guard = check_market_close_guard(
        config=config,
        now_utc=effective_now_utc,
        force=force,
    )
    if not guard.allowed:
        logger.info("[%s] Guard blocked run: %s", config.market, guard.reason)
        print(f"[{config.market}] 未到收盘后可落盘窗口，安全退出：{guard.reason}")
        return 0

    adapter = adapter_override or _load_adapter(market_slug, config)

    # 2. Fetch raw OHLCV data.
    if fixture_histories is not None:
        histories = fixture_histories
    else:
        histories = adapter.fetch_histories(all_tickers)

    # 3. Prepare benchmark indicators and regime.
    benchmark_frames: dict[str, pd.DataFrame | None] = {}
    for bench in watchlist.benchmarks:
        fetched = histories.get(bench.ticker)
        if fetched is None or fetched.df is None or fetched.error:
            benchmark_frames[bench.ticker] = None
            continue
        adj = prepare_adjusted_ohlcv(
            fetched.df, timezone=config.timezone, ticker=bench.ticker
        )
        benchmark_frames[bench.ticker] = compute_indicators(adj) if not adj.empty else None

    regime, market_weak, benchmark_summaries = evaluate_benchmarks(
        benchmark_frames=benchmark_frames,
        benchmarks=watchlist.benchmarks,
        config=config,
    )

    # 4. Prepare stock indicator frames.
    stock_frames: dict[str, pd.DataFrame] = {}
    stock_errors: dict[str, str] = {}
    stock_extra_meta: dict[str, dict[str, Any]] = {}
    latest_dates: list[date] = []

    for bench_df in benchmark_frames.values():
        if bench_df is not None and not bench_df.empty:
            latest_dates.append(pd.Timestamp(bench_df.index[-1]).date())

    for stock in watchlist.stocks:
        fetched = histories.get(stock.ticker)
        if fetched is None:
            stock_errors[stock.ticker] = "missing_fetch_result"
            continue
        stock_extra_meta[stock.ticker] = fetched.extra_meta
        if fetched.error or fetched.df is None or fetched.df.empty:
            stock_errors[stock.ticker] = fetched.error or "empty_dataframe"
            continue
        try:
            adj = prepare_adjusted_ohlcv(
                fetched.df, timezone=config.timezone, ticker=stock.ticker
            )
            if adj.empty:
                stock_errors[stock.ticker] = "no_valid_ohlcv_rows"
                continue
            ind = compute_indicators(adj)
            stock_frames[stock.ticker] = ind
            latest_dates.append(pd.Timestamp(ind.index[-1]).date())
        except Exception as exc:
            logger.warning("Indicator computation failed for %s: %s", stock.ticker, exc)
            stock_errors[stock.ticker] = str(exc)

    valid_stock_count = len(stock_frames)
    if valid_stock_count == 0:
        logger.error(
            "[%s] Entire batch failed (%d/%d stocks); existing snapshot will NOT be overwritten",
            config.market,
            len(watchlist.stocks),
            len(watchlist.stocks),
        )
        print(
            f"[{config.market}] 错误：全部 {len(watchlist.stocks)} 只标的抓取失败，"
            "禁止覆写原有快照。"
        )
        return 2

    as_of_date = max(latest_dates)
    as_of_str = as_of_date.isoformat()

    if offline_fixture is not None and now_utc is None and fixture_now_utc is None:
        expected_session: date | None = as_of_date
    elif guard.expected_session is not None:
        expected_session = max(guard.expected_session, as_of_date)
    else:
        expected_session = as_of_date

    # 5. Load previous snapshot for single-ticker failure carry-forward.
    data_dir = root / "public" / "data"
    snapshot_path = data_dir / f"{market_slug}.json"
    prev_snapshot = load_json_if_exists(snapshot_path, default={}) or {}
    prev_items_map: dict[str, dict[str, Any]] = {
        str(item["ticker"]): item
        for item in (prev_snapshot.get("items") or [])
        if isinstance(item, dict) and "ticker" in item
    }

    # 6. Evaluate signals and build items + chart series.
    items: list[dict[str, Any]] = []
    charts: dict[str, list[dict[str, Any]]] = {}

    for stock in watchlist.stocks:
        base_holding = holdings.get(stock.ticker)
        ind_df = stock_frames.get(stock.ticker)
        if ind_df is None:
            items.append(
                _build_failed_item(
                    stock=stock,
                    market_slug=market_slug,
                    error=stock_errors.get(stock.ticker, "unknown_error"),
                    prev_item=prev_items_map.get(stock.ticker),
                    market_weak=market_weak,
                    adapter=adapter,
                    base_holding=base_holding,
                    config=config,
                )
            )
            continue

        last = ind_df.iloc[-1]
        price_raw = _opt_float(last.get("close_raw"))
        daily_change_pct = _opt_float(last.get("daily_change_pct"))
        atr_14 = _opt_float(last.get("atr_14"))

        market_meta = adapter.build_market_meta(
            stock=stock,
            price_raw=price_raw,
            extra_meta=stock_extra_meta.get(stock.ticker),
            offline=(offline_fixture is not None),
        )
        earnings_date = adapter.extract_earnings_date(market_meta)

        evaluation = evaluate_stock_signals(
            ind_df=ind_df,
            risk_group_name=stock.risk_group,
            config=config,
            holding=base_holding,
            market_weak=market_weak,
            earnings_date=earnings_date,
            expected_session=expected_session,
        )

        metrics = MetricsSnapshot(
            ma5=_opt_float(last.get("ma5")),
            ma10=_opt_float(last.get("ma10")),
            ma20=_opt_float(last.get("ma20")),
            ma30=_opt_float(last.get("ma30")),
            ma60=_opt_float(last.get("ma60")),
            ma120=_opt_float(last.get("ma120")),
            ma200=_opt_float(last.get("ma200")),
            rsi_14=_opt_float(last.get("rsi_14")),
            atr_14=atr_14,
            dd_60_pct=_opt_float(last.get("dd_60_pct")),
            vol_ratio=_opt_float(last.get("vol_ratio")),
            bias_ma20_pct=_opt_float(last.get("bias_ma20_pct")),
        )

        charts[stock.ticker] = build_chart_series(ind_df, chart_days=config.chart_days)

        items.append(
            {
                "ticker": stock.ticker,
                "name": stock.name,
                "sector": stock.sector,
                "risk_group": stock.risk_group,
                "price_raw": round(price_raw, 4) if price_raw is not None else None,
                "daily_change_pct": (
                    round(daily_change_pct, 2) if daily_change_pct is not None else None
                ),
                "state": evaluation.state,
                "state_changed": evaluation.state_changed,
                "reasons": evaluation.reasons,
                "unmet_checks": evaluation.unmet_checks,
                "flags": evaluation.flags,
                "metrics": metrics.to_dict(),
                "market_meta": market_meta,
                "holding": _build_holding_output(base_holding, price_raw, atr_14, config),
                "chart_path": f"charts/{market_slug}/{stock.ticker}.json",
                "chart_markers": evaluation.chart_markers,
                "backtest": evaluation.backtest,
            }
        )

    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "market": config.market,
        "currency": config.currency,
        "generated_at_utc": effective_now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": as_of_str,
        "regime": regime,
        "benchmarks": benchmark_summaries,
        "items": items,
    }

    # 7. Evaluate notification cooldown and render console preview.
    state_path = root / "state" / f"{market_slug}_notify_state.json"
    notify_state = load_json_if_exists(state_path, default={}) or {}
    decisions, updated_notify_state = evaluate_notifications(
        items=items,
        as_of=as_of_str,
        notify_state=notify_state,
        config=config,
    )

    report = format_console_report(
        snapshot=snapshot,
        decisions=decisions,
        config=config,
        dry_run=(dry_run or no_write),
    )
    print(report)

    # 8. Persist outputs according to CLI flags.
    if no_write:
        logger.info("[%s] --no-write active; skipping snapshot, charts, and state files", config.market)
        return 0

    try:
        written_path = write_market_snapshot(
            data_dir=data_dir,
            market_slug=market_slug,
            snapshot=snapshot,
            charts=charts,
            valid_stock_count=valid_stock_count,
        )
    except BatchFetchFailedError as exc:
        logger.error("[%s] %s", config.market, exc)
        return 2

    logger.info("[%s] Wrote snapshot to %s (%d charts)", config.market, written_path, len(charts))

    if not dry_run:
        deliveries = dispatch_notifications(
            snapshot=snapshot,
            decisions=decisions,
            config=config,
            dry_run=False,
        )
        if deliveries and not any(d.success for d in deliveries):
            logger.warning(
                "[%s] All external notification channels failed; preserving previous notify timestamps for retry",
                config.market,
            )
            safe_state = dict(notify_state)
            for item in items:
                tk = str(item["ticker"])
                prev_rec = dict(safe_state.get(tk) or {})
                prev_rec["last_seen_date"] = as_of_str
                prev_rec["last_seen_state"] = item.get("state")
                safe_state[tk] = prev_rec
            atomic_write_json(state_path, safe_state)
        else:
            atomic_write_json(state_path, updated_notify_state)
            logger.info("[%s] Updated notify state at %s", config.market, state_path)
    else:
        logger.info(
            "[%s] --dry-run active; state file %s was NOT modified",
            config.market,
            state_path,
        )

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="US/HK sector-leader swing pullback scanner"
    )
    parser.add_argument(
        "--market",
        required=True,
        type=str.lower,
        choices=SUPPORTED_MARKETS,
        help="Target market code (us or hk)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip external push and do NOT modify state/{market}_notify_state.json, "
        "while still writing public/data snapshots and charts for local verification",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Terminal preview only; do not write snapshots, charts, or notify state",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Skip trading-day and post-close buffer checks (local debugging only)",
    )
    parser.add_argument(
        "--offline-fixture",
        type=Path,
        default=None,
        help="Optional path to an offline JSON market data fixture",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity (default: INFO)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return run_scan(
        market=args.market,
        dry_run=args.dry_run,
        no_write=args.no_write,
        force=args.force,
        offline_fixture=args.offline_fixture,
    )


if __name__ == "__main__":
    raise SystemExit(main())
