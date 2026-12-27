"""Weekend sector-rotation, weekly-uptrend, and upcoming-earnings digest CLI."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import math
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from core.notify import (
    DeliveryResult,
    HttpPostFn,
    _default_http_post_json,
    has_configured_channels,
    send_bark,
    send_dingtalk,
    send_serverchan,
    send_wechat_work,
)
from core.signals import (
    FLAG_FETCH_FAILED,
    FLAG_PULLBACK_READY,
    FLAG_WEEKLY_UPTREND,
    STATE_LEFT_BUY,
    STATE_RIGHT_BUY,
    STATE_RISK_EXIT,
    STATE_WATCH_PULLBACK,
    SUBTYPE_TREND_PULLBACK,
    compute_sector_summary,
)
from core.storage import load_json_if_exists

SUPPORTED_MARKETS = ("us", "hk", "cn")
EXIT_CODE_OK = 0
EXIT_CODE_NO_DATA = 1
EXIT_CODE_NOTIFY_FAILED = 3

_REGIME_CN = {
    "NORMAL": "正常",
    "CAUTION": "谨慎",
    "RISK_OFF": "偏弱",
    "UNKNOWN": "未知",
}


def _to_finite(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _fmt_pct(val: float | None, digits: int = 1) -> str:
    if val is None:
        return "N/A"
    r = round(val, digits)
    if r == 0.0:
        r = 0.0
    return f"{r:+.{digits}f}%"


def _parse_iso_date(raw: Any) -> date | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def build_weekly_digest(
    snapshots: Mapping[str, dict[str, Any]],
    *,
    reference_date: date | None = None,
    earnings_horizon_days: int = 7,
) -> dict[str, Any]:
    """Build structured weekly sector-rotation & upcoming-earnings digest across loaded markets."""
    as_of_dates: list[date] = []
    for snap in snapshots.values():
        d = _parse_iso_date(snap.get("as_of"))
        if d is not None:
            as_of_dates.append(d)
    if reference_date is not None:
        ref_date = reference_date
    else:
        today_cst = datetime.now(timezone(timedelta(hours=8))).date()
        ref_date = max([today_cst, *as_of_dates]) if as_of_dates else today_cst
    horizon_end = ref_date + timedelta(days=max(1, earnings_horizon_days))

    market_sections: list[dict[str, Any]] = []
    for slug in SUPPORTED_MARKETS:
        snap = snapshots.get(slug)
        if not isinstance(snap, dict) or not snap.get("items"):
            continue
        items = list(snap.get("items") or [])
        valid_items = [
            it for it in items if FLAG_FETCH_FAILED not in (it.get("flags") or [])
        ]
        sectors = list(snap.get("sector_summary") or compute_sector_summary(items))
        ranked_sectors = [
            row for row in sectors if _to_finite(row.get("avg_rs_20_pct")) is not None
        ]
        top_sectors = ranked_sectors[:3]
        remaining_sectors = ranked_sectors[3:]
        bottom_sectors = (
            list(reversed(remaining_sectors[-min(3, len(remaining_sectors)) :]))
            if remaining_sectors
            else []
        )

        buys: list[dict[str, Any]] = []
        weekly_up_items: list[dict[str, Any]] = []
        ready_items: list[dict[str, Any]] = []
        risk_exit_count = 0
        watch_count = 0
        upcoming_earnings: list[dict[str, Any]] = []

        for it in valid_items:
            flags = set(it.get("flags") or [])
            st = str(it.get("state") or "")
            metrics = it.get("metrics") or {}
            rs20 = _to_finite(metrics.get("rs_20_pct"))
            is_wk = FLAG_WEEKLY_UPTREND in flags
            if is_wk:
                weekly_up_items.append(
                    {
                        "ticker": str(it["ticker"]),
                        "name": str(it.get("name") or it["ticker"]),
                        "sector": str(it.get("sector") or ""),
                        "state": st,
                        "rs_20_pct": rs20,
                    }
                )
            if st in (STATE_RIGHT_BUY, STATE_LEFT_BUY):
                buys.append(
                    {
                        "ticker": str(it["ticker"]),
                        "name": str(it.get("name") or it["ticker"]),
                        "sector": str(it.get("sector") or ""),
                        "state": st,
                        "signal_subtype": it.get("signal_subtype"),
                        "weekly_uptrend": is_wk,
                        "rs_20_pct": rs20,
                        "price_raw": it.get("price_raw"),
                    }
                )
            elif st == STATE_RISK_EXIT:
                risk_exit_count += 1
            elif st == STATE_WATCH_PULLBACK:
                watch_count += 1
                if FLAG_PULLBACK_READY in flags:
                    ready_items.append(
                        {
                            "ticker": str(it["ticker"]),
                            "name": str(it.get("name") or it["ticker"]),
                            "sector": str(it.get("sector") or ""),
                            "rs_20_pct": rs20,
                        }
                    )

            meta = it.get("market_meta") or {}
            ed = _parse_iso_date(meta.get("earnings_date"))
            if ed is not None and ref_date <= ed <= horizon_end:
                upcoming_earnings.append(
                    {
                        "ticker": str(it["ticker"]),
                        "name": str(it.get("name") or it["ticker"]),
                        "earnings_date": ed.isoformat(),
                        "state": st,
                    }
                )

        buys.sort(
            key=lambda x: (
                0 if x["weekly_uptrend"] else 1,
                0 if x["state"] == STATE_RIGHT_BUY else 1,
                -(x["rs_20_pct"] if x["rs_20_pct"] is not None else -1e9),
                x["ticker"],
            )
        )
        weekly_up_items.sort(
            key=lambda x: (
                -(x["rs_20_pct"] if x["rs_20_pct"] is not None else -1e9),
                x["ticker"],
            )
        )
        ready_items.sort(
            key=lambda x: (
                -(x["rs_20_pct"] if x["rs_20_pct"] is not None else -1e9),
                x["ticker"],
            )
        )
        upcoming_earnings.sort(key=lambda x: (x["earnings_date"], x["ticker"]))

        market_sections.append(
            {
                "slug": slug,
                "market": str(snap.get("market") or slug.upper()),
                "currency": str(snap.get("currency") or ""),
                "as_of": str(snap.get("as_of") or "N/A"),
                "regime": str(snap.get("regime") or "UNKNOWN"),
                "primary_benchmark": snap.get("primary_benchmark"),
                "valid_count": len(valid_items),
                "total_count": len(items),
                "top_sectors": top_sectors,
                "bottom_sectors": bottom_sectors,
                "buys": buys,
                "weekly_uptrend_count": len(weekly_up_items),
                "top_weekly_uptrend": weekly_up_items[:5],
                "risk_exit_count": risk_exit_count,
                "watch_count": watch_count,
                "pullback_ready_items": ready_items,
                "upcoming_earnings": upcoming_earnings,
            }
        )

    return {
        "reference_date": ref_date.isoformat(),
        "earnings_horizon_end": horizon_end.isoformat(),
        "markets": market_sections,
    }


def format_weekly_markdown(
    digest: dict[str, Any],
    *,
    dashboard_url: str | None = None,
) -> tuple[str, str]:
    """Render mobile-friendly Markdown weekly rotation digest (includes DingTalk keyword '波段')."""
    ref_str = digest["reference_date"]
    title = f"[波段周报] 美/港/A股一周板块轮动与财报预警 ({ref_str})"
    lines: list[str] = [f"### 美/港/A股波段板块轮动周报 ({ref_str})"]

    for sec in digest.get("markets") or []:
        regime = sec["regime"]
        regime_cn = _REGIME_CN.get(regime, regime)
        bench = sec.get("primary_benchmark") or "-"
        lines.append("")
        lines.append(
            f"#### [{sec['market']}] 数据日 {sec['as_of']} · 大盘 `{regime}` ({regime_cn}) · 基准 {bench}"
        )
        ready_list = sec.get("pullback_ready_items") or []
        ready_part = f" (⚡待启动 {len(ready_list)})" if ready_list else ""
        lines.append(
            f"- **池内概览**: 有效 {sec['valid_count']}/{sec['total_count']} 只 · "
            f"买点 {len(sec['buys'])} · 观察 {sec['watch_count']}{ready_part} · 离场 {sec['risk_exit_count']} · "
            f"周线多头 {sec['weekly_uptrend_count']} 只"
        )

        top_s = sec.get("top_sectors") or []
        if top_s:
            top_txt = " / ".join(
                f"{r['sector']} {_fmt_pct(_to_finite(r.get('avg_rs_20_pct')))} (周多 {r.get('weekly_uptrend_count', 0)}/{r.get('valid_count', r.get('count', 0))})"
                for r in top_s
            )
            lines.append(f"- **强势板块 Top {len(top_s)}**: {top_txt}")

        bot_s = sec.get("bottom_sectors") or []
        if bot_s:
            bot_txt = " / ".join(
                f"{r['sector']} {_fmt_pct(_to_finite(r.get('avg_rs_20_pct')))}"
                for r in bot_s
            )
            lines.append(f"- **偏弱板块 Bottom {len(bot_s)}**: {bot_txt}")

        buys = sec.get("buys") or []
        if buys:
            buy_txt = "、".join(
                f"{b['ticker']} {b['name']}{'[顺势回踩]' if b.get('signal_subtype') == SUBTYPE_TREND_PULLBACK else ''}"
                f"{'★' if b['weekly_uptrend'] else ''} ({_fmt_pct(b['rs_20_pct'])})"
                for b in buys[:6]
            )
            more_s = f" 等共 {len(buys)} 只" if len(buys) > 6 else ""
            lines.append(f"- **当前买点信号**: {buy_txt}{more_s}")

        if ready_list:
            ready_txt = "、".join(
                f"⚡{r['ticker']}({r['name']} {_fmt_pct(r['rs_20_pct'])})"
                for r in ready_list[:5]
            )
            more_r = f" 等共 {len(ready_list)} 只" if len(ready_list) > 5 else ""
            lines.append(f"- **企稳待启动 (⚡)**: {ready_txt}{more_r}")

        wk_top = sec.get("top_weekly_uptrend") or []
        if wk_top:
            wk_txt = "、".join(
                f"{w['ticker']}({w['name']} {_fmt_pct(w['rs_20_pct'])})"
                for w in wk_top[:5]
            )
            lines.append(f"- **周线多头领涨**: {wk_txt}")

        earnings = sec.get("upcoming_earnings") or []
        if earnings:
            e_txt = "、".join(
                f"{e['ticker']} {e['name']} ({e['earnings_date']})"
                for e in earnings
            )
            lines.append(f"- **未来7日财报预警**: {e_txt}")

    if dashboard_url and dashboard_url.strip():
        lines.append("")
        lines.append(f"[打开美/港/A股波段雷达看板]({dashboard_url.strip()})")

    return title, "\n".join(lines)


def format_weekly_plain(digest: dict[str, Any]) -> tuple[str, str]:
    """Render concise plain-text weekly digest for Bark."""
    ref_str = digest["reference_date"]
    title = f"[波段周报] 美/港/A股板块轮动 ({ref_str})"
    lines: list[str] = []
    for sec in digest.get("markets") or []:
        regime_cn = _REGIME_CN.get(sec["regime"], sec["regime"])
        top_names = "/".join(
            f"{r['sector']}{_fmt_pct(_to_finite(r.get('avg_rs_20_pct')))}"
            for r in (sec.get("top_sectors") or [])[:2]
        )
        e_count = len(sec.get("upcoming_earnings") or [])
        e_part = f" · 近7日财报{e_count}只" if e_count else ""
        lines.append(
            f"[{sec['market']}] 大盘{regime_cn} · 强板块:{top_names or '-'} · "
            f"买点{len(sec['buys'])}/周多{sec['weekly_uptrend_count']}/离场{sec['risk_exit_count']}{e_part}"
        )
    return title, "\n".join(lines) if lines else "暂无可用行情快照。"


def dispatch_weekly_digest(
    digest: dict[str, Any],
    *,
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
    http_post: HttpPostFn = _default_http_post_json,
) -> list[DeliveryResult]:
    """Send weekly rotation digest to all configured external push channels."""
    if dry_run:
        return []
    source_env = env if env is not None else os.environ
    wechat_url = (source_env.get("WECHAT_WORK_WEBHOOK_URL") or "").strip()
    dingtalk_url = (source_env.get("DINGTALK_WEBHOOK_URL") or "").strip()
    dingtalk_secret = (source_env.get("DINGTALK_SECRET") or "").strip() or None
    serverchan_key = (source_env.get("SERVERCHAN_SENDKEY") or "").strip()
    bark_url = (source_env.get("BARK_URL") or "").strip()
    dashboard_url = (source_env.get("DASHBOARD_URL") or "").strip() or None

    if not any((wechat_url, dingtalk_url, serverchan_key, bark_url)):
        return []

    title_md, body_md = format_weekly_markdown(digest, dashboard_url=dashboard_url)
    title_plain, body_plain = format_weekly_plain(digest)

    results: list[DeliveryResult] = []
    if wechat_url:
        results.append(send_wechat_work(wechat_url, body_md, http_post=http_post))
    if dingtalk_url:
        results.append(
            send_dingtalk(
                dingtalk_url,
                title_md,
                body_md,
                secret=dingtalk_secret,
                http_post=http_post,
            )
        )
    if serverchan_key:
        results.append(send_serverchan(serverchan_key, title_md, body_md, http_post=http_post))
    if bark_url:
        results.append(
            send_bark(
                bark_url,
                title_plain,
                body_plain,
                click_url=dashboard_url,
                http_post=http_post,
            )
        )
    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate and optionally push weekend US/HK/CN sector rotation & earnings digest"
    )
    parser.add_argument(
        "--market",
        default="all",
        type=str.lower,
        choices=("us", "hk", "cn", "all"),
        help="Target market(s) to include (default: all)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print preview only without sending external notifications",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Optional reference date YYYY-MM-DD for upcoming earnings window",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Optional repository root path (defaults to current project root)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = (
        args.repo_root.resolve()
        if args.repo_root is not None
        else Path(__file__).resolve().parent.parent
    )
    targets = SUPPORTED_MARKETS if args.market == "all" else (args.market,)
    snapshots: dict[str, dict[str, Any]] = {}
    for slug in targets:
        snap = load_json_if_exists(root / "public" / "data" / f"{slug}.json", default=None)
        if isinstance(snap, dict) and snap.get("items"):
            snapshots[slug] = snap

    if not snapshots:
        print("Error: no valid market snapshot JSON found under public/data/", file=sys.stderr)
        return EXIT_CODE_NO_DATA

    ref_date = _parse_iso_date(args.as_of) if args.as_of else None
    if args.as_of and ref_date is None:
        print(f"Error: invalid --as-of date: {args.as_of}", file=sys.stderr)
        return EXIT_CODE_NO_DATA

    digest = build_weekly_digest(snapshots, reference_date=ref_date)
    dashboard_url = (os.environ.get("DASHBOARD_URL") or "").strip() or None
    title, body = format_weekly_markdown(digest, dashboard_url=dashboard_url)
    print(title)
    print("=" * 72)
    print(body)

    if args.dry_run:
        print("\n[--dry-run active; no external notifications sent]")
        return EXIT_CODE_OK

    if not has_configured_channels():
        print("\n[No external push channels configured; preview only]")
        return EXIT_CODE_OK

    results = dispatch_weekly_digest(digest, dry_run=False)
    for r in results:
        status = "OK" if r.success else "FAILED"
        print(f"[weekly_report] channel={r.channel} status={status} detail={r.detail}")
    if results and not any(r.success for r in results):
        return EXIT_CODE_NOTIFY_FAILED
    return EXIT_CODE_OK


if __name__ == "__main__":
    raise SystemExit(main())
