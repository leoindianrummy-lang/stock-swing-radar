"""Pool-level 5-year historical signal backtest & sector RS evaluation CLI."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any, Sequence

from core.signals import compute_pool_backtest_summary
from core.storage import atomic_write_json, load_json_if_exists

SUPPORTED_MARKETS = ("us", "hk", "cn")


def build_market_backtest_summary(
    snapshot: dict[str, Any],
    *,
    min_samples: int = 3,
) -> dict[str, Any]:
    """Compute weighted market-wide, per-sector, and per-stock 5y backtest + RS audit summary."""
    items = list(snapshot.get("items") or [])
    core_summary = compute_pool_backtest_summary(
        items,
        sector_summary=snapshot.get("sector_summary"),
        min_samples=min_samples,
    )
    return {
        "market": str(snapshot.get("market") or "UNKNOWN"),
        "as_of": str(snapshot.get("as_of") or "N/A"),
        "regime": str(snapshot.get("regime") or "UNKNOWN"),
        "primary_benchmark": snapshot.get("primary_benchmark"),
        **core_summary,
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
    ]
    if "right_reversal" in summary["pool"]:
        labels.append(("right_reversal", "  RIGHT_REV"))
    if "trend_pullback" in summary["pool"]:
        labels.append(("trend_pullback", "  TREND_PB"))
    labels.append(("all_buys", "ALL_BUYS"))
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
        description="Summarize 5-year historical backtest and sector relative strength across US/HK/CN pools"
    )
    parser.add_argument(
        "--market",
        default="all",
        type=str.lower,
        choices=("us", "hk", "cn", "all"),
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
