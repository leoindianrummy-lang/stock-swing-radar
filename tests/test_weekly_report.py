"""Tests for weekend sector-rotation & upcoming-earnings digest CLI."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.weekly_report import (
    EXIT_CODE_NO_DATA,
    EXIT_CODE_NOTIFY_FAILED,
    EXIT_CODE_OK,
    build_weekly_digest,
    dispatch_weekly_digest,
    format_weekly_markdown,
    format_weekly_plain,
    main,
)


def _make_us_snapshot() -> dict[str, Any]:
    return {
        "market": "US",
        "currency": "USD",
        "as_of": "2026-12-26",
        "regime": "CAUTION",
        "primary_benchmark": "SPY",
        "sector_summary": [
            {"sector": "强板块1", "count": 2, "valid_count": 2, "avg_rs_20_pct": 10.0, "weekly_uptrend_count": 2, "strength_tier": "STRONG"},
            {"sector": "强板块2", "count": 1, "valid_count": 1, "avg_rs_20_pct": 5.0, "weekly_uptrend_count": 1, "strength_tier": "STRONG"},
            {"sector": "中板块3", "count": 1, "valid_count": 1, "avg_rs_20_pct": 1.0, "weekly_uptrend_count": 0, "strength_tier": "NEUTRAL"},
            {"sector": "弱板块4", "count": 1, "valid_count": 1, "avg_rs_20_pct": -6.0, "weekly_uptrend_count": 0, "strength_tier": "WEAK"},
        ],
        "items": [
            {
                "ticker": "BUY_PLAIN",
                "name": "普通买点",
                "sector": "强板块1",
                "state": "RIGHT_BUY",
                "price_raw": 100.0,
                "flags": [],
                "metrics": {"rs_20_pct": 12.0},
                "market_meta": {"earnings_date": "2026-12-29"},
            },
            {
                "ticker": "BUY_RES",
                "name": "共振买点",
                "sector": "强板块1",
                "state": "LEFT_BUY",
                "price_raw": 90.0,
                "flags": ["WEEKLY_UPTREND"],
                "metrics": {"rs_20_pct": 8.0},
                "market_meta": {"earnings_date": "2027-01-20"},  # > 7 days away
            },
            {
                "ticker": "PAST_ERN",
                "name": "已过财报",
                "sector": "强板块2",
                "state": "WATCH_PULLBACK",
                "price_raw": 80.0,
                "flags": ["WEEKLY_UPTREND"],
                "metrics": {"rs_20_pct": 5.0},
                "market_meta": {"earnings_date": "2026-12-24"},  # before ref_date
            },
            {
                "ticker": "EXIT_STK",
                "name": "离场标的",
                "sector": "弱板块4",
                "state": "RISK_EXIT",
                "price_raw": 50.0,
                "flags": [],
                "metrics": {"rs_20_pct": -6.0},
                "market_meta": {"earnings_date": "2027-01-02"},  # exactly +7 days
            },
            {
                "ticker": "FAIL_STK",
                "name": "失败标的",
                "sector": "弱板块4",
                "state": "NEUTRAL",
                "price_raw": None,
                "flags": ["FETCH_FAILED"],
                "metrics": {"rs_20_pct": 99.0},
                "market_meta": {"earnings_date": "2026-12-28"},
            },
        ],
    }


def test_build_and_format_weekly_digest_and_earnings_window() -> None:
    digest = build_weekly_digest(
        {"us": _make_us_snapshot()},
        reference_date=date(2026, 12, 26),
        earnings_horizon_days=7,
    )
    assert len(digest["markets"]) == 1
    sec = digest["markets"][0]
    assert sec["valid_count"] == 4
    assert sec["total_count"] == 5
    # Top 3 and Bottom 1 do not overlap.
    assert [s["sector"] for s in sec["top_sectors"]] == ["强板块1", "强板块2", "中板块3"]
    assert [s["sector"] for s in sec["bottom_sectors"]] == ["弱板块4"]
    # Weekly resonance buy sorts ahead of plain buy.
    assert [b["ticker"] for b in sec["buys"]] == ["BUY_RES", "BUY_PLAIN"]
    # Earnings window [2026-12-26, 2027-01-02] includes BUY_PLAIN & EXIT_STK only (excludes past, >7d, FETCH_FAILED).
    assert [e["ticker"] for e in sec["upcoming_earnings"]] == ["BUY_PLAIN", "EXIT_STK"]

    title, md = format_weekly_markdown(
        digest, dashboard_url="https://example.github.io/stock-swing-radar/"
    )
    assert "波段" in title and "波段" in md
    assert "强板块1 +10.0%" in md
    assert "弱板块4 -6.0%" in md
    assert "BUY_RES 共振买点★" in md
    assert "BUY_PLAIN 普通买点 (2026-12-29)" in md
    assert "EXIT_STK 离场标的 (2027-01-02)" in md
    assert "PAST_ERN" not in md.split("未来7日财报预警")[-1]
    assert "https://example.github.io/stock-swing-radar/" in md

    # Verify TREND_PULLBACK buy tag, pullback_ready_items RS sorting, and >5 overflow suffix.
    snap_ready = _make_us_snapshot()
    snap_ready["items"][0]["signal_subtype"] = "TREND_PULLBACK"
    for idx, rs_val in enumerate((1.0, 9.5, 4.0, 7.2, 3.0, 6.0), start=1):
        snap_ready["items"].append(
            {
                "ticker": f"RDY{idx}",
                "name": f"待启{idx}",
                "sector": "强板块1",
                "state": "WATCH_PULLBACK",
                "price_raw": 50.0,
                "flags": ["PULLBACK_READY"],
                "metrics": {"rs_20_pct": rs_val},
                "market_meta": {},
            }
        )
    dig_r = build_weekly_digest({"us": snap_ready}, reference_date=date(2026, 12, 26))
    rdy_tks = [x["ticker"] for x in dig_r["markets"][0]["pullback_ready_items"]]
    assert rdy_tks == ["RDY2", "RDY4", "RDY6", "RDY3", "RDY5", "RDY1"]
    _, md_r = format_weekly_markdown(dig_r)
    assert "BUY_PLAIN 普通买点[顺势回踩]" in md_r
    assert "⚡待启动 6" in md_r
    assert "等共 6 只" in md_r

    plain_title, plain_body = format_weekly_plain(digest)
    assert "波段" in plain_title
    assert "近7日财报2只" in plain_body


def test_weekly_digest_dispatch_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "public" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "us.json").write_text(
        json.dumps(_make_us_snapshot(), ensure_ascii=False), encoding="utf-8"
    )

    # Dry-run CLI succeeds without touching network.
    rc_dry = main(["--market", "us", "--dry-run", "--as-of", "2026-12-26", "--repo-root", str(tmp_path)])
    assert rc_dry == EXIT_CODE_OK

    # Missing market returns EXIT_CODE_NO_DATA (1).
    rc_missing = main(["--market", "hk", "--dry-run", "--repo-root", str(tmp_path)])
    assert rc_missing == EXIT_CODE_NO_DATA

    # Invalid --as-of returns EXIT_CODE_NO_DATA (1).
    rc_bad_date = main(["--market", "us", "--dry-run", "--as-of", "bad-date", "--repo-root", str(tmp_path)])
    assert rc_bad_date == EXIT_CODE_NO_DATA

    # Direct dispatch delivers to DingTalk & Bark cleanly.
    digest = build_weekly_digest({"us": _make_us_snapshot()}, reference_date=date(2026, 12, 26))
    calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_ok(url: str, payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        calls.append((url, payload))
        if "day.app" in url:
            return 200, json.dumps({"code": 200, "message": "ok"})
        return 200, json.dumps({"errcode": 0, "errmsg": "ok"})

    env = {
        "DINGTALK_WEBHOOK_URL": "https://oapi.dingtalk.com/robot/send?access_token=demo",
        "DINGTALK_SECRET": "SECdemo",
        "BARK_URL": "https://api.day.app/demo",
        "DASHBOARD_URL": "https://example.github.io/stock-swing-radar/",
    }
    res = dispatch_weekly_digest(digest, dry_run=False, env=env, http_post=_fake_ok)
    assert len(res) == 2 and all(r.success for r in res)
    assert "sign=" in calls[0][0]
    assert "波段" in calls[0][1]["markdown"]["text"]

    # Missing sector_summary falls back to compute_sector_summary; UNKNOWN sectors are excluded from bottom_sectors.
    snap_no_sec = {k: v for k, v in _make_us_snapshot().items() if k != "sector_summary"}
    snap_no_sec["items"].append(
        {
            "ticker": "NO_RS",
            "name": "缺基准板块",
            "sector": "未知板块",
            "state": "NEUTRAL",
            "price_raw": 10.0,
            "flags": [],
            "metrics": {"rs_20_pct": None},
            "market_meta": {},
        }
    )
    fallback_digest = build_weekly_digest({"us": snap_no_sec}, reference_date=date(2026, 12, 26))
    fb_sec = fallback_digest["markets"][0]
    assert "未知板块" not in [s["sector"] for s in fb_sec["bottom_sectors"]]

    # Unconfigured push channels exit cleanly with EXIT_CODE_OK (preview only).
    for var in ("WECHAT_WORK_WEBHOOK_URL", "DINGTALK_WEBHOOK_URL", "SERVERCHAN_SENDKEY", "BARK_URL"):
        monkeypatch.delenv(var, raising=False)
    assert main(["--market", "us", "--as-of", "2026-12-26", "--repo-root", str(tmp_path)]) == EXIT_CODE_OK

    # CLI returns EXIT_CODE_NOTIFY_FAILED (3) if all configured channels fail.
    monkeypatch.setenv("DINGTALK_WEBHOOK_URL", "https://oapi.dingtalk.com/robot/send?access_token=demo")
    monkeypatch.delenv("WECHAT_WORK_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("SERVERCHAN_SENDKEY", raising=False)
    monkeypatch.delenv("BARK_URL", raising=False)
    monkeypatch.setattr(
        "scripts.weekly_report.dispatch_weekly_digest",
        lambda *_a, **_kw: [type("R", (), {"channel": "dingtalk", "success": False, "detail": "err"})()],
    )
    rc_fail = main(["--market", "us", "--as-of", "2026-12-26", "--repo-root", str(tmp_path)])
    assert rc_fail == EXIT_CODE_NOTIFY_FAILED
