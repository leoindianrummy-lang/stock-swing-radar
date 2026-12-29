"""Mutually exclusive swing state machine (v2), benchmark regime, markers, and backtest."""

from __future__ import annotations

from datetime import date
import logging
import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

from core.calendar_guard import trading_days_between
from core.models import (
    BenchmarkSpec,
    HoldingInfo,
    MarketConfig,
    RiskGroupParams,
    SignalEvaluation,
)

logger = logging.getLogger(__name__)

STATE_RISK_EXIT = "RISK_EXIT"
STATE_TAKE_PROFIT = "TAKE_PROFIT"
STATE_RIGHT_BUY = "RIGHT_BUY"
STATE_LEFT_BUY = "LEFT_BUY"
STATE_WATCH_PULLBACK = "WATCH_PULLBACK"
STATE_NEUTRAL = "NEUTRAL"

FLAG_EARNINGS_SOON = "EARNINGS_SOON"
FLAG_MARKET_WEAK = "MARKET_WEAK"
FLAG_DATA_STALE = "DATA_STALE"
FLAG_FETCH_FAILED = "FETCH_FAILED"
FLAG_OVERBOUGHT_RUN = "OVERBOUGHT_RUN"
FLAG_WEEKLY_UPTREND = "WEEKLY_UPTREND"
FLAG_PULLBACK_READY = "PULLBACK_READY"

SUBTYPE_LEFT_SUPPORT = "LEFT_SUPPORT"
SUBTYPE_RIGHT_REVERSAL = "RIGHT_REVERSAL"
SUBTYPE_TREND_PULLBACK = "TREND_PULLBACK"

REGIME_NORMAL = "NORMAL"
REGIME_CAUTION = "CAUTION"
REGIME_RISK_OFF = "RISK_OFF"
REGIME_UNKNOWN = "UNKNOWN"


def _to_finite(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fval):
        return None
    return 0.0 if fval == 0.0 else fval


def _round_opt(val: float | None, ndigits: int) -> float | None:
    if val is None:
        return None
    return round(val, ndigits)


def scale_atr_to_raw(atr_14: float | None, adj_factor: float | None) -> float | None:
    """Convert forward-adjusted ATR(14) to raw-price scale when adj_factor deviates from 1.0."""
    if atr_14 is None or not math.isfinite(atr_14):
        return None
    if (
        adj_factor is not None
        and math.isfinite(adj_factor)
        and adj_factor > 0.0
        and abs(adj_factor - 1.0) > 0.01
    ):
        return atr_14 / adj_factor
    return atr_14


def evaluate_benchmarks(
    benchmark_frames: dict[str, pd.DataFrame | None],
    benchmarks: list[BenchmarkSpec],
    config: MarketConfig,
) -> tuple[str, bool, list[dict[str, Any]]]:
    """Evaluate benchmark indices against MA60 to compute market regime and MARKET_WEAK."""
    summaries: list[dict[str, Any]] = []
    below_flags: list[bool] = []

    for bench in benchmarks:
        ind_df = benchmark_frames.get(bench.ticker)
        if ind_df is None or ind_df.empty:
            summaries.append(
                {
                    "ticker": bench.ticker,
                    "name": bench.name,
                    "price_raw": None,
                    "daily_change_pct": None,
                    "ma60": None,
                    "below_ma60": None,
                    "as_of": None,
                    "fetch_failed": True,
                }
            )
            continue

        last = ind_df.iloc[-1]
        as_of_str = pd.Timestamp(ind_df.index[-1]).strftime("%Y-%m-%d")
        price_raw = _to_finite(last.get("close_raw"))
        daily_change_pct = _to_finite(last.get("daily_change_pct"))
        adj_close = _to_finite(last.get("adj_close"))
        ma60 = _to_finite(last.get("ma60"))

        below_ma60: bool | None = None
        if adj_close is not None and ma60 is not None:
            below_ma60 = bool(adj_close < ma60)
            below_flags.append(below_ma60)

        summaries.append(
            {
                "ticker": bench.ticker,
                "name": bench.name,
                "price_raw": _round_opt(price_raw, 4),
                "daily_change_pct": _round_opt(daily_change_pct, 2),
                "ma60": _round_opt(ma60, 4),
                "below_ma60": below_ma60,
                "as_of": as_of_str,
                "fetch_failed": False,
            }
        )

    if not below_flags:
        regime = REGIME_UNKNOWN
        market_weak = False
    else:
        weak_count = sum(1 for flag in below_flags if flag)
        if weak_count == 0:
            regime = REGIME_NORMAL
        elif weak_count == len(below_flags):
            regime = REGIME_RISK_OFF
        else:
            regime = REGIME_CAUTION

        if config.market_weak_rule == "all":
            market_weak = weak_count == len(below_flags)
        else:
            market_weak = weak_count > 0

    return regime, market_weak, summaries


