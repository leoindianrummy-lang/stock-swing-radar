"""Exchange-calendar trading day and post-close buffer guard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from core.models import MarketConfig


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    reason: str
    market_date: date
    expected_session: date | None
    session_close_utc: datetime | None
    allowed_after_utc: datetime | None
    forced: bool = False


@lru_cache(maxsize=16)
def get_exchange_calendar(calendar_name: str) -> xcals.ExchangeCalendar:
    return xcals.get_calendar(calendar_name)


def _to_date(value: date | datetime | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def latest_completed_session(
    calendar_name: str,
    now_utc: datetime | None = None,
) -> date | None:
    """Return the most recent exchange session whose official close is <= now_utc."""
    now = _ensure_utc(now_utc)
    cal = get_exchange_calendar(calendar_name)
    now_ts = pd.Timestamp(now)

    first_close = cal.session_close(cal.first_session)
    if now_ts < first_close:
        return None

    # Search recent sessions ending on or before today UTC + 1 day (covers UTC+ markets).
    upper_label = min(
        pd.Timestamp((now + timedelta(days=1)).date()),
        cal.last_session,
    )
    lower_label = max(
        upper_label - pd.Timedelta(days=30),
        cal.first_session,
    )
    if lower_label > upper_label:
        return cal.last_session.date()

    sessions = cal.sessions_in_range(lower_label, upper_label)
    for session in reversed(sessions):
        close_ts = cal.session_close(session)
        if close_ts <= now_ts:
            return session.date()

    # Fallback if 30-day window didn't find one (unlikely).
    prev = cal.date_to_session(lower_label, direction="previous")
    return prev.date()


def check_market_close_guard(
    config: MarketConfig,
    now_utc: datetime | None = None,
    force: bool = False,
) -> GuardDecision:
    """Verify whether the current time has cleared today's trading session close + buffer.

    Automatically handles DST transitions, exchange holidays, and early-close half-days
    via exchange_calendars.
    """
    now = _ensure_utc(now_utc)
    tz = ZoneInfo(config.timezone)
    local_now = now.astimezone(tz)
    market_date = local_now.date()

    cal = get_exchange_calendar(config.exchange_calendar)
    session_label = pd.Timestamp(market_date)
    in_bounds = cal.first_session <= session_label <= cal.last_session

    if not in_bounds:
        fallback_expected = latest_completed_session(config.exchange_calendar, now)
        if force:
            return GuardDecision(
                allowed=True,
                reason=(
                    f"--force enabled; date {market_date} is outside "
                    f"{config.exchange_calendar} calendar bounds"
                ),
                market_date=market_date,
                expected_session=fallback_expected,
                session_close_utc=None,
                allowed_after_utc=None,
                forced=True,
            )
        return GuardDecision(
            allowed=False,
            reason=(
                f"Date {market_date} is outside {config.exchange_calendar} calendar bounds "
                f"({cal.first_session.date()}..{cal.last_session.date()})"
            ),
            market_date=market_date,
            expected_session=fallback_expected,
            session_close_utc=None,
            allowed_after_utc=None,
            forced=False,
        )

    is_trading_day = bool(cal.is_session(session_label))
    if not is_trading_day:
        expected = latest_completed_session(config.exchange_calendar, now)
        if force:
            return GuardDecision(
                allowed=True,
                reason=(
                    f"--force enabled; bypassing non-trading day {market_date} "
                    f"({config.exchange_calendar})"
                ),
                market_date=market_date,
                expected_session=expected,
                session_close_utc=None,
                allowed_after_utc=None,
                forced=True,
            )
        return GuardDecision(
            allowed=False,
            reason=(
                f"{market_date} is not a trading day for {config.exchange_calendar}; "
                "skipping snapshot write"
            ),
            market_date=market_date,
            expected_session=expected,
            session_close_utc=None,
            allowed_after_utc=None,
            forced=False,
        )

    session_close_utc = cal.session_close(session_label).to_pydatetime().astimezone(timezone.utc)
    allowed_after_utc = session_close_utc + timedelta(minutes=config.close_buffer_minutes)
    close_local_str = session_close_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    allowed_local_str = allowed_after_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
    now_local_str = local_now.strftime("%Y-%m-%d %H:%M %Z")

    if now >= allowed_after_utc:
        return GuardDecision(
            allowed=True,
            reason=(
                f"Session {market_date} closed at {close_local_str}; "
                f"buffer cleared at {allowed_local_str} (now {now_local_str})"
            ),
            market_date=market_date,
            expected_session=market_date,
            session_close_utc=session_close_utc,
            allowed_after_utc=allowed_after_utc,
            forced=force,
        )

    expected = (
        market_date
        if now >= session_close_utc
        else latest_completed_session(config.exchange_calendar, now)
    )
    if force:
        return GuardDecision(
            allowed=True,
            reason=(
                f"--force enabled; bypassing close buffer for {market_date} "
                f"(close {close_local_str}, allowed after {allowed_local_str}, now {now_local_str})"
            ),
            market_date=market_date,
            expected_session=expected,
            session_close_utc=session_close_utc,
            allowed_after_utc=allowed_after_utc,
            forced=True,
        )

    return GuardDecision(
        allowed=False,
        reason=(
            f"Session {market_date} not ready: official close {close_local_str}, "
            f"buffer ({config.close_buffer_minutes}m) clears at {allowed_local_str}, "
            f"current time {now_local_str}"
        ),
        market_date=market_date,
        expected_session=expected,
        session_close_utc=session_close_utc,
        allowed_after_utc=allowed_after_utc,
        forced=False,
    )


def trading_days_between(
    calendar_name: str,
    start_date: date | datetime | str,
    end_date: date | datetime | str,
) -> int:
    """Count exchange trading sessions strictly after start_date up to and including end_date.

    Returns 0 when start_date == end_date, positive when end_date > start_date,
    and negative when end_date < start_date. Falls back to weekday business-day counts
    when dates fall outside the exchange_calendars supported window.
    """
    d_start = _to_date(start_date)
    d_end = _to_date(end_date)
    if d_start == d_end:
        return 0

    sign = 1
    if d_end < d_start:
        d_start, d_end = d_end, d_start
        sign = -1

    cal = get_exchange_calendar(calendar_name)
    range_start = pd.Timestamp(d_start + timedelta(days=1))
    range_end = pd.Timestamp(d_end)

    if range_start < cal.first_session or range_end > cal.last_session:
        # Safe out-of-bounds fallback to Mon-Fri business days.
        count = int(np.busday_count(d_start.isoformat(), d_end.isoformat()))
        return sign * count

    if range_start > range_end:
        return 0

    sessions = cal.sessions_in_range(range_start, range_end)
    return sign * len(sessions)
