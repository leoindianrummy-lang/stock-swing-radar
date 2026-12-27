"""Tests for exchange calendar guard (DST, early-close, holidays) and notify cooldown."""

from __future__ import annotations

from datetime import datetime, timezone

from core.calendar_guard import (
    check_market_close_guard,
    get_exchange_calendar,
    latest_completed_session,
    trading_days_between,
)
from core.models import MarketConfig
from core.notify import evaluate_notifications, format_console_report
from core.signals import (
    STATE_LEFT_BUY,
    STATE_NEUTRAL,
    STATE_RIGHT_BUY,
    STATE_RISK_EXIT,
    STATE_TAKE_PROFIT,
)


def _cfg(market: str, currency: str, cal: str, tz: str) -> MarketConfig:
    return MarketConfig.from_dict(
        {
            "market": market,
            "currency": currency,
            "exchange_calendar": cal,
            "timezone": tz,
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
                "defensive": {
                    "dd_60_min": -12.0,
                    "dd_60_max": -6.0,
                    "rsi_left_buy_max": 38.0,
                    "rsi_take_profit": 70.0,
                    "bias_ma20_take_profit_pct": 8.0,
                    "ma60_touch_pct": 2.0,
                }
            },
        }
    )


def test_calendar_guard_handles_dst_winter_and_summer() -> None:
    us_cfg = _cfg("US", "USD", "XNYS", "America/New_York")

    # Winter EST (UTC-5): 2026-01-15 closes 16:00 EST = 21:00 UTC -> allowed at 21:25 UTC.
    before_winter = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 1, 15, 21, 15, tzinfo=timezone.utc), force=False
    )
    after_winter = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 1, 15, 21, 26, tzinfo=timezone.utc), force=False
    )
    assert before_winter.allowed is False
    assert after_winter.allowed is True

    # Summer EDT (UTC-4): 2026-07-15 closes 16:00 EDT = 20:00 UTC -> allowed at 20:25 UTC.
    before_summer = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 7, 15, 20, 10, tzinfo=timezone.utc), force=False
    )
    after_summer = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 7, 15, 20, 26, tzinfo=timezone.utc), force=False
    )
    assert before_summer.allowed is False
    assert after_summer.allowed is True


def test_calendar_guard_handles_early_close_holidays_and_force() -> None:
    us_cfg = _cfg("US", "USD", "XNYS", "America/New_York")
    hk_cfg = _cfg("HK", "HKD", "XHKG", "Asia/Hong_Kong")

    # US Black Friday 2026-11-27 closes early at 13:00 EST = 18:00 UTC.
    bf_before = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 11, 27, 18, 10, tzinfo=timezone.utc), force=False
    )
    bf_after = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 11, 27, 18, 26, tzinfo=timezone.utc), force=False
    )
    assert bf_before.allowed is False
    assert bf_after.allowed is True

    # US Thanksgiving holiday 2026-11-26 is not a trading day.
    holiday_blocked = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 11, 26, 22, 0, tzinfo=timezone.utc), force=False
    )
    holiday_forced = check_market_close_guard(
        us_cfg, now_utc=datetime(2026, 11, 26, 22, 0, tzinfo=timezone.utc), force=True
    )
    assert holiday_blocked.allowed is False
    assert holiday_forced.allowed is True

    # HK normal day 2026-12-23 closes 16:00 HKT = 08:00 UTC -> allowed at 08:25 UTC.
    hk_before = check_market_close_guard(
        hk_cfg, now_utc=datetime(2026, 12, 23, 8, 10, tzinfo=timezone.utc), force=False
    )
    hk_after = check_market_close_guard(
        hk_cfg, now_utc=datetime(2026, 12, 23, 8, 26, tzinfo=timezone.utc), force=False
    )
    assert hk_before.allowed is False
    assert hk_after.allowed is True

    # HK Christmas Eve 2026-12-24 closes early at 12:00 HKT = 04:00 UTC.
    hk_eve_before = check_market_close_guard(
        hk_cfg, now_utc=datetime(2026, 12, 24, 4, 10, tzinfo=timezone.utc), force=False
    )
    hk_eve_after = check_market_close_guard(
        hk_cfg, now_utc=datetime(2026, 12, 24, 4, 26, tzinfo=timezone.utc), force=False
    )
    assert hk_eve_before.allowed is False
    assert hk_eve_after.allowed is True


