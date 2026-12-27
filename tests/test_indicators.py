"""Tests for OHLCV MultiIndex flattening, forward adjustment, and pure pandas/numpy indicators."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.indicators import (
    build_chart_series,
    compute_daily_weekly_uptrend,
    compute_indicators,
    compute_relative_strength,
    compute_rs_line,
    compute_vol_ratio,
    compute_weekly_trend,
    flatten_ohlcv_columns,
    prepare_adjusted_ohlcv,
)
from core.models import MarketConfig
from core.signals import STATE_LEFT_BUY, STATE_NEUTRAL, STATE_RISK_EXIT, evaluate_stock_signals


def _sample_config() -> MarketConfig:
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


def test_flatten_multiindex_price_ticker_and_ticker_price() -> None:
    dates = pd.bdate_range("2026-01-02", periods=5)
    # Layout 1: (PriceField, Ticker) - default yfinance download layout
    cols_pt = pd.MultiIndex.from_product(
        [["Open", "High", "Low", "Close", "Adj Close", "Volume"], ["NVDA", "AMD"]],
        names=["Price", "Ticker"],
    )
    data_pt = np.arange(5 * len(cols_pt), dtype=float).reshape(5, len(cols_pt)) + 100.0
    df_pt = pd.DataFrame(data_pt, index=dates, columns=cols_pt)

    flat_nvda = flatten_ohlcv_columns(df_pt, ticker="NVDA")
    assert list(flat_nvda.columns) == ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
    assert flat_nvda["Close"].iloc[0] == df_pt[("Close", "NVDA")].iloc[0]

    # Layout 2: (Ticker, PriceField) - group_by='ticker' layout
    cols_tp = pd.MultiIndex.from_product(
        [["NVDA", "AMD"], ["Open", "High", "Low", "Close", "Adj Close", "Volume"]],
        names=["Ticker", "Price"],
    )
    data_tp = np.arange(5 * len(cols_tp), dtype=float).reshape(5, len(cols_tp)) + 200.0
    df_tp = pd.DataFrame(data_tp, index=dates, columns=cols_tp)

    flat_amd = flatten_ohlcv_columns(df_tp, ticker="AMD")
    assert list(flat_amd.columns) == ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
    assert flat_amd["Adj Close"].iloc[-1] == df_tp[("AMD", "Adj Close")].iloc[-1]


def test_prepare_adjusted_ohlcv_filters_invalid_rows() -> None:
    dates = pd.bdate_range("2026-01-02", periods=5)
    raw = pd.DataFrame(
        {
            "Open": [10.0, 10.0, 10.0, 10.0, 11.0],
            "High": [11.0, 11.0, 11.0, 11.0, 12.0],
            "Low": [9.0, 9.0, 9.0, 9.0, 10.0],
            "Close": [10.0, 0.0, -5.0, np.nan, 11.0],
            "Adj Close": [10.0, 10.0, 10.0, 10.0, 11.0],
            "Volume": [1000, 1000, 1000, 1000, 1500],
        },
        index=dates,
    )
    adj = prepare_adjusted_ohlcv(raw)
    assert len(adj) == 2
    assert adj["close_raw"].tolist() == [10.0, 11.0]
    assert adj["daily_change_pct"].iloc[-1] == pytest.approx(10.0)


def test_prepare_adjusted_ohlcv_handles_trailing_nan_adj_close() -> None:
    """Yahoo Finance can temporarily emit NaN Adj Close on the latest bar while Close is valid."""
    dates = pd.bdate_range("2026-12-21", periods=3)
    raw = pd.DataFrame(
        {
            "Open": [100.0, 101.0, 102.0],
            "High": [102.0, 103.0, 104.0],
            "Low": [99.0, 100.0, 101.0],
            "Close": [100.0, 102.0, 104.04],
            "Adj Close": [100.0, 102.0, np.nan],
            "Volume": [1000, 1100, 1500],
        },
        index=dates,
    )
    adj = prepare_adjusted_ohlcv(raw)
    assert len(adj) == 3
    assert adj.index[-1].strftime("%Y-%m-%d") == "2026-12-23"
    assert adj["adj_close"].iloc[-1] == pytest.approx(104.04)
    assert adj["daily_change_pct"].iloc[-1] == pytest.approx(2.0)


def test_prepare_adjusted_ohlcv_clamps_inverted_ohlc_envelope() -> None:
    """Upstream inverted bars (open > high or low > close) are defensively clamped while preserving NaN."""
    dates = pd.bdate_range("2026-12-01", periods=2)
    raw = pd.DataFrame(
        {
            "Open": [38.98, 40.0],
            "High": [38.94, np.nan],
            "Low": [39.10, np.nan],
            "Close": [38.90, 40.5],
            "Adj Close": [38.90, 40.5],
            "Volume": [1000, 1200],
        },
        index=dates,
    )
    adj = prepare_adjusted_ohlcv(raw)
    assert adj["adj_high"].iloc[0] == pytest.approx(38.98)
    assert adj["adj_low"].iloc[0] == pytest.approx(38.90)
    assert np.isnan(adj["adj_high"].iloc[1])
    assert np.isnan(adj["adj_low"].iloc[1])


def test_split_and_ex_dividend_day_no_false_crash_or_signals() -> None:
    """On a 2-for-1 split day (raw Close 200 -> 101, Adj Close 100 -> 101):
    - price_raw reflects actual unadjusted price (101)
    - daily_change_pct reflects adjusted return (+1.0%, NOT -49.5%)
    - does NOT falsely trigger LEFT_BUY or RISK_EXIT
    """
    n = 240
    dates = pd.bdate_range("2025-07-01", periods=n)
    # Realistic mild oscillation around 100 (neutral RSI ~50), ending at 100.0 then 101.0.
    adj_close = 100.0 + 0.8 * np.sin(np.arange(n) * 0.6)
    adj_close[-2] = 100.0
    adj_close[-1] = 101.0  # +1.0% real gain on split day!
    adj_open = adj_close * 0.995
    adj_high = adj_close * 1.008
    adj_low = adj_close * 0.992

    # Before split (all days except last), unadjusted prices were 2x adjusted prices.
    raw_mult = np.full(n, 2.0)
    raw_mult[-1] = 1.0

    raw_df = pd.DataFrame(
        {
            "Open": adj_open * raw_mult,
            "High": adj_high * raw_mult,
            "Low": adj_low * raw_mult,
            "Close": adj_close * raw_mult,
            "Adj Close": adj_close,
            "Volume": np.full(n, 1_000_000.0),
        },
        index=dates,
    )

    adj_df = prepare_adjusted_ohlcv(raw_df)
    ind_df = compute_indicators(adj_df)

    # Raw price is unadjusted 101.0 while adjusted daily return is +1.0%.
    assert ind_df["close_raw"].iloc[-1] == pytest.approx(101.0)
    assert ind_df["daily_change_pct"].iloc[-1] == pytest.approx(1.0, abs=1e-6)
    assert ind_df["dd_60_pct"].iloc[-1] > -2.0

    ev = evaluate_stock_signals(
        ind_df=ind_df,
        risk_group_name="growth_cyclical",
        config=_sample_config(),
    )
    assert ev.state not in (STATE_LEFT_BUY, STATE_RISK_EXIT)
    assert ev.state == STATE_NEUTRAL

    # Chart points use forward-adjusted prices with no fake 50% cliff, including all 7 MAs.
    chart = build_chart_series(ind_df, chart_days=180)
    assert len(chart) == 180
    assert chart[-2]["close"] == pytest.approx(100.0, abs=0.05)
    assert chart[-1]["close"] == pytest.approx(101.0, abs=0.05)
    for ma_key in ("ma5", "ma10", "ma20", "ma30", "ma60", "ma120", "ma200"):
        assert chart[-1][ma_key] is not None


def test_vol_ratio_excludes_current_day_and_skips_zero_volume_days() -> None:
    # 20 valid days of volume=100, with 2 zero-volume days interspersed, then day with 300.
    vols = [100.0] * 10 + [0.0, np.nan] + [100.0] * 10 + [300.0]
    series = pd.Series(vols, index=pd.bdate_range("2026-01-02", periods=len(vols)))
    vr = compute_vol_ratio(series, window=20)

    # Prior 20 valid non-zero days all have 100.0; current day 300.0 MUST NOT enter denominator.
    assert vr.iloc[-1] == pytest.approx(3.0, abs=1e-9)
    # Zero / NaN volume days produce NaN ratio.
    assert np.isnan(vr.iloc[10])
    assert np.isnan(vr.iloc[11])
    # Day 19 (only 19 prior valid days) still lacks 20 prior valid days -> NaN.
    assert np.isnan(vr.iloc[21])


def test_compute_relative_strength_aligned_geometric() -> None:
    common_dates = pd.bdate_range("2026-01-02", periods=65)
    # Stock climbs linearly from 100 to 132 (+32%); benchmark climbs 100 to 110 (+10%).
    s_vals = np.linspace(100.0, 132.0, 65)
    b_vals = np.linspace(100.0, 110.0, 65)

    # Inject misaligned extra holiday dates on both sides plus an invalid NaN row.
    stock_series = pd.Series(s_vals, index=common_dates)
    stock_series.loc[pd.Timestamp("2026-01-01")] = 99.0  # stock-only date
    bench_series = pd.Series(b_vals, index=common_dates)
    bench_series.loc[pd.Timestamp("2026-04-10")] = 115.0  # benchmark-only future date
    stock_series = stock_series.sort_index()
    bench_series = bench_series.sort_index()

    rs = compute_relative_strength(stock_series, bench_series, windows=(20, 60))
    expected_20 = ((s_vals[-1] / b_vals[-1]) / (s_vals[-21] / b_vals[-21]) - 1.0) * 100.0
    expected_60 = ((s_vals[-1] / b_vals[-1]) / (s_vals[-61] / b_vals[-61]) - 1.0) * 100.0
    assert rs[20] == pytest.approx(expected_20, rel=1e-9)
    assert rs[60] == pytest.approx(expected_60, rel=1e-9)

    # Short history (<21 common points) safely yields None for both windows.
    short_rs = compute_relative_strength(stock_series.iloc[:15], bench_series.iloc[:15])
    assert short_rs == {20: None, 60: None}


def test_compute_weekly_trend_uptrend_and_downtrend() -> None:
    dates = pd.bdate_range("2026-01-02", periods=160)  # ~32 weeks

    up_df = pd.DataFrame({"adj_close": np.linspace(80.0, 140.0, 160)}, index=dates)
    up_info = compute_weekly_trend(up_df)
    assert up_info["weekly_uptrend"] is True
    assert up_info["weekly_ma20"] is not None
    assert up_info["weekly_ma20_slope_pct"] is not None
    assert up_info["weekly_ma20_slope_pct"] > 0

    down_df = pd.DataFrame({"adj_close": np.linspace(140.0, 80.0, 160)}, index=dates)
    down_info = compute_weekly_trend(down_df)
    assert down_info["weekly_uptrend"] is False
    assert down_info["weekly_ma20"] is not None
    assert down_info["weekly_ma20_slope_pct"] is not None
    assert down_info["weekly_ma20_slope_pct"] < 0

    short_df = pd.DataFrame({"adj_close": np.linspace(80.0, 95.0, 80)}, index=dates[:80])
    short_info = compute_weekly_trend(short_df)
    assert short_info["weekly_ma20"] is None
    assert short_info["weekly_uptrend"] is None

    # 21-week history computes weekly_ma20 but lacks 3-week slope window -> weekly_uptrend stays None.
    mid_df = pd.DataFrame({"adj_close": np.linspace(80.0, 105.0, 105)}, index=dates[:105])
    mid_info = compute_weekly_trend(mid_df)
    assert mid_info["weekly_ma20"] is not None
    assert mid_info["weekly_uptrend"] is None


def test_compute_rs_line_and_chart_series_rebasing() -> None:
    dates = pd.bdate_range("2026-01-02", periods=30)
    stock_close = pd.Series(np.linspace(100.0, 150.0, 30), index=dates)
    bench_close = pd.Series(np.linspace(100.0, 120.0, 30), index=dates)
    # Drop one benchmark holiday date to verify NaN alignment without lookahead.
    bench_gapped = bench_close.drop(dates[15])

    rs_line = compute_rs_line(stock_close, bench_gapped)
    assert rs_line.iloc[0] == pytest.approx(100.0)
    assert np.isnan(rs_line.iloc[15])
    expected_end = ((150.0 / 120.0) / (100.0 / 100.0)) * 100.0
    assert rs_line.iloc[-1] == pytest.approx(expected_end)

    raw_df = pd.DataFrame(
        {
            "Open": stock_close * 0.995,
            "High": stock_close * 1.005,
            "Low": stock_close * 0.99,
            "Close": stock_close,
            "Adj Close": stock_close,
            "Volume": np.full(30, 1_000_000.0),
        },
        index=dates,
    )
    ind_df = compute_indicators(prepare_adjusted_ohlcv(raw_df))

    # Chart window of last 10 bars rebases first valid rs in window cleanly to 100.0.
    pts = build_chart_series(ind_df, chart_days=10, rs_line=rs_line)
    assert len(pts) == 10
    assert pts[0]["rs"] == pytest.approx(100.0)
    assert pts[-1]["rs"] > 100.0

    # Without rs_line, "rs" key is omitted for clean backwards compatibility.
    pts_no_rs = build_chart_series(ind_df, chart_days=10)
    assert "rs" not in pts_no_rs[0]

    # Empty, non-positive, or mismatched inputs safely return NaN series without crashing.
    empty_rs = compute_rs_line(pd.Series(dtype=float), bench_close)
    assert empty_rs.empty
    bad_bench = pd.Series([0.0, -5.0, np.nan], index=dates[:3])
    bad_rs = compute_rs_line(stock_close.iloc[:3], bad_bench)
    assert bad_rs.isna().all()


def test_compute_daily_weekly_uptrend_matches_weekly_trend_and_is_lookahead_free() -> None:
    dates = pd.bdate_range("2025-01-02", periods=180)
    up_close = pd.Series(np.linspace(80.0, 145.0, 180), index=dates)
    daily_up = compute_daily_weekly_uptrend(up_close)
    weekly_up = compute_weekly_trend(pd.DataFrame({"adj_close": up_close}, index=dates))
    assert weekly_up["weekly_uptrend"] is True
    assert daily_up.iloc[-1] == pytest.approx(1.0)
    # Warmup period (< 23 weeks) stays NaN.
    assert np.isnan(daily_up.iloc[50])

    # Strict lookahead-free guarantee: crashing future bars after index 140 must not alter bar 140.
    mutated_close = up_close.copy()
    mutated_close.iloc[141:] = 30.0
    daily_mut = compute_daily_weekly_uptrend(mutated_close)
    assert daily_mut.iloc[140] == daily_up.iloc[140]
    assert daily_mut.iloc[-1] == pytest.approx(0.0)
    assert compute_weekly_trend(pd.DataFrame({"adj_close": mutated_close}, index=dates))["weekly_uptrend"] is False

    # Timezone-aware index works cleanly without error.
    tz_close = up_close.copy()
    tz_close.index = tz_close.index.tz_localize("UTC")
    assert compute_daily_weekly_uptrend(tz_close).iloc[-1] == pytest.approx(1.0)
