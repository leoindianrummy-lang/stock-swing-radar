"""Tests for NaN-safe JSON storage, partial/total failure isolation, dry-run, and adapters."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shutil
import time

import numpy as np
import pandas as pd
import pytest

from core.models import BaseMarketAdapter, FetchedHistory, MarketConfig, StockSpec
from core.notify import DeliveryResult
from core.signals import FLAG_FETCH_FAILED
from core.storage import (
    BatchFetchFailedError,
    atomic_write_json,
    dumps_strict_json,
    write_market_snapshot,
)
from markets.hk.adapter import HKMarketAdapter
from markets.us.adapter import USMarketAdapter
from scripts.scan import EXIT_CODE_NOTIFY_FAILED, run_scan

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


def _build_risk_exit_bars(n: int = 215) -> list[dict[str, object]]:
    """Build bars whose last 2 closes trigger RISK_EXIT (below MA200*0.97 with MA60<MA200)."""
    dates = pd.bdate_range("2026-02-02", periods=n)
    prices = [110.0] * 140 + [98.0] * 73 + [90.0, 89.0]
    bars: list[dict[str, object]] = []
    for ts, price in zip(dates, prices):
        bars.append(
            {
                "date": ts.strftime("%Y-%m-%d"),
                "open": round(price * 1.002, 4),
                "high": round(price * 1.006, 4),
                "low": round(price * 0.994, 4),
                "close": round(price, 4),
                "adj_close": round(price, 4),
                "volume": 1_000_000,
            }
        )
    return bars


def test_unconfigured_channels_preserve_cooldown_and_failed_delivery_returns_exit_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _prepare_temp_repo(tmp_path)
    watchlist = json.loads((repo / "markets/us/watchlist.json").read_text(encoding="utf-8"))
    tickers_payload: dict[str, object] = {
        b["ticker"]: {"bars": _build_fixture_bars(215, 500.0)} for b in watchlist["benchmarks"]
    }
    for s in watchlist["stocks"]:
        tickers_payload[s["ticker"]] = {"bars": _build_risk_exit_bars(215)}

    fixture = tmp_path / "risk_exit_us.json"
    fixture.write_text(
        json.dumps({"as_of_utc": "2026-12-23T22:00:00Z", "tickers": tickers_payload}),
        encoding="utf-8",
    )

    for var in (
        "WECHAT_WORK_WEBHOOK_URL",
        "DINGTALK_WEBHOOK_URL",
        "DINGTALK_SECRET",
        "SERVERCHAN_SENDKEY",
        "BARK_URL",
        "NOTIFY_ON_EMPTY",
    ):
        monkeypatch.delenv(var, raising=False)

    # 1) No channels configured -> exit 0, snapshot written, cooldown NOT consumed.
    rc_unconf = run_scan(
        market="us", dry_run=False, force=True, offline_fixture=fixture, repo_root=repo
    )
    assert rc_unconf == 0
    state_after_unconf = json.loads((repo / "state/us_notify_state.json").read_text(encoding="utf-8"))
    assert state_after_unconf["NVDA"]["last_seen_state"] == "RISK_EXIT"
    assert "last_notified_date" not in state_after_unconf["NVDA"]

    # 2) Channel configured but all deliveries fail -> exit 3, snapshot still written, cooldown preserved.
    monkeypatch.setenv("WECHAT_WORK_WEBHOOK_URL", "https://example.com/webhook")
    monkeypatch.setattr(
        "scripts.scan.dispatch_notifications",
        lambda **_kwargs: [DeliveryResult("wechat_work", False, "simulated 500")],
    )
    rc_fail = run_scan(
        market="us", dry_run=False, force=True, offline_fixture=fixture, repo_root=repo
    )
    assert rc_fail == EXIT_CODE_NOTIFY_FAILED
    assert (repo / "public/data/us.json").exists()
    state_after_fail = json.loads((repo / "state/us_notify_state.json").read_text(encoding="utf-8"))
    assert "last_notified_date" not in state_after_fail["NVDA"]

    # 3) Channel delivery succeeds -> exit 0 and last_notified_date recorded.
    monkeypatch.setattr(
        "scripts.scan.dispatch_notifications",
        lambda **_kwargs: [DeliveryResult("wechat_work", True, "HTTP 200")],
    )
    rc_ok = run_scan(
        market="us", dry_run=False, force=True, offline_fixture=fixture, repo_root=repo
    )
    assert rc_ok == 0
    state_after_ok = json.loads((repo / "state/us_notify_state.json").read_text(encoding="utf-8"))
    assert state_after_ok["NVDA"]["last_notified_date"] is not None
    assert state_after_ok["NVDA"]["last_notified_state"] == "RISK_EXIT"


def test_idempotent_skip_for_complete_official_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _prepare_temp_repo(tmp_path)
    us_cfg = MarketConfig.from_dict(
        json.loads((repo / "markets/us/config.json").read_text(encoding="utf-8"))
    )

    for var in (
        "WECHAT_WORK_WEBHOOK_URL",
        "DINGTALK_WEBHOOK_URL",
        "DINGTALK_SECRET",
        "SERVERCHAN_SENDKEY",
        "BARK_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    # Build a synthetic series ending exactly on 2026-07-15 (summer EDT trading day).
    dates = pd.bdate_range(end="2026-07-15", periods=215)
    base_df = pd.DataFrame(
        {
            "Open": np.linspace(99.5, 119.5, len(dates)),
            "High": np.linspace(100.5, 120.5, len(dates)),
            "Low": np.linspace(99.0, 119.0, len(dates)),
            "Close": np.linspace(100.0, 120.0, len(dates)),
            "Adj Close": np.linspace(100.0, 120.0, len(dates)),
            "Volume": np.full(len(dates), 1_000_000.0),
        },
        index=dates,
    )

    class _CountingAdapter(BaseMarketAdapter):
        def __init__(self, cfg: MarketConfig) -> None:
            super().__init__(cfg)
            self.fetch_calls = 0

        def fetch_histories(self, tickers: list[str]) -> dict[str, FetchedHistory]:
            self.fetch_calls += 1
            return {tk: FetchedHistory(ticker=tk, df=base_df.copy()) for tk in tickers}

        def build_market_meta(
            self,
            stock: StockSpec,
            price_raw: float | None,
            extra_meta: dict[str, object] | None = None,
            offline: bool = False,
        ) -> dict[str, object]:
            return {"adr": False, "earnings_date": None}

    adapter = _CountingAdapter(us_cfg)

    # Cron #1 at 20:35 UTC (EDT 16:35, after 16:00 close + 25m buffer).
    rc1 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 20, 35, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc1 == 0
    assert adapter.fetch_calls == 1
    snap_first = (repo / "public/data/us.json").read_text(encoding="utf-8")

    # Cron #2 at 21:35 UTC (1 hour later, same expected_session 2026-07-15) -> idempotently skipped!
    rc2 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 21, 35, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc2 == 0
    assert adapter.fetch_calls == 1
    assert (repo / "public/data/us.json").read_text(encoding="utf-8") == snap_first

    # --force bypasses idempotent skip and refreshes snapshot.
    rc3 = run_scan(
        market="us",
        dry_run=False,
        force=True,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 21, 35, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc3 == 0
    assert adapter.fetch_calls == 2

    # Pre-close intraday snapshot with matching as_of MUST NOT trigger idempotent skip after close.
    intraday_snap = json.loads((repo / "public/data/us.json").read_text(encoding="utf-8"))
    intraday_snap["generated_at_utc"] = "2026-07-15T15:00:00Z"  # 11:00 EDT (intraday < 20:25Z)
    (repo / "public/data/us.json").write_text(json.dumps(intraday_snap), encoding="utf-8")
    rc4 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 20, 35, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc4 == 0
    assert adapter.fetch_calls == 3


def test_idempotent_run_retries_pending_notification_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When cron #1 writes a complete snapshot but push fails (exit 3), cron #2 must retry push."""
    repo = _prepare_temp_repo(tmp_path)
    us_cfg = MarketConfig.from_dict(
        json.loads((repo / "markets/us/config.json").read_text(encoding="utf-8"))
    )

    dates = pd.bdate_range(end="2026-07-15", periods=215)
    prices = [110.0] * 140 + [98.0] * 73 + [90.0, 89.0]
    exit_df = pd.DataFrame(
        {
            "Open": [p * 1.002 for p in prices],
            "High": [p * 1.006 for p in prices],
            "Low": [p * 0.994 for p in prices],
            "Close": prices,
            "Adj Close": prices,
            "Volume": np.full(len(dates), 1_000_000.0),
        },
        index=dates,
    )

    class _RiskExitAdapter(BaseMarketAdapter):
        def __init__(self, cfg: MarketConfig) -> None:
            super().__init__(cfg)
            self.fetch_calls = 0

        def fetch_histories(self, tickers: list[str]) -> dict[str, FetchedHistory]:
            self.fetch_calls += 1
            return {tk: FetchedHistory(ticker=tk, df=exit_df.copy()) for tk in tickers}

        def build_market_meta(
            self,
            stock: StockSpec,
            price_raw: float | None,
            extra_meta: dict[str, object] | None = None,
            offline: bool = False,
        ) -> dict[str, object]:
            return {"adr": False, "earnings_date": None}

    adapter = _RiskExitAdapter(us_cfg)
    for var in (
        "DINGTALK_WEBHOOK_URL",
        "DINGTALK_SECRET",
        "SERVERCHAN_SENDKEY",
        "BARK_URL",
        "NOTIFY_ON_EMPTY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("WECHAT_WORK_WEBHOOK_URL", "https://example.com/webhook")

    dispatch_calls: list[bool] = []
    should_succeed = {"ok": False}

    def _fake_dispatch(**_kwargs: object) -> list[DeliveryResult]:
        dispatch_calls.append(should_succeed["ok"])
        return [DeliveryResult("wechat_work", should_succeed["ok"], "simulated")]

    monkeypatch.setattr("scripts.scan.dispatch_notifications", _fake_dispatch)

    # Cron #1 (20:35 UTC): fetches data, writes snapshot, push fails -> exit 3 with pending retry flag.
    rc1 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 20, 35, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc1 == EXIT_CODE_NOTIFY_FAILED
    assert adapter.fetch_calls == 1
    assert dispatch_calls == [False]
    st1 = json.loads((repo / "state/us_notify_state.json").read_text(encoding="utf-8"))
    assert st1["_meta"]["pending_retry_as_of"] == "2026-07-15"
    assert "last_notified_date" not in st1["NVDA"]

    # Cron #2 (21:35 UTC) while webhook is STILL down -> reuses complete snapshot, retries push, still returns 3!
    rc2 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 21, 35, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc2 == EXIT_CODE_NOTIFY_FAILED
    assert adapter.fetch_calls == 1
    assert dispatch_calls == [False, False]

    # Re-run once webhook recovers -> reuses snapshot, delivers push, clears pending flag, returns 0!
    should_succeed["ok"] = True
    rc3 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 21, 45, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc3 == 0
    assert adapter.fetch_calls == 1
    assert dispatch_calls == [False, False, True]
    st3 = json.loads((repo / "state/us_notify_state.json").read_text(encoding="utf-8"))
    assert "_meta" not in st3
    assert st3["NVDA"]["last_notified_date"] == "2026-07-15"

    # Subsequent duplicate run after recovery -> cleanly idempotent skip (no fetch, no push).
    rc4 = run_scan(
        market="us",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=datetime(2026, 7, 15, 22, 0, tzinfo=timezone.utc),
        adapter_override=adapter,
    )
    assert rc4 == 0
    assert adapter.fetch_calls == 1
    assert len(dispatch_calls) == 3


def test_us_adapter_earnings_timeout_daemon_and_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    us_cfg = MarketConfig.from_dict(
        json.loads((REPO_ROOT / "markets/us/config.json").read_text(encoding="utf-8"))
    )
    adapter = USMarketAdapter(
        us_cfg, earnings_timeout=0.05, max_consecutive_earnings_timeouts=2
    )
    calls: list[str] = []

    def _hang(ticker: str) -> str | None:
        calls.append(ticker)
        time.sleep(0.5)
        return "2027-01-01"

    monkeypatch.setattr(adapter, "_fetch_earnings_date_sync", _hang)

    assert adapter.fetch_earnings_date("NVDA") is None
    assert adapter.fetch_earnings_date("AMD") is None
    # 3rd ticker must trip circuit breaker immediately without invoking _hang again.
    t0 = time.monotonic()
    assert adapter.fetch_earnings_date("AVGO") is None
    elapsed = time.monotonic() - t0
    assert calls == ["NVDA", "AMD"]
    assert elapsed < 0.04


def test_us_adapter_prefetch_market_meta_concurrent_and_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    us_cfg = MarketConfig.from_dict(
        json.loads((REPO_ROOT / "markets/us/config.json").read_text(encoding="utf-8"))
    )
    adapter = USMarketAdapter(us_cfg, earnings_timeout=2.0, earnings_max_workers=4)
    called: list[str] = []

    def _fake_sync(ticker: str) -> str | None:
        time.sleep(0.05)
        called.append(ticker)
        return f"2027-02-{10 + len(ticker):02d}"

    monkeypatch.setattr(adapter, "_fetch_earnings_date_sync", _fake_sync)
    stocks = [
        StockSpec(tk, tk, "Tech", "growth_cyclical", {"adr": False})
        for tk in ("NVDA", "AVGO", "AMD", "MU", "MSFT", "GOOGL", "AMZN", "META")
    ]

    t0 = time.monotonic()
    adapter.prefetch_market_meta(stocks, offline=False)
    elapsed = time.monotonic() - t0
    assert len(called) == len(stocks)
    # 8 stocks * 50ms with 4 workers finishes well below sequential 400ms.
    assert elapsed < 0.35

    # Subsequent build_market_meta MUST reuse prefetched cache without extra calls.
    for s in stocks:
        meta = adapter.build_market_meta(s, price_raw=100.0, offline=False)
        assert meta["earnings_date"] is not None
    assert len(called) == len(stocks)

    # Concurrent timeouts trip the shared circuit breaker safely without hanging.
    slow_adapter = USMarketAdapter(
        us_cfg,
        earnings_timeout=0.05,
        max_consecutive_earnings_timeouts=2,
        earnings_max_workers=2,
    )
    slow_calls: list[str] = []

    def _hang_sync(ticker: str) -> str | None:
        slow_calls.append(ticker)
        time.sleep(0.5)
        return "2027-01-01"

    monkeypatch.setattr(slow_adapter, "_fetch_earnings_date_sync", _hang_sync)
    slow_adapter.prefetch_market_meta(stocks[:6], offline=False)
    assert len(slow_calls) <= 3
    for s in stocks[:6]:
        assert slow_adapter.build_market_meta(s, price_raw=100.0, offline=False)["earnings_date"] is None


def test_build_failed_item_forwards_adj_factor_to_holding_stop() -> None:
    from core.models import HoldingInfo
    from scripts.scan import _build_failed_item

    us_cfg = MarketConfig.from_dict(
        json.loads((REPO_ROOT / "markets/us/config.json").read_text(encoding="utf-8"))
    )
    adapter = USMarketAdapter(us_cfg)
    stock = StockSpec("NVDA", "英伟达", "半导体与AI硬件", "growth_cyclical", {"adr": False})
    holding = HoldingInfo(avg_cost=100.0, shares=10)

    # Carry-forward with adj_factor=0.5 scales adj ATR(4.0) -> raw ATR(8.0) -> atr_stop = 100 - 2*8 = 84.0.
    prev_with_factor = {
        "ticker": "NVDA",
        "price_raw": 102.0,
        "adj_factor": 0.5,
        "daily_change_pct": 0.5,
        "metrics": {"atr_14": 4.0},
        "market_meta": {"adr": False, "earnings_date": None},
    }
    failed_scaled = _build_failed_item(
        stock=stock,
        market_slug="us",
        error="timeout",
        prev_item=prev_with_factor,
        market_weak=False,
        adapter=adapter,
        base_holding=holding,
        config=us_cfg,
    )
    assert failed_scaled["holding"]["atr_stop"] == pytest.approx(84.0)

    # Legacy snapshot without adj_factor falls back safely to unscaled atr_14 -> atr_stop = 100 - 2*4 = 92.0.
    prev_no_factor = {k: v for k, v in prev_with_factor.items() if k != "adj_factor"}
    failed_fallback = _build_failed_item(
        stock=stock,
        market_slug="us",
        error="timeout",
        prev_item=prev_no_factor,
        market_weak=False,
        adapter=adapter,
        base_holding=holding,
        config=us_cfg,
    )
    assert failed_fallback["holding"]["atr_stop"] == pytest.approx(92.0)


def test_cn_adapter_lot_sizes_and_offline_scan(tmp_path: Path) -> None:
    from markets.cn.adapter import CNMarketAdapter, _infer_cn_board

    assert _infer_cn_board("688041.SS") == "科创板"
    assert _infer_cn_board("300750.SZ") == "创业板"
    assert _infer_cn_board("301001.SZ") == "创业板"
    assert _infer_cn_board("002371.SZ") == "深市主板"
    assert _infer_cn_board("000333.SZ") == "深市主板"
    assert _infer_cn_board("600900.SS") == "沪市主板"
    assert _infer_cn_board("999999.SS") == "A股"

    cn_cfg = MarketConfig.from_dict(
        json.loads((REPO_ROOT / "markets/cn/config.json").read_text(encoding="utf-8"))
    )
    adapter = CNMarketAdapter(cn_cfg)

    main_stock = StockSpec("600900.SS", "长江电力", "水电与公用红利", "defensive", {"lot_size": 100, "lot_size_verified": True, "board": "沪市主板"})
    meta_main = adapter.build_market_meta(main_stock, price_raw=28.5)
    assert meta_main == {
        "board": "沪市主板",
        "lot_size": 100,
        "lot_size_verified": True,
        "min_lot_cost": 2850.0,
    }

    # Non-positive / non-finite prices never produce negative or invalid min_lot_cost.
    assert adapter.build_market_meta(main_stock, price_raw=0.0)["min_lot_cost"] is None
    assert adapter.build_market_meta(main_stock, price_raw=-5.0)["min_lot_cost"] is None
    assert adapter.build_market_meta(main_stock, price_raw=float("nan"))["min_lot_cost"] is None
    assert adapter.build_market_meta(main_stock, price_raw=None)["min_lot_cost"] is None

    # Invalid/zero/bool lot_size falls back safely to board default.
    bad_lot_stock = StockSpec("688041.SS", "海光信息", "半导体设备与算力", "growth_cyclical", {"lot_size": 0})
    assert adapter.build_market_meta(bad_lot_stock, price_raw=100.0)["lot_size"] == 200
    bool_lot_stock = StockSpec("600900.SS", "长江电力", "水电与公用红利", "defensive", {"lot_size": True})
    assert adapter.build_market_meta(bool_lot_stock, price_raw=20.0)["lot_size"] == 100

    # STAR Market (688xxx) defaults to 200-share minimum lot even when lot_size omitted.
    star_stock = StockSpec("688041.SS", "海光信息", "半导体设备与算力", "growth_cyclical", {})
    meta_star = adapter.build_market_meta(star_stock, price_raw=120.0)
    assert meta_star["board"] == "科创板"
    assert meta_star["lot_size"] == 200
    assert meta_star["min_lot_cost"] == 24000.0

    # End-to-end offline scan for CN market covering both 100-share Main Board and 200-share STAR Market.
    repo = tmp_path / "cn_repo"
    (repo / "markets/cn").mkdir(parents=True)
    (repo / "state").mkdir(parents=True)
    (repo / "public/data").mkdir(parents=True)
    (repo / "markets/cn/config.json").write_text(
        (REPO_ROOT / "markets/cn/config.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "markets/cn/watchlist.json").write_text(
        json.dumps(
            {
                "benchmarks": [{"ticker": "510300.SS", "name": "沪深300 ETF"}],
                "stocks": [
                    {
                        "ticker": "600900.SS",
                        "name": "长江电力",
                        "sector": "水电与公用红利",
                        "risk_group": "defensive",
                        "board": "沪市主板",
                        "lot_size": 100,
                        "lot_size_verified": True,
                    },
                    {
                        "ticker": "688041.SS",
                        "name": "海光信息",
                        "sector": "半导体设备与算力",
                        "risk_group": "growth_cyclical",
                        "board": "科创板",
                        "lot_size": 200,
                        "lot_size_verified": True,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (repo / "state/cn_notify_state.json").write_text("{}", encoding="utf-8")

    dates = pd.bdate_range(end="2026-12-25", periods=220)
    bars = [
        {
            "Date": d.strftime("%Y-%m-%d"),
            "Open": round(25.0 + i * 0.02, 4),
            "High": round(25.2 + i * 0.02, 4),
            "Low": round(24.8 + i * 0.02, 4),
            "Close": round(25.1 + i * 0.02, 4),
            "Adj Close": round(25.1 + i * 0.02, 4),
            "Volume": 10_000_000,
        }
        for i, d in enumerate(dates)
    ]
    fixture_path = tmp_path / "cn_fixture.json"
    fixture_path.write_text(
        json.dumps(
            {
                "as_of_utc": "2026-12-25T08:00:00Z",
                "tickers": {
                    "510300.SS": {"bars": bars},
                    "600900.SS": {"bars": bars},
                    "688041.SS": {"bars": bars},
                },
            }
        ),
        encoding="utf-8",
    )

    rc = run_scan(
        market="cn",
        dry_run=True,
        force=False,
        offline_fixture=fixture_path,
        repo_root=repo,
    )
    assert rc == 0
    snap = json.loads((repo / "public/data/cn.json").read_text(encoding="utf-8"))
    assert snap["market"] == "CN"
    assert snap["currency"] == "CNY"
    assert snap["primary_benchmark"] == "510300.SS"
    assert len(snap["items"]) == 2
    by_tk = {it["ticker"]: it for it in snap["items"]}
    assert by_tk["600900.SS"]["market_meta"]["board"] == "沪市主板"
    assert by_tk["600900.SS"]["market_meta"]["lot_size"] == 100
    assert by_tk["688041.SS"]["market_meta"]["board"] == "科创板"
    assert by_tk["688041.SS"]["market_meta"]["lot_size"] == 200
    assert by_tk["688041.SS"]["market_meta"]["min_lot_cost"] == pytest.approx(
        round(by_tk["688041.SS"]["price_raw"] * 200, 2)
    )
    assert (repo / "public/data/charts/cn/600900.SS.json").exists()
    assert (repo / "public/data/charts/cn/688041.SS.json").exists()


def test_post_horizon_unlisted_holiday_preserves_clean_snapshot_without_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta
    from core.calendar_guard import get_exchange_calendar
    from core.signals import FLAG_DATA_STALE
    from markets.cn.adapter import CNMarketAdapter

    xshg_last = get_exchange_calendar("XSHG").last_session.date()
    holiday_weekday = xshg_last + timedelta(days=1)
    while holiday_weekday.weekday() >= 5:
        holiday_weekday += timedelta(days=1)

    repo = tmp_path / "cn_holiday_repo"
    (repo / "markets/cn").mkdir(parents=True)
    (repo / "state").mkdir(parents=True)
    (repo / "public/data").mkdir(parents=True)
    cn_cfg_dict = json.loads((REPO_ROOT / "markets/cn/config.json").read_text(encoding="utf-8"))
    cn_cfg = MarketConfig.from_dict(cn_cfg_dict)
    (repo / "markets/cn/config.json").write_text(json.dumps(cn_cfg_dict), encoding="utf-8")
    (repo / "markets/cn/watchlist.json").write_text(
        json.dumps(
            {
                "benchmarks": [{"ticker": "510300.SS", "name": "沪深300 ETF"}],
                "stocks": [
                    {
                        "ticker": "600900.SS",
                        "name": "长江电力",
                        "sector": "水电与公用红利",
                        "risk_group": "defensive",
                        "board": "沪市主板",
                        "lot_size": 100,
                        "lot_size_verified": True,
                    },
                    {
                        "ticker": "688041.SS",
                        "name": "海光信息",
                        "sector": "半导体设备与算力",
                        "risk_group": "growth_cyclical",
                        "board": "科创板",
                        "lot_size": 200,
                        "lot_size_verified": True,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (repo / "state/cn_notify_state.json").write_text("{}", encoding="utf-8")

    dates = pd.bdate_range(end=xshg_last.isoformat(), periods=220)
    full_df = pd.DataFrame(
        {
            "Open": 25.0 + np.arange(len(dates)) * 0.02,
            "High": 25.2 + np.arange(len(dates)) * 0.02,
            "Low": 24.8 + np.arange(len(dates)) * 0.02,
            "Close": 25.1 + np.arange(len(dates)) * 0.02,
            "Adj Close": 25.1 + np.arange(len(dates)) * 0.02,
            "Volume": np.full(len(dates), 10_000_000.0),
        },
        index=dates,
    )
    halted_df = full_df.iloc[:-4].copy()

    class _HolidayAdapter(CNMarketAdapter):
        def __init__(self, cfg: MarketConfig, halt_star: bool = False) -> None:
            super().__init__(cfg)
            self.halt_star = halt_star

        def fetch_histories(self, tickers: list[str]) -> dict[str, FetchedHistory]:
            out: dict[str, FetchedHistory] = {}
            for tk in tickers:
                df = halted_df.copy() if (self.halt_star and tk == "688041.SS") else full_df.copy()
                out[tk] = FetchedHistory(ticker=tk, df=df)
            return out

    dispatch_calls: list[int] = []
    monkeypatch.setattr(
        "scripts.scan.dispatch_notifications",
        lambda **_kw: dispatch_calls.append(1) or [],
    )
    for var in (
        "WECHAT_WORK_WEBHOOK_URL",
        "DINGTALK_WEBHOOK_URL",
        "DINGTALK_SECRET",
        "SERVERCHAN_SENDKEY",
        "BARK_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    # 1. Official run on cal.last_session produces a clean snapshot (as_of == xshg_last, zero DATA_STALE).
    last_day_utc = datetime(xshg_last.year, xshg_last.month, xshg_last.day, 7, 30, tzinfo=timezone.utc)
    rc_last = run_scan(
        market="cn",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=last_day_utc,
        adapter_override=_HolidayAdapter(cn_cfg),
    )
    assert rc_last == 0
    snap_path = repo / "public/data/cn.json"
    snap_before = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap_before["as_of"] == xshg_last.isoformat()
    assert all(FLAG_DATA_STALE not in it["flags"] for it in snap_before["items"])

    # 2. Scheduled run on the post-horizon weekday holiday (bars still end at xshg_last):
    #    must safe-skip with exit 0, preserve clean snapshot untouched, and send zero notifications.
    holiday_utc = datetime(
        holiday_weekday.year, holiday_weekday.month, holiday_weekday.day, 7, 30, tzinfo=timezone.utc
    )
    rc_hol = run_scan(
        market="cn",
        dry_run=False,
        force=False,
        repo_root=repo,
        now_utc=holiday_utc,
        adapter_override=_HolidayAdapter(cn_cfg),
    )
    assert rc_hol == 0
    snap_after = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap_after == snap_before
    assert dispatch_calls == []

    # 3. Bootstrap / dry-run on that same unlisted holiday with one genuinely halted stock:
    #    healthy stock (at xshg_last) gets NO DATA_STALE, while halted stock DOES get DATA_STALE.
    snap_path.unlink()
    rc_boot = run_scan(
        market="cn",
        dry_run=True,
        force=False,
        repo_root=repo,
        now_utc=holiday_utc,
        adapter_override=_HolidayAdapter(cn_cfg, halt_star=True),
    )
    assert rc_boot == 0
    snap_boot = json.loads(snap_path.read_text(encoding="utf-8"))
    by_tk = {it["ticker"]: it for it in snap_boot["items"]}
    assert FLAG_DATA_STALE not in by_tk["600900.SS"]["flags"]
    assert FLAG_DATA_STALE in by_tk["688041.SS"]["flags"]


def test_production_watchlists_integrity_and_zero_hk_cn_overlap() -> None:
    import re
    from markets.cn.adapter import _infer_cn_board

    valid_groups = {"defensive", "growth_cyclical"}
    us_re = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")
    hk_re = re.compile(r"^\d{4}\.HK$")
    cn_re = re.compile(r"^\d{6}\.(SS|SZ)$")
    suffix_strip_re = re.compile(r"(?:-[A-Z]+|股份公司[A-Z]?|有限公司|股份|控股|集团|公司)$")

    def _norm_company_name(name: str) -> str:
        cur = name.strip()
        while True:
            nxt = suffix_strip_re.sub("", cur).strip()
            if nxt == cur or not nxt:
                return cur
            cur = nxt

    by_market: dict[str, dict[str, object]] = {}
    for slug in ("us", "hk", "cn"):
        wl = json.loads((REPO_ROOT / f"markets/{slug}/watchlist.json").read_text(encoding="utf-8"))
        by_market[slug] = wl
        benchmarks = wl["benchmarks"]
        assert benchmarks, f"{slug} watchlist missing benchmarks"
        bench_tickers = [b["ticker"] for b in benchmarks]
        assert len(bench_tickers) == len(set(bench_tickers)), f"Duplicate benchmark in {slug}"
        for b in benchmarks:
            assert isinstance(b["name"], str) and b["name"].strip(), f"Empty benchmark name in {slug}"

        stocks = wl["stocks"]
        assert stocks, f"{slug} watchlist missing stocks"
        tickers = [s["ticker"] for s in stocks]
        assert len(tickers) == len(set(tickers)), f"Duplicate ticker in {slug} watchlist"
        assert not (set(tickers) & set(bench_tickers)), f"Benchmark overlaps stock list in {slug}"
        for s in stocks:
            assert s["risk_group"] in valid_groups, f"Invalid risk_group for {s['ticker']}"
            assert isinstance(s["sector"], str) and s["sector"].strip(), f"Empty sector for {s['ticker']}"
            assert isinstance(s["name"], str) and s["name"].strip(), f"Empty name for {s['ticker']}"

        # Verify committed charts directory has no missing or orphan chart files vs watchlist.
        charts_dir = REPO_ROOT / "public" / "data" / "charts" / slug
        if charts_dir.exists():
            chart_tickers = {p.stem for p in charts_dir.glob("*.json")}
            assert chart_tickers == set(tickers), (
                f"{slug} chart files out of sync with watchlist: "
                f"missing={sorted(set(tickers) - chart_tickers)}, "
                f"orphan={sorted(chart_tickers - set(tickers))}"
            )

    for s in by_market["us"]["stocks"]:
        assert us_re.match(s["ticker"]), f"Invalid US ticker format: {s['ticker']}"
        assert isinstance(s.get("adr"), bool), f"US stock {s['ticker']} missing boolean adr flag"

    for s in by_market["hk"]["stocks"]:
        assert hk_re.match(s["ticker"]), f"Invalid HK ticker format: {s['ticker']}"
        lot = s["lot_size"]
        assert isinstance(lot, int) and not isinstance(lot, bool) and lot > 0, (
            f"Invalid HK lot_size for {s['ticker']}: {lot!r}"
        )
        assert s["lot_size_verified"] is True

    for s in by_market["cn"]["stocks"]:
        tk = s["ticker"]
        assert cn_re.match(tk), f"Invalid CN ticker format: {tk}"
        code, exch = tk.split(".")
        if code.startswith(("60", "688")):
            assert exch == "SS", f"SSE code {tk} must end with .SS"
        elif code.startswith(("00", "30")):
            assert exch == "SZ", f"SZSE code {tk} must end with .SZ"
        expected_board = _infer_cn_board(tk)
        assert s["board"] == expected_board, f"Board mismatch for {tk}: {s['board']} != {expected_board}"
        lot = s["lot_size"]
        assert isinstance(lot, int) and not isinstance(lot, bool), f"Non-int lot_size for {tk}"
        expected_lot = 200 if code.startswith("688") else 100
        assert lot == expected_lot, f"Lot size mismatch for {tk}"
        assert s["lot_size_verified"] is True

    hk_norm = {_norm_company_name(s["name"]) for s in by_market["hk"]["stocks"]}
    cn_norm = {_norm_company_name(s["name"]) for s in by_market["cn"]["stocks"]}
    overlap = hk_norm & cn_norm
    assert not overlap, f"Unexpected HK/CN company overlap: {sorted(overlap)}"