def _evaluate_single_day(
    ind_df: pd.DataFrame,
    idx: int,
    prior_states: list[tuple[str, str]],
    overbought_history: list[bool],
    rg: RiskGroupParams,
    config: MarketConfig,
    holding: HoldingInfo | None = None,
    allow_ma200_fallback: bool = True,
    allow_weekly_fallback: bool = True,
    earnings_soon_today: bool = False,
) -> tuple[str, list[str], list[str], bool, bool, str | None]:
    """Evaluate a single trading day strictly without lookahead (structural swing rules).

    Returns (state, reasons, unmet_checks, is_overbought_run_today, is_pullback_ready_today, signal_subtype).
    """
    params = config.signal_params
    row = ind_df.iloc[idx]
    prev_row = ind_df.iloc[idx - 1] if idx >= 1 else None

    adj_open = _to_finite(row.get("adj_open"))
    adj_high = _to_finite(row.get("adj_high"))
    adj_low = _to_finite(row.get("adj_low"))
    adj_close = _to_finite(row.get("adj_close"))
    price_raw = _to_finite(row.get("close_raw"))
    adj_factor = _to_finite(row.get("adj_factor"))
    volume_val = _to_finite(row.get("volume"))
    ma5 = _to_finite(row.get("ma5"))
    ma10 = _to_finite(row.get("ma10"))
    ma20 = _to_finite(row.get("ma20"))
    ma60 = _to_finite(row.get("ma60"))
    ma200 = _to_finite(row.get("ma200"))
    rsi_14 = _to_finite(row.get("rsi_14"))
    atr_14 = _to_finite(row.get("atr_14"))
    dd_60_pct = _to_finite(row.get("dd_60_pct"))
    vol_ratio = _to_finite(row.get("vol_ratio"))
    bias_ma20_pct = _to_finite(row.get("bias_ma20_pct"))
    bias_ma200_pct = _to_finite(row.get("bias_ma200_pct"))
    if (
        bias_ma200_pct is None
        and adj_close is not None
        and ma200 is not None
        and ma200 > 0.0
    ):
        bias_ma200_pct = (adj_close / ma200 - 1.0) * 100.0
    run_120_pct = _to_finite(row.get("run_120_pct"))
    weekly_up_raw = _to_finite(row.get("weekly_uptrend"))
    daily_change_pct = _to_finite(row.get("daily_change_pct"))

    # Intraday close position within the candle range [0.0=low, 1.0=high].
    bar_pos = (
        (adj_close - adj_low) / (adj_high - adj_low)
        if (
            adj_close is not None
            and adj_high is not None
            and adj_low is not None
            and adj_high > adj_low
        )
        else 0.5
    )

    # Track whether today is in an extended overbought zone (well above MA60, bull trend when required).
    min_bias_ma60 = rg.bias_ma20_take_profit_pct * params.take_profit_min_bias_ma60_mult
    bias_ma60_pct = (
        (adj_close / ma60 - 1.0) * 100.0
        if (adj_close is not None and ma60 is not None and ma60 > 0.0)
        else None
    )
    tp_bull_ok = (
        not params.take_profit_require_bull_trend
        or (
            adj_close is not None
            and ma60 is not None
            and ma200 is not None
            and adj_close > ma200
            and ma60 > ma200
        )
    )
    extended_above_ma60 = bias_ma60_pct is not None and bias_ma60_pct >= min_bias_ma60
    ob_rsi_hit = rsi_14 is not None and rsi_14 >= rg.rsi_take_profit
    ob_bias20_hit = (
        bias_ma20_pct is not None and bias_ma20_pct >= rg.bias_ma20_take_profit_pct
    )
    is_ob_today = tp_bull_ok and extended_above_ma60 and (ob_rsi_hit or ob_bias20_hit)

    # --- 1. RISK_EXIT ---
    risk_reasons: list[str] = []
    risk_unmet: list[str] = []
    scale_notes: list[str] = []

    req_days = max(1, params.risk_exit_consecutive_days)
    below_streak = 0
    for back in range(req_days):
        pos = idx - back
        if pos < 0:
            break
        r_row = ind_df.iloc[pos]
        r_close = _to_finite(r_row.get("adj_close"))
        r_ma200 = _to_finite(r_row.get("ma200"))
        if r_close is not None and r_ma200 is not None and r_close < r_ma200 * params.ma200_exit_mult:
            below_streak += 1
        else:
            break

    tech_streak_met = below_streak >= req_days
    ma60_dc_ok = (
        not params.risk_exit_require_ma60_lt_ma200
        or (ma60 is not None and ma200 is not None and ma60 < ma200)
    )
    ma20_bear_ok = (
        not params.risk_exit_require_ma20_lt_ma60
        or (ma20 is not None and ma60 is not None and ma20 < ma60)
    )

    if tech_streak_met and ma60_dc_ok and ma20_bear_ok and adj_close is not None and ma200 is not None:
        threshold = ma200 * params.ma200_exit_mult
        detail_parts = [
            f"连续{req_days}日收盘低于 MA200*{params.ma200_exit_mult:.2f} "
            f"(当日 {adj_close:.2f} < 阈值 {threshold:.2f})"
        ]
        if params.risk_exit_require_ma60_lt_ma200 and ma60 is not None:
            detail_parts.append(f"且 MA60 ({ma60:.2f}) < MA200 ({ma200:.2f}) 确认中长期走空")
        if params.risk_exit_require_ma20_lt_ma60 and ma20 is not None and ma60 is not None:
            detail_parts.append(f"且 MA20 ({ma20:.2f}) < MA60 ({ma60:.2f}) 确认波段走弱")
        risk_reasons.append("，".join(detail_parts))
    elif below_streak > 0 and adj_close is not None and ma200 is not None:
        threshold = ma200 * params.ma200_exit_mult
        if not tech_streak_met:
            risk_unmet.append(
                f"当日已低于 MA200*{params.ma200_exit_mult:.2f} ({adj_close:.2f} < {threshold:.2f})，"
                f"已连续 {below_streak}/{req_days} 日，尚未确认风控退出"
            )
        elif not ma60_dc_ok and ma60 is not None:
            risk_unmet.append(
                f"连续{req_days}日低于 MA200*{params.ma200_exit_mult:.2f}，但 MA60 ({ma60:.2f}) >= MA200 ({ma200:.2f})，暂过滤为牛市洗盘"
            )
        elif not ma20_bear_ok and ma20 is not None and ma60 is not None:
            risk_unmet.append(
                f"连续{req_days}日低于 MA200*{params.ma200_exit_mult:.2f}，但 MA20 ({ma20:.2f}) >= MA60 ({ma60:.2f})，暂不触发破位离场"
            )

    if holding is not None and price_raw is not None:
        atr_14_raw = scale_atr_to_raw(atr_14, adj_factor)
        if (
            atr_14 is not None
            and atr_14_raw is not None
            and adj_factor is not None
            and adj_factor > 0.0
            and abs(adj_factor - 1.0) > 0.01
        ):
            warning_msg = (
                f"最新日复权系数 adj_factor={adj_factor:.4f} 偏离 1.0，"
                f"持仓 ATR 止损已按原始价量纲换算 (ATR14_raw={atr_14_raw:.2f})"
            )
            logger.warning(warning_msg)
            scale_notes.append(warning_msg)

        if holding.custom_stop is not None and price_raw <= holding.custom_stop:
            risk_reasons.append(
                f"持仓触发自定义止损: 原始价 {price_raw:.2f} <= custom_stop {holding.custom_stop:.2f}"
            )
        if atr_14_raw is not None:
            atr_stop = holding.avg_cost - params.holding_atr_stop_mult * atr_14_raw
            if price_raw <= atr_stop:
                risk_reasons.append(
                    f"持仓触发 ATR 止损: 原始价 {price_raw:.2f} <= "
                    f"avg_cost({holding.avg_cost:.2f}) - {params.holding_atr_stop_mult:.1f}*ATR14_raw({atr_14_raw:.2f}) = {atr_stop:.2f}"
                )

    if risk_reasons:
        return STATE_RISK_EXIT, risk_reasons + scale_notes, risk_unmet, False, False, None

    # --- 2. TAKE_PROFIT (Bull-trend trailing momentum break with optional multi-day & MA5<MA10 confirmation) ---
    tp_lb = params.take_profit_confirm_lookback_days
    recent_ob_window = overbought_history[-tp_lb:] if tp_lb > 0 else []
    had_recent_ob = is_ob_today or any(recent_ob_window)

    tp_col = "ma20" if params.take_profit_break_ma == "ma20" else "ma10"
    tp_ma_name = "MA20" if tp_col == "ma20" else "MA10"
    tp_ref_ma = ma20 if tp_col == "ma20" else ma10
    tp_req_days = max(1, params.take_profit_confirm_days)
    tp_below_streak = 0
    for back in range(tp_req_days):
        pos = idx - back
        if pos < 0:
            break
        t_row = ind_df.iloc[pos]
        t_close = _to_finite(t_row.get("adj_close"))
        t_ma = _to_finite(t_row.get(tp_col))
        if t_close is not None and t_ma is not None and t_close < t_ma:
            tp_below_streak += 1
        else:
            break
    broke_tp_ma = tp_below_streak >= tp_req_days
    tp_ma5_lt_10_ok = (
        not params.take_profit_require_ma5_lt_ma10
        or (ma5 is not None and ma10 is not None and ma5 < ma10)
    )

    if (
        had_recent_ob
        and tp_bull_ok
        and broke_tp_ma
        and tp_ma5_lt_10_ok
        and adj_close is not None
        and tp_ref_ma is not None
    ):
        streak_prefix = f"连续{tp_req_days}日" if tp_req_days > 1 else ""
        tp_reasons = [
            f"近{tp_lb}日内曾进入多头高位超买区（偏离MA60 >= {min_bias_ma60:.1f}% 且 RSI/MA20乖离达标）",
            f"右侧移动止盈触发: {streak_prefix}收盘 {adj_close:.2f} 跌破趋势保护线 {tp_ma_name} ({tp_ref_ma:.2f})",
        ]
        if params.take_profit_require_ma5_lt_ma10 and ma5 is not None and ma10 is not None:
            tp_reasons.append(f"短期均线转弱确认: MA5 ({ma5:.2f}) < MA10 ({ma10:.2f})")
        if rsi_14 is not None:
            tp_reasons.append(f"当前 RSI(14)={rsi_14:.2f}")
        return STATE_TAKE_PROFIT, tp_reasons + scale_notes, risk_unmet, False, False, None

    tp_notes: list[str] = []
    if is_ob_today and adj_close is not None and tp_ref_ma is not None:
        tp_notes.append(
            f"高位强势运行中（MA60偏离 {bias_ma60_pct:.1f}% >= {min_bias_ma60:.1f}%），"
            f"尚未确认跌破 {tp_ma_name} ({tp_ref_ma:.2f}) 移动止盈线，暂不提前卖飞"
        )

    # --- Stage-2 Medium-Term Uptrend Assessment ---
    slope_lb = params.ma60_slope_lookback_days
    ma60_slope_pct: float | None = None
    if ma60 is not None and idx >= slope_lb:
        prev_ma60 = _to_finite(ind_df.iloc[idx - slope_lb].get("ma60"))
        if prev_ma60 is not None and prev_ma60 > 0.0:
            ma60_slope_pct = (ma60 / prev_ma60 - 1.0) * 100.0

    stage2_reasons: list[str] = []
    stage2_unmet: list[str] = []

    if ma60_slope_pct is None:
        stage2_ok = False
        stage2_unmet.append("中期趋势未就绪: MA60 历史数据不足")
    else:
        ma60_rising = ma60_slope_pct >= params.ma60_slope_min_pct
        if ma60_rising:
            stage2_reasons.append(
                f"MA60 趋势向上: 近{slope_lb}日变化 {ma60_slope_pct:+.2f}% >= {params.ma60_slope_min_pct:.2f}%"
            )
        else:
            stage2_unmet.append(
                f"MA60 趋势下行: 近{slope_lb}日变化 {ma60_slope_pct:+.2f}% < {params.ma60_slope_min_pct:.2f}%"
            )

        if ma200 is not None and adj_close is not None and ma60 is not None:
            min_ma200 = ma200 * params.ma200_left_min_mult
            close_above_200 = adj_close >= min_ma200
            ma60_above_200 = ma60 >= min_ma200
            if close_above_200 and ma60_above_200:
                stage2_reasons.append(
                    f"多头排列完好: 收盘 {adj_close:.2f} 与 MA60 ({ma60:.2f}) 均 >= MA200*{params.ma200_left_min_mult:.2f} ({min_ma200:.2f})"
                )
            else:
                if not close_above_200:
                    stage2_unmet.append(
                        f"收盘 {adj_close:.2f} < MA200*{params.ma200_left_min_mult:.2f} ({min_ma200:.2f})"
                    )
                if not ma60_above_200:
                    stage2_unmet.append(
                        f"MA60 ({ma60:.2f}) 尚未站稳 MA200*{params.ma200_left_min_mult:.2f} ({min_ma200:.2f})"
                    )
            stage2_ok = ma60_rising and close_above_200 and ma60_above_200
        elif allow_ma200_fallback:
            stage2_ok = ma60_rising
            if stage2_ok:
                stage2_reasons.append("MA200 缺失，按 MA60 上行斜率确认中期趋势")
        else:
            stage2_ok = False
            stage2_unmet.append("MA200 预热期数据不足（仅次新股允许 MA60 斜率兜底）")

    # --- Structural Buy Guardrails (Weekly Resonance + Anti-Late-Parabolic Chase) ---
    buy_struct_reasons: list[str] = []
    buy_struct_unmet: list[str] = []

    weekly_gate_ok = True
    if params.buy_require_weekly_uptrend:
        if weekly_up_raw is not None:
            if weekly_up_raw >= 0.5:
                buy_struct_reasons.append("日/周线多头共振确认（周线收盘 >= W-MA20 且趋势向上）")
            else:
                weekly_gate_ok = False
                buy_struct_unmet.append("周线未处于多头趋势（需站上W-MA20且趋势走平向上），暂缓买点")
        elif allow_weekly_fallback:
            buy_struct_reasons.append("周线历史不足23周，按日线多头趋势兜底")
        else:
            weekly_gate_ok = False
            buy_struct_unmet.append("周线均线预热期数据不足，暂缓买点")

    not_late_chase_ok = True
    if (
        params.buy_max_bias_ma200_pct is not None
        and bias_ma200_pct is not None
        and bias_ma200_pct > params.buy_max_bias_ma200_pct
    ):
        not_late_chase_ok = False
        buy_struct_unmet.append(
            f"距MA200偏离 {bias_ma200_pct:+.1f}% > 上限 {params.buy_max_bias_ma200_pct:.1f}%（防主升末期高位接盘）"
        )
    if (
        params.buy_max_run_120_pct is not None
        and run_120_pct is not None
        and run_120_pct > params.buy_max_run_120_pct
    ):
        not_late_chase_ok = False
        buy_struct_unmet.append(
            f"近120日累计涨幅 {run_120_pct:+.1f}% > 上限 {params.buy_max_run_120_pct:.1f}%（防主升末期追高）"
        )

    buy_guard_ok = weekly_gate_ok and not_late_chase_ok

    # --- 3. RIGHT_BUY (Stage-2 uptrend pullback reversal confirmation, no chasing) ---
    lookback = params.right_buy_lookback_days
    recent_window = prior_states[-lookback:] if lookback > 0 else []
    last_exit_pos = -1
    for pos, (_, st) in enumerate(recent_window):
        if st == STATE_RISK_EXIT:
            last_exit_pos = pos
    effective_window = (
        recent_window[last_exit_pos + 1 :] if last_exit_pos >= 0 else recent_window
    )
    pullback_hits = [
        (dt_str, st)
        for dt_str, st in effective_window
        if st in (STATE_WATCH_PULLBACK, STATE_LEFT_BUY)
    ]
    had_recent_pullback = len(pullback_hits) > 0

    above_ma60_floor = (
        adj_close is not None
        and ma60 is not None
        and adj_close >= ma60 * params.right_buy_ma60_floor_mult
    )
    bullish_candle = (
        adj_close is not None
        and adj_open is not None
        and adj_close > adj_open
        and bar_pos >= params.right_buy_min_bar_pos
    )
    above_ma10 = adj_close is not None and ma10 is not None and adj_close > ma10
    above_ma20 = adj_close is not None and ma20 is not None and adj_close > ma20
    ma5_cross_ma10 = False
    ma5_turning_up = False
    if prev_row is not None and ma5 is not None:
        prev_ma5 = _to_finite(prev_row.get("ma5"))
        prev_ma10 = _to_finite(prev_row.get("ma10"))
        if prev_ma5 is not None:
            ma5_eps = max(1e-9, abs(prev_ma5) * 1e-9)
            ma5_turning_up = ma5 > prev_ma5 + ma5_eps
            if prev_ma10 is not None and ma10 is not None:
                ma5_cross_ma10 = prev_ma5 <= prev_ma10 and ma5 > ma10

    if params.right_buy_reclaim_ma == "ma20":
        reclaim_ok = above_ma20
        reclaim_label = "MA20"
    else:
        reclaim_ok = above_ma10 or ma5_cross_ma10
        reclaim_label = "MA10"

    ma20_turning_up = True
    if params.right_buy_require_ma20_up:
        prev3_ma20 = _to_finite(ind_df.iloc[idx - 3].get("ma20")) if idx >= 3 else None
        ma20_turning_up = (
            ma20 is not None and prev3_ma20 is not None and ma20 >= prev3_ma20
        )

    momentum_ok = reclaim_ok and ma5_turning_up and ma20_turning_up
    not_chasing = (
        bias_ma20_pct is not None and bias_ma20_pct <= params.right_buy_max_bias_ma20_pct
    )
    not_one_day_spike = (
        params.right_buy_max_daily_change_pct is None
        or daily_change_pct is None
        or daily_change_pct <= params.right_buy_max_daily_change_pct
    )
    rsi_momentum_ok = rsi_14 is not None and rsi_14 >= params.right_buy_min_rsi
    vol_ok = vol_ratio is not None and vol_ratio >= params.right_buy_vol_ratio_min

    classic_right_ok = (
        had_recent_pullback
        and stage2_ok
        and buy_guard_ok
        and above_ma60_floor
        and bullish_candle
        and momentum_ok
        and not_chasing
        and not_one_day_spike
        and rsi_momentum_ok
        and vol_ok
    )

    # Path 2 (optional, config-driven): Bull-trend shallow MA20 pullback bounce.
    # Captures strong Stage-2 leaders that touch MA20 intraday without breaking MA60
    # and resume upward on volume without ever dipping deep enough into WATCH_PULLBACK.
    # Intentionally independent of right_buy_require_ma20_up because full bull alignment
    # (MA20 > MA60 > MA200) + MA5 turning up already enforces trend and momentum without
    # the 3-day MA20 lag deadlock.
    shallow_right_ok = False
    shallow_lb = params.right_buy_shallow_lookback_days
    shallow_touched_ma20 = False
    shallow_held_ma60 = True
    shallow_no_recent_exit = True
    if params.right_buy_allow_shallow_ma20_bounce and idx >= shallow_lb:
        recent_sh_states = prior_states[-shallow_lb:] if shallow_lb > 0 else []
        shallow_no_recent_exit = all(st != STATE_RISK_EXIT for _, st in recent_sh_states)
        for pos in range(idx - shallow_lb, idx + 1):
            s_row = ind_df.iloc[pos]
            s_low = _to_finite(s_row.get("adj_low"))
            s_close = _to_finite(s_row.get("adj_close"))
            s_ma20 = _to_finite(s_row.get("ma20"))
            s_ma60 = _to_finite(s_row.get("ma60"))
            if s_close is None or s_ma60 is None or s_close < s_ma60 * params.right_buy_ma60_floor_mult:
                shallow_held_ma60 = False
                break
            if s_low is not None and s_ma20 is not None and s_low <= s_ma20 * 1.005:
                shallow_touched_ma20 = True

    shallow_bull_align = (
        ma20 is not None
        and ma60 is not None
        and ma20 > ma60
        and (
            (ma200 is not None and adj_close is not None and adj_close > ma200 and ma60 > ma200)
            or (ma200 is None and allow_ma200_fallback)
        )
    )
    shallow_bias_ok = (
        bias_ma20_pct is not None
        and 0.0 <= bias_ma20_pct <= params.right_buy_shallow_max_bias_ma20_pct
    )
    shallow_vol_ok = (
        vol_ratio is not None and vol_ratio >= params.right_buy_shallow_vol_ratio_min
    )
    shallow_rsi_ok = (
        rsi_14 is not None
        and params.right_buy_shallow_min_rsi <= rsi_14 <= params.right_buy_shallow_max_rsi
    )

    if (
        params.right_buy_allow_shallow_ma20_bounce
        and not classic_right_ok
        and idx >= shallow_lb
        and stage2_ok
        and buy_guard_ok
        and above_ma60_floor
        and shallow_bull_align
        and bullish_candle
        and above_ma20
        and above_ma10
        and ma5_turning_up
        and not_one_day_spike
        and shallow_bias_ok
        and shallow_vol_ok
        and shallow_rsi_ok
        and shallow_no_recent_exit
        and shallow_touched_ma20
        and shallow_held_ma60
    ):
        shallow_right_ok = True

    right_unmet: list[str] = []
    if classic_right_ok or shallow_right_ok:
        if classic_right_ok:
            hit_dt, hit_st = pullback_hits[-1]
            reasons = [
                f"近{lookback}日内曾出现 {hit_st} ({hit_dt}) 且其后未触发风控退出",
                *stage2_reasons,
                *buy_struct_reasons,
                f"强势阳线企稳 (收盘 {adj_close:.2f} > 开盘 {adj_open:.2f}，收于日内 {bar_pos*100:.0f}% 位置)",
            ]
            if params.right_buy_reclaim_ma == "ma20" and ma20 is not None:
                reasons.append(f"站上 MA20 ({ma20:.2f}) 且短期均线拐头向上")
            else:
                if above_ma10 and ma10 is not None:
                    reasons.append(f"站上 MA10 ({ma10:.2f}) 且 MA5 拐头向上")
                if ma5_cross_ma10 and ma5 is not None and ma10 is not None:
                    reasons.append(f"MA5 ({ma5:.2f}) 当日金叉 MA10 ({ma10:.2f})")
            reasons.append(
                f"量价与动能确认: 量比 {vol_ratio:.2f} >= {params.right_buy_vol_ratio_min:.2f}，"
                f"RSI(14)={rsi_14:.1f} >= {params.right_buy_min_rsi:.0f}，"
                f"MA20乖离 {bias_ma20_pct:+.2f}% <= {params.right_buy_max_bias_ma20_pct:.1f}%"
            )
            rb_subtype = SUBTYPE_RIGHT_REVERSAL
        else:
            reasons = [
                f"强势多头顺势回踩 MA20 企稳反包（近{shallow_lb}日盘中回踩触及MA20且全程守稳MA60）",
                *stage2_reasons,
                *buy_struct_reasons,
                f"强势阳线站稳 MA10/MA20 (收盘 {adj_close:.2f} > MA20 {ma20:.2f}，收于日内 {bar_pos*100:.0f}% 位置)",
                f"量价与动能确认: 量比 {vol_ratio:.2f} >= {params.right_buy_shallow_vol_ratio_min:.2f}，"
                f"RSI(14)={rsi_14:.1f} 位于 [{params.right_buy_shallow_min_rsi:.0f}, {params.right_buy_shallow_max_rsi:.0f}]，"
                f"MA20乖离 {bias_ma20_pct:+.2f}% <= {params.right_buy_shallow_max_bias_ma20_pct:.1f}%",
            ]
            rb_subtype = SUBTYPE_TREND_PULLBACK
        if earnings_soon_today and params.block_buy_on_earnings_soon:
            guard_note = (
                f"财报前保护拦截: 距离已知财报 <= {config.earnings_soon_trading_days} 个交易日，"
                "技术面已达右侧买点但暂降级为回调观察（规避财报跳空风险）"
            )
            unmet_note = (
                f"未触发右侧买点: 距离已知财报 <= {config.earnings_soon_trading_days} 个交易日（财报前保护）"
            )
            return (
                STATE_WATCH_PULLBACK,
                [guard_note] + reasons + scale_notes,
                [unmet_note] + risk_unmet + tp_notes,
                is_ob_today,
                False,
                None,
            )
        return STATE_RIGHT_BUY, reasons + scale_notes, risk_unmet + tp_notes, is_ob_today, False, rb_subtype
    else:
        if not had_recent_pullback:
            if last_exit_pos >= 0:
                right_unmet.append(
                    f"未触发右侧买点: 近{lookback}日内出现过 RISK_EXIT 已重置回调观察窗口"
                )
            else:
                right_unmet.append(
                    f"未触发右侧买点: 近{lookback}日内未出现 WATCH_PULLBACK/LEFT_BUY"
                )
        else:
            missing_parts: list[str] = []
            if not stage2_ok:
                missing_parts.append("中期趋势未处于多头")
            if not buy_guard_ok:
                missing_parts.extend(buy_struct_unmet)
            if not above_ma60_floor and ma60 is not None:
                missing_parts.append(f"低于MA60保护底线({ma60 * params.right_buy_ma60_floor_mult:.2f})")
            if not bullish_candle:
                missing_parts.append("当日非强势收阳")
            if not reclaim_ok:
                missing_parts.append(f"未站上{reclaim_label}")
            elif not ma5_turning_up:
                missing_parts.append("MA5未拐头向上")
            elif not ma20_turning_up:
                missing_parts.append("MA20未走平拐头")
            if not not_chasing and bias_ma20_pct is not None:
                missing_parts.append(
                    f"MA20乖离 {bias_ma20_pct:+.2f}% > {params.right_buy_max_bias_ma20_pct:.1f}%（防追高）"
                )
            if not not_one_day_spike and daily_change_pct is not None:
                missing_parts.append(
                    f"单日涨幅 {daily_change_pct:+.2f}% > {params.right_buy_max_daily_change_pct:.1f}%（防拉高一日游）"
                )
            if not rsi_momentum_ok:
                rsi_s = f"{rsi_14:.1f}" if rsi_14 is not None else "N/A"
                missing_parts.append(f"RSI(14)={rsi_s} < {params.right_buy_min_rsi:.0f}（动能偏弱）")
            if not vol_ok:
                if vol_ratio is None and (volume_val is None or volume_val <= 0.0):
                    missing_parts.append(
                        "当日成交量为0或缺失（常见于半日市/数据源延迟），量比不可用，暂缓放量确认"
                    )
                else:
                    vr_str = f"{vol_ratio:.2f}" if vol_ratio is not None else "N/A"
                    missing_parts.append(f"量比 {vr_str} < {params.right_buy_vol_ratio_min:.2f}")
            right_unmet.append("未触发右侧买点: " + "；".join(missing_parts))

        if (
            params.right_buy_allow_shallow_ma20_bounce
            and idx >= shallow_lb
            and stage2_ok
            and buy_guard_ok
            and shallow_bull_align
        ):
            sh_missing: list[str] = []
            if not shallow_no_recent_exit:
                sh_missing.append(f"近{shallow_lb}日内出现过 RISK_EXIT")
            if not shallow_held_ma60:
                sh_missing.append(f"近{shallow_lb}日内曾收破MA60支撑")
            elif not shallow_touched_ma20:
                sh_missing.append(f"近{shallow_lb}日盘中未触及MA20")
            if not (above_ma20 and above_ma10):
                sh_missing.append("收盘未同时站稳MA10与MA20")
            if not bullish_candle:
                sh_missing.append("当日非强势收阳")
            elif not ma5_turning_up:
                sh_missing.append("MA5未拐头向上")
            if not shallow_bias_ok and bias_ma20_pct is not None:
                sh_missing.append(
                    f"MA20乖离 {bias_ma20_pct:+.2f}% 超出 [0%, {params.right_buy_shallow_max_bias_ma20_pct:.1f}%]"
                )
            if not not_one_day_spike and daily_change_pct is not None:
                sh_missing.append(
                    f"单日涨幅 {daily_change_pct:+.2f}% > {params.right_buy_max_daily_change_pct:.1f}%"
                )
            if not shallow_rsi_ok:
                rsi_s = f"{rsi_14:.1f}" if rsi_14 is not None else "N/A"
                sh_missing.append(
                    f"RSI(14)={rsi_s} 不在 [{params.right_buy_shallow_min_rsi:.0f}, {params.right_buy_shallow_max_rsi:.0f}]"
                )
            if not shallow_vol_ok:
                if vol_ratio is None and (volume_val is None or volume_val <= 0.0):
                    sh_missing.append("当日成交量为0或缺失，量比不可用")
                else:
                    vr_str = f"{vol_ratio:.2f}" if vol_ratio is not None else "N/A"
                    sh_missing.append(f"量比 {vr_str} < {params.right_buy_shallow_vol_ratio_min:.2f}")
            if sh_missing:
                right_unmet.append("未触发顺势回踩买点: " + "；".join(sh_missing))

    # --- 4. LEFT_BUY (v2.1: Market-tunable MA60 floor / MA20>=MA60 structure + RSI cooling) ---
    below_ma20 = adj_close is not None and ma20 is not None and adj_close < ma20
    left_ma60_floor_ok = (
        params.left_buy_ma60_floor_mult is None
        or (
            adj_close is not None
            and ma60 is not None
            and adj_close >= ma60 * params.left_buy_ma60_floor_mult
        )
    )
    left_ma20_struct_ok = (
        not params.left_buy_require_ma20_ge_ma60
        or (ma20 is not None and ma60 is not None and ma20 >= ma60 * 0.99)
    )
    has_real_range = (
        adj_high is not None and adj_low is not None and adj_high > adj_low
    )
    red_bar = adj_close is not None and adj_open is not None and adj_close < adj_open
    flat_limit_down = (
        not has_real_range
        and daily_change_pct is not None
        and daily_change_pct <= params.left_buy_anti_waterfall_drop_pct
    )
    waterfall_crash = flat_limit_down or (
        daily_change_pct is not None
        and red_bar
        and bar_pos < params.left_buy_anti_waterfall_bar_pos_max
        and (
            daily_change_pct <= params.left_buy_anti_waterfall_drop_pct
            or (
                daily_change_pct <= params.left_buy_anti_waterfall_vol_drop_pct
                and vol_ratio is not None
                and vol_ratio >= params.left_buy_anti_waterfall_vol_min
            )
        )
    )

    pos_hits: list[str] = []
    pos_misses: list[str] = []

    if dd_60_pct is not None:
        if rg.dd_60_min <= dd_60_pct <= rg.dd_60_max:
            pos_hits.append(
                f"60日回撤 {dd_60_pct:.2f}% 落在左侧区间 [{rg.dd_60_min:.1f}%, {rg.dd_60_max:.1f}%]"
            )
        elif dd_60_pct < rg.dd_60_min:
            pos_misses.append(
                f"60日回撤 {dd_60_pct:.2f}% 超出左侧买点下限 {rg.dd_60_min:.1f}%（防深跌接飞刀）"
            )
        else:
            pos_misses.append(
                f"60日回撤 {dd_60_pct:.2f}% 浅于左侧上限 {rg.dd_60_max:.1f}%"
            )
    else:
        pos_misses.append("60日回撤数据不足")

    if adj_close is not None and ma60 is not None and ma60 > 0.0:
        ma60_dist_pct = abs(adj_close / ma60 - 1.0) * 100.0
        if ma60_dist_pct <= rg.ma60_touch_pct:
            pos_hits.append(
                f"回踩MA60支撑: 偏离 {ma60_dist_pct:.2f}% <= {rg.ma60_touch_pct:.1f}% (MA60={ma60:.2f})"
            )
        else:
            pos_misses.append(
                f"未触及MA60支撑: 偏离 {ma60_dist_pct:.2f}% > {rg.ma60_touch_pct:.1f}%"
            )
    else:
        pos_misses.append("MA60数据不足")

    position_ok = len(pos_hits) >= 1
    rsi_cool_ok = rsi_14 is not None and rsi_14 <= rg.rsi_left_buy_max

    if (
        stage2_ok
        and buy_guard_ok
        and left_ma60_floor_ok
        and left_ma20_struct_ok
        and below_ma20
        and position_ok
        and rsi_cool_ok
        and not waterfall_crash
    ):
        reasons = (
            stage2_reasons
            + buy_struct_reasons
            + pos_hits
            + [f"情绪充分降温: RSI(14)={rsi_14:.2f} <= {rg.rsi_left_buy_max:.1f} 且无恐慌长阴砸盘"]
            + scale_notes
        )
        unmet = risk_unmet + tp_notes + right_unmet + pos_misses
        if earnings_soon_today and params.block_buy_on_earnings_soon:
            guard_note = (
                f"财报前保护拦截: 距离已知财报 <= {config.earnings_soon_trading_days} 个交易日，"
                "技术面已达左侧买点但暂降级为回调观察（规避财报跳空风险）"
            )
            unmet_note = (
                f"未触发左侧买点: 距离已知财报 <= {config.earnings_soon_trading_days} 个交易日（财报前保护）"
            )
            return (
                STATE_WATCH_PULLBACK,
                [guard_note] + reasons,
                [unmet_note] + unmet,
                is_ob_today,
                False,
                None,
            )
        return STATE_LEFT_BUY, reasons, unmet, is_ob_today, False, SUBTYPE_LEFT_SUPPORT

    left_unmet_parts: list[str] = []
    if not stage2_ok:
        left_unmet_parts.append("左侧趋势过滤未通过: " + "；".join(stage2_unmet))
    if not buy_guard_ok:
        left_unmet_parts.append("左侧结构过滤未通过: " + "；".join(buy_struct_unmet))
    if not left_ma60_floor_ok and adj_close is not None and ma60 is not None:
        left_unmet_parts.append(
            f"已跌破MA60支撑底线 ({adj_close:.2f} < {ma60 * params.left_buy_ma60_floor_mult:.2f})，暂缓左侧抄底"
        )
    if not left_ma20_struct_ok and ma20 is not None and ma60 is not None:
        left_unmet_parts.append(
            f"短期均线未呈多头排列 (MA20 {ma20:.2f} < MA60*0.99 {ma60 * 0.99:.2f})"
        )
    if not below_ma20 and adj_close is not None and ma20 is not None:
        left_unmet_parts.append(f"股价未回调至MA20下方 ({adj_close:.2f} >= {ma20:.2f})")
    if not position_ok:
        left_unmet_parts.append("回调位置未到位: " + "；".join(pos_misses))
    elif pos_misses:
        # Surface knife-guard note when deep drawdown exceeded lower bound even if near MA60.
        for msg in pos_misses:
            if "防深跌接飞刀" in msg:
                left_unmet_parts.append(msg)
    if not rsi_cool_ok:
        rsi_s = f"{rsi_14:.2f}" if rsi_14 is not None else "N/A"
        left_unmet_parts.append(
            f"未达左侧超卖降温门槛: RSI(14)={rsi_s} > {rg.rsi_left_buy_max:.1f}"
        )
    if waterfall_crash:
        left_unmet_parts.append(
            f"当日大阴线加速下挫 ({daily_change_pct:+.2f}%)，暂缓左侧接飞刀"
        )

    # --- 5. WATCH_PULLBACK ---
    watch_rsi_ok = rsi_14 is not None and rsi_14 <= params.watch_rsi_max
    watch_dd_ok = dd_60_pct is not None and dd_60_pct <= params.watch_dd60_max

    if below_ma20 and (watch_rsi_ok or watch_dd_ok):
        watch_reasons = [f"收盘 {adj_close:.2f} < MA20 ({ma20:.2f})"]
        if watch_rsi_ok and rsi_14 is not None:
            watch_reasons.append(f"RSI(14)={rsi_14:.2f} <= 观察阈值 {params.watch_rsi_max:.1f}")
        if watch_dd_ok and dd_60_pct is not None:
            watch_reasons.append(
                f"60日回撤 {dd_60_pct:.2f}% <= 观察阈值 {params.watch_dd60_max:.1f}%"
            )
        reclaim_ref = ma20 if params.right_buy_reclaim_ma == "ma20" else ma10
        near_reclaim = (
            reclaim_ref is not None
            and reclaim_ref > 0.0
            and adj_close is not None
            and adj_close >= reclaim_ref * 0.96
        )
        has_real_volume = volume_val is not None and volume_val > 0.0
        flat_gap_down = (
            not has_real_range
            and daily_change_pct is not None
            and daily_change_pct < 0.0
        )
        green_candle = (
            adj_close is not None and adj_open is not None and adj_close > adj_open
        )
        flat_non_drop = (
            has_real_range
            and adj_close is not None
            and adj_open is not None
            and adj_close == adj_open
            and (daily_change_pct is None or daily_change_pct >= 0.0)
        )
        upper_half_close = has_real_range and bar_pos >= 0.50
        not_sharp_drop_day = (
            daily_change_pct is None
            or daily_change_pct > params.left_buy_anti_waterfall_drop_pct
        )
        stabilizing = (
            has_real_volume
            and not flat_gap_down
            and not_sharp_drop_day
            and (green_candle or flat_non_drop or upper_half_close or ma5_turning_up)
        )
        is_pullback_ready = (
            stage2_ok
            and buy_guard_ok
            and above_ma60_floor
            and not waterfall_crash
            and stabilizing
            and near_reclaim
            and not (earnings_soon_today and params.block_buy_on_earnings_soon)
        )
        if is_pullback_ready:
            watch_reasons.insert(
                0,
                f"⚡ 企稳待启动：已守住MA60支撑并出现止跌信号，后续放量站上 {reclaim_label} ({reclaim_ref:.2f}) 且动能达标可触发右侧买点",
            )
        return (
            STATE_WATCH_PULLBACK,
            watch_reasons + scale_notes,
            risk_unmet + tp_notes + right_unmet + left_unmet_parts,
            is_ob_today,
            is_pullback_ready,
            None,
        )

    # --- 6. NEUTRAL ---
    neutral_reasons = (
        tp_notes
        if tp_notes
        else ["未触发风控、止盈、买卖点或回调观察条件"]
    )
    neutral_unmet: list[str] = list(risk_unmet)
    if not below_ma20:
        if adj_close is not None and ma20 is not None:
            neutral_unmet.append(f"未进入回调观察: 收盘 {adj_close:.2f} >= MA20 ({ma20:.2f})")
        else:
            neutral_unmet.append("未进入回调观察: MA20数据不足")
    else:
        rsi_s = f"{rsi_14:.2f}" if rsi_14 is not None else "N/A"
        dd_s = f"{dd_60_pct:.2f}%" if dd_60_pct is not None else "N/A"
        neutral_unmet.append(
            f"未进入回调观察: RSI(14)={rsi_s} > {params.watch_rsi_max:.1f} 且 "
            f"60日回撤={dd_s} > {params.watch_dd60_max:.1f}%"
        )
    neutral_unmet.extend(left_unmet_parts)
    neutral_unmet.extend(right_unmet)

    return STATE_NEUTRAL, neutral_reasons + scale_notes, neutral_unmet, is_ob_today, False, None


