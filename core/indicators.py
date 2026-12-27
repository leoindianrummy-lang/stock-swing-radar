"""OHLCV normalization, forward adjustment, and pure pandas/numpy technical indicators."""

from __future__ import annotations

from collections import deque
import math
from typing import Any

import numpy as np
import pandas as pd

_CANONICAL_FIELDS: dict[str, str] = {
    "open": "Open",
    "high": "High",
    "low": "Low",
    "close": "Close",
    "adj close": "Adj Close",
    "adj_close": "Adj Close",
    "adjclose": "Adj Close",
    "adjusted close": "Adj Close",
    "volume": "Volume",
}


def _canonicalize_field_name(name: Any) -> str | None:
    if name is None:
        return None
    key = str(name).strip().lower()
    return _CANONICAL_FIELDS.get(key)


def flatten_ohlcv_columns(
    df: pd.DataFrame | None,
    ticker: str | None = None,
) -> pd.DataFrame:
    """Flatten single-level or MultiIndex OHLCV columns into canonical field names.

    Supports both (PriceField, Ticker) and (Ticker, PriceField) MultiIndex layouts
    returned by yfinance, as well as flat lowercase/mixed-case columns.
    """
    if df is None or df.empty:
        return pd.DataFrame()

    work = df.copy()

    if isinstance(work.columns, pd.MultiIndex):
        nlevels = work.columns.nlevels
        field_level: int | None = None
        for lvl in range(nlevels):
            lvl_vals = work.columns.get_level_values(lvl)
            matches = sum(1 for v in set(lvl_vals) if _canonicalize_field_name(v) is not None)
            if matches >= 3:
                field_level = lvl
                break

        if field_level is None:
            return pd.DataFrame()

        ticker_levels = [lvl for lvl in range(nlevels) if lvl != field_level]
        selected_cols: dict[str, pd.Series] = {}

        if ticker is not None and ticker_levels:
            ticker_norm = ticker.strip().upper()
            for col in work.columns:
                field_name = _canonicalize_field_name(col[field_level])
                if field_name is None:
                    continue
                other_vals = [str(col[lvl]).strip().upper() for lvl in ticker_levels]
                if ticker_norm in other_vals:
                    selected_cols[field_name] = work[col]
            if not selected_cols:
                # Fallback only when MultiIndex holds a single unique ticker symbol.
                unique_other = {
                    tuple(str(col[lvl]).strip().upper() for lvl in ticker_levels)
                    for col in work.columns
                }
                if len(unique_other) == 1:
                    for col in work.columns:
                        field_name = _canonicalize_field_name(col[field_level])
                        if field_name is not None:
                            selected_cols[field_name] = work[col]
        else:
            unique_other = {
                tuple(str(col[lvl]).strip().upper() for lvl in ticker_levels)
                for col in work.columns
            }
            if len(unique_other) > 1:
                raise ValueError(
                    "MultiIndex DataFrame contains multiple tickers; explicit ticker is required"
                )
            for col in work.columns:
                field_name = _canonicalize_field_name(col[field_level])
                if field_name is not None:
                    selected_cols[field_name] = work[col]

        if not selected_cols:
            return pd.DataFrame()
        flat = pd.DataFrame(selected_cols, index=work.index)
    else:
        rename_map: dict[Any, str] = {}
        keep_cols: list[Any] = []
        for col in work.columns:
            canonical = _canonicalize_field_name(col)
            if canonical is not None:
                rename_map[col] = canonical
                keep_cols.append(col)
            elif str(col).strip().lower() in ("date", "time", "datetime"):
                keep_cols.append(col)
        flat = work[keep_cols].rename(columns=rename_map)
        flat = flat.loc[:, ~flat.columns.duplicated(keep="last")]

    return flat


def _normalize_date_index(df: pd.DataFrame, timezone: str | None = None) -> pd.DataFrame:
    out = df.copy()
    if not isinstance(out.index, pd.DatetimeIndex):
        date_col = None
        for col in out.columns:
            if str(col).strip().lower() in ("date", "time", "datetime"):
                date_col = col
                break
        if date_col is not None:
            out.index = pd.to_datetime(out[date_col], errors="coerce")
            out = out.drop(columns=[date_col])
        else:
            out.index = pd.to_datetime(out.index, errors="coerce")

    out = out.loc[out.index.notna()]
    if out.empty:
        return out

    idx = out.index
    if isinstance(idx, pd.DatetimeIndex) and idx.tz is not None:
        if timezone:
            idx = idx.tz_convert(timezone)
        idx = idx.tz_localize(None)
    out.index = pd.DatetimeIndex(idx).normalize()
    out = out.sort_index()
    out = out.loc[~out.index.duplicated(keep="last")]
    return out


