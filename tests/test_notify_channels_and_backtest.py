"""Tests for external push channels (WeChat Work, DingTalk, ServerChan, Bark), chart markers, and backtest."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import numpy as np
import pandas as pd

from core.indicators import compute_indicators, prepare_adjusted_ohlcv
from core.models import MarketConfig
from core.notify import (
    NotificationDecision,
    _format_dingtalk_markdown,
    _truncate_utf8,
    dispatch_notifications,
    format_console_report,
    format_markdown_alert,
    format_plain_alert,
    has_configured_channels,
    resolve_serverchan_endpoint,
    send_bark,
    send_dingtalk,
    send_serverchan,
    send_wechat_work,
    sign_dingtalk_webhook,
    split_wechat_work_markdown,
)
from core.signals import (
    FLAG_WEEKLY_UPTREND,
    STATE_LEFT_BUY,
    STATE_RIGHT_BUY,
    STATE_RISK_EXIT,
    evaluate_stock_signals,
)


def _cfg() -> MarketConfig:
    return MarketConfig.from_dict(
        {
            "market": "TEST",
            "currency": "USD",
            "exchange_calendar": "XNYS",
            "timezone": "America/New_York",
            "close_buffer_minutes": 25,
            "market_weak_rule": "any",
            "lookback_period": "2y",
            "chart_days": 180,
            "stale_after_trading_days": 1,
            "notify_cooldown_trading_days": 3,
            "earnings_soon_trading_days": 5,
            "signal_params": {
                "ma200_exit_mult": 0.97,
                "ma200_left_min_mult": 0.98,
                "ma60_slope_lookback_days": 5,
                "ma60_slope_min_pct": -0.5,
                "right_buy_lookback_days": 10,
                "right_buy_vol_ratio_min": 1.2,
                "watch_rsi_max": 45.0,
                "watch_dd60_max": -5.0,
                "holding_atr_stop_mult": 2.0,
            },
            "risk_groups": {
                "growth_cyclical": {
                    "dd_60_min": -20.0,
                    "dd_60_max": -10.0,
                    "rsi_left_buy_max": 35.0,
                    "rsi_take_profit": 75.0,
                    "bias_ma20_take_profit_pct": 14.0,
                    "ma60_touch_pct": 2.0,
                }
            },
        }
    )


def test_serverchan_endpoint_resolution() -> None:
    assert resolve_serverchan_endpoint("SCT12345abc") == "https://sctapi.ftqq.com/SCT12345abc.send"
    assert (
        resolve_serverchan_endpoint("sctp9876tXYZ")
        == "https://9876.push.ft07.com/send/sctp9876tXYZ.send"
    )


def test_dispatch_notifications_dry_run_and_all_four_channels() -> None:
    cfg = _cfg()
    snapshot = {
        "market": "TEST",
        "currency": "USD",
        "as_of": "2026-12-23",
        "regime": "CAUTION",
        "benchmarks": [],
        "items": [
            {
                "ticker": "NVDA",
                "name": "英伟达",
                "price_raw": 140.0,
                "daily_change_pct": 2.5,
                "state": STATE_RIGHT_BUY,
                "state_changed": True,
                "reasons": ["放量收阳站上 MA10"],
                "flags": ["MARKET_WEAK"],
                "market_meta": {"earnings_date": "2027-02-24"},
            }
        ],
    }
    decisions = [
        NotificationDecision(
            ticker="NVDA",
            name="英伟达",
            state=STATE_RIGHT_BUY,
            should_notify=True,
            reason="first_alert",
        )
    ]

    sent_calls: list[tuple[str, dict[str, Any]]] = []

    def _fake_post(url: str, payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        sent_calls.append((url, payload))
        if "day.app" in url:
            return 200, json.dumps({"code": 200, "message": "success"})
        if "qyapi" in url or "dingtalk" in url:
            return 200, json.dumps({"errcode": 0, "errmsg": "ok"})
        return 200, json.dumps({"code": 0, "message": "ok"})

    env = {
        "WECHAT_WORK_WEBHOOK_URL": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo",
        "DINGTALK_WEBHOOK_URL": "https://oapi.dingtalk.com/robot/send?access_token=demo",
        "DINGTALK_SECRET": "SECdemokey",
        "SERVERCHAN_SENDKEY": "SCTdemo123",
        "BARK_URL": "https://api.day.app/demodevice",
        "DASHBOARD_URL": "https://example.github.io/stock-swing-radar/",
    }

    # dry_run MUST NOT send any HTTP calls.
    dry_res = dispatch_notifications(
        snapshot, decisions, cfg, dry_run=True, env=env, http_post=_fake_post
    )
    assert dry_res == []
    assert sent_calls == []

    # Quiet when no notifications triggered.
    quiet_res = dispatch_notifications(
        snapshot,
        [NotificationDecision("NVDA", "英伟达", "NEUTRAL", False, "non_alert_state")],
        cfg,
        dry_run=False,
        env=env,
        http_post=_fake_post,
    )
    assert quiet_res == []
    assert sent_calls == []

    # Real dispatch delivers to all 4 channels (WeChat Work, DingTalk, ServerChan, Bark).
    live_res = dispatch_notifications(
        snapshot, decisions, cfg, dry_run=False, env=env, http_post=_fake_post
    )
    assert len(live_res) == 4
    assert all(r.success for r in live_res)
    assert len(sent_calls) == 4
    assert "market=test" in sent_calls[0][1]["markdown"]["content"]
    assert "timestamp=" in sent_calls[1][0] and "sign=" in sent_calls[1][0]
    assert "波段" in sent_calls[1][1]["markdown"]["text"]
    assert "market=test" in sent_calls[1][1]["markdown"]["text"]
    assert sent_calls[3][1]["url"].endswith("?market=test")


def test_chart_markers_and_backtest_forward_returns() -> None:
    cfg = _cfg()
    # Construct a 260-bar series with a clean pullback (LEFT_BUY) followed by a +15% rebound.
    up1 = list(np.linspace(90.0, 125.0, 200))
    dip = [122.0, 118.0, 114.0, 111.0, 108.5, 108.0]  # pullback near MA60 & low RSI
    rally = list(np.linspace(112.0, 155.0, 54))  # clear +20d rebound above entry
    closes = up1 + dip + rally
    dates = pd.bdate_range("2025-11-03", periods=len(closes))
    c = np.array(closes, dtype=float)
    raw = pd.DataFrame(
        {
            "Open": c * 0.996,
            "High": c * 1.006,
            "Low": c * 0.992,
            "Close": c,
            "Adj Close": c,
            "Volume": np.full(len(c), 1_000_000.0),
        },
        index=dates,
    )
    ind_df = compute_indicators(prepare_adjusted_ohlcv(raw))
    ev = evaluate_stock_signals(ind_df, "growth_cyclical", cfg)

    assert len(ev.chart_markers) >= 1
    assert any(m["state"] == STATE_LEFT_BUY for m in ev.chart_markers)
    assert ev.backtest["lookback_bars"] == len(closes)
    assert ev.backtest["left_buy"]["signals_total"] >= 1
    assert ev.backtest["left_buy"]["evaluated_20d"] >= 1
    assert ev.backtest["left_buy"]["win_rate_20d_pct"] == 100.0
    assert ev.backtest["left_buy"]["avg_return_20d_pct"] > 5.0


def test_wechat_work_chunks_payloads_over_4096_bytes() -> None:
    cfg = _cfg()
    items = []
    decisions = []
    for i in range(25):
        tk = f"STK{i:02d}"
        items.append(
            {
                "ticker": tk,
                "name": f"龙头公司{i:02d}号",
                "price_raw": 123.45,
                "daily_change_pct": -2.35,
                "state": STATE_LEFT_BUY,
                "state_changed": True,
                "reasons": [
                    "多头排列完好: 收盘 123.45 与 MA60 (121.00) 均 >= MA200*0.98 (112.00)",
                    "60日回撤 -12.50% 落在左侧区间 [-20.0%, -10.0%] 且 RSI 充分降温",
                ],
                "flags": ["MARKET_WEAK", "OVERBOUGHT_RUN"],
                "market_meta": {"earnings_date": "2027-02-20"},
            }
        )
        decisions.append(
            NotificationDecision(tk, f"龙头公司{i:02d}号", STATE_LEFT_BUY, True, "first_alert")
        )

    snapshot = {
        "market": "TEST",
        "currency": "USD",
        "as_of": "2026-12-23",
        "regime": "RISK_OFF",
        "benchmarks": [],
        "items": items,
    }
    _, body = format_markdown_alert(
        snapshot, decisions, cfg, dashboard_url="https://example.github.io/stock-swing-radar/"
    )
    assert len(body.encode("utf-8")) > 4096

    chunks = split_wechat_work_markdown(body, max_bytes=4096)
    assert len(chunks) >= 2
    assert all(len(c.encode("utf-8")) <= 4096 for c in chunks)
    assert "高位强势·盯止盈线" in body

    posted: list[str] = []

    def _fake_post(_url: str, payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        content = payload["markdown"]["content"]
        assert len(content.encode("utf-8")) <= 4096
        posted.append(content)
        return 200, json.dumps({"errcode": 0, "errmsg": "ok"})

    res = send_wechat_work("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x", body, http_post=_fake_post)
    assert res.success is True
    assert len(posted) == len(chunks)
    assert "chunks" in res.detail


def test_push_channels_reject_http_200_non_json_or_non_2xx() -> None:
    def _html_200(_url: str, _payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        return 200, "<html><body>Bad Gateway</body></html>"

    def _redirect_302(_url: str, _payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        return 302, "Found"

    def _empty_json_200(_url: str, _payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        return 200, json.dumps({"message": "missing status code"})

    for fn in (_html_200, _redirect_302, _empty_json_200):
        r_wc = send_wechat_work("https://example.com/wc", "hello", http_post=fn)
        r_dt = send_dingtalk("https://example.com/dt", "title", "hello", http_post=fn)
        r_sc = send_serverchan("SCTdemo", "title", "body", http_post=fn)
        r_bk = send_bark("https://api.day.app/demo", "title", "body", http_post=fn)
        assert r_wc.success is False
        assert r_dt.success is False
        assert r_sc.success is False
        assert r_bk.success is False

    # Small max_bytes edge case must stay strictly within budget without dropping lines.
    mini_md = "\n".join(
        ["### [TEST] 提醒"]
        + [f"**[左买] T{i}** — 价格 {100 + i} 触发条件说明" for i in range(1, 7)]
    )
    assert len(mini_md.encode("utf-8")) > 160
    small_chunks = split_wechat_work_markdown(mini_md, max_bytes=160)
    assert len(small_chunks) >= 2
    assert all(len(c.encode("utf-8")) <= 160 for c in small_chunks)
    joined = "\n".join(small_chunks)
    for i in range(1, 7):
        assert f"[左买] T{i}" in joined

    # _truncate_utf8 must never exceed max_bytes even when max_bytes < len("…".encode("utf-8")).
    assert len(_truncate_utf8("你好", 2).encode("utf-8")) <= 2
    assert _truncate_utf8("a你好", 2) == "a"


def test_dingtalk_signing_config_detection_error_and_chunking() -> None:
    # 1) HMAC-SHA256 signing matches DingTalk official specification exactly.
    ts = 1766670000000
    secret = "SECtest123456"
    base_url = "https://oapi.dingtalk.com/robot/send?access_token=abc"
    signed = sign_dingtalk_webhook(base_url, secret, timestamp_ms=ts)
    expected_digest = hmac.new(
        secret.encode("utf-8"),
        f"{ts}\n{secret}".encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    expected_sign = quote_plus(base64.b64encode(expected_digest).decode("utf-8"))
    assert signed == f"{base_url}&timestamp={ts}&sign={expected_sign}"

    # Without secret, URL is returned unchanged.
    assert sign_dingtalk_webhook(base_url, None) == base_url
    assert sign_dingtalk_webhook(base_url, "   ") == base_url

    # URL without query string uses '?'.
    plain_signed = sign_dingtalk_webhook("https://example.com/hook", secret, timestamp_ms=ts)
    parsed = urlparse(plain_signed)
    qs = parse_qs(parsed.query)
    assert qs["timestamp"] == [str(ts)]
    assert "sign" in qs

    # 2) has_configured_channels requires DINGTALK_WEBHOOK_URL, not DINGTALK_SECRET alone.
    assert has_configured_channels({"DINGTALK_SECRET": "SEC_ONLY"}) is False
    assert has_configured_channels({"DINGTALK_WEBHOOK_URL": base_url}) is True

    # 3) Business error (e.g. errcode=310000 keyword/sign mismatch) returns failure.
    def _biz_err(_url: str, _payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        return 200, json.dumps({"errcode": 310000, "errmsg": "keywords not in content"})

    err_res = send_dingtalk(base_url, "title", "body", http_post=_biz_err)
    assert err_res.success is False
    assert "310000" in err_res.detail

    # 4) Oversized markdown (>20000 bytes) chunks cleanly within DingTalk's 20KB limit.
    huge_md = "\n".join(
        ["### [TEST] 波段回调扫描提醒 (2026-12-25)"]
        + [
            f"**[左买] STK{i:03d} 龙头公司{i:03d}** — `123.45 USD` (-2.10%)\n"
            f"> 多头排列完好且 60日回撤落在左侧区间，RSI(14) 充分降温，无恐慌长阴砸盘（明细编号 {i:03d}）"
            for i in range(130)
        ]
    )
    assert len(huge_md.encode("utf-8")) > 20000
    posted: list[tuple[str, dict[str, Any]]] = []

    def _ok_post(url: str, payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        assert len(payload["markdown"]["text"].encode("utf-8")) <= 20000
        assert "波段" in payload["markdown"]["text"]
        posted.append((url, payload))
        return 200, json.dumps({"errcode": 0, "errmsg": "ok"})

    ok_res = send_dingtalk(
        base_url,
        "[TEST] 130个波段信号",
        huge_md,
        secret=secret,
        http_post=_ok_post,
    )
    assert ok_res.success is True
    assert len(posted) >= 2
    assert "chunks" in ok_res.detail
    assert all("timestamp=" in u and "sign=" in u for u, _ in posted)

    # 5) _format_dingtalk_markdown inserts hard breaks for consecutive quotes, closes blockquotes, and separates adjacent headers.
    raw_md = (
        "### [TEST] 波段回调扫描提醒 (2026-12-25)\n"
        "**[左买] A** — 100\n"
        "> 原因1\n"
        "> 原因2\n"
        "**[右买] B** — 200\n"
        "**[离场] C** — 300"
    )
    formatted_dt = _format_dingtalk_markdown(raw_md)
    assert "> 原因1  \n> 原因2\n\n**[右买] B** — 200\n\n**[离场] C** — 300" in formatted_dt

    # 6) Empty-signal notify_on_empty=True payload still carries the keyword "波段" for DingTalk.
    cfg = _cfg()
    empty_snap = {
        "market": "TEST",
        "currency": "USD",
        "as_of": "2026-12-25",
        "regime": "NORMAL",
        "benchmarks": [],
        "items": [],
    }
    empty_calls: list[dict[str, Any]] = []

    def _capture_ok(_url: str, payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        empty_calls.append(payload)
        return 200, json.dumps({"errcode": 0, "errmsg": "ok"})

    empty_res = dispatch_notifications(
        empty_snap,
        [],
        cfg,
        dry_run=False,
        env={"DINGTALK_WEBHOOK_URL": base_url},
        notify_on_empty=True,
        http_post=_capture_ok,
    )
    assert len(empty_res) == 1 and empty_res[0].success is True
    assert "波段" in empty_calls[0]["markdown"]["text"]

    # 7) Multi-chunk partial failure (chunk 1 ok, chunk 2 fails) returns failure citing chunk 2.
    attempt = {"n": 0}

    def _fail_second(_url: str, _payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        attempt["n"] += 1
        if attempt["n"] == 1:
            return 200, json.dumps({"errcode": 0, "errmsg": "ok"})
        return 200, json.dumps({"errcode": 310000, "errmsg": "rate limited"})

    partial_res = send_dingtalk(base_url, "x" * 110, huge_md, http_post=_fail_second)
    assert partial_res.success is False
    assert "chunk 2/" in partial_res.detail

    # 8) Boolean errcode=False must NOT be treated as integer 0.
    def _bool_err(_url: str, _payload: dict[str, Any], _timeout: float) -> tuple[int, str]:
        return 200, json.dumps({"errcode": False})

    assert send_dingtalk(base_url, "t", "b", http_post=_bool_err).success is False
    assert send_wechat_work("https://example.com/wc", "b", http_post=_bool_err).success is False


def test_alert_enrichment_rs20_sector_rank_and_weekly_resonance_priority() -> None:
    cfg = _cfg()
    snapshot = {
        "market": "TEST",
        "currency": "USD",
        "as_of": "2026-12-27",
        "regime": "NORMAL",
        "benchmarks": [],
        "sector_summary": [
            {"sector": "强势主线", "strength_tier": "STRONG", "avg_rs_20_pct": 8.5},
            {"sector": "弱势周期", "strength_tier": "WEAK", "avg_rs_20_pct": -5.2},
        ],
        "items": [
            {
                "ticker": "BUY_PLAIN",
                "name": "普通右买",
                "sector": "强势主线",
                "price_raw": 100.0,
                "daily_change_pct": 2.1,
                "state": STATE_RIGHT_BUY,
                "flags": [],
                "metrics": {"rs_20_pct": 12.0},
                "reasons": ["放量收阳"],
                "market_meta": {},
            },
            {
                "ticker": "BUY_RES",
                "name": "共振右买",
                "sector": "强势主线",
                "price_raw": 120.0,
                "daily_change_pct": 1.8,
                "state": STATE_RIGHT_BUY,
                "flags": [FLAG_WEEKLY_UPTREND],
                "metrics": {"rs_20_pct": 4.5},
                "reasons": ["放量企稳"],
                "market_meta": {},
            },
            {
                "ticker": "EXIT1",
                "name": "破位离场",
                "sector": "弱势周期",
                "price_raw": 50.0,
                "daily_change_pct": -3.2,
                "state": STATE_RISK_EXIT,
                "flags": [],
                "metrics": {"rs_20_pct": -8.0},
                "reasons": ["连续跌破 MA200"],
                "market_meta": {},
            },
        ],
    }
    decisions = [
        NotificationDecision("BUY_PLAIN", "普通右买", STATE_RIGHT_BUY, True, "first_alert"),
        NotificationDecision("BUY_RES", "共振右买", STATE_RIGHT_BUY, True, "first_alert"),
        NotificationDecision("EXIT1", "破位离场", STATE_RISK_EXIT, True, "first_alert"),
    ]

    title, md = format_markdown_alert(snapshot, decisions, cfg)
    assert "波段" in title
    # RISK_EXIT remains #1; within RIGHT_BUY, weekly resonance ranks ahead of plain buy.
    assert md.index("EXIT1") < md.index("BUY_RES") < md.index("BUY_PLAIN")
    assert "[日周共振]" in md
    assert "RS20 +4.5% · 板块第1/2·强" in md
    assert "RS20 -8.0% · 板块第2/2·弱" in md

    _, plain = format_plain_alert(snapshot, decisions, cfg)
    assert plain.index("EXIT1") < plain.index("BUY_RES") < plain.index("BUY_PLAIN")
    assert "[日周共振]" in plain
    assert "RS20 +4.5%" in plain

    console = format_console_report(snapshot, decisions, cfg, dry_run=True)
    assert console.index("EXIT1") < console.index("BUY_RES") < console.index("BUY_PLAIN")
    assert "[日周共振]" in console
    assert "板块第1/2·强" in console

    # Malformed empty sector_summary rows must not inflate total sector denominator or shift rank.
    malformed_snap = {
        **snapshot,
        "sector_summary": [
            {"sector": "强势主线", "strength_tier": "STRONG"},
            {},
            {"sector": "弱势周期", "strength_tier": "WEAK"},
        ],
    }
    _, mal_md = format_markdown_alert(malformed_snap, decisions, cfg)
    assert "板块第1/2·强" in mal_md
    assert "板块第2/2·弱" in mal_md

    # Legacy snapshot without sector_summary or metrics still formats cleanly.
    legacy_snap = {
        "market": "TEST",
        "currency": "USD",
        "as_of": "2026-12-27",
        "regime": "NORMAL",
        "items": [
            {
                "ticker": "OLD1",
                "name": "旧快照",
                "price_raw": 10.0,
                "daily_change_pct": 0.5,
                "state": STATE_LEFT_BUY,
                "flags": [],
                "reasons": ["回踩支撑"],
            }
        ],
    }
    _, legacy_md = format_markdown_alert(
        legacy_snap,
        [NotificationDecision("OLD1", "旧快照", STATE_LEFT_BUY, True, "first_alert")],
        cfg,
    )
    assert "OLD1 旧快照" in legacy_md
    assert "RS20" not in legacy_md