def _extract_denoised_events(
    ind_df: pd.DataFrame,
    state_history: list[tuple[str, str]],
    start_idx: int,
    cooldown_days: int,
    *,
    take_profit_cooldown_days: int | None = None,
    risk_exit_cooldown_days: int | None = None,
    risk_exit_rearm_ma200_mult: float = 1.0,
    risk_exit_rearm_require_ma60_gt_ma200: bool = False,
) -> list[tuple[int, str, str]]:
    """Extract clean actionable entry events with per-state cooldown and strict RISK_EXIT re-arming.

    RISK_EXIT only re-arms after price recovers back above MA200 * rearm_mult (and optionally
    MA60 > MA200), eliminating repeated whipsaw exit arrows during protracted range chop.
    """
    actionable = {
        STATE_LEFT_BUY,
        STATE_RIGHT_BUY,
        STATE_TAKE_PROFIT,
        STATE_RISK_EXIT,
    }
    adj_close = ind_df["adj_close"].to_numpy(dtype=float)
    ma60 = (
        ind_df["ma60"].to_numpy(dtype=float)
        if "ma60" in ind_df.columns
        else np.full(len(adj_close), np.nan, dtype=float)
    )
    ma200 = ind_df["ma200"].to_numpy(dtype=float)

    tp_cd = take_profit_cooldown_days if take_profit_cooldown_days is not None else cooldown_days
    re_cd = risk_exit_cooldown_days if risk_exit_cooldown_days is not None else cooldown_days

    events: list[tuple[int, str, str]] = []
    last_emitted_bar: dict[str, int] = {}
    risk_exit_armed = True
    prev_state: str | None = None

    for rel_i, (dt_str, st) in enumerate(state_history):
        bar_i = start_idx + rel_i
        if bar_i < 0 or bar_i >= len(adj_close):
            prev_state = st
            continue

        c = adj_close[bar_i]
        m60 = ma60[bar_i]
        m200 = ma200[bar_i]
        if not risk_exit_armed and np.isfinite(c) and np.isfinite(m200):
            price_reclaimed = c >= m200 * risk_exit_rearm_ma200_mult
            struct_reclaimed = (
                not risk_exit_rearm_require_ma60_gt_ma200
                or (np.isfinite(m60) and m60 > m200)
            )
            if price_reclaimed and struct_reclaimed:
                risk_exit_armed = True

        if st in actionable and st != prev_state:
            emit = st != STATE_RISK_EXIT or risk_exit_armed
            state_cd = (
                tp_cd
                if st == STATE_TAKE_PROFIT
                else (re_cd if st == STATE_RISK_EXIT else cooldown_days)
            )
            if emit and (bar_i - last_emitted_bar.get(st, -10_000)) >= state_cd:
                last_emitted_bar[st] = bar_i
                if st == STATE_RISK_EXIT:
                    risk_exit_armed = False
                events.append((bar_i, dt_str, st))

        prev_state = st

    return events


