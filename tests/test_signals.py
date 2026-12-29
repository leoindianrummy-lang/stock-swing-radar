"""Tests for the v2 mutually exclusive swing state machine, regime, markers, and risk flags."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from core.indicators import compute_indicators, prepare_adjusted_ohlcv
from core.models import BenchmarkSpec, HoldingInfo, MarketConfig
from core.signals import (
    FLAG_DATA_STALE,
    FLAG_EARNINGS_SOON,
    FLAG_FETCH_FAILED,
    FLAG_MARKET_WEAK,
    FLAG_OVERBOUGHT_RUN,
    FLAG_WEEKLY_UPTREND,
    REGIME_CAUTION,
    REGIME_NORMAL,
    REGIME_RISK_OFF,
    STATE_LEFT_BUY,
    STATE_NEUTRAL,
    STATE_RIGHT_BUY,
    STATE_RISK_EXIT,
    STATE_TAKE_PROFIT,
    STATE_WATCH_PULLBACK,
    compute_sector_summary,
    evaluate_benchmarks,
    evaluate_stock_signals,
    scale_atr_to_raw,
)


def _make_config(market_weak_rule: str = "any") -> MarketConfig:
    return MarketConfig.from_dict(
        {
            "market": "TEST",
            "currency": "USD",
            "exchange_calendar": "XNYS",
            "timezone": "America/New_York",
            "close_buffer_minutes": 25,
            "market_weak_rule": market_weak_rule,
            "lookback_period": "2y",
            "chart_days": 180,
            "stale_after_trading_days": 1,
            "notify_cooldown_trading_days": 3,
            "earnings_soon_trading_days": 5,
            "signal_params": {
                "ma200_exit_mult": 0.97,
                "ma200_left_min_mult": 0.98,
                "ma60_slope_lookback_days": 5,
                "ma60_slope_min_pct": 0.0,
                "left_buy_anti_waterfall_drop_pct": -2.5,
                "left_buy_anti_waterfall_vol_drop_pct": -1.8,
                "left_buy_anti_waterfall_vol_min": 1.3,
                "left_buy_anti_waterfall_bar_pos_max": 0.35,
                "right_buy_lookback_days": 10,
                "right_buy_vol_ratio_min": 1.2,
                "right_buy_max_bias_ma20_pct": 4.5,
                "right_buy_min_rsi": 54.0,
                "right_buy_min_bar_pos": 0.55,
                "right_buy_ma60_floor_mult": 0.99,
                "take_profit_confirm_lookback_days": 10,
                "take_profit_min_bias_ma60_mult": 1.5,
                "marker_cooldown_trading_days": 12,
                "watch_rsi_max": 45.0,
                "watch_dd60_max": -5.0,
                "holding_atr_stop_mult": 2.0,
            },
            "risk_groups": {
                "defensive": {
                    "dd_60_min": -12.0,
                    "dd_60_max": -6.0,
                    "rsi_left_buy_max": 41.0,
                    "rsi_take_profit": 70.0,
                    "bias_ma20_take_profit_pct": 8.0,
                    "ma60_touch_pct": 2.0,
                },
                "growth_cyclical": {
                    "dd_60_min": -20.0,
                    "dd_60_max": -10.0,
                    "rsi_left_buy_max": 38.0,
                    "rsi_take_profit": 75.0,
                    "bias_ma20_take_profit_pct": 14.0,
                    "ma60_touch_pct": 2.0,
                },
            },
        }
    )


def _make_ind_df(
    closes: list[float],
    *,
    opens: list[float] | None = None,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    volumes: list[float] | None = None,
    start: str = "2025-07-01",
) -> pd.DataFrame:
    n = len(closes)
    dates = pd.bdate_range(start, periods=n)
    c = np.array(closes, dtype=float)
    o = np.array(opens, dtype=float) if opens is not None else c * 0.999
    h = np.array(highs, dtype=float) if highs is not None else np.maximum(o, c) * 1.005
    l = np.array(lows, dtype=float) if lows is not None else np.minimum(o, c) * 0.995
    v = np.array(volumes, dtype=float) if volumes is not None else np.full(n, 1_000_000.0)
    raw = pd.DataFrame(
        {"Open": o, "High": h, "Low": l, "Close": c, "Adj Close": c, "Volume": v},
        index=dates,
    )
    return compute_indicators(prepare_adjusted_ohlcv(raw))


def test_risk_exit_requires_two_consecutive_days_and_rearms_marker_only_after_ma200_reclaim() -> None:
    cfg = _make_config()
    # 210 days at 100.0 -> MA200 = 100.0; threshold = 97.0.
    closes_1d = [100.0] * 209 + [95.0]
    ev_1d = evaluate_stock_signals(_make_ind_df(closes_1d), "growth_cyclical", cfg)
    assert ev_1d.state != STATE_RISK_EXIT

    closes_2d = [100.0] * 208 + [95.0, 94.0]
    ev_2d = evaluate_stock_signals(_make_ind_df(closes_2d), "growth_cyclical", cfg)
    assert ev_2d.state == STATE_RISK_EXIT
    assert ev_2d.state_changed is True

    # Whipsaw below MA200 (never reclaiming MA200) MUST NOT emit multiple RISK_EXIT chart markers.
    whipsaw = (
        [100.0] * 205
        + [95.0, 94.0, 98.0, 98.0]  # First RISK_EXIT, brief bounce to 98 (< MA200=100)
        + [95.0] * 15               # Stays below threshold past cooldown
        + [98.0, 98.0, 94.0, 93.0]  # Second dip without ever reclaiming MA200
    )
    ev_whip = evaluate_stock_signals(_make_ind_df(whipsaw), "growth_cyclical", cfg)
    assert ev_whip.state == STATE_RISK_EXIT
    exit_markers = [m for m in ev_whip.chart_markers if m["state"] == STATE_RISK_EXIT]
    assert len(exit_markers) == 1
    assert "MA200" in exit_markers[0]["reason"]


def test_risk_exit_on_holding_custom_stop_and_atr_stop() -> None:
    cfg = _make_config()
    closes = [100.0] * 210
    ind_df = _make_ind_df(closes)

    ev_custom = evaluate_stock_signals(
        ind_df,
        "defensive",
        cfg,
        holding=HoldingInfo(avg_cost=105.0, shares=10, custom_stop=100.5),
    )
    assert ev_custom.state == STATE_RISK_EXIT
    assert any("custom_stop" in r for r in ev_custom.reasons)

    # ATR on steady 100 +/- 0.5% is ~1.0; avg_cost=104 -> atr_stop ~102 >= price_raw 100.
    ev_atr = evaluate_stock_signals(
        ind_df,
        "defensive",
        cfg,
        holding=HoldingInfo(avg_cost=104.0, shares=10),
    )
    assert ev_atr.state == STATE_RISK_EXIT
    assert any("ATR" in r for r in ev_atr.reasons)


def test_take_profit_v2_waits_for_ma10_break_and_flags_overbought_run_first() -> None:
    cfg = _make_config()
    # Extended rally well above MA60 (>12% for defensive) riding above MA10 -> OVERBOUGHT_RUN, NOT premature TAKE_PROFIT.
    rally = [100.0] * 200 + [100.0 + i * 2.2 for i in range(1, 16)]
    ev_run = evaluate_stock_signals(_make_ind_df(rally), "defensive", cfg)
    assert ev_run.state != STATE_TAKE_PROFIT
    assert FLAG_OVERBOUGHT_RUN in ev_run.flags

    # Once price rolls over and closes below MA10 after hitting overbought -> clean TAKE_PROFIT!
    rollover = rally + [128.0, 121.0]
    ev_tp = evaluate_stock_signals(_make_ind_df(rollover), "defensive", cfg)
    assert ev_tp.state == STATE_TAKE_PROFIT


def test_left_buy_rejects_falling_knife_and_waterfall_bars_and_requires_rsi_cooling() -> None:
    cfg = _make_config()
    # 1) Below MA200*0.98 MUST block LEFT_BUY even if MA60 is flat/rising.
    closes_below200 = [100.0] * 150 + [112.0] * 55 + [98.0]
    ev_below = evaluate_stock_signals(_make_ind_df(closes_below200), "growth_cyclical", cfg)
    assert ev_below.state != STATE_LEFT_BUY
    assert any("左侧趋势过滤未通过" in u for u in ev_below.unmet_checks)

    # 2) Heavy-volume waterfall red bar closing at its low MUST defer LEFT_BUY.
    up = list(np.linspace(90.0, 130.0, 200))
    dip = [126.0, 122.0, 118.0, 115.0, 111.0]
    closes_wf = up + dip
    opens_wf = [c * 0.998 for c in closes_wf]
    opens_wf[-1] = 115.0  # Big -3.5% red bar
    highs_wf = [max(o, c) * 1.003 for o, c in zip(opens_wf, closes_wf)]
    lows_wf = [min(o, c) * 0.997 for o, c in zip(opens_wf, closes_wf)]
    lows_wf[-1] = 110.9   # Closed right on the intraday low (bar_pos ~ 0.02 < 0.35)
    vols_wf = [1_000_000.0] * (len(closes_wf) - 1) + [1_800_000.0]
    ev_wf = evaluate_stock_signals(
        _make_ind_df(closes_wf, opens=opens_wf, highs=highs_wf, lows=lows_wf, volumes=vols_wf),
        "growth_cyclical",
        cfg,
    )
    assert ev_wf.state != STATE_LEFT_BUY
    assert any("暂缓左侧接飞刀" in u for u in ev_wf.unmet_checks)

    # 3) Neutral RSI (~48) touching MA60 with -7% drawdown MUST NOT trigger LEFT_BUY (no overlap double-counting).
    # Mirrors WMT Dec 2026: pulled back to ~120 then bounced to ~124 (still -7% off 60d high & near MA60, but RSI > 45).
    chop = (
        list(np.linspace(90.0, 134.0, 200))
        + [131.0, 128.0, 125.0, 122.0, 120.0, 122.0, 124.5, 123.5, 125.5, 126.0]
    )
    ind_chop = _make_ind_df(chop)
    assert ind_chop["rsi_14"].iloc[-1] > 41.0
    ev_chop = evaluate_stock_signals(ind_chop, "defensive", cfg)
    assert ev_chop.state != STATE_LEFT_BUY
    assert any("未达左侧超卖降温门槛" in u for u in ev_chop.unmet_checks)


def test_left_buy_ma60_fallback_for_short_history_and_deep_drawdown_knife_guard() -> None:
    cfg = _make_config()
    # Newly listed stock (100 bars, MA200 is NaN): climbs 100->125, pulls back gently to rising MA60 with cool RSI.
    closes = list(np.linspace(100.0, 125.0, 88)) + list(np.linspace(124.0, 114.5, 12))
    ind_df = _make_ind_df(closes)
    assert np.isnan(ind_df["ma200"].iloc[-1])

    ev = evaluate_stock_signals(ind_df, "defensive", cfg)
    assert ev.state == STATE_LEFT_BUY
    assert any("MA200 缺失" in r for r in ev.reasons)

    # Deep drawdown (-25% for growth_cyclical whose dd_60_min=-20%) logs knife-guard explanation.
    deep_closes = [80.0] * 160 + list(np.linspace(85.0, 140.0, 40)) + list(np.linspace(135.0, 102.0, 15))
    ev_deep = evaluate_stock_signals(_make_ind_df(deep_closes), "growth_cyclical", cfg)
    assert any("防深跌接飞刀" in u for u in ev_deep.unmet_checks)


def test_right_buy_v2_triggers_on_stage2_reversal_and_blocks_deadcat_or_chasing() -> None:
    cfg = _make_config()
    # 1) Clean Stage-2 uptrend pullback -> WATCH_PULLBACK/LEFT_BUY -> strong bullish high-vol reclaim above MA10
    #    with MA5 turning up, RSI >= 54, and bias_ma20 <= 4.5% -> RIGHT_BUY.
    base = list(np.linspace(90.0, 125.0, 200))
    pullback = [123.5, 121.5, 119.5, 118.0, 117.0, 116.5, 117.5, 119.0]
    rebound = [123.0]  # Reclaims MA10 (~119.5), above MA60 (~120), RSI ~57, bias_ma20 ~+1.4% <= 4.5%
    closes = base + pullback + rebound
    opens = [c * 0.998 for c in closes]
    opens[-1] = 119.2  # Strong bullish candle closing near high
    highs = [max(o, c) * 1.003 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.997 for o, c in zip(opens, closes)]
    volumes = [1_000_000.0] * (len(closes) - 1) + [1_600_000.0]

    ind_df = _make_ind_df(closes, opens=opens, highs=highs, lows=lows, volumes=volumes)
    ev = evaluate_stock_signals(ind_df, "growth_cyclical", cfg)
    assert ev.state == STATE_RIGHT_BUY
    assert ev.state_changed is True
    assert len(ev.state_history) >= 15

    # 2) Chasing extended rally (bias_ma20 > 4.5%) MUST NOT trigger RIGHT_BUY.
    chase_closes = base + pullback + [129.0]  # > +6% above MA20
    chase_opens = list(opens)
    chase_opens[-1] = 122.0
    ev_chase = evaluate_stock_signals(
        _make_ind_df(chase_closes, opens=chase_opens, volumes=volumes),
        "growth_cyclical",
        cfg,
    )
    assert ev_chase.state != STATE_RIGHT_BUY

    # 3) Dead-cat bounce after RISK_EXIT MUST NOT trigger RIGHT_BUY.
    crash_closes = [100.0] * 205 + [98.0, 95.0, 92.0, 90.0, 93.0]
    crash_opens = [c * 0.999 for c in crash_closes]
    crash_opens[-1] = 89.5
    crash_vols = [1_000_000.0] * (len(crash_closes) - 1) + [2_000_000.0]
    ev_deadcat = evaluate_stock_signals(
        _make_ind_df(crash_closes, opens=crash_opens, volumes=crash_vols),
        "growth_cyclical",
        cfg,
    )
    assert ev_deadcat.state != STATE_RIGHT_BUY


def test_flags_and_benchmark_regime_rules() -> None:
    cfg_any = _make_config(market_weak_rule="any")
    cfg_all = _make_config(market_weak_rule="all")

    strong_df = _make_ind_df(list(np.linspace(100.0, 130.0, 80)), start="2026-08-03")
    weak_df = _make_ind_df(list(np.linspace(130.0, 100.0, 80)), start="2026-08-03")
    benches = [BenchmarkSpec("B1", "Bench 1"), BenchmarkSpec("B2", "Bench 2")]

    regime_mixed, weak_any, _ = evaluate_benchmarks({"B1": strong_df, "B2": weak_df}, benches, cfg_any)
    assert regime_mixed == REGIME_CAUTION
    assert weak_any is True

    _, weak_all, _ = evaluate_benchmarks({"B1": strong_df, "B2": weak_df}, benches, cfg_all)
    assert weak_all is False

    regime_norm, weak_norm, _ = evaluate_benchmarks({"B1": strong_df, "B2": strong_df}, benches, cfg_any)
    assert regime_norm == REGIME_NORMAL
    assert weak_norm is False

    regime_off, weak_off, _ = evaluate_benchmarks({"B1": weak_df, "B2": weak_df}, benches, cfg_all)
    assert regime_off == REGIME_RISK_OFF
    assert weak_off is True

    # Flags: EARNINGS_SOON (within 5 trading days), MARKET_WEAK, DATA_STALE.
    stock_df = _make_ind_df([100.0] * 210, start="2026-02-02")
    stock_last = pd.Timestamp(stock_df.index[-1]).date()
    ev = evaluate_stock_signals(
        ind_df=stock_df,
        risk_group_name="defensive",
        config=cfg_any,
        market_weak=True,
        earnings_date=date(stock_last.year, stock_last.month, stock_last.day).isoformat(),
        expected_session=date(2026, 12, 23),
    )
    assert FLAG_EARNINGS_SOON in ev.flags
    assert FLAG_MARKET_WEAK in ev.flags
    assert FLAG_DATA_STALE in ev.flags


def test_market_differentiated_v21_knobs() -> None:
    """Verify configurable v2.1 knobs (MA20 TP, death-cross RISK_EXIT, spike cap) via config."""
    # 1) US-style MA20 trailing take-profit holds through a shallow MA10 dip and triggers on MA20 break.
    base_dict = {
        "market": "TEST_A",
        "currency": "USD",
        "exchange_calendar": "XNYS",
        "timezone": "America/New_York",
        "close_buffer_minutes": 25,
        "market_weak_rule": "any",
        "lookback_period": "5y",
        "chart_days": 1260,
        "stale_after_trading_days": 1,
        "notify_cooldown_trading_days": 3,
        "earnings_soon_trading_days": 5,
        "signal_params": {
            "ma200_exit_mult": 0.97,
            "risk_exit_consecutive_days": 2,
            "risk_exit_require_ma60_lt_ma200": True,
            "risk_exit_require_ma20_lt_ma60": False,
            "ma200_left_min_mult": 0.98,
            "ma60_slope_lookback_days": 5,
            "ma60_slope_min_pct": 0.0,
            "left_buy_ma60_floor_mult": 0.98,
            "right_buy_lookback_days": 10,
            "right_buy_reclaim_ma": "ma20",
            "right_buy_max_daily_change_pct": 4.5,
            "right_buy_vol_ratio_min": 1.2,
            "right_buy_max_bias_ma20_pct": 4.5,
            "right_buy_min_rsi": 54.0,
            "take_profit_break_ma": "ma20",
            "take_profit_confirm_lookback_days": 15,
            "take_profit_min_bias_ma60_mult": 1.7,
            "watch_rsi_max": 45.0,
            "watch_dd60_max": -5.0,
            "holding_atr_stop_mult": 2.0,
        },
        "risk_groups": {
            "defensive": {
                "dd_60_min": -12.0,
                "dd_60_max": -6.0,
                "rsi_left_buy_max": 41.0,
                "rsi_take_profit": 70.0,
                "bias_ma20_take_profit_pct": 8.0,
                "ma60_touch_pct": 2.0,
            }
        },
    }
    cfg_a = MarketConfig.from_dict(base_dict)

    # Extended rally then dip below MA10 (~124) while STILL above MA20 (~118) -> NOT TAKE_PROFIT yet.
    rally = [100.0] * 200 + [100.0 + i * 2.5 for i in range(1, 16)]  # peaks at 137.5
    dip_below_ma10_only = rally + [126.0, 124.0]
    ev_hold = evaluate_stock_signals(_make_ind_df(dip_below_ma10_only), "defensive", cfg_a)
    assert ev_hold.state != STATE_TAKE_PROFIT

    # Deeper rollover breaking below MA20 (~119) -> triggers TAKE_PROFIT cleanly.
    dip_below_ma20 = dip_below_ma10_only + [114.0]
    ev_tp20 = evaluate_stock_signals(_make_ind_df(dip_below_ma20), "defensive", cfg_a)
    assert ev_tp20.state == STATE_TAKE_PROFIT

    # 2) risk_exit_require_ma60_lt_ma200 filters out a brief flash dip when MA60 is still above MA200.
    flash_dip = [100.0] * 150 + [115.0] * 55 + [98.0, 97.0]  # MA60 (~113) > MA200 (~104)
    ev_flash = evaluate_stock_signals(_make_ind_df(flash_dip), "defensive", cfg_a)
    assert ev_flash.state != STATE_RISK_EXIT
    assert any("牛市洗盘" in u for u in ev_flash.unmet_checks)


def test_cold_start_ma200_null_blocked_for_mature_stock() -> None:
    """Mature stocks (>=200 bars) must NOT emit LEFT_BUY/RIGHT_BUY markers while MA200 is warming up."""
    cfg = _make_config()
    # First 100 bars match the exact pullback pattern that triggers LEFT_BUY on a 100-bar IPO.
    early = list(np.linspace(100.0, 125.0, 88)) + list(np.linspace(124.0, 114.5, 12))
    # Extend to 250 bars so this is a mature stock with valid MA200 later in history.
    later = list(np.linspace(116.0, 145.0, 150))
    ind_mature = _make_ind_df(early + later)
    assert ind_mature["ma200"].iloc[99] != ind_mature["ma200"].iloc[99]  # NaN at bar 99
    assert np.isfinite(ind_mature["ma200"].iloc[-1])

    ev_mature = evaluate_stock_signals(
        ind_mature, "defensive", cfg, full_history=True
    )
    ma200_by_date = {
        ts.strftime("%Y-%m-%d"): val
        for ts, val in ind_mature["ma200"].items()
    }
    cold_buy_markers = [
        mk
        for mk in ev_mature.chart_markers
        if mk["state"] in (STATE_LEFT_BUY, STATE_RIGHT_BUY)
        and not np.isfinite(ma200_by_date[mk["time"]])
    ]
    assert cold_buy_markers == []

    # True short-history IPO (<200 bars) STILL triggers LEFT_BUY via MA60 fallback.
    ind_ipo = ind_mature.iloc[:100].copy()
    ev_ipo = evaluate_stock_signals(ind_ipo, "defensive", cfg, full_history=True)
    assert ev_ipo.state == STATE_LEFT_BUY


def test_holding_stop_uses_raw_scale_when_adj_factor_deviates() -> None:
    """When adj_factor != 1.0, holding stops compare raw price against raw-scaled ATR (never adj_close)."""
    cfg = _make_config()
    n = 210
    dates = pd.bdate_range("2025-07-01", periods=n)
    adj_c = np.full(n, 100.0)
    raw_c = np.full(n, 200.0)  # adj_factor = 0.5 on every bar including latest
    raw = pd.DataFrame(
        {
            "Open": raw_c * 0.999,
            "High": raw_c * 1.005,
            "Low": raw_c * 0.995,
            "Close": raw_c,
            "Adj Close": adj_c,
            "Volume": np.full(n, 1_000_000.0),
        },
        index=dates,
    )
    ind_df = compute_indicators(prepare_adjusted_ohlcv(raw))
    adj_atr = float(ind_df["atr_14"].iloc[-1])
    raw_atr = scale_atr_to_raw(adj_atr, float(ind_df["adj_factor"].iloc[-1]))
    assert raw_atr is not None
    assert raw_atr == pytest.approx(adj_atr * 2.0, rel=1e-4)

    # price_raw=200 is safely above custom_stop=190 and avg_cost(202)-2*raw_atr(~4)=198 -> NO false RISK_EXIT.
    ev_safe = evaluate_stock_signals(
        ind_df,
        "defensive",
        cfg,
        holding=HoldingInfo(avg_cost=202.0, shares=10, custom_stop=190.0),
    )
    assert ev_safe.state != STATE_RISK_EXIT

    # avg_cost=206 -> raw ATR stop (~202) >= price_raw (200) -> triggers RISK_EXIT in raw scale.
    ev_hit = evaluate_stock_signals(
        ind_df,
        "defensive",
        cfg,
        holding=HoldingInfo(avg_cost=206.0, shares=10),
    )
    assert ev_hit.state == STATE_RISK_EXIT
    assert any("ATR14_raw" in r for r in ev_hit.reasons)


def test_hk_style_and_us_style_v21_knobs_comprehensive() -> None:
    """Cover 3-day RISK_EXIT + MA20<MA60, left_buy MA60 floor & MA20>=MA60, and right_buy MA20/up/spike cap."""
    hk_like_dict = {
        "market": "TEST_B",
        "currency": "HKD",
        "exchange_calendar": "XHKG",
        "timezone": "Asia/Hong_Kong",
        "close_buffer_minutes": 25,
        "market_weak_rule": "any",
        "lookback_period": "5y",
        "chart_days": 1260,
        "stale_after_trading_days": 1,
        "notify_cooldown_trading_days": 3,
        "earnings_soon_trading_days": 5,
        "signal_params": {
            "ma200_exit_mult": 0.97,
            "risk_exit_consecutive_days": 3,
            "risk_exit_require_ma60_lt_ma200": False,
            "risk_exit_require_ma20_lt_ma60": True,
            "ma200_left_min_mult": 0.98,
            "ma60_slope_lookback_days": 5,
            "ma60_slope_min_pct": 0.0,
            "left_buy_min_conditions": 2,  # legacy unknown key must be safely ignored
            "left_buy_ma60_floor_mult": None,
            "left_buy_require_ma20_ge_ma60": True,
            "right_buy_lookback_days": 10,
            "right_buy_reclaim_ma": "ma20",
            "right_buy_require_ma20_up": True,
            "right_buy_vol_ratio_min": 1.2,
            "right_buy_max_bias_ma20_pct": 3.0,
            "right_buy_max_daily_change_pct": 4.5,
            "right_buy_min_rsi": 54.0,
            "right_buy_min_bar_pos": 0.55,
            "right_buy_ma60_floor_mult": 0.99,
            "take_profit_break_ma": "ma10",
            "take_profit_confirm_lookback_days": 10,
            "take_profit_min_bias_ma60_mult": 1.5,
            "watch_rsi_max": 45.0,
            "watch_dd60_max": -5.0,
            "holding_atr_stop_mult": 2.0,
        },
        "risk_groups": {
            "growth_cyclical": {
                "dd_60_min": -20.0,
                "dd_60_max": -10.0,
                "rsi_left_buy_max": 38.0,
                "rsi_take_profit": 75.0,
                "bias_ma20_take_profit_pct": 14.0,
                "ma60_touch_pct": 2.0,
            },
            "defensive": {
                "dd_60_min": -12.0,
                "dd_60_max": -6.0,
                "rsi_left_buy_max": 41.0,
                "rsi_take_profit": 70.0,
                "bias_ma20_take_profit_pct": 8.0,
                "ma60_touch_pct": 2.0,
            },
        },
    }
    cfg_b = MarketConfig.from_dict(hk_like_dict)

    # 1) risk_exit_consecutive_days=3 + risk_exit_require_ma20_lt_ma60=True
    closes_2d_below = [100.0] * 180 + [99.0] * 25 + [95.0, 94.0]
    ev_2d = evaluate_stock_signals(_make_ind_df(closes_2d_below), "defensive", cfg_b)
    assert ev_2d.state != STATE_RISK_EXIT

    closes_3d_below = closes_2d_below + [93.0]
    ev_3d = evaluate_stock_signals(_make_ind_df(closes_3d_below), "defensive", cfg_b)
    assert ev_3d.state == STATE_RISK_EXIT

    # 3 days below MA200*0.97 while MA20 is STILL >= MA60 -> blocked by risk_exit_require_ma20_lt_ma60.
    closes_ma20_high = [100.0] * 180 + [102.0] * 15 + [108.0] * 10 + [95.0, 94.0, 93.0]
    ind_ma20_high = _make_ind_df(closes_ma20_high)
    assert ind_ma20_high["ma20"].iloc[-1] >= ind_ma20_high["ma60"].iloc[-1]
    ev_ma20_guard = evaluate_stock_signals(ind_ma20_high, "defensive", cfg_b)
    assert ev_ma20_guard.state != STATE_RISK_EXIT
    assert any("暂不触发破位离场" in u for u in ev_ma20_guard.unmet_checks)

    # 2) left_buy_require_ma20_ge_ma60 blocks LEFT_BUY when MA20 < MA60 * 0.99.
    # Build rising MA60 above MA200, then prolonged 22-bar dip so MA20 falls >1% below MA60 while close > MA200.
    up_then_sag = (
        list(np.linspace(80.0, 122.0, 185))
        + list(np.linspace(120.0, 107.0, 22))
    )
    ind_sag = _make_ind_df(up_then_sag)
    assert ind_sag["ma20"].iloc[-1] < ind_sag["ma60"].iloc[-1] * 0.99
    ev_sag = evaluate_stock_signals(ind_sag, "defensive", cfg_b)
    assert ev_sag.state != STATE_LEFT_BUY
    assert any("MA60*0.99" in u for u in ev_sag.unmet_checks)

    # 3) left_buy_ma60_floor_mult=0.98 blocks LEFT_BUY when price drops below MA60 * 0.98.
    us_floor_dict = {
        **hk_like_dict,
        "signal_params": {
            **hk_like_dict["signal_params"],
            "left_buy_ma60_floor_mult": 0.98,
            "left_buy_require_ma20_ge_ma60": False,
        },
    }
    cfg_floor = MarketConfig.from_dict(us_floor_dict)
    below_ma60_floor = list(np.linspace(80.0, 130.0, 200)) + [126.0, 122.0, 118.0, 115.0, 113.0]
    ind_floor = _make_ind_df(below_ma60_floor)
    assert ind_floor["adj_close"].iloc[-1] < ind_floor["ma60"].iloc[-1] * 0.98
    ev_floor = evaluate_stock_signals(ind_floor, "growth_cyclical", cfg_floor)
    assert ev_floor.state != STATE_LEFT_BUY
    assert any("MA60支撑底线" in u for u in ev_floor.unmet_checks)

    # 4) right_buy_max_daily_change_pct=4.5 blocks a +6% one-day spike even when reclaiming MA20.
    base = list(np.linspace(85.0, 118.0, 190)) + list(np.linspace(119.0, 126.0, 10))
    pullback = [123.5, 121.5, 119.5, 118.5, 119.0, 120.0]
    spike_closes = base + pullback + [127.2]  # +6.0% single-day jump (> 4.5% cap)
    spike_opens = [c * 0.998 for c in spike_closes]
    spike_opens[-1] = 120.2
    spike_vols = [1_000_000.0] * (len(spike_closes) - 1) + [1_800_000.0]
    ev_spike = evaluate_stock_signals(
        _make_ind_df(spike_closes, opens=spike_opens, volumes=spike_vols),
        "growth_cyclical",
        cfg_b,
    )
    assert ev_spike.state != STATE_RIGHT_BUY
    assert any("防拉高一日游" in u for u in ev_spike.unmet_checks)

    # 5) right_buy_require_ma20_up=True blocks reclaim when MA20 is still declining over 3 bars.
    flat_base = list(np.linspace(90.0, 125.0, 200))
    declining_ma20_closes = flat_base + [123.5, 122.0, 120.5, 119.5, 120.0, 121.0, 124.2]
    declining_opens = [c * 0.998 for c in declining_ma20_closes]
    declining_opens[-1] = 121.2
    declining_vols = [1_000_000.0] * (len(declining_ma20_closes) - 1) + [1_600_000.0]
    ev_ma20_down = evaluate_stock_signals(
        _make_ind_df(declining_ma20_closes, opens=declining_opens, volumes=declining_vols),
        "growth_cyclical",
        cfg_b,
    )
    assert ev_ma20_down.state != STATE_RIGHT_BUY
    assert any("MA20未走平拐头" in u for u in ev_ma20_down.unmet_checks)

    # Clean controlled +3.1% reclaim above RISING MA20 (bias <=3% and daily_change <=4.5%) -> RIGHT_BUY.
    clean_closes = base + pullback + [123.7]  # +3.08% daily gain, > rising MA20 (~121.3), bias +1.9%
    clean_opens = [c * 0.998 for c in clean_closes]
    clean_opens[-1] = 120.2
    clean_vols = [1_000_000.0] * (len(clean_closes) - 1) + [1_600_000.0]
    ind_clean = _make_ind_df(clean_closes, opens=clean_opens, volumes=clean_vols)
    assert ind_clean["ma20"].iloc[-1] >= ind_clean["ma20"].iloc[-4]
    ev_clean = evaluate_stock_signals(ind_clean, "growth_cyclical", cfg_b)
    assert ev_clean.state == STATE_RIGHT_BUY
    assert ev_clean.chart_markers
    assert all(isinstance(mk.get("reason"), str) and mk["reason"] for mk in ev_clean.chart_markers)
    rb_markers = [mk for mk in ev_clean.chart_markers if mk["state"] == STATE_RIGHT_BUY]
    assert rb_markers
    assert "量比" in rb_markers[-1]["reason"]
    assert "RSI(14)" in rb_markers[-1]["reason"]


def test_weekly_uptrend_flag_and_sector_summary_ranking() -> None:
    cfg = _make_config()

    # Neutral stock with weekly_uptrend=True receives FLAG_WEEKLY_UPTREND.
    up_closes = list(np.linspace(90.0, 120.0, 220))
    ev_up = evaluate_stock_signals(
        _make_ind_df(up_closes),
        "growth_cyclical",
        cfg,
        weekly_uptrend=True,
    )
    assert ev_up.state != STATE_RISK_EXIT
    assert FLAG_WEEKLY_UPTREND in ev_up.flags

    # RISK_EXIT suppresses FLAG_WEEKLY_UPTREND to avoid contradictory green resonance badge.
    crash_closes = list(np.linspace(120.0, 110.0, 218)) + [95.0, 94.0]
    ev_exit = evaluate_stock_signals(
        _make_ind_df(crash_closes),
        "growth_cyclical",
        cfg,
        weekly_uptrend=True,
    )
    assert ev_exit.state == STATE_RISK_EXIT
    assert FLAG_WEEKLY_UPTREND not in ev_exit.flags

    # compute_sector_summary ranks sectors by avg_rs_20_pct desc and ignores FETCH_FAILED items.
    sample_items = [
        {
            "ticker": "A1",
            "sector": "弱势板块",
            "state": STATE_RISK_EXIT,
            "flags": [],
            "metrics": {"rs_20_pct": -5.0, "rs_60_pct": -10.0},
        },
        {
            "ticker": "A2",
            "sector": "弱势板块",
            "state": STATE_NEUTRAL,
            "flags": [FLAG_FETCH_FAILED],
            "metrics": {"rs_20_pct": 50.0, "rs_60_pct": 50.0},
        },
        {
            "ticker": "B1",
            "sector": "主线科技",
            "state": STATE_RIGHT_BUY,
            "flags": [FLAG_WEEKLY_UPTREND],
            "metrics": {"rs_20_pct": 6.0, "rs_60_pct": 12.0},
        },
        {
            "ticker": "B2",
            "sector": "主线科技",
            "state": STATE_NEUTRAL,
            "flags": [],
            "metrics": {"rs_20_pct": 2.0, "rs_60_pct": 4.0},
        },
        {
            "ticker": "C1",
            "sector": "震荡消费",
            "state": STATE_LEFT_BUY,
            "flags": [FLAG_WEEKLY_UPTREND],
            "metrics": {"rs_20_pct": 0.5, "rs_60_pct": -1.0},
        },
    ]
    summary = compute_sector_summary(sample_items)
    assert [row["sector"] for row in summary] == ["主线科技", "震荡消费", "弱势板块"]
    assert summary[0]["avg_rs_20_pct"] == pytest.approx(4.0)
    assert summary[0]["avg_rs_60_pct"] == pytest.approx(8.0)
    assert summary[0]["strength_tier"] == "STRONG"
    assert summary[0]["weekly_uptrend_count"] == 1
    assert summary[0]["actionable_buy_count"] == 1

    assert summary[1]["strength_tier"] == "NEUTRAL"
    assert summary[2]["avg_rs_20_pct"] == pytest.approx(-5.0)
    assert summary[2]["valid_count"] == 1
    assert summary[2]["count"] == 2
    assert summary[2]["strength_tier"] == "WEAK"
    assert summary[2]["risk_exit_count"] == 1


def _make_v200_config(**overrides: object) -> MarketConfig:
    base_sp: dict[str, object] = {
        "ma200_exit_mult": 0.97,
        "risk_exit_consecutive_days": 3,
        "risk_exit_require_ma60_lt_ma200": True,
        "risk_exit_require_ma20_lt_ma60": True,
        "risk_exit_rearm_ma200_mult": 1.05,
        "risk_exit_rearm_require_ma60_gt_ma200": True,
        "risk_exit_cooldown_trading_days": 30,
        "ma200_left_min_mult": 0.98,
        "ma60_slope_lookback_days": 5,
        "ma60_slope_min_pct": 0.0,
        "buy_require_weekly_uptrend": True,
        "buy_max_bias_ma200_pct": 30.0,
        "buy_max_run_120_pct": 65.0,
        "block_buy_on_earnings_soon": True,
        "left_buy_ma60_floor_mult": 0.99,
        "left_buy_require_ma20_ge_ma60": True,
        "left_buy_anti_waterfall_drop_pct": -2.5,
        "left_buy_anti_waterfall_vol_drop_pct": -1.8,
        "left_buy_anti_waterfall_vol_min": 1.3,
        "left_buy_anti_waterfall_bar_pos_max": 0.35,
        "right_buy_lookback_days": 10,
        "right_buy_reclaim_ma": "ma10",
        "right_buy_require_ma20_up": False,
        "right_buy_vol_ratio_min": 1.2,
        "right_buy_max_bias_ma20_pct": 4.5,
        "right_buy_min_rsi": 54.0,
        "right_buy_min_bar_pos": 0.55,
        "right_buy_ma60_floor_mult": 0.99,
        "take_profit_require_bull_trend": True,
        "take_profit_break_ma": "ma20",
        "take_profit_confirm_days": 2,
        "take_profit_require_ma5_lt_ma10": True,
        "take_profit_confirm_lookback_days": 15,
        "take_profit_min_bias_ma60_mult": 2.0,
        "take_profit_cooldown_trading_days": 30,
        "marker_cooldown_trading_days": 12,
        "watch_rsi_max": 45.0,
        "watch_dd60_max": -5.0,
        "holding_atr_stop_mult": 2.0,
    }
    base_sp.update(overrides)
    return MarketConfig.from_dict(
        {
            "market": "TEST",
            "currency": "USD",
            "exchange_calendar": "XNYS",
            "timezone": "America/New_York",
            "close_buffer_minutes": 25,
            "market_weak_rule": "any",
            "lookback_period": "5y",
            "chart_days": 1260,
            "stale_after_trading_days": 1,
            "notify_cooldown_trading_days": 3,
            "earnings_soon_trading_days": 5,
            "signal_params": base_sp,
            "risk_groups": {
                "defensive": {
                    "dd_60_min": -12.0,
                    "dd_60_max": -6.0,
                    "rsi_left_buy_max": 41.0,
                    "rsi_take_profit": 70.0,
                    "bias_ma20_take_profit_pct": 8.0,
                    "ma60_touch_pct": 2.0,
                },
                "growth_cyclical": {
                    "dd_60_min": -20.0,
                    "dd_60_max": -10.0,
                    "rsi_left_buy_max": 38.0,
                    "rsi_take_profit": 75.0,
                    "bias_ma20_take_profit_pct": 14.0,
                    "ma60_touch_pct": 2.0,
                },
            },
        }
    )


def _make_left_buy_pullback_df() -> pd.DataFrame:
    """Create a 235-bar steady Stage-2 uptrend ending in a controlled pullback onto MA60."""
    # Steady uptrend 100 -> 142 over 225 bars (W-MA20 ~ 130, MA60 ~ 135, MA200 ~ 124),
    # then a controlled 10-day pullback onto MA60 (~134.5) staying above W-MA20 and MA60*0.99.
    up = list(np.linspace(100.0, 142.0, 225))
    pullback = [141.5, 140.8, 140.1, 139.4, 138.7, 138.1, 137.6, 137.2, 136.8, 136.5]
    closes = up + pullback
    opens = [c * 1.001 for c in closes]
    highs = [max(o, c) * 1.004 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.996 for o, c in zip(opens, closes)]
    return _make_ind_df(closes, opens=opens, highs=highs, lows=lows, start="2025-01-02")


def test_v200_weekly_uptrend_and_late_chase_guardrails() -> None:
    ind_df = _make_left_buy_pullback_df()
    cfg = _make_v200_config()

    # Baseline clean setup triggers LEFT_BUY when weekly_uptrend=1 and bias_ma200/run_120 are modest.
    ev_pass = evaluate_stock_signals(ind_df, "defensive", cfg)
    assert ev_pass.state == STATE_LEFT_BUY
    assert any("周线多头共振" in r for r in ev_pass.reasons)

    # Forcing weekly_uptrend=0 on the final bar blocks LEFT_BUY cleanly.
    ind_no_wk = ind_df.copy()
    ind_no_wk.iloc[-1, ind_no_wk.columns.get_loc("weekly_uptrend")] = 0.0
    ev_no_wk = evaluate_stock_signals(ind_no_wk, "defensive", cfg)
    assert ev_no_wk.state == STATE_WATCH_PULLBACK
    assert any("周线未处于多头" in u for u in ev_no_wk.unmet_checks)

    # Tightening buy_max_bias_ma200_pct below current bias blocks late-stage chase.
    cfg_tight_bias = _make_v200_config(buy_max_bias_ma200_pct=3.0)
    ev_bias = evaluate_stock_signals(ind_df, "defensive", cfg_tight_bias)
    assert ev_bias.state == STATE_WATCH_PULLBACK
    assert any("防主升末期高位接盘" in u for u in ev_bias.unmet_checks)

    # Tightening buy_max_run_120_pct below current 120d run blocks late-stage chase.
    cfg_tight_run = _make_v200_config(buy_max_run_120_pct=5.0)
    ev_run = evaluate_stock_signals(ind_df, "defensive", cfg_tight_run)
    assert ev_run.state == STATE_WATCH_PULLBACK
    assert any("防主升末期追高" in u for u in ev_run.unmet_checks)


def test_v200_earnings_soon_downgrades_live_buy_to_watch() -> None:
    ind_df = _make_left_buy_pullback_df()
    last_dt = pd.Timestamp(ind_df.index[-1]).date()
    # 2 calendar days ahead -> within 5 trading days on XNYS.
    near_earnings = (pd.Timestamp(last_dt) + pd.Timedelta(days=3)).strftime("%Y-%m-%d")
    far_earnings = (pd.Timestamp(last_dt) + pd.Timedelta(days=30)).strftime("%Y-%m-%d")

    cfg_block = _make_v200_config(block_buy_on_earnings_soon=True)
    ev_blocked = evaluate_stock_signals(
        ind_df, "defensive", cfg_block, earnings_date=near_earnings
    )
    assert ev_blocked.state == STATE_WATCH_PULLBACK
    assert FLAG_EARNINGS_SOON in ev_blocked.flags
    assert any("财报前保护拦截" in r for r in ev_blocked.reasons)

    # Far-away earnings do NOT block the buy signal.
    ev_far = evaluate_stock_signals(
        ind_df, "defensive", cfg_block, earnings_date=far_earnings
    )
    assert ev_far.state == STATE_LEFT_BUY
    assert FLAG_EARNINGS_SOON not in ev_far.flags

    # When block_buy_on_earnings_soon=False, buy signal is preserved with FLAG_EARNINGS_SOON attached.
    cfg_allow = _make_v200_config(block_buy_on_earnings_soon=False)
    ev_allow = evaluate_stock_signals(
        ind_df, "defensive", cfg_allow, earnings_date=near_earnings
    )
    assert ev_allow.state == STATE_LEFT_BUY
    assert FLAG_EARNINGS_SOON in ev_allow.flags

    # Earnings protection also downgrades RIGHT_BUY cleanly.
    up = list(np.linspace(100.0, 142.0, 225))
    pb = [141.5, 140.5, 139.5, 138.5, 137.8, 137.2, 136.8, 136.6, 137.5, 139.2]
    rb_closes = up + pb + [142.5]
    rb_opens = [c * 1.001 for c in rb_closes]
    rb_opens[-1] = 139.8
    rb_highs = [max(o, c) * 1.004 for o, c in zip(rb_opens, rb_closes)]
    rb_lows = [min(o, c) * 0.996 for o, c in zip(rb_opens, rb_closes)]
    rb_vols = [1_000_000.0] * (len(rb_closes) - 1) + [1_600_000.0]
    ind_rb = _make_ind_df(rb_closes, opens=rb_opens, highs=rb_highs, lows=rb_lows, volumes=rb_vols, start="2025-01-02")
    rb_last = pd.Timestamp(ind_rb.index[-1]).date()
    rb_near = (pd.Timestamp(rb_last) + pd.Timedelta(days=3)).strftime("%Y-%m-%d")
    ev_rb_ok = evaluate_stock_signals(ind_rb, "defensive", cfg_block)
    assert ev_rb_ok.state == STATE_RIGHT_BUY
    ev_rb_blocked = evaluate_stock_signals(ind_rb, "defensive", cfg_block, earnings_date=rb_near)
    assert ev_rb_blocked.state == STATE_WATCH_PULLBACK
    assert FLAG_EARNINGS_SOON in ev_rb_blocked.flags
    assert any("财报前保护拦截" in r for r in ev_rb_blocked.reasons)


def test_v200_take_profit_ma5_guard_and_independent_cooldowns() -> None:
    # 1. MA5 >= MA10 blocks TAKE_PROFIT even on 2 consecutive closes below MA20.
    bull_base = list(np.linspace(100.0, 120.0, 210))
    surge = list(np.linspace(122.0, 175.0, 18))
    ind_2d = _make_ind_df(bull_base + surge + [165.0, 160.0, 155.0, 148.0, 145.0], start="2024-06-03")
    cfg_tp = _make_v200_config(
        take_profit_require_bull_trend=True,
        take_profit_break_ma="ma20",
        take_profit_confirm_days=2,
        take_profit_require_ma5_lt_ma10=True,
        take_profit_cooldown_trading_days=30,
    )
    ind_ma5_hi = ind_2d.copy()
    ind_ma5_hi.iloc[-1, ind_ma5_hi.columns.get_loc("ma5")] = float(ind_ma5_hi.iloc[-1]["ma10"]) + 2.0
    ev_blocked_ma5 = evaluate_stock_signals(ind_ma5_hi, "defensive", cfg_tp)
    assert ev_blocked_ma5.state != STATE_TAKE_PROFIT

    # 2. Direct _extract_denoised_events test: independent TP/RE cooldowns AND cooldown-before-disarm!
    from core.signals import _extract_denoised_events

    dates = pd.bdate_range("2025-01-02", periods=90)
    # Build synthetic ind_df where price starts below MA200 (bar 10), V-rebounds >= MA200*1.05 & MA60>MA200 (bar 20),
    # drops back below MA200 (bar 25, inside 30-day RE cooldown), then enters RISK_EXIT again at bar 45 (after 30-day cooldown).
    ind_syn = pd.DataFrame(
        {
            "adj_close": [90.0] * 18 + [110.0] * 5 + [90.0] * 67,
            "ma60": [95.0] * 18 + [105.0] * 5 + [95.0] * 67,
            "ma200": [100.0] * 90,
        },
        index=dates,
    )
    states = [(d.strftime("%Y-%m-%d"), STATE_NEUTRAL) for d in dates]
    # Two TAKE_PROFIT entries 15 bars apart: allowed under marker_cd=12, suppressed under tp_cd=30.
    states[5] = (dates[5].strftime("%Y-%m-%d"), STATE_TAKE_PROFIT)
    states[20] = (dates[20].strftime("%Y-%m-%d"), STATE_TAKE_PROFIT)
    # RISK_EXIT at bar 10 (emits, disarms), re-armed at bar 18-22, re-enters at bar 25 (blocked by re_cd=30,
    # MUST NOT consume armed flag!), drops back to NEUTRAL at bar 44 and enters RISK_EXIT at bar 45 (emits!).
    states[10] = (dates[10].strftime("%Y-%m-%d"), STATE_RISK_EXIT)
    states[25] = (dates[25].strftime("%Y-%m-%d"), STATE_RISK_EXIT)
    states[45] = (dates[45].strftime("%Y-%m-%d"), STATE_RISK_EXIT)

    ev_tight = _extract_denoised_events(
        ind_syn,
        states,
        start_idx=0,
        cooldown_days=12,
        take_profit_cooldown_days=30,
        risk_exit_cooldown_days=30,
        risk_exit_rearm_ma200_mult=1.05,
        risk_exit_rearm_require_ma60_gt_ma200=True,
    )
    tp_bars = [b for b, _, s in ev_tight if s == STATE_TAKE_PROFIT]
    re_bars = [b for b, _, s in ev_tight if s == STATE_RISK_EXIT]
    assert tp_bars == [5]
    assert re_bars == [10, 45]


def test_v200_flat_ma5_ulp_tolerance_and_weekly_warmup_guard() -> None:
    # 1. Exact flat MA5 with IEEE-754 +1e-14 ULP drift must NOT count as ma5_turning_up.
    up = list(np.linspace(100.0, 142.0, 225))
    pb = [141.5, 140.5, 139.5, 138.5, 137.8, 137.2, 136.8, 136.6, 137.5, 139.2]
    rb_closes = up + pb + [142.5]
    rb_opens = [c * 1.001 for c in rb_closes]
    rb_opens[-1] = 139.8
    rb_highs = [max(o, c) * 1.004 for o, c in zip(rb_opens, rb_closes)]
    rb_lows = [min(o, c) * 0.996 for o, c in zip(rb_opens, rb_closes)]
    rb_vols = [1_000_000.0] * (len(rb_closes) - 1) + [1_600_000.0]
    ind_flat = _make_ind_df(rb_closes, opens=rb_opens, highs=rb_highs, lows=rb_lows, volumes=rb_vols, start="2025-01-02")
    prev_ma5 = float(ind_flat.iloc[-2]["ma5"])
    ind_flat.iloc[-1, ind_flat.columns.get_loc("ma5")] = prev_ma5 + 2.84e-14
    cfg = _make_v200_config()
    ev_flat = evaluate_stock_signals(ind_flat, "defensive", cfg)
    assert ev_flat.state != STATE_RIGHT_BUY
    assert any("MA5未拐头向上" in u for u in ev_flat.unmet_checks)

    # 2. Mature stock (>=23w) does NOT bypass weekly warmup, while short IPO (<23w) falls back cleanly.
    short_up = list(np.linspace(100.0, 125.0, 85))
    short_pb = [124.2, 123.5, 122.8, 122.1, 121.5, 121.0, 120.6, 120.2, 119.9, 119.7]
    ind_short = _make_ind_df(short_up + short_pb, start="2025-06-02")
    assert ind_short["weekly_uptrend"].isna().all()
    ev_short = evaluate_stock_signals(ind_short, "defensive", cfg)
    assert ev_short.state == STATE_LEFT_BUY
    assert any("周线历史不足23周" in r for r in ev_short.reasons)

    # Mature frame whose final bar is manually NaN while earlier bars are non-NaN must block (no fallback).
    ind_mature = _make_left_buy_pullback_df()
    ind_mature.iloc[-1, ind_mature.columns.get_loc("weekly_uptrend")] = np.nan
    ev_mature_nan = evaluate_stock_signals(ind_mature, "defensive", cfg)
    assert ev_mature_nan.state != STATE_LEFT_BUY
    assert any("周线均线预热期数据不足" in u for u in ev_mature_nan.unmet_checks)


def test_v200_take_profit_requires_bull_trend_two_days_and_ma5_below_ma10() -> None:
    # 1. Bear-market bounce below MA200 must NEVER emit TAKE_PROFIT when take_profit_require_bull_trend=True.
    bear = (
        [200.0] * 170
        + list(np.linspace(190.0, 90.0, 50))
        + list(np.linspace(92.0, 130.0, 12))  # sharp bear bounce still < MA200 (~175)
        + [112.0, 108.0]
    )
    ind_bear = _make_ind_df(bear, start="2024-06-03")
    cfg_tp = _make_v200_config(
        take_profit_require_bull_trend=True,
        take_profit_break_ma="ma20",
        take_profit_confirm_days=2,
        take_profit_require_ma5_lt_ma10=True,
    )
    ev_bear = evaluate_stock_signals(ind_bear, "defensive", cfg_tp)
    tp_bear_markers = [m for m in ev_bear.chart_markers if m["state"] == STATE_TAKE_PROFIT]
    assert tp_bear_markers == []

    # 2. Bull-trend parabolic run followed by 1-day MA20 dip stays NEUTRAL/WATCH; 2nd consecutive day below MA20 + MA5<MA10 fires TAKE_PROFIT.
    bull_base = list(np.linspace(100.0, 120.0, 210))
    surge = list(np.linspace(122.0, 170.0, 18))  # bias_ma60 >> 16%, RSI > 75
    pull_1d = [165.0, 160.0, 155.0, 148.0]  # drops below MA20 (~150) for 1 day, MA5 < MA10
    ind_1d = _make_ind_df(bull_base + surge + pull_1d, start="2024-06-03")
    ev_1d = evaluate_stock_signals(ind_1d, "defensive", cfg_tp)
    assert ev_1d.state != STATE_TAKE_PROFIT

    ind_2d = _make_ind_df(bull_base + surge + pull_1d + [145.0], start="2024-06-03")
    ev_2d = evaluate_stock_signals(ind_2d, "defensive", cfg_tp)
    assert ev_2d.state == STATE_TAKE_PROFIT
    assert any("连续2日" in r for r in ev_2d.reasons)
    assert any("MA5" in r and "MA10" in r for r in ev_2d.reasons)


def test_v200_risk_exit_strict_rearm_prevents_ma200_chop_whipsaw() -> None:
    # Build bull -> bear break (triggers 1st RISK_EXIT) -> weak chop touching MA200*1.01
    # (MA60 still < MA200) -> 2nd drop below MA200*0.97: strict re-arm must emit ONLY 1 RISK_EXIT marker.
    closes = (
        [100.0] * 190
        + list(np.linspace(100.0, 82.0, 35))   # breaks MA200*0.97 & MA20<MA60<MA200 -> 1st RISK_EXIT
        + list(np.linspace(84.0, 101.0, 12))   # weak bounce barely > MA200 while MA60 < MA200
        + [90.0, 88.0, 86.0, 85.0, 84.0]       # drops back below MA200*0.97
    )
    ind_chop = _make_ind_df(closes, start="2024-06-03")
    cfg_strict = _make_v200_config(
        risk_exit_rearm_ma200_mult=1.05,
        risk_exit_rearm_require_ma60_gt_ma200=True,
        risk_exit_cooldown_trading_days=12,
    )
    ev_strict = evaluate_stock_signals(ind_chop, "growth_cyclical", cfg_strict)
    re_markers = [m for m in ev_strict.chart_markers if m["state"] == STATE_RISK_EXIT]
    assert len(re_markers) == 1


def test_zero_volume_half_day_bar_gives_clear_right_buy_unmet_reason() -> None:
    # Uptrend -> pullback to WATCH_PULLBACK -> green bounce day with volume=0 (e.g. half-day feed glitch).
    up = list(np.linspace(100.0, 130.0, 220))
    pb = [128.0, 126.0, 124.0, 122.5, 121.8, 122.2]
    bounce = [127.5]
    closes = up + pb + bounce
    opens = [c * 0.998 for c in closes]
    opens[-1] = 123.0  # strong bullish bar
    highs = [max(o, c) * 1.003 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.997 for o, c in zip(opens, closes)]
    vols = [1_000_000.0] * (len(closes) - 1) + [0.0]
    ind_df = _make_ind_df(closes, opens=opens, highs=highs, lows=lows, volumes=vols, start="2025-01-02")

    cfg = _make_config()
    ev = evaluate_stock_signals(ind_df, "defensive", cfg)
    assert ev.state != STATE_RIGHT_BUY
    assert any("成交量为0或缺失" in u for u in ev.unmet_checks)


def test_v230_shallow_ma20_bounce_triggers_right_buy_and_respects_guards() -> None:
    from core.signals import SUBTYPE_TREND_PULLBACK

    # Realistic bull uptrend with natural zig-zag (so RSI stays ~55-60, not 99 on a straight line),
    # then a 4-day shallow consolidation hugging MA20 (never RSI<=45 or DD60<=-5%) and a bullish bounce.
    t = np.arange(230, dtype=float)
    up = list(100.0 + 0.16 * t + 1.4 * np.sin(t * 0.7))
    top = up[-1]
    pb = [top - 0.6, top - 1.1, top - 1.3, top - 0.7]
    bounce = [top + 0.6]
    closes = up + pb + bounce
    opens = [c * 0.999 for c in closes]
    opens[-1] = top - 0.8
    highs = [max(o, c) * 1.003 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.996 for o, c in zip(opens, closes)]
    # Ensure intraday low touches MA20 during lookback window.
    lows[-3] = top - 2.6
    vols = [1_000_000.0] * (len(closes) - 1) + [1_400_000.0]
    ind_df = _make_ind_df(closes, opens=opens, highs=highs, lows=lows, volumes=vols, start="2025-01-02")

    # 1. Disabled (v2.2 behavior): stays NEUTRAL because no prior WATCH_PULLBACK.
    cfg_off = _make_v200_config(right_buy_allow_shallow_ma20_bounce=False)
    ev_off = evaluate_stock_signals(ind_df, "defensive", cfg_off)
    assert ev_off.state == STATE_NEUTRAL

    # 2. Enabled (v2.3 behavior): triggers RIGHT_BUY with TREND_PULLBACK subtype and chart marker subtype.
    cfg_on = _make_v200_config(
        right_buy_allow_shallow_ma20_bounce=True,
        right_buy_shallow_lookback_days=5,
        right_buy_shallow_vol_ratio_min=1.15,
        right_buy_shallow_max_bias_ma20_pct=2.5,
        right_buy_shallow_min_rsi=49.0,
        right_buy_shallow_max_rsi=66.0,
        block_buy_on_earnings_soon=True,
    )
    ev_on = evaluate_stock_signals(ind_df, "defensive", cfg_on)
    assert ev_on.state == STATE_RIGHT_BUY
    assert ev_on.signal_subtype == SUBTYPE_TREND_PULLBACK
    assert any("顺势回踩 MA20" in r for r in ev_on.reasons)
    assert ev_on.chart_markers and ev_on.chart_markers[-1].get("subtype") == SUBTYPE_TREND_PULLBACK
    assert ev_on.backtest["trend_pullback"]["signals_total"] >= 1
    assert (
        ev_on.backtest["trend_pullback"]["signals_total"]
        + ev_on.backtest["right_reversal"]["signals_total"]
        == ev_on.backtest["right_buy"]["signals_total"]
    )

    # 3. Earnings-soon guard STILL downgrades shallow MA20 bounce to WATCH_PULLBACK without PULLBACK_READY.
    from core.signals import FLAG_PULLBACK_READY

    last_dt = pd.Timestamp(ind_df.index[-1]).date()
    near_earnings = (pd.Timestamp(last_dt) + pd.Timedelta(days=3)).strftime("%Y-%m-%d")
    ev_earn = evaluate_stock_signals(ind_df, "defensive", cfg_on, earnings_date=near_earnings)
    assert ev_earn.state == STATE_WATCH_PULLBACK
    assert FLAG_EARNINGS_SOON in ev_earn.flags
    assert FLAG_PULLBACK_READY not in ev_earn.flags

    # 4. Chasing above shallow_max_bias_ma20_pct blocks shallow bounce and emits shallow unmet explanation.
    cfg_tight = _make_v200_config(
        right_buy_allow_shallow_ma20_bounce=True,
        right_buy_shallow_max_bias_ma20_pct=0.2,
    )
    ev_chase = evaluate_stock_signals(ind_df, "defensive", cfg_tight)
    assert ev_chase.state != STATE_RIGHT_BUY
    assert any("未触发顺势回踩买点" in u for u in ev_chase.unmet_checks)

    # 5. Reverse-blocking guards on shallow bounce:
    # (a) Intraday lows never touch MA20 -> blocked.
    ind_no_touch = ind_df.copy()
    ind_no_touch.iloc[-6:, ind_no_touch.columns.get_loc("adj_low")] = (
        ind_no_touch["ma20"].iloc[-6:].to_numpy() * 1.03
    )
    ev_no_touch = evaluate_stock_signals(ind_no_touch, "defensive", cfg_on)
    assert ev_no_touch.state != STATE_RIGHT_BUY
    assert any("未触及MA20" in u for u in ev_no_touch.unmet_checks)

    # (b) Lookback window broke below MA60*floor -> blocked.
    ind_broke60 = ind_df.copy()
    ind_broke60.iloc[-3, ind_broke60.columns.get_loc("adj_close")] = (
        float(ind_broke60.iloc[-3]["ma60"]) * 0.95
    )
    ev_broke60 = evaluate_stock_signals(ind_broke60, "defensive", cfg_on)
    assert ev_broke60.state != STATE_RIGHT_BUY

    # (c) RSI above shallow_max_rsi -> blocked.
    cfg_low_rsi_cap = _make_v200_config(
        right_buy_allow_shallow_ma20_bounce=True,
        right_buy_shallow_min_rsi=40.0,
        right_buy_shallow_max_rsi=45.0,
    )
    assert evaluate_stock_signals(ind_df, "defensive", cfg_low_rsi_cap).state != STATE_RIGHT_BUY

    # (d) Non-bull MA20 <= MA60 -> blocked.
    ind_flat20 = ind_df.copy()
    ind_flat20.iloc[-1, ind_flat20.columns.get_loc("ma20")] = float(ind_flat20.iloc[-1]["ma60"]) - 0.5
    assert evaluate_stock_signals(ind_flat20, "defensive", cfg_on).state != STATE_RIGHT_BUY

    # (e) Classic RIGHT_BUY takes priority over shallow bounce and returns RIGHT_REVERSAL subtype.
    from core.signals import SUBTYPE_RIGHT_REVERSAL

    up_c = list(np.linspace(100.0, 142.0, 225))
    pb_c = [141.5, 140.5, 139.5, 138.5, 137.8, 137.2, 136.8, 136.6, 137.5, 139.2]
    rb_c = up_c + pb_c + [142.5]
    rb_o = [c * 1.001 for c in rb_c]
    rb_o[-1] = 139.8
    rb_h = [max(o, c) * 1.004 for o, c in zip(rb_o, rb_c)]
    rb_l = [min(o, c) * 0.996 for o, c in zip(rb_o, rb_c)]
    rb_v = [1_000_000.0] * (len(rb_c) - 1) + [1_600_000.0]
    ind_classic = _make_ind_df(rb_c, opens=rb_o, highs=rb_h, lows=rb_l, volumes=rb_v, start="2025-01-02")
    ev_classic = evaluate_stock_signals(ind_classic, "defensive", cfg_on)
    assert ev_classic.state == STATE_RIGHT_BUY
    assert ev_classic.signal_subtype == SUBTYPE_RIGHT_REVERSAL
    assert ev_classic.backtest["right_reversal"]["signals_total"] >= 1
    assert (
        ev_classic.backtest["trend_pullback"]["signals_total"]
        + ev_classic.backtest["right_reversal"]["signals_total"]
        == ev_classic.backtest["right_buy"]["signals_total"]
    )

    # (f) SignalParams.from_dict rejects non-finite or invalid shallow thresholds.
    from core.models import SignalParams

    base_sp = {
        "ma200_exit_mult": 0.97,
        "ma200_left_min_mult": 0.98,
        "ma60_slope_lookback_days": 5,
        "ma60_slope_min_pct": 0.0,
        "right_buy_lookback_days": 10,
        "right_buy_vol_ratio_min": 1.2,
        "watch_rsi_max": 45.0,
        "watch_dd60_max": -5.0,
        "holding_atr_stop_mult": 2.0,
    }
    for bad_patch in (
        {"right_buy_shallow_vol_ratio_min": 0.0},
        {"right_buy_shallow_vol_ratio_min": float("nan")},
        {"right_buy_shallow_max_bias_ma20_pct": -1.0},
        {"right_buy_shallow_min_rsi": 70.0, "right_buy_shallow_max_rsi": 60.0},
        {"right_buy_shallow_max_rsi": float("inf")},
    ):
        with pytest.raises(ValueError):
            SignalParams.from_dict({**base_sp, **bad_patch})


def test_v230_pullback_ready_flag_and_notify_formatting() -> None:
    from core.notify import (
        NotificationDecision,
        format_console_report,
        format_markdown_alert,
        format_plain_alert,
    )
    from core.signals import FLAG_PULLBACK_READY, SUBTYPE_TREND_PULLBACK

    # Stage-2 bull stock pulling back below MA20 (RSI in (41, 45] so WATCH_PULLBACK, not LEFT_BUY)
    # while holding MA60 with a green stabilization candle near MA10 -> PULLBACK_READY.
    t = np.arange(225, dtype=float)
    up = list(100.0 + 0.18 * t + 1.5 * np.sin(t * 0.7))
    top = up[-1]
    pb = [top - 0.8, top - 1.8, top - 2.9, top - 3.6, top - 3.9, top - 3.3]
    closes = up + pb
    opens = [c * 1.002 for c in closes]
    opens[-1] = closes[-1] - 0.7  # green stabilizing candle still < MA20, near MA10, > MA60
    highs = [max(o, c) * 1.003 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.997 for o, c in zip(opens, closes)]
    vols = [1_000_000.0] * len(closes)
    ind_df = _make_ind_df(closes, opens=opens, highs=highs, lows=lows, volumes=vols, start="2025-01-02")

    cfg = _make_v200_config(right_buy_reclaim_ma="ma10")
    ev_ready = evaluate_stock_signals(ind_df, "defensive", cfg)
    assert ev_ready.state == STATE_WATCH_PULLBACK
    assert FLAG_PULLBACK_READY in ev_ready.flags
    assert any("企稳待启动" in r for r in ev_ready.reasons)

    # Waterfall red plunge must NOT get PULLBACK_READY.
    ind_fall = ind_df.copy()
    ind_fall.iloc[-1, ind_fall.columns.get_loc("adj_open")] = closes[-1] + 5.0
    ind_fall.iloc[-1, ind_fall.columns.get_loc("adj_high")] = closes[-1] + 5.1
    ind_fall.iloc[-1, ind_fall.columns.get_loc("adj_low")] = closes[-1] - 0.1
    ind_fall.iloc[-1, ind_fall.columns.get_loc("daily_change_pct")] = -3.6
    ev_fall = evaluate_stock_signals(ind_fall, "defensive", cfg)
    assert ev_fall.state == STATE_WATCH_PULLBACK
    assert FLAG_PULLBACK_READY not in ev_fall.flags

    # P1 regression 1: Zero-volume flat half-day placeholder (O==H==L==C, vol=0, e.g. holiday half-day)
    # MUST NOT trigger PULLBACK_READY even if price is flat or slightly down (-0.53%).
    ind_halfday = ind_df.copy()
    flat_px = closes[-1]
    ind_halfday.iloc[-1, ind_halfday.columns.get_loc("adj_open")] = flat_px
    ind_halfday.iloc[-1, ind_halfday.columns.get_loc("adj_high")] = flat_px
    ind_halfday.iloc[-1, ind_halfday.columns.get_loc("adj_low")] = flat_px
    ind_halfday.iloc[-1, ind_halfday.columns.get_loc("adj_close")] = flat_px
    ind_halfday.iloc[-1, ind_halfday.columns.get_loc("volume")] = 0.0
    ind_halfday.iloc[-1, ind_halfday.columns.get_loc("daily_change_pct")] = -0.53
    ev_halfday = evaluate_stock_signals(ind_halfday, "defensive", cfg)
    assert ev_halfday.state == STATE_WATCH_PULLBACK
    assert FLAG_PULLBACK_READY not in ev_halfday.flags

    # P1 regression 2: Limit-down flat gap bar (O==H==L==C, vol>0, daily_change=-10%) MUST NOT trigger
    # PULLBACK_READY (and triggers flat_limit_down waterfall protection).
    ind_limit_down = ind_df.copy()
    ind_limit_down.iloc[-1, ind_limit_down.columns.get_loc("adj_open")] = flat_px
    ind_limit_down.iloc[-1, ind_limit_down.columns.get_loc("adj_high")] = flat_px
    ind_limit_down.iloc[-1, ind_limit_down.columns.get_loc("adj_low")] = flat_px
    ind_limit_down.iloc[-1, ind_limit_down.columns.get_loc("adj_close")] = flat_px
    ind_limit_down.iloc[-1, ind_limit_down.columns.get_loc("volume")] = 1_500_000.0
    ind_limit_down.iloc[-1, ind_limit_down.columns.get_loc("daily_change_pct")] = -10.0
    ev_ld = evaluate_stock_signals(ind_limit_down, "defensive", cfg)
    assert ev_ld.state == STATE_WATCH_PULLBACK
    assert FLAG_PULLBACK_READY not in ev_ld.flags

    # Ordinary WATCH_PULLBACK within earnings window with block_buy_on_earnings_soon=True must NOT get PULLBACK_READY.
    cfg_eb = _make_v200_config(right_buy_reclaim_ma="ma10", block_buy_on_earnings_soon=True)
    last_dt = pd.Timestamp(ind_df.index[-1]).date()
    near_ern = (pd.Timestamp(last_dt) + pd.Timedelta(days=3)).strftime("%Y-%m-%d")
    ev_ern_watch = evaluate_stock_signals(ind_df, "defensive", cfg_eb, earnings_date=near_ern)
    assert ev_ern_watch.state == STATE_WATCH_PULLBACK
    assert FLAG_EARNINGS_SOON in ev_ern_watch.flags
    assert FLAG_PULLBACK_READY not in ev_ern_watch.flags

    # Notification formatting prioritizes PULLBACK_READY with lightning marker and surfaces TREND_PULLBACK subtype.
    snap = {
        "as_of": "2026-12-24",
        "regime": "NORMAL",
        "benchmarks": [],
        "sector_summary": [],
        "items": [
            {
                "ticker": "AAA",
                "name": "顺势龙头",
                "sector": "科技",
                "price_raw": 100.0,
                "daily_change_pct": 1.8,
                "state": STATE_RIGHT_BUY,
                "signal_subtype": SUBTYPE_TREND_PULLBACK,
                "flags": [FLAG_WEEKLY_UPTREND],
                "reasons": ["强势多头顺势回踩 MA20 企稳反包"],
                "metrics": {"rsi_14": 56.0, "dd_60_pct": -1.5},
                "market_meta": {},
            },
            {
                "ticker": "ZZZ",
                "name": "普通观察",
                "sector": "消费",
                "price_raw": 50.0,
                "daily_change_pct": -0.5,
                "state": STATE_WATCH_PULLBACK,
                "flags": [],
                "reasons": [],
                "metrics": {"rsi_14": 42.0, "dd_60_pct": -6.0},
                "market_meta": {},
            },
            {
                "ticker": "BBB",
                "name": "企稳观察",
                "sector": "科技",
                "price_raw": 80.0,
                "daily_change_pct": 0.6,
                "state": STATE_WATCH_PULLBACK,
                "flags": [FLAG_PULLBACK_READY],
                "reasons": [],
                "metrics": {"rsi_14": 44.0, "dd_60_pct": -5.5},
                "market_meta": {},
            },
        ],
    }
    decs = [NotificationDecision("AAA", "顺势龙头", STATE_RIGHT_BUY, True, "new")]
    _, md = format_markdown_alert(snap, decs, cfg)
    assert "[右侧顺势回踩]" in md
    assert "⚡BBB(企稳观察)" in md
    assert md.index("⚡BBB(企稳观察)") < md.index("ZZZ(普通观察)")
    console = format_console_report(snap, decs, cfg, dry_run=True)
    assert "[顺势回踩]" in console
    assert "[⚡企稳待启动]" in console
    _, plain = format_plain_alert(snap, decs, cfg)
    assert "[右侧顺势回踩]" in plain
