"""Strategy parameter comparison sandbox CLI (4-state 5-year lookahead-free audit).

Compares a baseline MarketConfig (from a git ref or JSON file) against a candidate
MarketConfig (defaulting to current markets/{market}/config.json) using local chart
JSON caches and the real core.indicators + core.signals state machine.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Any, Sequence

import numpy as np
import pandas as pd

from core.indicators import compute_indicators, prepare_adjusted_ohlcv
from core.models import MarketConfig, Watchlist
from core.signals import (
    STATE_LEFT_BUY,
    STATE_RIGHT_BUY,
    STATE_RISK_EXIT,
    STATE_TAKE_PROFIT,
    evaluate_stock_signals,
)
from core.storage import atomic_write_json, load_json_if_exists

SUPPORTED_MARKETS = ("us", "hk", "cn")
RAPID_CHOP_TRADING_DAYS = 130  # ~6 months
CRASH_THRESHOLD_PCT = -8.0
SOLD_EARLY_THRESHOLD_PCT = 8.0


def _norm_zero(val: float | None, ndigits: int) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    r = round(val, ndigits)
    return 0.0 if r == 0.0 else r


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_config_from_git_ref(repo_root: Path, git_ref: str, market_slug: str) -> MarketConfig:
    """Load markets/{market_slug}/config.json from a git commit/tag without mutating workspace."""
    cleaned_ref = git_ref.strip()
    if not cleaned_ref or cleaned_ref.startswith("-"):
        raise ValueError(f"Invalid git ref: {git_ref!r}")
    spec = f"{cleaned_ref}:markets/{market_slug}/config.json"
    proc = subprocess.run(
        ["git", "show", spec],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15.0,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"git show {spec} failed: {err}")
    return MarketConfig.from_dict(json.loads(proc.stdout))


def load_cached_stock_frames(
    repo_root: Path,
    market_slug: str,
    watchlist: Watchlist,
    timezone_name: str,
) -> dict[str, pd.DataFrame]:
    """Build indicator DataFrames directly from cached public/data/charts/{market}/*.json."""
    charts_dir = repo_root / "public" / "data" / "charts" / market_slug
    frames: dict[str, pd.DataFrame] = {}
    for stock in watchlist.stocks:
        chart_path = charts_dir / f"{stock.ticker}.json"
        rows = load_json_if_exists(chart_path, default=None)
        if not isinstance(rows, list) or not rows:
            continue
        raw = pd.DataFrame(
            {
                "Date": [r.get("time") for r in rows],
                "Open": [r.get("open") for r in rows],
                "High": [r.get("high") for r in rows],
                "Low": [r.get("low") for r in rows],
                "Close": [r.get("close") for r in rows],
                "Adj Close": [r.get("close") for r in rows],
                "Volume": [r.get("volume") for r in rows],
            }
        )
        adj = prepare_adjusted_ohlcv(raw, timezone=timezone_name, ticker=stock.ticker)
        if adj.empty:
            continue
        frames[stock.ticker] = compute_indicators(adj)
    return frames


def _profit_factor(returns: list[float]) -> float | None:
    if not returns:
        return None
    wins = sum(r for r in returns if r > 0.0)
    losses = -sum(r for r in returns if r <= 0.0)
    if losses <= 0.0:
        return None if wins <= 0.0 else 99.99
    return _norm_zero(wins / losses, 2)


def _summarize_buy_bucket(records: list[dict[str, Any]]) -> dict[str, Any]:
    r10 = [r["r10"] for r in records if r["r10"] is not None]
    r20 = [r["r20"] for r in records if r["r20"] is not None]
    mae20 = [r["mae20"] for r in records if r["mae20"] is not None]
    n10 = len(r10)
    n20 = len(r20)
    return {
        "signals_total": len(records),
        "evaluated_10d": n10,
        "win_rate_10d_pct": _norm_zero(100.0 * sum(1 for x in r10 if x > 0.0) / n10, 1)
        if n10 > 0
        else None,
        "avg_return_10d_pct": _norm_zero(sum(r10) / n10, 2) if n10 > 0 else None,
        "evaluated_20d": n20,
        "win_rate_20d_pct": _norm_zero(100.0 * sum(1 for x in r20 if x > 0.0) / n20, 1)
        if n20 > 0
        else None,
        "avg_return_20d_pct": _norm_zero(sum(r20) / n20, 2) if n20 > 0 else None,
        "profit_factor_20d": _profit_factor(r20),
        "avg_max_dd_20d_pct": _norm_zero(sum(mae20) / len(mae20), 2) if mae20 else None,
        "crash_rate_20d_pct": _norm_zero(
            100.0 * sum(1 for x in r20 if x <= CRASH_THRESHOLD_PCT) / n20, 1
        )
        if n20 > 0
        else None,
    }


def evaluate_config_four_state(
    frames: dict[str, pd.DataFrame],
    watchlist: Watchlist,
    config: MarketConfig,
    *,
    recent_year: str | None = None,
) -> dict[str, Any]:
    """Run the real core.signals engine on all stocks and audit all 4 actionable states."""
    left_recs: list[dict[str, Any]] = []
    right_recs: list[dict[str, Any]] = []
    all_buy_recs: list[dict[str, Any]] = []
    tp_records: list[dict[str, Any]] = []
    re_records: list[dict[str, Any]] = []
    rapid_chop_total = 0
    latest_years: list[str] = []
    all_market_dates: set[str] = set()
    buy_dates: set[str] = set()
    growth_tickers_total = 0
    zero_buy_growth_tickers = 0

    stock_map = {s.ticker: s for s in watchlist.stocks}
    min_buy_spacing = config.signal_params.marker_cooldown_trading_days
    for ticker, ind_df in frames.items():
        stock = stock_map.get(ticker)
        if stock is None or ind_df.empty:
            continue
        if stock.risk_group == "growth_cyclical":
            growth_tickers_total += 1
        if len(ind_df) > 0:
            latest_years.append(pd.Timestamp(ind_df.index[-1]).strftime("%Y"))
            for ts in ind_df.index:
                all_market_dates.add(pd.Timestamp(ts).strftime("%Y-%m-%d"))

        full_cfg = replace(config, chart_days=max(config.chart_days, len(ind_df)))
        ev = evaluate_stock_signals(
            ind_df=ind_df,
            risk_group_name=stock.risk_group,
            config=full_cfg,
            full_history=True,
        )
        closes = ind_df["adj_close"].to_numpy(dtype=float)
        lows = ind_df["adj_low"].to_numpy(dtype=float)
        ma200 = ind_df["ma200"].to_numpy(dtype=float)
        date_to_idx = {
            pd.Timestamp(ts).strftime("%Y-%m-%d"): idx for idx, ts in enumerate(ind_df.index)
        }
        n = len(ind_df)
        re_bars: list[int] = []
        last_all_buy_idx = -10_000
        ticker_buy_count = 0

        for marker in ev.chart_markers:
            dt = str(marker["time"])
            st = str(marker["state"])
            idx = date_to_idx.get(dt)
            if idx is None:
                continue
            entry = closes[idx]
            if not math.isfinite(entry) or entry <= 0.0:
                continue

            r10 = (
                (closes[idx + 10] / entry - 1.0) * 100.0
                if idx + 10 < n and math.isfinite(closes[idx + 10])
                else None
            )
            r20 = (
                (closes[idx + 20] / entry - 1.0) * 100.0
                if idx + 20 < n and math.isfinite(closes[idx + 20])
                else None
            )
            mae20: float | None = None
            if idx + 20 < n and r20 is not None:
                win_lows = lows[idx + 1 : idx + 21]
                fin = win_lows[np.isfinite(win_lows)]
                if len(fin) > 0:
                    mae20 = (float(fin.min()) / entry - 1.0) * 100.0

            rec = {
                "ticker": ticker,
                "risk_group": stock.risk_group,
                "time": dt,
                "year": dt[:4],
                "state": st,
                "r10": r10,
                "r20": r20,
                "mae20": mae20,
                "above_ma200": bool(math.isfinite(ma200[idx]) and entry > ma200[idx]),
            }
            if st == STATE_LEFT_BUY:
                left_recs.append(rec)
                if (idx - last_all_buy_idx) >= min_buy_spacing:
                    all_buy_recs.append(rec)
                    last_all_buy_idx = idx
                    ticker_buy_count += 1
                    buy_dates.add(dt)
            elif st == STATE_RIGHT_BUY:
                right_recs.append(rec)
                if (idx - last_all_buy_idx) >= min_buy_spacing:
                    all_buy_recs.append(rec)
                    last_all_buy_idx = idx
                    ticker_buy_count += 1
                    buy_dates.add(dt)
            elif st == STATE_TAKE_PROFIT:
                tp_records.append(rec)
            elif st == STATE_RISK_EXIT:
                re_bars.append(idx)
                re_records.append(rec)

        if stock.risk_group == "growth_cyclical" and ticker_buy_count == 0:
            zero_buy_growth_tickers += 1

        rapid_chop_total += sum(
            1 for a, b in zip(re_bars, re_bars[1:]) if (b - a) <= RAPID_CHOP_TRADING_DAYS
        )

    sorted_dates = sorted(all_market_dates)
    active_dates = sorted_dates[200:] if len(sorted_dates) > 200 else sorted_dates
    active_date_set = set(active_dates)
    active_buy_count = sum(1 for r in all_buy_recs if r["time"] in active_date_set)
    max_drought_days = 0
    cur_drought = 0
    droughts_ge_20d = 0
    for d_str in active_dates:
        if d_str in buy_dates:
            if cur_drought >= 20:
                droughts_ge_20d += 1
            cur_drought = 0
        else:
            cur_drought += 1
            if cur_drought > max_drought_days:
                max_drought_days = cur_drought
    if cur_drought >= 20:
        droughts_ge_20d += 1
    buys_per_month = (
        _norm_zero(active_buy_count / max(len(active_dates) / 21.0, 1e-9), 1)
        if active_dates
        else None
    )

    target_year = recent_year or (max(latest_years) if latest_years else "")

    def_recs = [r for r in all_buy_recs if r["risk_group"] == "defensive"]
    growth_recs = [r for r in all_buy_recs if r["risk_group"] == "growth_cyclical"]
    recent_recs = [r for r in all_buy_recs if target_year and r["year"] == target_year]

    tp_r20 = [r["r20"] for r in tp_records if r["r20"] is not None]
    re_r20 = [r["r20"] for r in re_records if r["r20"] is not None]

    return {
        "market": config.market,
        "stocks_evaluated": len(frames),
        "recent_year": target_year,
        "left_buy": _summarize_buy_bucket(left_recs),
        "right_buy": _summarize_buy_bucket(right_recs),
        "all_buys": _summarize_buy_bucket(all_buy_recs),
        "by_risk_group": {
            "defensive": _summarize_buy_bucket(def_recs),
            "growth_cyclical": _summarize_buy_bucket(growth_recs),
        },
        "recent_year_buys": _summarize_buy_bucket(recent_recs),
        "cadence": {
            "active_trading_days": len(active_dates),
            "buys_per_month": buys_per_month,
            "max_buy_drought_days": max_drought_days,
            "droughts_ge_20d": droughts_ge_20d,
            "growth_stock_count": growth_tickers_total,
            "zero_buy_growth_stocks": zero_buy_growth_tickers,
        },
        "take_profit": {
            "signals_total": len(tp_records),
            "evaluated_20d": len(tp_r20),
            "bear_tp_count": sum(1 for r in tp_records if not r["above_ma200"]),
            "pullback_rate_20d_pct": _norm_zero(
                100.0 * sum(1 for x in tp_r20 if x <= 0.0) / len(tp_r20), 1
            )
            if tp_r20
            else None,
            "avg_return_20d_pct": _norm_zero(sum(tp_r20) / len(tp_r20), 2)
            if tp_r20
            else None,
            "sold_early_rate_20d_pct": _norm_zero(
                100.0 * sum(1 for x in tp_r20 if x >= SOLD_EARLY_THRESHOLD_PCT) / len(tp_r20),
                1,
            )
            if tp_r20
            else None,
        },
        "risk_exit": {
            "signals_total": len(re_records),
            "evaluated_20d": len(re_r20),
            "rapid_chop_count": rapid_chop_total,
            "drop_continue_rate_20d_pct": _norm_zero(
                100.0 * sum(1 for x in re_r20 if x < 0.0) / len(re_r20), 1
            )
            if re_r20
            else None,
            "avg_return_20d_pct": _norm_zero(sum(re_r20) / len(re_r20), 2)
            if re_r20
            else None,
        },
    }


def _fmt_num(val: float | None, *, suffix: str = "", signed: bool = False, digits: int = 2) -> str:
    if val is None:
        return "N/A"
    r = round(val, digits)
    if r == 0.0:
        r = 0.0
    if signed:
        return f"{r:+.{digits}f}{suffix}"
    return f"{r:.{digits}f}{suffix}"


def _fmt_delta(base: float | None, cand: float | None, *, suffix: str = "", digits: int = 2) -> str:
    if base is None or cand is None:
        return "-"
    diff = round(cand - base, digits)
    if diff == 0.0:
        diff = 0.0
    return f"{diff:+.{digits}f}{suffix}"


def format_comparison_report(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    baseline_label: str = "Baseline",
    candidate_label: str = "Candidate",
) -> str:
    """Format a readable side-by-side 4-state comparison report."""
    mkt = candidate["market"]
    yr = candidate.get("recent_year") or "Recent"
    lines: list[str] = [
        "=" * 92,
        f"[{mkt}] 策略参数 5 年对比报告 ({baseline_label} -> {candidate_label}) | 标的数={candidate['stocks_evaluated']}",
        "=" * 92,
        "",
        "【1. 买点质量对比（20日无未来函数回测，基于本地4位小数前复权缓存）】",
        f"  {'分组':<14} {'20d样本(旧->新)':>14} {'20日胜率':>18} {'20日均益':>18} {'盈亏比PF':>15} {'均回撤':>16} {'暴跌率':>14}",
    ]

    buy_rows = [
        ("ALL_BUYS", baseline["all_buys"], candidate["all_buys"]),
        ("LEFT_BUY", baseline["left_buy"], candidate["left_buy"]),
        ("RIGHT_BUY", baseline["right_buy"], candidate["right_buy"]),
        ("defensive", baseline["by_risk_group"]["defensive"], candidate["by_risk_group"]["defensive"]),
        ("growth_cyc", baseline["by_risk_group"]["growth_cyclical"], candidate["by_risk_group"]["growth_cyclical"]),
        (f"year_{yr}", baseline["recent_year_buys"], candidate["recent_year_buys"]),
    ]
    for name, b, c in buy_rows:
        n_s = f"{b['evaluated_20d']}->{c['evaluated_20d']}"
        wr_s = f"{_fmt_num(b['win_rate_20d_pct'], suffix='%', digits=1)}->{_fmt_num(c['win_rate_20d_pct'], suffix='%', digits=1)}"
        avg_s = f"{_fmt_num(b['avg_return_20d_pct'], suffix='%', signed=True)}->{_fmt_num(c['avg_return_20d_pct'], suffix='%', signed=True)}"
        pf_s = f"{_fmt_num(b['profit_factor_20d'])}->{_fmt_num(c['profit_factor_20d'])}"
        dd_s = f"{_fmt_num(b['avg_max_dd_20d_pct'], suffix='%')}->{_fmt_num(c['avg_max_dd_20d_pct'], suffix='%')}"
        cr_s = f"{_fmt_num(b['crash_rate_20d_pct'], suffix='%', digits=1)}->{_fmt_num(c['crash_rate_20d_pct'], suffix='%', digits=1)}"
        lines.append(
            f"  {name:<14} {n_s:>14} {wr_s:>18} {avg_s:>18} {pf_s:>15} {dd_s:>16} {cr_s:>14}"
        )

    b_tp, c_tp = baseline["take_profit"], candidate["take_profit"]
    b_re, c_re = baseline["risk_exit"], candidate["risk_exit"]
    lines.extend(
        [
            "",
            "【2. 止盈 (TAKE_PROFIT) 与风控离场 (RISK_EXIT) 去噪对比】",
            f"  TAKE_PROFIT : 次数 {b_tp['signals_total']} -> {c_tp['signals_total']} "
            f"({c_tp['signals_total'] - b_tp['signals_total']:+d}) | "
            f"熊市(<MA200)乱弹 {b_tp['bear_tp_count']} -> {c_tp['bear_tp_count']} | "
            f"20日回落率 {_fmt_num(b_tp['pullback_rate_20d_pct'], suffix='%', digits=1)} -> "
            f"{_fmt_num(c_tp['pullback_rate_20d_pct'], suffix='%', digits=1)} | "
            f"卖飞率(>=+8%) {_fmt_num(b_tp['sold_early_rate_20d_pct'], suffix='%', digits=1)} -> "
            f"{_fmt_num(c_tp['sold_early_rate_20d_pct'], suffix='%', digits=1)}",
            f"  RISK_EXIT   : 次数 {b_re['signals_total']} -> {c_re['signals_total']} "
            f"({c_re['signals_total'] - b_re['signals_total']:+d}) | "
            f"半年内反复刷屏 {b_re['rapid_chop_count']} -> {c_re['rapid_chop_count']} | "
            f"20日续跌率 {_fmt_num(b_re['drop_continue_rate_20d_pct'], suffix='%', digits=1)} -> "
            f"{_fmt_num(c_re['drop_continue_rate_20d_pct'], suffix='%', digits=1)}",
            "",
            "【3. 核心指标增量与频率/空窗对比（Candidate - Baseline）】",
            f"  ALL_BUYS 20日胜率 {_fmt_delta(baseline['all_buys']['win_rate_20d_pct'], candidate['all_buys']['win_rate_20d_pct'], suffix='%', digits=1)} | "
            f"均益 {_fmt_delta(baseline['all_buys']['avg_return_20d_pct'], candidate['all_buys']['avg_return_20d_pct'], suffix='%')} | "
            f"盈亏比 {_fmt_delta(baseline['all_buys']['profit_factor_20d'], candidate['all_buys']['profit_factor_20d'])} | "
            f"回撤 {_fmt_delta(baseline['all_buys']['avg_max_dd_20d_pct'], candidate['all_buys']['avg_max_dd_20d_pct'], suffix='%')}",
            f"  频率与空窗  : 月均买点 {_fmt_num((baseline.get('cadence') or {}).get('buys_per_month'), suffix='次/月', digits=1)} -> "
            f"{_fmt_num((candidate.get('cadence') or {}).get('buys_per_month'), suffix='次/月', digits=1)} | "
            f"最长无买点空窗 {(baseline.get('cadence') or {}).get('max_buy_drought_days', 0)}交易日 -> "
            f"{(candidate.get('cadence') or {}).get('max_buy_drought_days', 0)}交易日 "
            f"(>=20交易日空窗 {(baseline.get('cadence') or {}).get('droughts_ge_20d', 0)} -> "
            f"{(candidate.get('cadence') or {}).get('droughts_ge_20d', 0)} 次) | "
            f"0买点成长股 {(baseline.get('cadence') or {}).get('zero_buy_growth_stocks', 0)}/{(baseline.get('cadence') or {}).get('growth_stock_count', 0)} -> "
            f"{(candidate.get('cadence') or {}).get('zero_buy_growth_stocks', 0)}/{(candidate.get('cadence') or {}).get('growth_stock_count', 0)}",
        ]
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare baseline vs candidate strategy config across 4 signal states on 5y cached charts"
    )
    parser.add_argument(
        "--market",
        default="all",
        type=str.lower,
        choices=("us", "hk", "cn", "all"),
        help="Target market (default: all)",
    )
    parser.add_argument(
        "--baseline-git-ref",
        default=None,
        help="Git ref (tag/commit/branch) to load baseline markets/{market}/config.json from (e.g. v1.5.0)",
    )
    parser.add_argument(
        "--baseline-config",
        type=Path,
        default=None,
        help="Explicit baseline config JSON path (requires single --market us|hk)",
    )
    parser.add_argument(
        "--candidate-config",
        type=Path,
        default=None,
        help="Explicit candidate config JSON path (defaults to working-tree markets/{market}/config.json)",
    )
    parser.add_argument(
        "--recent-year",
        default=None,
        help="Optional 4-digit year for recent-period spotlight (defaults to latest year in data)",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write structured comparison JSON",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Optional repository root path (defaults to project root)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = build_parser().parse_args(argv)
    root = (
        args.repo_root.resolve()
        if args.repo_root is not None
        else Path(__file__).resolve().parent.parent
    )

    if args.baseline_git_ref and args.baseline_config:
        print("错误：--baseline-git-ref 与 --baseline-config 只能二选一。")
        return 2
    if not args.baseline_git_ref and not args.baseline_config:
        print("错误：请指定 --baseline-git-ref（如 v1.5.0）或 --baseline-config。")
        return 2
    if args.market == "all" and (args.baseline_config or args.candidate_config):
        print("错误：传入单文件 --baseline-config / --candidate-config 时，请指定单个 --market us、hk 或 cn。")
        return 2

    markets = SUPPORTED_MARKETS if args.market == "all" else (args.market,)
    results: dict[str, dict[str, Any]] = {}

    for mkt in markets:
        market_dir = root / "markets" / mkt
        watchlist = Watchlist.from_dict(_load_json(market_dir / "watchlist.json"))
        cand_path = args.candidate_config or (market_dir / "config.json")
        cand_cfg = MarketConfig.from_dict(_load_json(cand_path))

        if args.baseline_git_ref:
            base_cfg = load_config_from_git_ref(root, args.baseline_git_ref, mkt)
            base_label = args.baseline_git_ref
        else:
            base_cfg = MarketConfig.from_dict(_load_json(args.baseline_config))
            base_label = args.baseline_config.name
        cand_label = args.candidate_config.name if args.candidate_config else "working-tree"

        frames = load_cached_stock_frames(root, mkt, watchlist, cand_cfg.timezone)
        if not frames:
            print(f"[{mkt.upper()}] 未找到本地图表缓存 public/data/charts/{mkt}/，请先运行 scripts.scan。")
            return 1

        base_eval = evaluate_config_four_state(
            frames, watchlist, base_cfg, recent_year=args.recent_year
        )
        cand_eval = evaluate_config_four_state(
            frames, watchlist, cand_cfg, recent_year=args.recent_year
        )
        results[mkt] = {
            "baseline_label": base_label,
            "candidate_label": cand_label,
            "baseline": base_eval,
            "candidate": cand_eval,
        }
        print(
            format_comparison_report(
                base_eval,
                cand_eval,
                baseline_label=base_label,
                candidate_label=cand_label,
            )
        )
        print()

    if args.json_out is not None:
        atomic_write_json(args.json_out, results)
        print(f"Saved JSON comparison report to {args.json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
