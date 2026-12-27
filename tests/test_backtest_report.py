"""Tests for pool-level 5-year historical backtest & sector RS report CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.signals import compute_pool_backtest_summary
from scripts.backtest_report import build_market_backtest_summary, format_backtest_report, main


def _sample_snapshot() -> dict:
    return {
        "schema_version": "0.1",
        "market": "US",
        "currency": "USD",
        "as_of": "2026-12-26",
        "regime": "CAUTION",
        "primary_benchmark": "SPY",
        "items": [
            {
                "ticker": "AAA",
                "name": "龙头A",
                "sector": "强势主线",
                "state": "RIGHT_BUY",
                "flags": ["WEEKLY_UPTREND"],
                "metrics": {"rs_20_pct": 8.0, "rs_60_pct": 14.0},
                "backtest": {
                    "left_buy": {
                        "signals_total": 6,
                        "evaluated_10d": 6,
                        "win_rate_10d_pct": 75.0,
                        "avg_return_10d_pct": 3.0,
                        "evaluated_20d": 6,
                        "win_rate_20d_pct": 80.0,
                        "avg_return_20d_pct": 6.0,
                        "avg_max_dd_20d_pct": -3.0,
                    },
                    "right_buy": {
                        "signals_total": 4,
                        "evaluated_10d": 4,
                        "win_rate_10d_pct": 75.0,
                        "avg_return_10d_pct": 4.0,
                        "evaluated_20d": 4,
                        "win_rate_20d_pct": 80.0,
                        "avg_return_20d_pct": 6.0,
                        "avg_max_dd_20d_pct": -2.0,
                    },
                    "all_buys": {
                        "signals_total": 10,
                        "evaluated_10d": 10,
                        "win_rate_10d_pct": 75.0,
                        "avg_return_10d_pct": 3.4,
                        "evaluated_20d": 10,
                        "win_rate_20d_pct": 80.0,
                        "avg_return_20d_pct": 6.0,
                        "avg_max_dd_20d_pct": -2.6,
                    },
                },
            },
            {
                "ticker": "BBB",
                "name": "次新B",
                "sector": "强势主线",
                "state": "NEUTRAL",
                "flags": [],
                "metrics": {"rs_20_pct": 2.0, "rs_60_pct": 4.0},
                "backtest": {
                    "left_buy": {"signals_total": 2, "evaluated_10d": 2, "win_rate_10d_pct": 50.0, "avg_return_10d_pct": 0.5, "evaluated_20d": 2, "win_rate_20d_pct": 50.0, "avg_return_20d_pct": 1.0, "avg_max_dd_20d_pct": -5.0},
                    "right_buy": {"signals_total": 0, "evaluated_10d": 0, "win_rate_10d_pct": None, "avg_return_10d_pct": None, "evaluated_20d": 0, "win_rate_20d_pct": None, "avg_return_20d_pct": None, "avg_max_dd_20d_pct": None},
                    "all_buys": {"signals_total": 2, "evaluated_10d": 2, "win_rate_10d_pct": 50.0, "avg_return_10d_pct": 0.5, "evaluated_20d": 2, "win_rate_20d_pct": 50.0, "avg_return_20d_pct": 1.0, "avg_max_dd_20d_pct": -5.0},
                },
            },
            {
                "ticker": "CCC",
                "name": "弱势C",
                "sector": "弱势周期",
                "state": "RISK_EXIT",
                "flags": [],
                "metrics": {"rs_20_pct": -6.0, "rs_60_pct": -12.0},
                "backtest": {
                    "left_buy": {"signals_total": 4, "evaluated_10d": 4, "win_rate_10d_pct": 25.0, "avg_return_10d_pct": -1.5, "evaluated_20d": 4, "win_rate_20d_pct": 25.0, "avg_return_20d_pct": -2.0, "avg_max_dd_20d_pct": -8.0},
                    "right_buy": {"signals_total": 0, "evaluated_10d": 0, "win_rate_10d_pct": None, "avg_return_10d_pct": None, "evaluated_20d": 0, "win_rate_20d_pct": None, "avg_return_20d_pct": None, "avg_max_dd_20d_pct": None},
                    "all_buys": {"signals_total": 4, "evaluated_10d": 4, "win_rate_10d_pct": 25.0, "avg_return_10d_pct": -1.5, "evaluated_20d": 4, "win_rate_20d_pct": 25.0, "avg_return_20d_pct": -2.0, "avg_max_dd_20d_pct": -8.0},
                },
            },
            {
                "ticker": "FAIL",
                "name": "抓取失败股",
                "sector": "弱势周期",
                "state": "NEUTRAL",
                "flags": ["FETCH_FAILED"],
                "metrics": {"rs_20_pct": 99.0, "rs_60_pct": 99.0},
                "backtest": {
                    "all_buys": {"signals_total": 50, "evaluated_20d": 50, "win_rate_20d_pct": 100.0, "avg_return_20d_pct": 50.0, "avg_max_dd_20d_pct": 0.0}
                },
            },
        ],
    }


def test_backtest_report_weighted_aggregation_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    snap = _sample_snapshot()
    summary = build_market_backtest_summary(snap, min_samples=3)

    # FETCH_FAILED stock MUST be ignored from valid counts, pool totals, and sector RS.
    assert summary["stock_count"] == 4
    assert summary["valid_stock_count"] == 3

    # CLI builder and core compute_pool_backtest_summary share identical single-source-of-truth output.
    core_only = compute_pool_backtest_summary(snap["items"], min_samples=3)
    assert core_only["pool"] == summary["pool"]
    assert core_only["sectors"] == summary["sectors"]
    assert core_only["ranked_stocks"] == summary["ranked_stocks"]
    assert core_only["low_sample_stocks"] == summary["low_sample_stocks"]

    # Weighted 20d win rate across 10@80% + 2@50% + 4@25% = 1000 / 16 = 62.5% (NOT unweighted 51.7%).
    pool_all = summary["pool"]["all_buys"]
    assert pool_all["evaluated_20d"] == 16
    assert pool_all["win_rate_20d_pct"] == pytest.approx(62.5)
    # Weighted 20d avg return = (10*6.0 + 2*1.0 + 4*(-2.0)) / 16 = 54 / 16 = 3.375 -> 3.38.
    assert pool_all["avg_return_20d_pct"] == pytest.approx(3.38)

    # Sectors ranked by avg_rs_20_pct desc: 强势主线 (+5.0%) ahead of 弱势周期 (-6.0%).
    assert [s["sector"] for s in summary["sectors"]] == ["强势主线", "弱势周期"]
    assert summary["sectors"][0]["avg_rs_20_pct"] == pytest.approx(5.0)
    assert summary["sectors"][0]["win_rate_20d_pct"] == pytest.approx(75.0)
    assert summary["sectors"][0]["weekly_uptrend_count"] == 1
    assert summary["sectors"][0]["valid_count"] == 2
    assert summary["sectors"][1]["avg_rs_20_pct"] == pytest.approx(-6.0)
    assert summary["sectors"][1]["valid_count"] == 1

    # Stock ranking respects min_samples=3 and places BBB in low_sample_stocks.
    assert [r["ticker"] for r in summary["ranked_stocks"]] == ["AAA", "CCC"]
    assert [r["ticker"] for r in summary["low_sample_stocks"]] == ["BBB"]

    report_text = format_backtest_report(summary, top_n=5)
    assert "[US] 全池回测与板块强弱体检报告" in report_text
    assert "强势主线" in report_text
    assert "AAA" in report_text
    assert "BBB(2次)" in report_text
    # Valid denominator matches frontend (0/1 for 弱势周期 with 1 failed stock) and Top/Bottom do not overlap.
    assert "0/1" in report_text
    assert "Bottom" not in report_text
    report_split = format_backtest_report(summary, top_n=1)
    assert "Bottom 1" in report_split

    # End-to-end CLI check with JSON export.
    data_dir = tmp_path / "public" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "us.json").write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    out_json = tmp_path / "report.json"

    rc = main(
        [
            "--market",
            "us",
            "--min-samples",
            "3",
            "--repo-root",
            str(tmp_path),
            "--json-out",
            str(out_json),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert "62.5%" in captured

    def _reject_nan(token: str) -> None:
        raise ValueError(f"Non-standard JSON constant: {token}")

    saved = json.loads(out_json.read_text(encoding="utf-8"), parse_constant=_reject_nan)
    assert saved["us"]["pool"]["all_buys"]["win_rate_20d_pct"] == pytest.approx(62.5)

    # Missing snapshot returns non-zero exit code 1 cleanly without crashing.
    missing_rc = main(["--market", "hk", "--repo-root", str(tmp_path)])
    assert missing_rc == 1

    # Boolean values must be rejected (never coerced to 1.0/0.0) and -0.0 normalized to 0.0.
    edge_items = [
        {
            "ticker": "EDGE1",
            "name": "边界测试",
            "sector": "测试板块",
            "state": "NEUTRAL",
            "flags": [],
            "metrics": {"rs_20_pct": True, "rs_60_pct": -0.0},
            "backtest": {
                "all_buys": {
                    "signals_total": 3,
                    "evaluated_20d": 3,
                    "win_rate_20d_pct": -0.0,
                    "avg_return_20d_pct": -0.0,
                    "avg_max_dd_20d_pct": False,
                }
            },
        }
    ]
    edge_summary = compute_pool_backtest_summary(edge_items, sector_summary=None, min_samples=3)
    row = edge_summary["ranked_stocks"][0]
    assert row["rs_20_pct"] is None
    assert row["rs_60_pct"] == 0.0 and not str(row["rs_60_pct"]).startswith("-")
    assert row["win_rate_20d_pct"] == 0.0 and not str(row["win_rate_20d_pct"]).startswith("-")
    assert row["avg_max_dd_20d_pct"] is None