def _summarize_entries(
    ret_10d: list[float],
    ret_20d: list[float],
    mdd_20d: list[float],
    signals_total: int = 0,
) -> dict[str, Any]:
    eval_10 = len(ret_10d)
    eval_20 = len(ret_20d)
    return {
        "signals_total": signals_total,
        "evaluated_10d": eval_10,
        "win_rate_10d_pct": round(100.0 * sum(1 for r in ret_10d if r > 0) / eval_10, 1)
        if eval_10 > 0
        else None,
        "avg_return_10d_pct": round(float(sum(ret_10d)) / eval_10, 2) if eval_10 > 0 else None,
        "evaluated_20d": eval_20,
        "win_rate_20d_pct": round(100.0 * sum(1 for r in ret_20d if r > 0) / eval_20, 1)
        if eval_20 > 0
        else None,
        "avg_return_20d_pct": round(float(sum(ret_20d)) / eval_20, 2) if eval_20 > 0 else None,
        "avg_max_dd_20d_pct": round(float(sum(mdd_20d)) / len(mdd_20d), 2)
        if mdd_20d
        else None,
    }


def compute_signal_backtest(
    ind_df: pd.DataFrame,
    full_state_history: list[tuple[str, str]],
    min_spacing_days: int = 12,
    *,
    subtype_history: Sequence[str | None] | None = None,
    take_profit_cooldown_days: int | None = None,
    risk_exit_cooldown_days: int | None = None,
    risk_exit_rearm_ma200_mult: float = 1.0,
    risk_exit_rearm_require_ma60_gt_ma200: bool = False,
) -> dict[str, Any]:
    """Compute lookahead-free forward-return audit statistics aligned with chart events."""
    n = len(ind_df)
    if n == 0 or not full_state_history:
        return {
            "lookback_bars": n,
            "left_buy": _summarize_entries([], [], []),
            "right_buy": _summarize_entries([], [], []),
            "right_reversal": _summarize_entries([], [], []),
            "trend_pullback": _summarize_entries([], [], []),
            "all_buys": _summarize_entries([], [], []),
        }

    if subtype_history is not None and len(subtype_history) != len(full_state_history):
        raise ValueError(
            "subtype_history length must match full_state_history length "
            f"({len(subtype_history)} != {len(full_state_history)})"
        )

    offset = n - len(full_state_history)
    events = _extract_denoised_events(
        ind_df=ind_df,
        state_history=full_state_history,
        start_idx=offset,
        cooldown_days=min_spacing_days,
        take_profit_cooldown_days=take_profit_cooldown_days,
        risk_exit_cooldown_days=risk_exit_cooldown_days,
        risk_exit_rearm_ma200_mult=risk_exit_rearm_ma200_mult,
        risk_exit_rearm_require_ma60_gt_ma200=risk_exit_rearm_require_ma60_gt_ma200,
    )
    adj_close = ind_df["adj_close"].to_numpy(dtype=float)
    adj_low = ind_df["adj_low"].to_numpy(dtype=float)

    left_indices = [bar_i for bar_i, _, st in events if st == STATE_LEFT_BUY]
    right_indices = [bar_i for bar_i, _, st in events if st == STATE_RIGHT_BUY]
    right_reversal_indices: list[int] = []
    trend_pullback_indices: list[int] = []
    for bar_i in right_indices:
        rel_i = bar_i - offset
        ev_subtype = (
            subtype_history[rel_i]
            if subtype_history is not None and 0 <= rel_i < len(subtype_history)
            else None
        )
        if ev_subtype == SUBTYPE_TREND_PULLBACK:
            trend_pullback_indices.append(bar_i)
        else:
            right_reversal_indices.append(bar_i)
    all_buy_indices: list[int] = []
    last_all = -10_000
    for bar_i, _, st in events:
        if st in (STATE_LEFT_BUY, STATE_RIGHT_BUY) and (bar_i - last_all) >= min_spacing_days:
            all_buy_indices.append(bar_i)
            last_all = bar_i

    def _eval_bucket(indices: list[int]) -> dict[str, Any]:
        ret_10d: list[float] = []
        ret_20d: list[float] = []
        mdd_20d: list[float] = []
        for idx in indices:
            entry = adj_close[idx]
            if not math.isfinite(entry) or entry <= 0.0:
                continue
            if idx + 10 < n and math.isfinite(adj_close[idx + 10]):
                ret_10d.append((adj_close[idx + 10] / entry - 1.0) * 100.0)
            if idx + 20 < n and math.isfinite(adj_close[idx + 20]):
                ret_20d.append((adj_close[idx + 20] / entry - 1.0) * 100.0)
                window_lows = adj_low[idx + 1 : idx + 21]
                finite_lows = window_lows[np.isfinite(window_lows)]
                if len(finite_lows) > 0:
                    mdd_20d.append((float(finite_lows.min()) / entry - 1.0) * 100.0)
        return _summarize_entries(
            ret_10d, ret_20d, mdd_20d, signals_total=len(indices)
        )

    return {
        "lookback_bars": n,
        "left_buy": _eval_bucket(left_indices),
        "right_buy": _eval_bucket(right_indices),
        "right_reversal": _eval_bucket(right_reversal_indices),
        "trend_pullback": _eval_bucket(trend_pullback_indices),
        "all_buys": _eval_bucket(all_buy_indices),
    }


