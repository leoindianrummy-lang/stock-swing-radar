"""Pool-level 5-year historical signal backtest & sector RS evaluation CLI."""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
from typing import Any, Sequence

from core.signals import FLAG_FETCH_FAILED, FLAG_WEEKLY_UPTREND, compute_sector_summary
from core.storage import atomic_write_json, load_json_if_exists

SUPPORTED_MARKETS = ("us", "hk")


def _to_finite(val: Any) -> float | None:
    if val is None:
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _aggregate_bucket(items: list[dict[str, Any]], bucket_key: str) -> dict[str, Any]:
    sig_total = 0
    eval_10 = 0
    eval_20 = 0
    win_10_num = 0.0
    ret_10_num = 0.0
    win_20_num = 0.0
    ret_20_num = 0.0
    mdd_20_num = 0.0
    mdd_20_den = 0

    for item in items:
        if FLAG_FETCH_FAILED in (item.get("flags") or []):
            continue
        bt = (item.get("backtest") or {}).get(bucket_key) or {}
        sig_total += int(bt.get("signals_total") or 0)

        n10 = int(bt.get("evaluated_10d") or 0)
        wr10 = _to_finite(bt.get("win_rate_10d_pct"))
        ar10 = _to_finite(bt.get("avg_return_10d_pct"))
        if n10 > 0 and wr10 is not None and ar10 is not None:
            eval_10 += n10
            win_10_num += wr10 * n10
            ret_10_num += ar10 * n10

        n20 = int(bt.get("evaluated_20d") or 0)
        wr20 = _to_finite(bt.get("win_rate_20d_pct"))
        ar20 = _to_finite(bt.get("avg_return_20d_pct"))
        mdd20 = _to_finite(bt.get("avg_max_dd_20d_pct"))
        if n20 > 0 and wr20 is not None and ar20 is not None:
            eval_20 += n20
            win_20_num += wr20 * n20
            ret_20_num += ar20 * n20
            if mdd20 is not None:
                mdd_20_num += mdd20 * n20
                mdd_20_den += n20

    return {
        "signals_total": sig_total,
        "evaluated_10d": eval_10,
        "win_rate_10d_pct": round(win_10_num / eval_10, 1) if eval_10 > 0 else None,
        "avg_return_10d_pct": round(ret_10_num / eval_10, 2) if eval_10 > 0 else None,
        "evaluated_20d": eval_20,
        "win_rate_20d_pct": round(win_20_num / eval_20, 1) if eval_20 > 0 else None,
        "avg_return_20d_pct": round(ret_20_num / eval_20, 2) if eval_20 > 0 else None,
        "avg_max_dd_20d_pct": round(mdd_20_num / mdd_20_den, 2) if mdd_20_den > 0 else None,
    }