def test_notify_three_trading_day_cooldown_and_bypasses() -> None:
    us_cfg = _cfg("US", "USD", "XNYS", "America/New_York")

    # Day 1 (Mon 2026-12-14): first TAKE_PROFIT alert -> notify.
    d1_items = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_TAKE_PROFIT, "state_changed": True, "flags": []}
    ]
    dec1, state1 = evaluate_notifications(d1_items, "2026-12-14", {}, us_cfg)
    assert dec1[0].should_notify is True

    # Same day rerun -> deduplicated.
    dec_same, _ = evaluate_notifications(d1_items, "2026-12-14", state1, us_cfg)
    assert dec_same[0].should_notify is False
    assert dec_same[0].reason == "same_day_duplicate"

    # Day 2 (Tue 2026-12-15, 1 trading day elapsed): still TAKE_PROFIT -> cooled down.
    d2_tp = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_TAKE_PROFIT, "state_changed": False, "flags": []}
    ]
    dec2_tp, _ = evaluate_notifications(d2_tp, "2026-12-15", state1, us_cfg)
    assert dec2_tp[0].should_notify is False

    # Day 2: newly enters LEFT_BUY -> breaks cooldown!
    d2_left = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_LEFT_BUY, "state_changed": True, "flags": []}
    ]
    dec2_left, state2 = evaluate_notifications(d2_left, "2026-12-15", state1, us_cfg)
    assert dec2_left[0].should_notify is True
    assert dec2_left[0].bypassed_cooldown is True

    # Day 3 (Wed 2026-12-16): stays LEFT_BUY -> cooled down.
    d3_same_left = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_LEFT_BUY, "state_changed": False, "flags": []}
    ]
    dec3_same, _ = evaluate_notifications(d3_same_left, "2026-12-16", state2, us_cfg)
    assert dec3_same[0].should_notify is False

    # Day 3: transitions LEFT_BUY -> RIGHT_BUY -> breaks cooldown!
    d3_right = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_RIGHT_BUY, "state_changed": True, "flags": []}
    ]
    dec3_right, state3 = evaluate_notifications(d3_right, "2026-12-16", state2, us_cfg)
    assert dec3_right[0].should_notify is True
    assert dec3_right[0].bypassed_cooldown is True

    # Day 4 (Thu 2026-12-17): newly enters RISK_EXIT -> breaks cooldown!
    d4_exit = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_RISK_EXIT, "state_changed": True, "flags": []}
    ]
    dec4_exit, state4 = evaluate_notifications(d4_exit, "2026-12-17", state3, us_cfg)
    assert dec4_exit[0].should_notify is True
    assert dec4_exit[0].bypassed_cooldown is True

    # Day 5 (Fri 2026-12-18, 1 trading day after RISK_EXIT): sustained RISK_EXIT obeys cooldown.
    d5_sustained_exit = [
        {"ticker": "NVDA", "name": "英伟达", "state": STATE_RISK_EXIT, "state_changed": False, "flags": []}
    ]
    dec5, _ = evaluate_notifications(d5_sustained_exit, "2026-12-18", state4, us_cfg)
    assert dec5[0].should_notify is False

    # 3 trading days after Thu 2026-12-17 is Tue 2026-12-22 (Fri 18, Mon 21, Tue 22).
    assert trading_days_between("XNYS", "2026-12-17", "2026-12-22") == 3
    dec_after_3, _ = evaluate_notifications(d5_sustained_exit, "2026-12-22", state4, us_cfg)
    assert dec_after_3[0].should_notify is True

    # Report prefix dynamically uses config.market.
    report = format_console_report(
        snapshot={"as_of": "2026-12-22", "regime": "NORMAL", "benchmarks": [], "items": d5_sustained_exit},
        decisions=dec_after_3,
        config=us_cfg,
        dry_run=True,
    )
    assert report.startswith("[US] ")

    # Non-alert NEUTRAL state is never notified.
    dec_neutral, _ = evaluate_notifications(
        [{"ticker": "KO", "name": "可口可乐", "state": STATE_NEUTRAL, "state_changed": False, "flags": []}],
        "2026-12-22",
        {},
        us_cfg,
    )
    assert dec_neutral[0].should_notify is False


def test_calendar_guard_horizon_fallback_for_xshg_post_year_end() -> None:
    cn_cfg = _cfg("CN", "CNY", "XSHG", "Asia/Shanghai")
    cal = get_exchange_calendar("XSHG")
    # Pick first Monday strictly after cal.last_session (e.g. 2027-01-04 when last_session is 2026-12-31).
    from datetime import timedelta

    probe = cal.last_session.date() + timedelta(days=1)
    while probe.weekday() != 0:
        probe += timedelta(days=1)
    sat = probe - timedelta(days=2)

    # In-bounds session has horizon_fallback == False.
    in_bounds_dt = datetime(2026, 12, 25, 7, 30, tzinfo=timezone.utc)
    dec_in = check_market_close_guard(cn_cfg, now_utc=in_bounds_dt, force=False)
    assert dec_in.allowed is True
    assert dec_in.horizon_fallback is False

    # Weekend strictly after calendar horizon is rejected as non-trading day.
    wknd_dt = datetime(sat.year, sat.month, sat.day, 8, 0, tzinfo=timezone.utc)
    dec_wknd = check_market_close_guard(cn_cfg, now_utc=wknd_dt, force=False)
    assert dec_wknd.allowed is False
    assert dec_wknd.horizon_fallback is True
    assert "not a trading day" in dec_wknd.reason

    # Weekday before 15:00 + 25m CST (15:10 CST = 07:10 UTC) is blocked by buffer.
    pre_buf = datetime(probe.year, probe.month, probe.day, 7, 10, tzinfo=timezone.utc)
    dec_pre = check_market_close_guard(cn_cfg, now_utc=pre_buf, force=False)
    assert dec_pre.allowed is False
    assert dec_pre.horizon_fallback is True
    assert "calendar-horizon weekday fallback" in dec_pre.reason

    # Weekday after 15:25 CST (15:30 CST = 07:30 UTC) is allowed with expected_session == probe.
    post_buf = datetime(probe.year, probe.month, probe.day, 7, 30, tzinfo=timezone.utc)
    dec_post = check_market_close_guard(cn_cfg, now_utc=post_buf, force=False)
    assert dec_post.allowed is True
    assert dec_post.horizon_fallback is True
    assert dec_post.expected_session == probe
    assert "calendar-horizon weekday fallback" in dec_post.reason
    assert latest_completed_session("XSHG", now_utc=post_buf, timezone_name="Asia/Shanghai") == probe