def _summarize_marker_reason(state: str, reasons: list[str]) -> str:
    """Build a concise single-line explanation stored alongside each historical chart marker."""
    if not reasons:
        return ""
    if state == STATE_RISK_EXIT:
        return "；".join(reasons[:2])
    if state == STATE_TAKE_PROFIT:
        picked = reasons[1:4] if len(reasons) >= 2 else reasons[:2]
        return "；".join(picked)
    if state == STATE_LEFT_BUY:
        picked = [
            r
            for r in reasons
            if any(k in r for k in ("60日回撤", "回踩MA60", "RSI(14)", "周线多头", "MA200 缺失"))
        ]
        return "；".join(picked[:4] if picked else reasons[:2])
    if state == STATE_RIGHT_BUY:
        # Match "内曾出现" (not bare "近", which would hit stage-2 "MA60 近5日变化") so volume/RSI/bias is always kept.
        picked = [
            r
            for r in reasons
            if any(k in r for k in ("顺势回踩", "内曾出现", "周线多头", "站上", "站稳", "金叉", "量价与动能"))
        ]
        if picked:
            confirm = [r for r in picked if "量价与动能" in r]
            others = [r for r in picked if "量价与动能" not in r]
            ordered = others[:3] + confirm[:1]
            return "；".join(ordered)
        return "；".join(reasons[:3])
    return reasons[0]


