"""Tests for NaN-safe JSON storage, partial/total failure isolation, dry-run, and adapters."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shutil

import numpy as np
import pandas as pd
import pytest

from core.models import MarketConfig, StockSpec
from core.signals import FLAG_FETCH_FAILED
from core.storage import (
    BatchFetchFailedError,
    atomic_write_json,
    dumps_strict_json,
    write_market_snapshot,
)
from markets.hk.adapter import HKMarketAdapter
from markets.us.adapter import USMarketAdapter
from scripts.scan import run_scan

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_fixture_bars(n: int = 220, start_price: float = 100.0) -> list[dict[str, object]]:
    dates = pd.bdate_range("2026-02-02", periods=n)
    bars: list[dict[str, object]] = []
    for i, ts in enumerate(dates):
        price = start_price + i * 0.05
        bars.append(
            {
                "date": ts.strftime("%Y-%m-%d"),
                "open": round(price * 0.995, 4),
                "high": round(price * 1.006, 4),
                "low": round(price * 0.994, 4),
                "close": round(price, 4),
                "adj_close": round(price, 4),
                "volume": 1_000_000,
            }
        )
    return bars


def _prepare_temp_repo(tmp_path: Path) -> Path:
    for rel in (
        "markets/us/config.json",
        "markets/us/watchlist.json",
        "markets/hk/config.json",
        "markets/hk/watchlist.json",
    ):
        src = REPO_ROOT / rel
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for rel_state in ("state/us_notify_state.json", "state/hk_notify_state.json"):
        dst = tmp_path / rel_state
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text("{}\n", encoding="utf-8")
    return tmp_path


def test_nan_and_infinity_sanitized_with_allow_nan_false(tmp_path: Path) -> None:
    dirty = {
        "nan_py": float("nan"),
        "inf_pos": float("inf"),
        "inf_neg": float("-inf"),
        "nan_np": np.nan,
        "inf_np": np.inf,
        "nested": [1.5, np.float64(2.5), np.int64(7), float("nan")],
        "ok": True,
    }
    raw_json = dumps_strict_json(dirty)

    def _forbid_constants(val: str) -> None:
        raise AssertionError(f"Illegal JSON constant found: {val}")

    parsed = json.loads(raw_json, parse_constant=_forbid_constants)
    assert parsed["nan_py"] is None
    assert parsed["inf_pos"] is None
    assert parsed["inf_neg"] is None
    assert parsed["nan_np"] is None
    assert parsed["inf_np"] is None
    assert parsed["nested"] == [1.5, 2.5, 7, None]

    out_file = tmp_path / "strict.json"
    atomic_write_json(out_file, dirty)
    assert json.loads(out_file.read_text(encoding="utf-8")) == parsed
    # No leftover .tmp files in directory.
    assert [p.name for p in tmp_path.iterdir()] == ["strict.json"]


def test_single_ticker_failure_isolated_and_total_failure_preserves_snapshot(
    tmp_path: Path,
) -> None:
    repo = _prepare_temp_repo(tmp_path)
    watchlist = json.loads((repo / "markets/us/watchlist.json").read_text(encoding="utf-8"))

    # 1) Create fixture where NVDA fails while all other tickers succeed.
    tickers_payload: dict[str, object] = {}
    for bench in watchlist["benchmarks"]:
        tickers_payload[bench["ticker"]] = {"bars": _build_fixture_bars(220, 500.0)}
    for stock in watchlist["stocks"]:
        if stock["ticker"] == "NVDA":
            tickers_payload["NVDA"] = {"error": "simulated_timeout"}
        else:
            tickers_payload[stock["ticker"]] = {"bars": _build_fixture_bars(220, 120.0)}

    partial_fixture = tmp_path / "partial_us.json"
    partial_fixture.write_text(
        json.dumps({"as_of_utc": "2026-12-23T22:00:00Z", "tickers": tickers_payload}),
        encoding="utf-8",
    )

    rc = run_scan(
        market="us",
        dry_run=True,
        force=False,
        offline_fixture=partial_fixture,
        repo_root=repo,
    )
    assert rc == 0

    snapshot_path = repo / "public/data/us.json"
    assert snapshot_path.exists()
    snapshot_before = snapshot_path.read_text(encoding="utf-8")
    snapshot_data = json.loads(snapshot_before)

    items_by_ticker = {item["ticker"]: item for item in snapshot_data["items"]}
    assert FLAG_FETCH_FAILED in items_by_ticker["NVDA"]["flags"]
    assert FLAG_FETCH_FAILED not in items_by_ticker["AVGO"]["flags"]
    assert (repo / "public/data/charts/us/AVGO.json").exists()

    # --dry-run MUST NOT modify state/us_notify_state.json.
    state_text = (repo / "state/us_notify_state.json").read_text(encoding="utf-8").strip()
    assert state_text == "{}"

    # 2) Total batch failure MUST return non-zero AND NOT overwrite existing valid snapshot.
    all_fail_payload = {
        s["ticker"]: {"error": "network_down"} for s in watchlist["stocks"]
    }
    fail_fixture = tmp_path / "all_fail_us.json"
    fail_fixture.write_text(
        json.dumps({"as_of_utc": "2026-12-23T22:00:00Z", "tickers": all_fail_payload}),
        encoding="utf-8",
    )

    rc_fail = run_scan(
        market="us",
        dry_run=False,
        force=True,
        offline_fixture=fail_fixture,
        repo_root=repo,
    )
    assert rc_fail != 0
    assert snapshot_path.read_text(encoding="utf-8") == snapshot_before

    with pytest.raises(BatchFetchFailedError):
        write_market_snapshot(repo / "public/data", "us", {}, {}, valid_stock_count=0)


def test_unclosed_market_refuses_write_and_no_write_skips_files(tmp_path: Path) -> None:
    repo = _prepare_temp_repo(tmp_path)
    watchlist = json.loads((repo / "markets/hk/watchlist.json").read_text(encoding="utf-8"))
    tickers_payload = {
        b["ticker"]: {"bars": _build_fixture_bars(220, 20.0)} for b in watchlist["benchmarks"]
    }
    for s in watchlist["stocks"]:
        tickers_payload[s["ticker"]] = {"bars": _build_fixture_bars(220, 10.0)}

    fixture = tmp_path / "hk_fixture.json"
    fixture.write_text(json.dumps({"tickers": tickers_payload}), encoding="utf-8")

    # Pre-populate sentinel snapshot to prove unclosed market does NOT overwrite it.
    snap_path = repo / "public/data/hk.json"
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text('{"sentinel": true}\n', encoding="utf-8")

    # 2026-12-23 08:10 UTC = 16:10 HKT (only 10 min after 16:00 close, < 25m buffer).
    rc_blocked = run_scan(
        market="hk",
        dry_run=False,
        force=False,
        offline_fixture=fixture,
        repo_root=repo,
        now_utc=datetime(2026, 12, 23, 8, 10, tzinfo=timezone.utc),
    )
    assert rc_blocked == 0
    assert json.loads(snap_path.read_text(encoding="utf-8")) == {"sentinel": True}

    # --no-write with --force also leaves existing snapshot untouched.
    rc_nowrite = run_scan(
        market="hk",
        no_write=True,
        force=True,
        offline_fixture=fixture,
        repo_root=repo,
        now_utc=datetime(2026, 12, 23, 8, 10, tzinfo=timezone.utc),
    )
    assert rc_nowrite == 0
    assert json.loads(snap_path.read_text(encoding="utf-8")) == {"sentinel": True}


def test_us_and_hk_adapters_meta_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    us_cfg = MarketConfig.from_dict(
        json.loads((REPO_ROOT / "markets/us/config.json").read_text(encoding="utf-8"))
    )
    hk_cfg = MarketConfig.from_dict(
        json.loads((REPO_ROOT / "markets/hk/config.json").read_text(encoding="utf-8"))
    )

    # US adapter degrades earnings_date errors to null without raising.
    us_adapter = USMarketAdapter(us_cfg)

    def _boom(_ticker: str) -> str | None:
        raise RuntimeError("simulated Yahoo 429")

    monkeypatch.setattr(us_adapter, "_fetch_earnings_date_sync", _boom)
    us_stock = StockSpec("NVDA", "英伟达", "半导体与AI硬件", "growth_cyclical", {"adr": False})
    us_meta = us_adapter.build_market_meta(us_stock, price_raw=140.0, offline=False)
    assert us_meta == {"adr": False, "earnings_date": None}

    # HK adapter keeps unverified null lot_size as null and computes min_lot_cost when set.
    hk_adapter = HKMarketAdapter(hk_cfg)
    hk_unverified = StockSpec(
        "0939.HK", "建设银行", "高股息红利", "defensive", {"lot_size": None, "lot_size_verified": False}
    )
    assert hk_adapter.build_market_meta(hk_unverified, price_raw=6.25) == {
        "lot_size": None,
        "lot_size_verified": False,
        "min_lot_cost": None,
    }

    hk_verified = StockSpec(
        "0939.HK", "建设银行", "高股息红利", "defensive", {"lot_size": 1000, "lot_size_verified": True}
    )
    assert hk_adapter.build_market_meta(hk_verified, price_raw=6.25) == {
        "lot_size": 1000,
        "lot_size_verified": True,
        "min_lot_cost": 6250.0,
    }
