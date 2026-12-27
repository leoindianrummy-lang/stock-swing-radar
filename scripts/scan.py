"""Unified CLI entry point for US/HK/CN swing pullback scanning."""

from __future__ import annotations

import argparse
from copy import deepcopy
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
    compute_relative_strength,
    compute_rs_line,
    compute_weekly_trend,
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
    has_configured_channels,
)
from core.signals import (
    FLAG_FETCH_FAILED,
    FLAG_MARKET_WEAK,
    STATE_NEUTRAL,
    compute_pool_backtest_summary,
    compute_sector_summary,
    evaluate_benchmarks,
    evaluate_stock_signals,
    scale_atr_to_raw,
)
from core.storage import (
    BatchFetchFailedError,
    atomic_write_json,
    load_json_if_exists,
    write_market_snapshot,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "0.1"
SUPPORTED_MARKETS = ("us", "hk", "cn")
EXIT_CODE_OK = 0
EXIT_CODE_BATCH_FAILED = 2
EXIT_CODE_NOTIFY_FAILED = 3
NOTIFY_META_KEY = "_meta"
PENDING_RETRY_KEY = "pending_retry_as_of"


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
    adj_factor: float | None = None,
) -> dict[str, Any] | None:
    if base_holding is None:
        return None

    atr_14_raw = scale_atr_to_raw(atr_14, adj_factor)
    atr_stop: float | None = None
    if atr_14_raw is not None:
        atr_stop = base_holding.avg_cost - config.signal_params.holding_atr_stop_mult * atr_14_raw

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