def evaluate_stock_signals(
    ind_df: pd.DataFrame,
    risk_group_name: str,
    config: MarketConfig,
    holding: HoldingInfo | None = None,
    market_weak: bool = False,
    earnings_date: str | None = None,
    expected_session: date | None = None,
    history_window: int = 15,
    full_history: bool = True,
    weekly_uptrend: bool | None = None,
) -> SignalEvaluation:
    """Sequentially evaluate trading days without lookahead, producing de-noised markers and backtest."""
    if ind_df is None or ind_df.empty:
        return SignalEvaluation(
            state=STATE_NEUTRAL,
            previous_state=None,
            state_changed=False,
            reasons=["无有效历史行情数据"],
            unmet_checks=[],
            flags=[FLAG_FETCH_FAILED] + ([FLAG_MARKET_WEAK] if market_weak else []),
            state_history=[],
            chart_markers=[],
            backtest={},
        )

    if risk_group_name not in config.risk_groups:
        raise KeyError(
            f"Unknown risk_group '{risk_group_name}' for market '{config.market}'"
        )
    rg = config.risk_groups[risk_group_name]

    n = len(ind_df)
    eval_window = max(15, int(history_window))
    if full_history:
        start_idx = 0
    else:
        warmup = max(
            config.signal_params.right_buy_lookback_days,
            config.signal_params.right_buy_shallow_lookback_days,
            config.signal_params.take_profit_confirm_lookback_days,
        ) + 5
        start_idx = max(0, n - eval_window - warmup)

    state_history: list[tuple[str, str]] = []
    reason_history: list[str] = []
    subtype_history: list[str | None] = []
    overbought_history: list[bool] = []
    last_reasons: list[str] = []
    last_unmet: list[str] = []
    last_is_overbought = False
    last_is_pullback_ready = False
    last_subtype: str | None = None

    # Only truly short-history listings (where MA200 / weekly_uptrend never become available)
    # may fall back; mature stocks wait until warmup finishes instead of emitting cold-start buys.
    allow_ma200_fallback = not bool(ind_df["ma200"].notna().any())
    allow_weekly_fallback = not bool(
        "weekly_uptrend" in ind_df.columns and ind_df["weekly_uptrend"].notna().any()
    )

    stock_as_of = pd.Timestamp(ind_df.index[-1]).date()
    is_earnings_soon = False
    if earnings_date:
        try:
            td_to_earnings = trading_days_between(
                config.exchange_calendar, stock_as_of, earnings_date
            )
            if 0 <= td_to_earnings <= config.earnings_soon_trading_days:
                is_earnings_soon = True
        except Exception as exc:
            logger.debug("Failed computing earnings proximity for %s: %s", earnings_date, exc)

    actionable_states = {
        STATE_RISK_EXIT,
        STATE_TAKE_PROFIT,
        STATE_RIGHT_BUY,
        STATE_LEFT_BUY,
    }

    for i in range(start_idx, n):
        day_holding = holding if i == n - 1 else None
        day_earnings_soon = is_earnings_soon if i == n - 1 else False
        st, reasons, unmet, is_ob, is_ready, sig_subtype = _evaluate_single_day(
            ind_df=ind_df,
            idx=i,
            prior_states=state_history,
            overbought_history=overbought_history,
            rg=rg,
            config=config,
            holding=day_holding,
            allow_ma200_fallback=allow_ma200_fallback,
            allow_weekly_fallback=allow_weekly_fallback,
            earnings_soon_today=day_earnings_soon,
        )
        dt_str = pd.Timestamp(ind_df.index[i]).strftime("%Y-%m-%d")
        state_history.append((dt_str, st))
        reason_history.append(
            _summarize_marker_reason(st, reasons) if st in actionable_states else ""
        )
        subtype_history.append(sig_subtype if st in actionable_states else None)
        overbought_history.append(is_ob)
        if i == n - 1:
            last_reasons = reasons
            last_unmet = unmet
            last_is_overbought = is_ob
            last_is_pullback_ready = is_ready
            last_subtype = sig_subtype

    current_state = state_history[-1][1]
    previous_state = state_history[-2][1] if len(state_history) >= 2 else None
    state_changed = previous_state is not None and current_state != previous_state

    params = config.signal_params
    marker_cooldown = params.marker_cooldown_trading_days
    events = _extract_denoised_events(
        ind_df=ind_df,
        state_history=state_history,
        start_idx=start_idx,
        cooldown_days=marker_cooldown,
        take_profit_cooldown_days=params.take_profit_cooldown_trading_days,
        risk_exit_cooldown_days=params.risk_exit_cooldown_trading_days,
        risk_exit_rearm_ma200_mult=params.risk_exit_rearm_ma200_mult,
        risk_exit_rearm_require_ma60_gt_ma200=params.risk_exit_rearm_require_ma60_gt_ma200,
    )
    chart_start_bar = max(0, n - config.chart_days)
    chart_markers: list[dict[str, Any]] = []
    for bar_i, dt_str, st in events:
        if bar_i >= chart_start_bar:
            close_val = _to_finite(ind_df.iloc[bar_i].get("adj_close"))
            rel_i = bar_i - start_idx
            marker_reason = (
                reason_history[rel_i] if 0 <= rel_i < len(reason_history) else ""
            )
            marker_subtype = (
                subtype_history[rel_i] if 0 <= rel_i < len(subtype_history) else None
            )
            mk_entry: dict[str, Any] = {
                "time": dt_str,
                "state": st,
                "price": _round_opt(close_val, 4),
                "reason": marker_reason,
            }
            if marker_subtype:
                mk_entry["subtype"] = marker_subtype
            chart_markers.append(mk_entry)

    backtest = compute_signal_backtest(
        ind_df,
        state_history,
        min_spacing_days=marker_cooldown,
        subtype_history=subtype_history,
        take_profit_cooldown_days=params.take_profit_cooldown_trading_days,
        risk_exit_cooldown_days=params.risk_exit_cooldown_trading_days,
        risk_exit_rearm_ma200_mult=params.risk_exit_rearm_ma200_mult,
        risk_exit_rearm_require_ma60_gt_ma200=params.risk_exit_rearm_require_ma60_gt_ma200,
    )

    # Coexisting risk / momentum flags.
    flags: list[str] = []

    if last_is_overbought and current_state != STATE_TAKE_PROFIT:
        flags.append(FLAG_OVERBOUGHT_RUN)

    if last_is_pullback_ready and current_state == STATE_WATCH_PULLBACK:
        flags.append(FLAG_PULLBACK_READY)

    resolved_weekly_up = weekly_uptrend
    if resolved_weekly_up is None and "weekly_uptrend" in ind_df.columns:
        last_wk = _to_finite(ind_df.iloc[-1].get("weekly_uptrend"))
        if last_wk is not None:
            resolved_weekly_up = last_wk >= 0.5
    if resolved_weekly_up is True and current_state != STATE_RISK_EXIT:
        flags.append(FLAG_WEEKLY_UPTREND)

    if is_earnings_soon:
        flags.append(FLAG_EARNINGS_SOON)

    if market_weak:
        flags.append(FLAG_MARKET_WEAK)

    if expected_session is not None:
        try:
            lag_days = trading_days_between(
                config.exchange_calendar, stock_as_of, expected_session
            )
            if lag_days >= config.stale_after_trading_days:
                flags.append(FLAG_DATA_STALE)
        except Exception as exc:
            logger.debug("Failed computing stale trading days: %s", exc)

    trimmed_history = state_history[-eval_window:]
    return SignalEvaluation(
        state=current_state,
        previous_state=previous_state,
        state_changed=state_changed,
        reasons=last_reasons,
        unmet_checks=last_unmet,
        flags=flags,
        state_history=trimmed_history,
        chart_markers=chart_markers,
        backtest=backtest,
        signal_subtype=last_subtype,
    )