def build_market_backtest_summary(
    snapshot: dict[str, Any],
    *,
    min_samples: int = 3,
) -> dict[str, Any]:
    """Compute weighted market-wide, per-sector, and per-stock 5y backtest + RS audit summary."""
    items = list(snapshot.get("items") or [])
    valid_items = [it for it in items if FLAG_FETCH_FAILED not in (it.get("flags") or [])]

    pool_buckets = {
        key: _aggregate_bucket(valid_items, key)
        for key in ("left_buy", "right_buy", "all_buys")
    }

    sector_base = snapshot.get("sector_summary") or compute_sector_summary(items)
    items_by_sector: dict[str, list[dict[str, Any]]] = {}
    for it in valid_items:
        sec = str(it.get("sector") or "未分类")
        items_by_sector.setdefault(sec, []).append(it)

    sector_rows: list[dict[str, Any]] = []
    for row in sector_base:
        sec = str(row["sector"])
        agg = _aggregate_bucket(items_by_sector.get(sec, []), "all_buys")
        valid_cnt = (
            int(row["valid_count"])
            if row.get("valid_count") is not None
            else len(items_by_sector.get(sec, []))
        )
        sector_rows.append(
            {
                "sector": sec,
                "count": int(row.get("count") or len(items_by_sector.get(sec, []))),
                "valid_count": valid_cnt,
                "avg_rs_20_pct": _to_finite(row.get("avg_rs_20_pct")),
                "avg_rs_60_pct": _to_finite(row.get("avg_rs_60_pct")),
                "weekly_uptrend_count": int(row.get("weekly_uptrend_count") or 0),
                "strength_tier": str(row.get("strength_tier") or "UNKNOWN"),
                "evaluated_20d": agg["evaluated_20d"],
                "win_rate_20d_pct": agg["win_rate_20d_pct"],
                "avg_return_20d_pct": agg["avg_return_20d_pct"],
                "avg_max_dd_20d_pct": agg["avg_max_dd_20d_pct"],
            }
        )

    stock_rows: list[dict[str, Any]] = []
    for it in valid_items:
        bt_all = (it.get("backtest") or {}).get("all_buys") or {}
        metrics = it.get("metrics") or {}
        flags = set(it.get("flags") or [])
        stock_rows.append(
            {
                "ticker": str(it["ticker"]),
                "name": str(it.get("name") or it["ticker"]),
                "sector": str(it.get("sector") or ""),
                "state": str(it.get("state") or ""),
                "rs_20_pct": _to_finite(metrics.get("rs_20_pct")),
                "rs_60_pct": _to_finite(metrics.get("rs_60_pct")),
                "weekly_uptrend": FLAG_WEEKLY_UPTREND in flags,
                "evaluated_20d": int(bt_all.get("evaluated_20d") or 0),
                "win_rate_20d_pct": _to_finite(bt_all.get("win_rate_20d_pct")),
                "avg_return_20d_pct": _to_finite(bt_all.get("avg_return_20d_pct")),
                "avg_max_dd_20d_pct": _to_finite(bt_all.get("avg_max_dd_20d_pct")),
            }
        )

    eligible = [
        r
        for r in stock_rows
        if r["evaluated_20d"] >= min_samples and r["win_rate_20d_pct"] is not None
    ]
    ranked_desc = sorted(
        eligible,
        key=lambda r: (
            -(r["win_rate_20d_pct"] if r["win_rate_20d_pct"] is not None else -1e9),
            -(r["avg_return_20d_pct"] if r["avg_return_20d_pct"] is not None else -1e9),
            -r["evaluated_20d"],
            r["ticker"],
        ),
    )
    low_sample = [
        r
        for r in stock_rows
        if r["evaluated_20d"] < min_samples or r["win_rate_20d_pct"] is None
    ]

    return {
        "market": str(snapshot.get("market") or "UNKNOWN"),
        "as_of": str(snapshot.get("as_of") or "N/A"),
        "regime": str(snapshot.get("regime") or "UNKNOWN"),
        "primary_benchmark": snapshot.get("primary_benchmark"),
        "stock_count": len(items),
        "valid_stock_count": len(valid_items),
        "min_samples": min_samples,
        "pool": pool_buckets,
        "sectors": sector_rows,
        "ranked_stocks": ranked_desc,
        "low_sample_stocks": low_sample,
    }


def _fmt_opt_pct(val: float | None, *, signed: bool = True, digits: int = 2) -> str:
    if val is None:
        return "N/A"
    rounded = round(val, digits)
    if rounded == 0.0:
        rounded = 0.0
    if signed:
        return f"{rounded:+.{digits}f}%"
    return f"{rounded:.{digits}f}%"