def test_calendar_guard_post_horizon_modal_close_dst_and_busday_count() -> None:
    from datetime import date, timedelta
    from zoneinfo import ZoneInfo
    from core.calendar_guard import _infer_regular_close_hm

    # 1. Out-of-bounds trading_days_between must follow (start, end] semantics without off-by-one.
    xshg_end = get_exchange_calendar("XSHG").last_session.date()
    first_mon = xshg_end + timedelta(days=1)
    while first_mon.weekday() != 0:
        first_mon += timedelta(days=1)
    sat = first_mon - timedelta(days=2)
    fri = first_mon - timedelta(days=3)
    tue = first_mon + timedelta(days=1)
    assert trading_days_between("XSHG", sat, first_mon) == 1
    assert trading_days_between("XSHG", first_mon, sat) == -1
    assert trading_days_between("XSHG", fri, sat) == 0
    assert trading_days_between("XSHG", first_mon, tue) == 1

    # 2. XHKG modal close inference must pick regular 16:00 HKT even if last_session is a 12:00 half-day.
    hk_cal = get_exchange_calendar("XHKG")
    assert _infer_regular_close_hm(hk_cal, ZoneInfo("Asia/Hong_Kong")) == (16, 0)
    hk_cfg = _cfg("HK", "HKD", "XHKG", "Asia/Hong_Kong")
    hk_mon = hk_cal.last_session.date() + timedelta(days=1)
    while hk_mon.weekday() != 0:
        hk_mon += timedelta(days=1)
    # 12:30 HKT (04:30 UTC) would wrongly pass if half-day 12:00 were used; modal 16:00 blocks it.
    hk_midday = datetime(hk_mon.year, hk_mon.month, hk_mon.day, 4, 30, tzinfo=timezone.utc)
    assert check_market_close_guard(hk_cfg, now_utc=hk_midday, force=False).allowed is False
    # 16:30 HKT (08:30 UTC) clears 16:00 + 25m buffer.
    hk_post = datetime(hk_mon.year, hk_mon.month, hk_mon.day, 8, 30, tzinfo=timezone.utc)
    dec_hk = check_market_close_guard(hk_cfg, now_utc=hk_post, force=False)
    assert dec_hk.allowed is True
    assert dec_hk.horizon_fallback is True

    # 3. XNYS post-horizon fallback respects both winter EST (UTC-5) and summer EDT (UTC-4).
    us_cfg = _cfg("US", "USD", "XNYS", "America/New_York")
    us_end_year = get_exchange_calendar("XNYS").last_session.date().year
    # Pick a winter Monday (Jan) and a summer Monday (Jul) strictly after XNYS horizon.
    winter_mon = date(us_end_year + 1, 1, 10)
    while winter_mon.weekday() != 0:
        winter_mon += timedelta(days=1)
    summer_mon = date(us_end_year + 1, 7, 10)
    while summer_mon.weekday() != 0:
        summer_mon += timedelta(days=1)
    # Winter EST: 16:00 EST = 21:00 UTC -> 21:20 UTC blocked, 21:30 UTC allowed.
    assert check_market_close_guard(
        us_cfg, now_utc=datetime(winter_mon.year, winter_mon.month, winter_mon.day, 21, 20, tzinfo=timezone.utc), force=False
    ).allowed is False
    assert check_market_close_guard(
        us_cfg, now_utc=datetime(winter_mon.year, winter_mon.month, winter_mon.day, 21, 30, tzinfo=timezone.utc), force=False
    ).allowed is True
    # Summer EDT: 16:00 EDT = 20:00 UTC -> 20:20 UTC blocked, 20:30 UTC allowed.
    assert check_market_close_guard(
        us_cfg, now_utc=datetime(summer_mon.year, summer_mon.month, summer_mon.day, 20, 20, tzinfo=timezone.utc), force=False
    ).allowed is False
    assert check_market_close_guard(
        us_cfg, now_utc=datetime(summer_mon.year, summer_mon.month, summer_mon.day, 20, 30, tzinfo=timezone.utc), force=False
    ).allowed is True