def compute_sector_summary(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate per-sector relative strength (RS20/RS60), weekly resonance, and state counts."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        sec = str(item.get("sector") or "未分类")
        buckets.setdefault(sec, []).append(item)

    summaries: list[dict[str, Any]] = []
    for sector, sec_items in buckets.items():
        rs20_vals: list[float] = []
        rs60_vals: list[float] = []
        valid_count = 0
        weekly_up_count = 0
        buy_count = 0
        exit_count = 0

        for it in sec_items:
            flags = set(it.get("flags") or [])
            if FLAG_FETCH_FAILED in flags:
                continue
            valid_count += 1
            metrics = it.get("metrics") or {}
            rs20 = _to_finite(metrics.get("rs_20_pct"))
            rs60 = _to_finite(metrics.get("rs_60_pct"))
            if rs20 is not None:
                rs20_vals.append(rs20)
            if rs60 is not None:
                rs60_vals.append(rs60)
            if FLAG_WEEKLY_UPTREND in flags:
                weekly_up_count += 1
            st = it.get("state")
            if st in (STATE_LEFT_BUY, STATE_RIGHT_BUY):
                buy_count += 1
            elif st == STATE_RISK_EXIT:
                exit_count += 1

        avg_rs20 = round(sum(rs20_vals) / len(rs20_vals), 2) + 0.0 if rs20_vals else None
        avg_rs60 = round(sum(rs60_vals) / len(rs60_vals), 2) + 0.0 if rs60_vals else None
        if avg_rs20 is None:
            tier = "UNKNOWN"
        elif avg_rs20 >= 2.0:
            tier = "STRONG"
        elif avg_rs20 <= -2.0:
            tier = "WEAK"
        else:
            tier = "NEUTRAL"

        summaries.append(
            {
                "sector": sector,
                "count": len(sec_items),
                "valid_count": valid_count,
                "avg_rs_20_pct": avg_rs20,
                "avg_rs_60_pct": avg_rs60,
                "weekly_uptrend_count": weekly_up_count,
                "actionable_buy_count": buy_count,
                "risk_exit_count": exit_count,
                "strength_tier": tier,
            }
        )

    summaries.sort(
        key=lambda row: (
            row["avg_rs_20_pct"] is None,
            -(row["avg_rs_20_pct"] if row["avg_rs_20_pct"] is not None else -1e9),
            -(row["avg_rs_60_pct"] if row["avg_rs_60_pct"] is not None else -1e9),
            row["sector"],
        )
    )
    return summaries


def _aggregate_backtest_bucket(
    items: list[dict[str, Any]],
    bucket_key: str,
) -> dict[str, Any]:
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

    def _r(num: float, den: int, digits: int) -> float | None:
        if den <= 0:
            return None
        val = round(num / den, digits)
        return 0.0 if val == 0.0 else val

    return {
        "signals_total": sig_total,
        "evaluated_10d": eval_10,
        "win_rate_10d_pct": _r(win_10_num, eval_10, 1),
        "avg_return_10d_pct": _r(ret_10_num, eval_10, 2),
        "evaluated_20d": eval_20,
        "win_rate_20d_pct": _r(win_20_num, eval_20, 1),
        "avg_return_20d_pct": _r(ret_20_num, eval_20, 2),
        "avg_max_dd_20d_pct": _r(mdd_20_num, mdd_20_den, 2),
    }


def compute_pool_backtest_summary(
    items: list[dict[str, Any]],
    *,
    sector_summary: list[dict[str, Any]] | None = None,
    min_samples: int = 3,
) -> dict[str, Any]:
    """Compute sample-weighted pool, sector, and stock backtest + RS audit summary."""
    valid_items = [it for it in items if FLAG_FETCH_FAILED not in (it.get("flags") or [])]

    has_subtype_buckets = bool(valid_items) and all(
        isinstance(it.get("backtest"), dict)
        and isinstance(it["backtest"].get("right_reversal"), dict)
        and isinstance(it["backtest"].get("trend_pullback"), dict)
        for it in valid_items
    )
    bucket_keys = (
        ("left_buy", "right_buy", "right_reversal", "trend_pullback", "all_buys")
        if has_subtype_buckets
        else ("left_buy", "right_buy", "all_buys")
    )
    pool_buckets = {
        key: _aggregate_backtest_bucket(valid_items, key)
        for key in bucket_keys
    }

    sector_base = sector_summary if sector_summary is not None else compute_sector_summary(items)
    items_by_sector: dict[str, list[dict[str, Any]]] = {}
    for it in valid_items:
        sec = str(it.get("sector") or "未分类")
        items_by_sector.setdefault(sec, []).append(it)

    sector_rows: list[dict[str, Any]] = []
    for row in sector_base:
        sec = str(row["sector"])
        agg = _aggregate_backtest_bucket(items_by_sector.get(sec, []), "all_buys")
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
        "stock_count": len(items),
        "valid_stock_count": len(valid_items),
        "min_samples": min_samples,
        "pool": pool_buckets,
        "sectors": sector_rows,
        "ranked_stocks": ranked_desc,
        "low_sample_stocks": low_sample,
    }