def _parse_utc_iso(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clear_pending_retry(state: dict[str, Any]) -> dict[str, Any]:
    cleaned = deepcopy(state) if state else {}
    meta = cleaned.get(NOTIFY_META_KEY)
    if isinstance(meta, dict):
        meta = dict(meta)
        meta.pop(PENDING_RETRY_KEY, None)
        if meta:
            cleaned[NOTIFY_META_KEY] = meta
        else:
            cleaned.pop(NOTIFY_META_KEY, None)
    return cleaned


def _mark_pending_retry(state: dict[str, Any], as_of_str: str) -> dict[str, Any]:
    marked = deepcopy(state) if state else {}
    meta = dict(marked.get(NOTIFY_META_KEY) or {})
    meta[PENDING_RETRY_KEY] = as_of_str
    marked[NOTIFY_META_KEY] = meta
    return marked


def _has_pending_notify_retry(notify_state: dict[str, Any], expected_session: date) -> bool:
    if not isinstance(notify_state, dict):
        return False
    meta = notify_state.get(NOTIFY_META_KEY)
    if not isinstance(meta, dict):
        return False
    return meta.get(PENDING_RETRY_KEY) == expected_session.isoformat()


def _build_seen_only_state(
    base_state: dict[str, Any],
    items: list[dict[str, Any]],
    as_of_str: str,
    *,
    pending_retry_as_of: str | None = None,
) -> dict[str, Any]:
    """Update last_seen_* fields while preserving previous last_notified_* timestamps."""
    safe_state: dict[str, Any] = _clear_pending_retry(base_state)
    for item in items:
        if FLAG_FETCH_FAILED in (item.get("flags") or []):
            continue
        tk = str(item["ticker"])
        prev_rec = dict(safe_state.get(tk) or {})
        prev_rec["last_seen_date"] = as_of_str
        prev_rec["last_seen_state"] = item.get("state")
        safe_state[tk] = prev_rec
    if pending_retry_as_of:
        safe_state = _mark_pending_retry(safe_state, pending_retry_as_of)
    return safe_state


def _is_existing_snapshot_complete(
    prev_snapshot: dict[str, Any],
    expected_session: date,
    watchlist: Watchlist,
    allowed_after_utc: datetime | None = None,
) -> bool:
    """Return True if prev_snapshot already cleanly covers expected_session post-close for all tickers."""
    if not isinstance(prev_snapshot, dict):
        return False
    if prev_snapshot.get("as_of") != expected_session.isoformat():
        return False

    if allowed_after_utc is not None:
        gen_dt = _parse_utc_iso(prev_snapshot.get("generated_at_utc"))
        if gen_dt is None or gen_dt < allowed_after_utc.astimezone(timezone.utc):
            return False

    prev_items = prev_snapshot.get("items")
    if not isinstance(prev_items, list) or len(prev_items) != len(watchlist.stocks):
        return False
    expected_tickers = {s.ticker for s in watchlist.stocks}
    prev_tickers = {str(it.get("ticker")) for it in prev_items if isinstance(it, dict)}
    if prev_tickers != expected_tickers:
        return False
    if any(FLAG_FETCH_FAILED in (it.get("flags") or []) for it in prev_items):
        return False

    prev_benches = prev_snapshot.get("benchmarks")
    if not isinstance(prev_benches, list) or len(prev_benches) != len(watchlist.benchmarks):
        return False
    expected_benches = {b.ticker for b in watchlist.benchmarks}
    prev_bench_tickers = {str(b.get("ticker")) for b in prev_benches if isinstance(b, dict)}
    if prev_bench_tickers != expected_benches:
        return False
    if any(b.get("fetch_failed") for b in prev_benches):
        return False

    return True


def _dispatch_and_persist_notify_state(
    *,
    snapshot: dict[str, Any],
    items: list[dict[str, Any]],
    as_of_str: str,
    decisions: list[Any],
    notify_state: dict[str, Any],
    updated_notify_state: dict[str, Any],
    state_path: Path,
    config: MarketConfig,
) -> int:
    """Dispatch external notifications (if configured) and persist cooldown/retry state."""
    to_notify = [d for d in decisions if d.should_notify]
    if not has_configured_channels():
        logger.info(
            "[%s] No external notification channels configured; updating last_seen_* only without consuming cooldown",
            config.market,
        )
        atomic_write_json(state_path, _build_seen_only_state(notify_state, items, as_of_str))
        return EXIT_CODE_OK

    deliveries = dispatch_notifications(
        snapshot=snapshot,
        decisions=decisions,
        config=config,
        dry_run=False,
    )
    if deliveries and not any(d.success for d in deliveries):
        logger.error(
            "[%s] All external notification channels failed; marking pending retry and preserving cooldown",
            config.market,
        )
        atomic_write_json(
            state_path,
            _build_seen_only_state(
                notify_state,
                items,
                as_of_str,
                pending_retry_as_of=as_of_str,
            ),
        )
        return EXIT_CODE_NOTIFY_FAILED

    if to_notify and not deliveries:
        atomic_write_json(state_path, _build_seen_only_state(notify_state, items, as_of_str))
        return EXIT_CODE_OK

    atomic_write_json(state_path, _clear_pending_retry(updated_notify_state))
    logger.info("[%s] Updated notify state at %s", config.market, state_path)
    return EXIT_CODE_OK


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
            "adj_factor": prev_item.get("adj_factor"),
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
                adj_factor=_opt_float(prev_item.get("adj_factor")),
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
        "adj_factor": None,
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
        return EXIT_CODE_OK

    data_dir = root / "public" / "data"
    snapshot_path = data_dir / f"{market_slug}.json"
    prev_snapshot = load_json_if_exists(snapshot_path, default={}) or {}
    state_path = root / "state" / f"{market_slug}_notify_state.json"
    notify_state = load_json_if_exists(state_path, default={}) or {}

    # 1b. Idempotent skip for official scheduled runs when today's clean post-close snapshot already
    # exists (prevents redundant Yahoo fetches and duplicate commits during DST dual-cron overlap).
    # If a previous run for this session failed external push delivery (pending retry), reuse the
    # complete snapshot to retry notifications instead of skipping with exit 0.
    if (
        not force
        and not dry_run
        and not no_write
        and offline_fixture is None
        and guard.expected_session is not None
        and _is_existing_snapshot_complete(
            prev_snapshot,
            guard.expected_session,
            watchlist,
            allowed_after_utc=guard.allowed_after_utc,
        )
    ):
        if _has_pending_notify_retry(notify_state, guard.expected_session):
            logger.info(
                "[%s] Clean snapshot for %s exists with pending notification retry; retrying push",
                config.market,
                guard.expected_session.isoformat(),
            )
            prev_items = prev_snapshot.get("items") or []
            prev_as_of = str(prev_snapshot.get("as_of") or guard.expected_session.isoformat())
            retry_decisions, retry_updated_state = evaluate_notifications(
                items=prev_items,
                as_of=prev_as_of,
                notify_state=notify_state,
                config=config,
            )
            print(
                format_console_report(
                    snapshot=prev_snapshot,
                    decisions=retry_decisions,
                    config=config,
                    dry_run=False,
                )
            )
            return _dispatch_and_persist_notify_state(
                snapshot=prev_snapshot,
                items=prev_items,
                as_of_str=prev_as_of,
                decisions=retry_decisions,
                notify_state=notify_state,
                updated_notify_state=retry_updated_state,
                state_path=state_path,
                config=config,
            )

        logger.info(
            "[%s] Clean snapshot for %s already exists; skipping duplicate scheduled run",
            config.market,
            guard.expected_session.isoformat(),
        )
        print(
            f"[{config.market}] 交易日 {guard.expected_session.isoformat()} "
            "正式快照已存在且无失败标的，幂等跳过重复扫描。"
        )
        return EXIT_CODE_OK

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
        return EXIT_CODE_BATCH_FAILED

    as_of_date = max(latest_dates)
    as_of_str = as_of_date.isoformat()

    # Post-horizon holiday protection: when operating past the installed exchange_calendars
    # horizon, an unlisted exchange holiday (e.g. New Year's Day) looks like a weekday to the
    # fallback guard while every ticker/benchmark still ends on the prior session. Never overwrite
    # a clean existing snapshot with pool-wide false DATA_STALE flags or fire duplicate alerts.
    if (
        guard.horizon_fallback
        and guard.expected_session is not None
        and as_of_date < guard.expected_session
    ):
        if (
            not force
            and not dry_run
            and not no_write
            and offline_fixture is None
            and _is_existing_snapshot_complete(prev_snapshot, as_of_date, watchlist)
            and not _has_pending_notify_retry(notify_state, as_of_date)
        ):
            logger.warning(
                "[%s] %s is beyond installed %s calendar horizon and all fetched symbols end at %s; "
                "treating %s as an unlisted holiday and preserving existing clean snapshot",
                config.market,
                guard.expected_session.isoformat(),
                config.exchange_calendar,
                as_of_str,
                guard.expected_session.isoformat(),
            )
            print(
                f"[{config.market}] 日期 {guard.expected_session.isoformat()} 超出本地交易日历范围"
                f"且全池行情仍停留在 {as_of_str}，疑似未收录休市日；已安全跳过，保留原有干净快照。"
            )
            return EXIT_CODE_OK
        logger.warning(
            "[%s] %s is beyond installed %s calendar horizon and no symbol has bars for that date "
            "(latest %s); clamping expected_session to %s to avoid false pool-wide DATA_STALE",
            config.market,
            guard.expected_session.isoformat(),
            config.exchange_calendar,
            as_of_str,
            as_of_str,
        )
        expected_session: date | None = as_of_date
    elif offline_fixture is not None and now_utc is None and fixture_now_utc is None:
        expected_session = as_of_date
    elif guard.expected_session is not None:
        expected_session = max(guard.expected_session, as_of_date)
    else:
        expected_session = as_of_date

    # 5. Prepare previous items map for single-ticker failure carry-forward.
    prev_items_map: dict[str, dict[str, Any]] = {
        str(item["ticker"]): item
        for item in (prev_snapshot.get("items") or [])
        if isinstance(item, dict) and "ticker" in item
    }

    # 6. Prefetch adapter metadata (e.g. concurrent earnings lookup) and evaluate signals.
    valid_stocks = [s for s in watchlist.stocks if s.ticker in stock_frames]
    adapter.prefetch_market_meta(valid_stocks, offline=(offline_fixture is not None))

    primary_bench_ticker: str | None = None
    primary_bench_close: pd.Series | None = None
    for bench in watchlist.benchmarks:
        b_df = benchmark_frames.get(bench.ticker)
        if b_df is not None and not b_df.empty and "adj_close" in b_df.columns:
            primary_bench_ticker = bench.ticker
            primary_bench_close = b_df["adj_close"]
            break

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
        adj_factor = _opt_float(last.get("adj_factor"))
        daily_change_pct = _opt_float(last.get("daily_change_pct"))
        atr_14 = _opt_float(last.get("atr_14"))

        market_meta = adapter.build_market_meta(
            stock=stock,
            price_raw=price_raw,
            extra_meta=stock_extra_meta.get(stock.ticker),
            offline=(offline_fixture is not None),
        )
        earnings_date = adapter.extract_earnings_date(market_meta)

        rs_map = compute_relative_strength(ind_df["adj_close"], primary_bench_close)
        rs_line = compute_rs_line(ind_df["adj_close"], primary_bench_close)
        weekly_info = compute_weekly_trend(ind_df)

        evaluation = evaluate_stock_signals(
            ind_df=ind_df,
            risk_group_name=stock.risk_group,
            config=config,
            holding=base_holding,
            market_weak=market_weak,
            earnings_date=earnings_date,
            expected_session=expected_session,
            weekly_uptrend=weekly_info["weekly_uptrend"],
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
            rs_20_pct=rs_map.get(20),
            rs_60_pct=rs_map.get(60),
            weekly_ma20=weekly_info.get("weekly_ma20"),
        )

        charts[stock.ticker] = build_chart_series(
            ind_df,
            chart_days=config.chart_days,
            rs_line=rs_line,
        )

        items.append(
            {
                "ticker": stock.ticker,
                "name": stock.name,
                "sector": stock.sector,
                "risk_group": stock.risk_group,
                "price_raw": round(price_raw, 4) if price_raw is not None else None,
                "adj_factor": round(adj_factor, 6) if adj_factor is not None else None,
                "daily_change_pct": (
                    (round(daily_change_pct, 2) + 0.0)
                    if daily_change_pct is not None
                    else None
                ),
                "state": evaluation.state,
                "signal_subtype": evaluation.signal_subtype,
                "state_changed": evaluation.state_changed,
                "reasons": evaluation.reasons,
                "unmet_checks": evaluation.unmet_checks,
                "flags": evaluation.flags,
                "metrics": metrics.to_dict(),
                "market_meta": market_meta,
                "holding": _build_holding_output(
                    base_holding, price_raw, atr_14, config, adj_factor=adj_factor
                ),
                "chart_path": f"charts/{market_slug}/{stock.ticker}.json",
                "chart_markers": evaluation.chart_markers,
                "backtest": evaluation.backtest,
            }
        )

    sector_summary = compute_sector_summary(items)
    pool_summary = compute_pool_backtest_summary(
        items,
        sector_summary=sector_summary,
        min_samples=3,
    )

    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "market": config.market,
        "currency": config.currency,
        "primary_benchmark": primary_bench_ticker,
        "holding_atr_stop_mult": config.signal_params.holding_atr_stop_mult,
        "generated_at_utc": effective_now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": as_of_str,
        "regime": regime,
        "benchmarks": benchmark_summaries,
        "sector_summary": sector_summary,
        "pool_summary": pool_summary,
        "items": items,
    }

    # 7. Evaluate notification cooldown and render console preview.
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
        return EXIT_CODE_BATCH_FAILED

    logger.info("[%s] Wrote snapshot to %s (%d charts)", config.market, written_path, len(charts))

    if not dry_run:
        return _dispatch_and_persist_notify_state(
            snapshot=snapshot,
            items=items,
            as_of_str=as_of_str,
            decisions=decisions,
            notify_state=notify_state,
            updated_notify_state=updated_notify_state,
            state_path=state_path,
            config=config,
        )

    logger.info(
        "[%s] --dry-run active; state file %s was NOT modified",
        config.market,
        state_path,
    )
    return EXIT_CODE_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="US/HK/CN sector-leader swing pullback scanner"
    )
    parser.add_argument(
        "--market",
        required=True,
        type=str.lower,
        choices=SUPPORTED_MARKETS,
        help="Target market code (us, hk, or cn)",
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