def prepare_adjusted_ohlcv(
    raw_df: pd.DataFrame | None,
    timezone: str | None = None,
    ticker: str | None = None,
) -> pd.DataFrame:
    """Validate raw OHLCV, retain unadjusted close_raw, and compute forward-adjusted OHLC.

    adj_factor = Adj Close / Close (rows with Close <= 0 or invalid Adj Close are dropped).
    daily_change_pct is computed strictly from forward-adjusted close to eliminate
    false crashes on split or ex-dividend dates.
    """
    flat = flatten_ohlcv_columns(raw_df, ticker=ticker)
    if flat.empty:
        return pd.DataFrame()

    norm = _normalize_date_index(flat, timezone=timezone)
    if norm.empty or "Close" not in norm.columns:
        return pd.DataFrame()

    close_raw = pd.to_numeric(norm["Close"], errors="coerce")
    if "Adj Close" in norm.columns:
        adj_close_raw = pd.to_numeric(norm["Adj Close"], errors="coerce")
    else:
        adj_close_raw = close_raw.copy()

    open_raw = (
        pd.to_numeric(norm["Open"], errors="coerce")
        if "Open" in norm.columns
        else close_raw.copy()
    )
    high_raw = (
        pd.to_numeric(norm["High"], errors="coerce")
        if "High" in norm.columns
        else close_raw.copy()
    )
    low_raw = (
        pd.to_numeric(norm["Low"], errors="coerce")
        if "Low" in norm.columns
        else close_raw.copy()
    )
    volume_raw = (
        pd.to_numeric(norm["Volume"], errors="coerce")
        if "Volume" in norm.columns
        else pd.Series(np.nan, index=norm.index, dtype=float)
    )

    valid_close = np.isfinite(close_raw) & (close_raw > 0.0)
    if not valid_close.any():
        return pd.DataFrame()

    close_raw = close_raw.loc[valid_close]
    adj_close_raw = adj_close_raw.loc[valid_close]
    open_raw = open_raw.loc[valid_close]
    high_raw = high_raw.loc[valid_close]
    low_raw = low_raw.loc[valid_close]
    volume_raw = volume_raw.loc[valid_close]

    # Compute adj_factor where Adj Close is valid (>0 & finite).
    # Yahoo Finance occasionally emits NaN Adj Close on the latest bar while Close is valid;
    # for trailing bars forward-adjusted factor is 1.0, and for interior gaps inherit nearby factor.
    valid_adj = np.isfinite(adj_close_raw) & (adj_close_raw > 0.0)
    adj_factor = pd.Series(np.nan, index=close_raw.index, dtype=float)
    adj_factor.loc[valid_adj] = adj_close_raw.loc[valid_adj] / close_raw.loc[valid_adj]

    if valid_adj.any():
        last_valid_pos = int(np.flatnonzero(valid_adj.to_numpy())[-1])
        if last_valid_pos < len(adj_factor) - 1:
            adj_factor.iloc[last_valid_pos + 1 :] = 1.0
        adj_factor = adj_factor.bfill().ffill().fillna(1.0)
    else:
        adj_factor[:] = 1.0

    finite_factor = np.isfinite(adj_factor) & (adj_factor > 0.0)
    if not finite_factor.any():
        return pd.DataFrame()

    close_raw = close_raw.loc[finite_factor]
    adj_close_raw = adj_close_raw.loc[finite_factor]
    open_raw = open_raw.loc[finite_factor]
    high_raw = high_raw.loc[finite_factor]
    low_raw = low_raw.loc[finite_factor]
    volume_raw = volume_raw.loc[finite_factor]
    adj_factor = adj_factor.loc[finite_factor]

    adj_close_final = np.where(
        np.isfinite(adj_close_raw) & (adj_close_raw > 0.0),
        adj_close_raw,
        close_raw * adj_factor,
    ).astype(float)
    adj_open_arr = (open_raw * adj_factor).to_numpy(dtype=float)
    adj_high_arr = (high_raw * adj_factor).to_numpy(dtype=float)
    adj_low_arr = (low_raw * adj_factor).to_numpy(dtype=float)

    # Defensively clamp upstream OHLC envelope inversions (e.g. open > high or low > close)
    # without synthesizing values where high/low are genuinely NaN.
    body_max = np.fmax(adj_open_arr, adj_close_final)
    body_min = np.fmin(adj_open_arr, adj_close_final)
    adj_high_clamped = np.where(
        np.isfinite(adj_high_arr),
        np.fmax(adj_high_arr, body_max),
        np.nan,
    )
    adj_low_clamped = np.where(
        np.isfinite(adj_low_arr),
        np.fmin(adj_low_arr, body_min),
        np.nan,
    )

    result = pd.DataFrame(index=close_raw.index)
    result["close_raw"] = close_raw.astype(float)
    result["adj_factor"] = adj_factor.astype(float)
    result["adj_open"] = pd.Series(adj_open_arr, index=close_raw.index, dtype=float)
    result["adj_high"] = pd.Series(adj_high_clamped, index=close_raw.index, dtype=float)
    result["adj_low"] = pd.Series(adj_low_clamped, index=close_raw.index, dtype=float)
    result["adj_close"] = pd.Series(adj_close_final, index=close_raw.index, dtype=float)
    result["volume"] = volume_raw.astype(float)
    result["daily_change_pct"] = (
        result["adj_close"] / result["adj_close"].shift(1) - 1.0
    ) * 100.0
    return result


