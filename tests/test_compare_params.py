"""Tests for scripts/compare_params.py 4-state parameter comparison sandbox CLI."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

import pytest

from scripts.compare_params import (
    evaluate_config_four_state,
    format_comparison_report,
    load_cached_stock_frames,
    load_config_from_git_ref,
    main as compare_main,
)
from core.models import MarketConfig, Watchlist


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_synthetic_repo(tmp_path: Path) -> tuple[Path, Path]:
    dates = pd.bdate_range("2024-06-03", periods=280)
    # 215-bar steady uptrend -> pullback onto MA60 -> 40-bar rally -> sharp bear dip.
    up = list(np.linspace(100.0, 132.0, 215))
    pb = [131.0, 129.8, 128.6, 127.4, 126.4, 125.6, 124.8, 124.2, 123.8, 123.5]
    rally = list(np.linspace(125.0, 152.0, 35))
    tail = list(np.linspace(150.0, 138.0, 20))
    closes = up + pb + rally + tail

    chart_rows = []
    for dt, c in zip(dates, closes):
        o = round(c * 1.001, 4)
        h = round(max(o, c) * 1.004, 4)
        l = round(min(o, c) * 0.996, 4)
        chart_rows.append(
            {
                "time": dt.strftime("%Y-%m-%d"),
                "open": o,
                "high": h,
                "low": l,
                "close": round(c, 4),
                "volume": 1_000_000,
            }
        )

    _write_json(
        tmp_path / "markets" / "us" / "watchlist.json",
        {
            "benchmarks": [{"ticker": "SPY", "name": "SPY"}],
            "stocks": [
                {
                    "ticker": "AAA",
                    "name": "测试龙头",
                    "sector": "防守消费",
                    "risk_group": "defensive",
                }
            ],
        },
    )
    _write_json(tmp_path / "public" / "data" / "charts" / "us" / "AAA.json", chart_rows)

    base_cfg_dict = {
        "market": "US",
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
            "ma200_left_min_mult": 0.98,
            "ma60_slope_lookback_days": 5,
            "ma60_slope_min_pct": 0.0,
            "left_buy_ma60_floor_mult": 0.98,
            "right_buy_lookback_days": 10,
            "right_buy_vol_ratio_min": 1.2,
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
    cand_cfg_dict = json.loads(json.dumps(base_cfg_dict))
    cand_cfg_dict["signal_params"].update(
        {
            "buy_require_weekly_uptrend": True,
            "buy_max_bias_ma200_pct": 30.0,
            "buy_max_run_120_pct": 65.0,
            "take_profit_require_bull_trend": True,
            "take_profit_break_ma": "ma20",
            "take_profit_confirm_days": 2,
            "take_profit_require_ma5_lt_ma10": True,
            "risk_exit_rearm_ma200_mult": 1.05,
            "risk_exit_rearm_require_ma60_gt_ma200": True,
        }
    )

    base_path = tmp_path / "base_cfg.json"
    cand_path = tmp_path / "markets" / "us" / "config.json"
    _write_json(base_path, base_cfg_dict)
    _write_json(cand_path, cand_cfg_dict)
    return base_path, cand_path


def test_compare_params_four_state_cli_and_json_output(tmp_path: Path, capsys) -> None:
    base_path, cand_path = _build_synthetic_repo(tmp_path)
    out_json = tmp_path / "compare_out.json"

    rc = compare_main(
        [
            "--market",
            "us",
            "--baseline-config",
            str(base_path),
            "--candidate-config",
            str(cand_path),
            "--repo-root",
            str(tmp_path),
            "--json-out",
            str(out_json),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert "策略参数 5 年对比报告" in captured
    assert "TAKE_PROFIT" in captured
    assert "RISK_EXIT" in captured
    assert "频率与空窗" in captured

    assert out_json.exists()
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert "us" in data
    cand_eval = data["us"]["candidate"]
    assert cand_eval["stocks_evaluated"] == 1
    assert cand_eval["all_buys"]["evaluated_20d"] >= 1
    assert cand_eval["all_buys"]["win_rate_20d_pct"] == 100.0
    assert cand_eval["take_profit"]["bear_tp_count"] == 0
    assert cand_eval["risk_exit"]["rapid_chop_count"] == 0
    assert "cadence" in cand_eval
    cad = cand_eval["cadence"]
    assert cad["active_trading_days"] > 0
    assert cad["buys_per_month"] is not None and cad["buys_per_month"] > 0
    assert cad["max_buy_drought_days"] >= 0
    assert cad["growth_stock_count"] == 0
    assert cad["zero_buy_growth_stocks"] == 0
    assert "交易日" in captured


def test_compare_params_rejects_ambiguous_cli_args(tmp_path: Path) -> None:
    assert compare_main(["--market", "us", "--repo-root", str(tmp_path)]) == 2
    assert (
        compare_main(
            [
                "--market",
                "all",
                "--baseline-config",
                str(tmp_path / "a.json"),
                "--repo-root",
                str(tmp_path),
            ]
        )
        == 2
    )


def test_compare_params_git_ref_validation_and_full_history_non_truncation(tmp_path: Path) -> None:
    base_path, _ = _build_synthetic_repo(tmp_path)
    wl = Watchlist.from_dict(json.loads((tmp_path / "markets" / "us" / "watchlist.json").read_text(encoding="utf-8")))
    raw_cfg = json.loads(base_path.read_text(encoding="utf-8"))
    cfg_full = MarketConfig.from_dict({**raw_cfg, "chart_days": 1260})
    cfg_short_window = MarketConfig.from_dict({**raw_cfg, "chart_days": 30})
    frames = load_cached_stock_frames(tmp_path, "us", wl, cfg_full.timezone)

    # Even if baseline config has chart_days=30 < len(ind_df)=280, compare_params evaluates full history.
    ev_full = evaluate_config_four_state(frames, wl, cfg_full)
    ev_short = evaluate_config_four_state(frames, wl, cfg_short_window)
    assert ev_short["all_buys"]["signals_total"] == ev_full["all_buys"]["signals_total"]
    assert ev_short["all_buys"]["evaluated_20d"] == ev_full["all_buys"]["evaluated_20d"]

    with pytest.raises(ValueError):
        load_config_from_git_ref(tmp_path, "--evil-flag", "us")
    with pytest.raises(ValueError):
        load_config_from_git_ref(tmp_path, "   ", "us")
    with pytest.raises(RuntimeError):
        load_config_from_git_ref(tmp_path, "nonexistent-ref-xyz", "us")
