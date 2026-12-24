"""Tests for external push channels (WeChat Work, ServerChan, Bark), chart markers, and backtest."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from core.indicators import compute_indicators, prepare_adjusted_ohlcv
from core.models import MarketConfig
from core.notify import (
    NotificationDecision,
    _truncate_utf8,
    dispatch_notifications,
    format_markdown_alert,
    resolve_serverchan_endpoint,
    send_bark,
    send_serverchan,
    send_wechat_work,
    split_wechat_work_markdown,
)
from core.signals import (
    STATE_LEFT_BUY,
    STATE_RIGHT_BUY,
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


def test_dispatch_notifications_dry_run_and_all_three_channels() -> None:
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
        if "qyapi" in url:
            return 200, json.dumps({"errcode": 0, "errmsg": "ok"})
        return 200, json.dumps({"code": 0, "message": "ok"})

    env = {
        "WECHAT_WORK_WEBHOOK_URL": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo",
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

    # Real dispatch delivers to all 3 channels.
    live_res = dispatch_notifications(
        snapshot, decisions, cfg, dry_run=False, env=env, http_post=_fake_post
    )
    assert len(live_res) == 3
    assert all(r.success for r in live_res)
    assert len(sent_calls) == 3
    assert "market=test" in sent_calls[0][1]["markdown"]["content"]
    assert sent_calls[2][1]["url"].endswith("?market=test")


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
        r_sc = send_serverchan("SCTdemo", "title", "body", http_post=fn)
        r_bk = send_bark("https://api.day.app/demo", "title", "body", http_post=fn)
        assert r_wc.success is False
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