def compute_wilder_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Compute RSI using exact Wilder smoothing seeded with the initial N-period SMA."""
    values = series.to_numpy(dtype=float)
    n = len(values)
    out = np.full(n, np.nan, dtype=float)
    if n <= period:
        return pd.Series(out, index=series.index, dtype=float)

    deltas = np.diff(values, prepend=np.nan)
    gains = np.where(np.isfinite(deltas) & (deltas > 0.0), deltas, 0.0)
    losses = np.where(np.isfinite(deltas) & (deltas < 0.0), -deltas, 0.0)
    valid_delta = np.isfinite(deltas)

    # Find first contiguous run of `period` valid deltas to seed Wilder smoothing.
    seed_idx: int | None = None
    run = 0
    for i in range(1, n):
        if valid_delta[i]:
            run += 1
            if run == period:
                seed_idx = i
                break
        else:
            run = 0

    if seed_idx is None:
        return pd.Series(out, index=series.index, dtype=float)

    avg_gain = float(np.mean(gains[seed_idx - period + 1 : seed_idx + 1]))
    avg_loss = float(np.mean(losses[seed_idx - period + 1 : seed_idx + 1]))

    def _calc_rsi(ag: float, al: float) -> float:
        if al == 0.0:
            return 50.0 if ag == 0.0 else 100.0
        rs = ag / al
        return 100.0 - (100.0 / (1.0 + rs))

    out[seed_idx] = _calc_rsi(avg_gain, avg_loss)
    for i in range(seed_idx + 1, n):
        if not valid_delta[i]:
            continue
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i] = _calc_rsi(avg_gain, avg_loss)

    return pd.Series(out, index=series.index, dtype=float)


def compute_wilder_atr(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    period: int = 14,
) -> pd.Series:
    """Compute 14-day Average True Range using Wilder smoothing."""
    h = high.to_numpy(dtype=float)
    l = low.to_numpy(dtype=float)
    c = close.to_numpy(dtype=float)
    n = len(c)
    out = np.full(n, np.nan, dtype=float)
    if n < period:
        return pd.Series(out, index=close.index, dtype=float)

    tr = np.full(n, np.nan, dtype=float)
    for i in range(n):
        if not (np.isfinite(h[i]) and np.isfinite(l[i])):
            continue
        hl = abs(h[i] - l[i])
        if i == 0 or not np.isfinite(c[i - 1]):
            tr[i] = hl
        else:
            hc = abs(h[i] - c[i - 1])
            lc = abs(l[i] - c[i - 1])
            tr[i] = max(hl, hc, lc)

    seed_idx: int | None = None
    run = 0
    for i in range(n):
        if np.isfinite(tr[i]):
            run += 1
            if run == period:
                seed_idx = i
                break
        else:
            run = 0

    if seed_idx is None:
        return pd.Series(out, index=close.index, dtype=float)

    atr = float(np.mean(tr[seed_idx - period + 1 : seed_idx + 1]))
    out[seed_idx] = atr
    for i in range(seed_idx + 1, n):
        if not np.isfinite(tr[i]):
            continue
        atr = (atr * (period - 1) + tr[i]) / period
        out[i] = atr

    return pd.Series(out, index=close.index, dtype=float)


def compute_vol_ratio(volume: pd.Series, window: int = 20) -> pd.Series:
    """Compute current volume / mean of the previous N valid non-zero volume days.

    Current day's volume is strictly excluded from its own denominator (shift-1 semantics),
    and zero/NaN volume days are excluded so they never dilute the rolling baseline.
    """
    vol = volume.to_numpy(dtype=float)
    n = len(vol)
    avg_prev = np.full(n, np.nan, dtype=float)
    valid_window: deque[float] = deque(maxlen=window)

    for i, v in enumerate(vol):
        if len(valid_window) == window:
            avg_prev[i] = sum(valid_window) / float(window)
        if np.isfinite(v) and v > 0.0:
            valid_window.append(float(v))

    ratio = np.where(
        np.isfinite(vol) & (vol > 0.0) & np.isfinite(avg_prev) & (avg_prev > 0.0),
        vol / avg_prev,
        np.nan,
    )
    return pd.Series(ratio, index=volume.index, dtype=float)


def compute_indicators(adj_df: pd.DataFrame) -> pd.DataFrame:
    """Compute all swing strategy technical indicators on forward-adjusted OHLCV."""
    if adj_df is None or adj_df.empty:
        return pd.DataFrame()

    df = adj_df.copy()
    close = df["adj_close"]
    high = df["adj_high"]
    low = df["adj_low"]

    for period in (5, 10, 20, 30, 60, 120, 200):
        df[f"ma{period}"] = close.rolling(window=period, min_periods=period).mean()

    df["rsi_14"] = compute_wilder_rsi(close, period=14)
    df["atr_14"] = compute_wilder_atr(high, low, close, period=14)

    rolling_60_high = high.rolling(window=60, min_periods=60).max()
    df["dd_60_pct"] = np.where(
        np.isfinite(rolling_60_high) & (rolling_60_high > 0.0),
        (close / rolling_60_high - 1.0) * 100.0,
        np.nan,
    )
    df["vol_ratio"] = compute_vol_ratio(df["volume"], window=20)
    df["bias_ma20_pct"] = np.where(
        np.isfinite(df["ma20"]) & (df["ma20"] > 0.0),
        (close / df["ma20"] - 1.0) * 100.0,
        np.nan,
    )
    df["bias_ma200_pct"] = np.where(
        np.isfinite(df["ma200"]) & (df["ma200"] > 0.0),
        (close / df["ma200"] - 1.0) * 100.0,
        np.nan,
    )
    rolling_120_low = low.rolling(window=120, min_periods=40).min()
    df["run_120_pct"] = np.where(
        np.isfinite(rolling_120_low) & (rolling_120_low > 0.0),
        (close / rolling_120_low - 1.0) * 100.0,
        np.nan,
    )
    df["weekly_uptrend"] = compute_daily_weekly_uptrend(close)
    return df


def compute_relative_strength(
    stock_close: pd.Series | None,
    benchmark_close: pd.Series | None,
    windows: tuple[int, ...] = (20, 60),
) -> dict[int, float | None]:
    """Compute geometric relative strength (%) vs a benchmark on aligned trading dates.

    RS_N = ((stock_t / bench_t) / (stock_{t-N} / bench_{t-N}) - 1) * 100, strictly lookahead-free.
    """
    result: dict[int, float | None] = {int(w): None for w in windows}
    if (
        stock_close is None
        or benchmark_close is None
        or stock_close.empty
        or benchmark_close.empty
    ):
        return result

    s_vals = pd.to_numeric(stock_close, errors="coerce")
    b_vals = pd.to_numeric(benchmark_close, errors="coerce")
    s_vals = s_vals[~s_vals.index.duplicated(keep="last")]
    b_vals = b_vals[~b_vals.index.duplicated(keep="last")]
    common_idx = s_vals.index.intersection(b_vals.index).sort_values()
    if common_idx.empty:
        return result

    s_aligned = s_vals.loc[common_idx].to_numpy(dtype=float)
    b_aligned = b_vals.loc[common_idx].to_numpy(dtype=float)
    valid = (
        np.isfinite(s_aligned)
        & np.isfinite(b_aligned)
        & (s_aligned > 0.0)
        & (b_aligned > 0.0)
    )
    if not valid.any():
        return result

    ratio = s_aligned[valid] / b_aligned[valid]
    n = len(ratio)
    for raw_w in windows:
        w = int(raw_w)
        if w <= 0 or n <= w:
            continue
        base = ratio[-1 - w]
        curr = ratio[-1]
        if math.isfinite(base) and math.isfinite(curr) and base > 0.0:
            val = (curr / base - 1.0) * 100.0
            if math.isfinite(val):
                result[w] = float(val)
    return result


def compute_daily_weekly_uptrend(close: pd.Series) -> pd.Series:
    """Compute lookahead-free daily evaluation of Friday-ending weekly uptrend.

    Matches compute_weekly_trend() strictly on each trading day using only
    previously completed weeks plus the current day's close (1.0=True, 0.0=False, NaN=warmup).
    """
    n = len(close)
    out = np.full(n, np.nan, dtype=float)
    if n == 0:
        return pd.Series(out, index=close.index, dtype=float)

    if isinstance(close.index, pd.DatetimeIndex):
        dt_index = close.index
    else:
        dt_index = pd.to_datetime(close.index, errors="coerce")
        if dt_index.isna().all():
            return pd.Series(out, index=close.index, dtype=float)
    if dt_index.tz is not None:
        dt_index = dt_index.tz_localize(None)

    vals = pd.to_numeric(close, errors="coerce").to_numpy(dtype=float)
    order = np.argsort(dt_index.to_numpy(), kind="mergesort")
    periods = dt_index.to_period("W-FRI")

    completed: list[float] = []
    cur_week: Any = None
    last_valid_in_week: float | None = None

    for pos in order:
        ts = dt_index[pos]
        if pd.isna(ts):
            continue
        w = periods[pos]
        v = vals[pos]
        if cur_week is not None and w != cur_week:
            if last_valid_in_week is not None:
                completed.append(last_valid_in_week)
            last_valid_in_week = None
        cur_week = w

        if math.isfinite(v) and v > 0.0:
            last_valid_in_week = float(v)
            if len(completed) + 1 >= 23:
                tail23 = completed[-22:] + [float(v)]
                w_ma10 = sum(tail23[-10:]) / 10.0
                w_ma20 = sum(tail23[-20:]) / 20.0
                prev3_m20 = sum(tail23[:20]) / 20.0
                is_up = (
                    float(v) >= w_ma20
                    and w_ma20 >= prev3_m20
                    and w_ma10 >= w_ma20 * 0.99
                )
                out[pos] = 1.0 if is_up else 0.0

    return pd.Series(out, index=close.index, dtype=float)


def compute_weekly_trend(adj_df: pd.DataFrame | None) -> dict[str, Any]:
    """Resample forward-adjusted daily closes to Friday-ending weekly bars and assess trend resonance."""
    empty = {
        "weekly_close": None,
        "weekly_ma10": None,
        "weekly_ma20": None,
        "weekly_ma20_slope_pct": None,
        "weekly_uptrend": None,
    }
    if adj_df is None or adj_df.empty or "adj_close" not in adj_df.columns:
        return empty

    close_series = pd.to_numeric(adj_df["adj_close"], errors="coerce").dropna()
    close_series = close_series[np.isfinite(close_series) & (close_series > 0.0)]
    if close_series.empty:
        return empty

    if not isinstance(close_series.index, pd.DatetimeIndex):
        close_series.index = pd.to_datetime(close_series.index)
    weekly_close = close_series.sort_index().resample("W-FRI").last().dropna()
    if weekly_close.empty:
        return empty

    w_ma10 = weekly_close.rolling(window=10, min_periods=10).mean()
    w_ma20 = weekly_close.rolling(window=20, min_periods=20).mean()

    raw_last_c = float(weekly_close.iloc[-1])
    raw_last_m10 = float(w_ma10.iloc[-1]) if pd.notna(w_ma10.iloc[-1]) else None
    raw_last_m20 = float(w_ma20.iloc[-1]) if pd.notna(w_ma20.iloc[-1]) else None

    last_c = _clean_float(raw_last_c, 4)
    last_m10 = _clean_float(raw_last_m10, 4)
    last_m20 = _clean_float(raw_last_m20, 4)

    slope_pct: float | None = None
    weekly_uptrend: bool | None = None
    if len(weekly_close) >= 23:
        raw_prev3_m20 = float(w_ma20.iloc[-4]) if pd.notna(w_ma20.iloc[-4]) else None
        if (
            math.isfinite(raw_last_c)
            and raw_last_m10 is not None
            and math.isfinite(raw_last_m10)
            and raw_last_m20 is not None
            and math.isfinite(raw_last_m20)
            and raw_prev3_m20 is not None
            and math.isfinite(raw_prev3_m20)
            and raw_prev3_m20 > 0.0
        ):
            raw_slope = (raw_last_m20 / raw_prev3_m20 - 1.0) * 100.0
            if math.isfinite(raw_slope):
                slope_pct = round(raw_slope, 2)
                if slope_pct == 0.0:
                    slope_pct = 0.0
                weekly_uptrend = bool(
                    raw_last_c >= raw_last_m20
                    and raw_last_m20 >= raw_prev3_m20
                    and raw_last_m10 >= raw_last_m20 * 0.99
                )

    return {
        "weekly_close": last_c,
        "weekly_ma10": last_m10,
        "weekly_ma20": last_m20,
        "weekly_ma20_slope_pct": slope_pct,
        "weekly_uptrend": weekly_uptrend,
    }


def compute_rs_line(
    stock_close: pd.Series | None,
    benchmark_close: pd.Series | None,
) -> pd.Series:
    """Compute lookahead-free relative strength ratio series (stock / benchmark) aligned on common dates."""
    if stock_close is None or stock_close.empty:
        return pd.Series(dtype=float)
    empty = pd.Series(np.nan, index=stock_close.index, dtype=float)
    if benchmark_close is None or benchmark_close.empty:
        return empty

    s_vals = pd.to_numeric(stock_close, errors="coerce")
    b_vals = pd.to_numeric(benchmark_close, errors="coerce")
    s_vals = s_vals[~s_vals.index.duplicated(keep="last")]
    b_vals = b_vals[~b_vals.index.duplicated(keep="last")]
    common_idx = s_vals.index.intersection(b_vals.index).sort_values()
    if common_idx.empty:
        return empty

    s_al = s_vals.loc[common_idx]
    b_al = b_vals.loc[common_idx]
    valid = np.isfinite(s_al) & np.isfinite(b_al) & (s_al > 0.0) & (b_al > 0.0)
    if not valid.any():
        return empty

    ratio = (s_al.loc[valid] / b_al.loc[valid]).astype(float)
    base = float(ratio.iloc[0])
    if not (math.isfinite(base) and base > 0.0):
        return empty

    norm = (ratio / base) * 100.0
    return norm.reindex(stock_close.index)


def _clean_float(val: Any, ndigits: int = 4) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fval):
        return None
    r = round(fval, ndigits)
    return 0.0 if r == 0.0 else r


def _clean_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fval):
        return None
    return int(round(fval))


def build_chart_series(
    ind_df: pd.DataFrame,
    chart_days: int = 180,
    rs_line: pd.Series | None = None,
) -> list[dict[str, Any]]:
    """Build Lightweight Charts compatible ascending daily series (forward-adjusted)."""
    if ind_df is None or ind_df.empty:
        return []

    tail = ind_df.tail(chart_days)
    rs_tail: pd.Series | None = None
    if rs_line is not None and not rs_line.empty:
        aligned = pd.to_numeric(rs_line.reindex(tail.index), errors="coerce")
        valid_rs = aligned[np.isfinite(aligned) & (aligned > 0.0)]
        if not valid_rs.empty:
            base = float(valid_rs.iloc[0])
            if math.isfinite(base) and base > 0.0:
                rs_tail = (aligned / base) * 100.0

    points: list[dict[str, Any]] = []
    for ts, row in tail.iterrows():
        time_str = pd.Timestamp(ts).strftime("%Y-%m-%d")
        point: dict[str, Any] = {
            "time": time_str,
            "open": _clean_float(row.get("adj_open"), 4),
            "high": _clean_float(row.get("adj_high"), 4),
            "low": _clean_float(row.get("adj_low"), 4),
            "close": _clean_float(row.get("adj_close"), 4),
            "volume": _clean_int(row.get("volume")),
            "ma5": _clean_float(row.get("ma5"), 4),
            "ma10": _clean_float(row.get("ma10"), 4),
            "ma20": _clean_float(row.get("ma20"), 4),
            "ma30": _clean_float(row.get("ma30"), 4),
            "ma60": _clean_float(row.get("ma60"), 4),
            "ma120": _clean_float(row.get("ma120"), 4),
            "ma200": _clean_float(row.get("ma200"), 4),
        }
        if rs_tail is not None:
            point["rs"] = _clean_float(rs_tail.loc[ts], 3)
        points.append(point)
    return points