def format_backtest_report(summary: dict[str, Any], *, top_n: int = 10) -> str:
    """Format a human-readable terminal report for a market's 5y backtest + sector RS."""
    bench = summary.get("primary_benchmark") or "N/A"
    lines: list[str] = [
        "=" * 84,
        f"[{summary['market']}] 全池回测与板块强弱体检报告 | as_of={summary['as_of']} | "
        f"regime={summary['regime']} | 基准={bench} | 标的={summary['valid_stock_count']}/{summary['stock_count']}",
        "=" * 84,
        "",
        "【1. 市场总览（按样本数加权）】",
        f"  {'信号类型':<12} {'总信号':>6} {'10日胜率':>9} {'10日均益':>9} {'20日样本':>8} {'20日胜率':>9} {'20日均益':>9} {'20日均回撤':>10}",
    ]
    labels = [
        ("left_buy", "LEFT_BUY"),
        ("right_buy", "RIGHT_BUY"),
        ("all_buys", "ALL_BUYS"),
    ]
    for key, label in labels:
        b = summary["pool"][key]
        lines.append(
            f"  {label:<12} {b['signals_total']:>6d} "
            f"{_fmt_opt_pct(b['win_rate_10d_pct'], signed=False, digits=1):>9} "
            f"{_fmt_opt_pct(b['avg_return_10d_pct']):>9} "
            f"{b['evaluated_20d']:>8d} "
            f"{_fmt_opt_pct(b['win_rate_20d_pct'], signed=False, digits=1):>9} "
            f"{_fmt_opt_pct(b['avg_return_20d_pct']):>9} "
            f"{_fmt_opt_pct(b['avg_max_dd_20d_pct'], signed=False):>10}"
        )

    lines.append("")
    lines.append("【2. 板块强弱排行（按 20 日相对大盘强度 RS20 降序）】")
    lines.append(
        f"  {'板块':<14} {'家数':>4} {'RS20':>8} {'RS60':>8} {'周线多头':>8} {'20日胜率(样本)':>15} {'20日均益':>9}"
    )
    for row in summary["sectors"]:
        wr_s = (
            f"{row['win_rate_20d_pct']:.1f}% ({row['evaluated_20d']})"
            if row["win_rate_20d_pct"] is not None
            else f"- ({row['evaluated_20d']})"
        )
        denom = row.get("valid_count", row["count"])
        lines.append(
            f"  {row['sector']:<14} {row['count']:>4d} "
            f"{_fmt_opt_pct(row['avg_rs_20_pct']):>8} "
            f"{_fmt_opt_pct(row['avg_rs_60_pct']):>8} "
            f"{row['weekly_uptrend_count']:>3d}/{denom:<4d} "
            f"{wr_s:>15} "
            f"{_fmt_opt_pct(row['avg_return_20d_pct']):>9}"
        )

    ranked = summary["ranked_stocks"]
    min_s = summary["min_samples"]
    lines.append("")
    lines.append(f"【3. 个股历史体检 Top {min(top_n, len(ranked))}（20日样本 >= {min_s} 次）】")
    if not ranked:
        lines.append("  暂无满足样本门槛的标的")
    else:
        for r in ranked[:top_n]:
            wk = "周线多头" if r["weekly_uptrend"] else "周线偏弱"
            lines.append(
                f"  + {r['ticker']:<8} {r['name']:<10} [{r['sector']}] "
                f"20日胜率 {r['win_rate_20d_pct']:>5.1f}% (n={r['evaluated_20d']:<2d}) "
                f"均益 {_fmt_opt_pct(r['avg_return_20d_pct']):>7} "
                f"回撤 {_fmt_opt_pct(r['avg_max_dd_20d_pct'], signed=False):>7} | "
                f"RS20 {_fmt_opt_pct(r['rs_20_pct']):>7} ({wk})"
            )

        remaining = ranked[top_n:]
        tail = list(reversed(remaining[-min(top_n, len(remaining)) :])) if remaining else []
        if tail:
            lines.append("")
            lines.append(f"【4. 历史胜率偏低观察 Bottom {len(tail)}（可评估是否替换标的）】")
            for r in tail:
                lines.append(
                    f"  - {r['ticker']:<8} {r['name']:<10} [{r['sector']}] "
                    f"20日胜率 {r['win_rate_20d_pct']:>5.1f}% (n={r['evaluated_20d']:<2d}) "
                    f"均益 {_fmt_opt_pct(r['avg_return_20d_pct']):>7} "
                    f"回撤 {_fmt_opt_pct(r['avg_max_dd_20d_pct'], signed=False):>7} | "
                    f"RS20 {_fmt_opt_pct(r['rs_20_pct']):>7}"
                )

    low_sample = summary["low_sample_stocks"]
    if low_sample:
        names = "、".join(f"{r['ticker']}({r['evaluated_20d']}次)" for r in low_sample)
        lines.append("")
        lines.append(f"【样本不足 (<{min_s}次) 未参与排名】: {names}")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Summarize 5-year historical backtest and sector relative strength across US/HK pools"
    )
    parser.add_argument(
        "--market",
        default="all",
        type=str.lower,
        choices=("us", "hk", "all"),
        help="Target market to audit (default: all)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=8,
        help="Number of top/bottom stocks to print (default: 8)",
    )
    parser.add_argument(
        "--min-samples",
        type=int,
        default=3,
        help="Minimum 20d evaluated buy signals required for stock ranking (default: 3)",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to save structured JSON summary",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Optional repository root path (defaults to current project root)",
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
    markets = SUPPORTED_MARKETS if args.market == "all" else (args.market,)

    reports: dict[str, dict[str, Any]] = {}
    for mkt in markets:
        snap_path = root / "public" / "data" / f"{mkt}.json"
        snapshot = load_json_if_exists(snap_path, default=None)
        if not isinstance(snapshot, dict) or not snapshot.get("items"):
            print(f"[{mkt.upper()}] 未找到有效快照：{snap_path}，请先运行 scripts.scan 生成数据。")
            return 1
        summary = build_market_backtest_summary(snapshot, min_samples=max(1, args.min_samples))
        reports[mkt] = summary
        print(format_backtest_report(summary, top_n=max(1, args.top)))
        print()

    if args.json_out is not None:
        atomic_write_json(args.json_out, reports)
        print(f"Saved JSON backtest report to {args.json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
