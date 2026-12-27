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
