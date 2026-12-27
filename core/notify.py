"""Console notification preview, trading-day cooldown, and webhook delivery channels."""

from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlencode
from urllib.request import Request, urlopen

from core.calendar_guard import trading_days_between
from core.models import MarketConfig
from core.signals import (
    FLAG_DATA_STALE,
    FLAG_EARNINGS_SOON,
    FLAG_FETCH_FAILED,
    FLAG_MARKET_WEAK,
    FLAG_OVERBOUGHT_RUN,
    FLAG_PULLBACK_READY,
    FLAG_WEEKLY_UPTREND,
    STATE_LEFT_BUY,
    STATE_RIGHT_BUY,
    STATE_RISK_EXIT,
    STATE_TAKE_PROFIT,
    STATE_WATCH_PULLBACK,
    SUBTYPE_TREND_PULLBACK,
)

logger = logging.getLogger(__name__)

_STATE_LABELS: dict[str, str] = {
    STATE_RISK_EXIT: "风控离场",
    STATE_RIGHT_BUY: "右侧买点",
    STATE_LEFT_BUY: "左侧买点",
    STATE_TAKE_PROFIT: "止盈区",
    STATE_WATCH_PULLBACK: "回调观察",
}

_STATE_PRIORITY: dict[str, int] = {
    STATE_RISK_EXIT: 0,
    STATE_RIGHT_BUY: 1,
    STATE_LEFT_BUY: 2,
    STATE_TAKE_PROFIT: 3,
    STATE_WATCH_PULLBACK: 4,
}

_REGIME_LABELS: dict[str, str] = {
    "NORMAL": "正常",
    "CAUTION": "谨慎",
    "RISK_OFF": "偏弱",
    "UNKNOWN": "未知",
}

_FLAG_LABELS: dict[str, str] = {
    FLAG_PULLBACK_READY: "企稳待启动",
    FLAG_OVERBOUGHT_RUN: "高位强势·盯止盈线",
    FLAG_WEEKLY_UPTREND: "周线多头",
    FLAG_MARKET_WEAK: "大盘偏弱",
    FLAG_EARNINGS_SOON: "财报临近",
    FLAG_DATA_STALE: "数据滞后",
    FLAG_FETCH_FAILED: "抓取失败",
}

_SECTOR_TIER_SHORT: dict[str, str] = {
    "STRONG": "强",
    "NEUTRAL": "中",
    "WEAK": "弱",
}

_SERVERCHAN3_RE = re.compile(r"^sctp(\d+)t", re.IGNORECASE)
_WECHAT_WORK_MAX_BYTES = 4096
_WECHAT_WORK_SAFE_CHUNK_BYTES = 3950
_DINGTALK_MAX_BYTES = 20000
_DINGTALK_SAFE_CHUNK_BYTES = 18000


@dataclass(frozen=True)
class NotificationDecision:
    ticker: str
    name: str
    state: str
    should_notify: bool
    reason: str
    bypassed_cooldown: bool = False


@dataclass(frozen=True)
class DeliveryResult:
    channel: str
    success: bool
    detail: str


HttpPostFn = Callable[[str, dict[str, Any], float], tuple[int, str]]


def _default_http_post_json(
    url: str,
    payload: dict[str, Any],
    timeout: float = 10.0,
) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            text = resp.read().decode("utf-8", errors="replace")
            return int(status), text
    except HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        return int(exc.code), err_body
    except URLError as exc:
        raise RuntimeError(f"network error: {exc.reason}") from exc


def evaluate_notifications(
    items: list[dict[str, Any]],
    as_of: str,
    notify_state: dict[str, Any],
    config: MarketConfig,
) -> tuple[list[NotificationDecision], dict[str, Any]]:
    """Determine which tickers should be alerted given trading-day cooldown state.

    Rules:
    - Only states listed in config.notify_states trigger alerts (skipping FETCH_FAILED).
    - Exact same-day same-state repeats are always deduplicated.
    - Within config.notify_cooldown_trading_days trading days:
      * Newly entering RISK_EXIT (or switching to RISK_EXIT from another notified state)
        breaks cooldown; sustained multi-day RISK_EXIT obeys cooldown to avoid daily spam.
      * Newly entering LEFT_BUY or RIGHT_BUY (state_changed is True or switching from a
        different notified state) breaks cooldown.
    - Returns (decisions, updated_state_copy) without mutating notify_state.
    """
    updated_state: dict[str, Any] = deepcopy(notify_state) if notify_state else {}
    decisions: list[NotificationDecision] = []
    alert_states = set(config.notify_states)
    cooldown_days = config.notify_cooldown_trading_days

    for item in items:
        ticker = str(item["ticker"])
        name = str(item.get("name", ticker))
        state = str(item.get("state", ""))
        flags = set(item.get("flags") or [])
        state_changed = bool(item.get("state_changed", False))

        if FLAG_FETCH_FAILED in flags:
            decisions.append(
                NotificationDecision(
                    ticker=ticker,
                    name=name,
                    state=state,
                    should_notify=False,
                    reason="fetch_failed_skipped",
                )
            )
            continue

        prev_record = updated_state.get(ticker, {})
        last_notified_date = prev_record.get("last_notified_date")
        last_notified_state = prev_record.get("last_notified_state")

        if state not in alert_states:
            updated_state[ticker] = {
                **prev_record,
                "last_seen_date": as_of,
                "last_seen_state": state,
            }
            decisions.append(
                NotificationDecision(
                    ticker=ticker,
                    name=name,
                    state=state,
                    should_notify=False,
                    reason="non_alert_state",
                )
            )
            continue

        should_notify = False
        bypassed = False
        decision_reason = ""

        if last_notified_date == as_of and last_notified_state == state:
            should_notify = False
            decision_reason = "same_day_duplicate"
        elif last_notified_date:
            elapsed = trading_days_between(
                config.exchange_calendar, last_notified_date, as_of
            )
            if elapsed < cooldown_days:
                if state == STATE_RISK_EXIT and (
                    state_changed or last_notified_state != STATE_RISK_EXIT
                ):
                    should_notify = True
                    bypassed = True
                    decision_reason = "risk_exit_bypass_cooldown"
                elif state in (STATE_LEFT_BUY, STATE_RIGHT_BUY) and (
                    state_changed or last_notified_state != state
                ):
                    should_notify = True
                    bypassed = True
                    decision_reason = "new_buy_entry_bypass_cooldown"
                else:
                    should_notify = False
                    decision_reason = (
                        f"cooldown_active ({elapsed}/{cooldown_days} trading days)"
                    )
            else:
                should_notify = True
                decision_reason = f"cooldown_expired ({elapsed} trading days)"
        else:
            should_notify = True
            decision_reason = "first_alert"

        new_record = {
            **prev_record,
            "last_seen_date": as_of,
            "last_seen_state": state,
        }
        if should_notify:
            new_record["last_notified_date"] = as_of
            new_record["last_notified_state"] = state
        updated_state[ticker] = new_record

        decisions.append(
            NotificationDecision(
                ticker=ticker,
                name=name,
                state=state,
                should_notify=should_notify,
                reason=decision_reason,
                bypassed_cooldown=bypassed,
            )
        )

    return decisions, updated_state


def _build_dashboard_link(base_url: str | None, config: MarketConfig) -> str | None:
    if not base_url or not base_url.strip():
        return None
    cleaned = base_url.strip()
    sep = "&" if "?" in cleaned else "?"
    return f"{cleaned}{sep}{urlencode({'market': config.market_slug})}"


def _to_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _build_sector_rank_map(snapshot: dict[str, Any]) -> dict[str, tuple[int, int, str]]:
    """Map sector name -> (1-based rank, total sectors, short strength tier label)."""
    summary = snapshot.get("sector_summary") or []
    if not isinstance(summary, list) or not summary:
        return {}
    valid_rows = [
        row for row in summary if isinstance(row, dict) and str(row.get("sector") or "").strip()
    ]
    total = len(valid_rows)
    rank_map: dict[str, tuple[int, int, str]] = {}
    for idx, row in enumerate(valid_rows, start=1):
        tier_label = _SECTOR_TIER_SHORT.get(str(row.get("strength_tier") or ""), "")
        rank_map[str(row["sector"])] = (idx, total, tier_label)
    return rank_map


def _is_weekly_buy_resonance(state: str, item: dict[str, Any]) -> bool:
    return state in (STATE_RIGHT_BUY, STATE_LEFT_BUY) and FLAG_WEEKLY_UPTREND in (
        item.get("flags") or []
    )


def _decision_sort_key(
    decision: NotificationDecision,
    item_map: dict[str, dict[str, Any]],
) -> tuple[int, int, float, str]:
    """Order alerts by state urgency, promoting weekly-uptrend buy resonance & stronger RS20."""
    item = item_map.get(decision.ticker, {})
    prio = _STATE_PRIORITY.get(decision.state, 99)
    resonance_rank = 0 if _is_weekly_buy_resonance(decision.state, item) else 1
    rs20 = _to_finite_float((item.get("metrics") or {}).get("rs_20_pct"))
    rs_sort = -rs20 if rs20 is not None else 1e9
    return (prio, resonance_rank, rs_sort, decision.ticker)


def _format_rs_and_sector_tag(
    item: dict[str, Any],
    sector_rank_map: dict[str, tuple[int, int, str]],
) -> str:
    parts: list[str] = []
    rs20 = _to_finite_float((item.get("metrics") or {}).get("rs_20_pct"))
    if rs20 is not None:
        r = round(rs20, 1)
        if r == 0.0:
            r = 0.0
        parts.append(f"RS20 {r:+.1f}%")
    sec = item.get("sector")
    if sec and sec in sector_rank_map:
        rank, total, tier_cn = sector_rank_map[str(sec)]
        tier_sfx = f"·{tier_cn}" if tier_cn else ""
        parts.append(f"板块第{rank}/{total}{tier_sfx}")
    return " · ".join(parts)


def format_markdown_alert(
    snapshot: dict[str, Any],
    decisions: list[NotificationDecision],
    config: MarketConfig,
    dashboard_url: str | None = None,
) -> tuple[str, str]:
    """Build a concise (title, markdown_body) alert suitable for WeChat Work, DingTalk & ServerChan."""
    as_of = str(snapshot.get("as_of") or "N/A")
    regime = str(snapshot.get("regime") or "UNKNOWN")
    regime_cn = _REGIME_LABELS.get(regime, regime)
    currency = config.currency
    item_map = {item["ticker"]: item for item in snapshot.get("items") or []}
    sector_rank_map = _build_sector_rank_map(snapshot)

    to_notify = sorted(
        [d for d in decisions if d.should_notify],
        key=lambda d: _decision_sort_key(d, item_map),
    )

    if to_notify:
        title = f"[{config.market}] {len(to_notify)}个波段信号 | 大盘:{regime_cn} | {as_of}"
    else:
        title = f"[{config.market}] 今日无新增信号 | 大盘:{regime_cn} | {as_of}"

    lines: list[str] = [
        f"### [{config.market}] 波段回调扫描提醒 ({as_of})",
        f"- **大盘环境**: `{regime}` ({regime_cn})",
    ]

    benchmarks = snapshot.get("benchmarks") or []
    if benchmarks:
        b_parts: list[str] = []
        for b in benchmarks:
            if b.get("fetch_failed"):
                b_parts.append(f"{b['ticker']} 抓取失败")
            else:
                chg = b.get("daily_change_pct")
                chg_s = f"{chg:+.2f}%" if chg is not None else "N/A"
                rel = "低于MA60" if b.get("below_ma60") else "站上MA60"
                b_parts.append(f"{b['ticker']} {b.get('price_raw')} ({chg_s}, {rel})")
        lines.append("- **基准指数**: " + " / ".join(b_parts))

    lines.append("")
    if not to_notify:
        lines.append("今日无新触发的买卖点或风控离场信号。")
    else:
        for d in to_notify:
            item = item_map.get(d.ticker, {})
            st_cn = (
                "右侧顺势回踩"
                if (d.state == STATE_RIGHT_BUY and item.get("signal_subtype") == SUBTYPE_TREND_PULLBACK)
                else _STATE_LABELS.get(d.state, d.state)
            )
            chg = item.get("daily_change_pct")
            chg_s = f"{chg:+.2f}%" if chg is not None else "N/A"
            price = item.get("price_raw")
            resonance_tag = " [日周共振]" if _is_weekly_buy_resonance(d.state, item) else ""
            bypass_tag = " [突破冷却]" if d.bypassed_cooldown else ""

            rs_sec = _format_rs_and_sector_tag(item, sector_rank_map)
            rs_sec_str = f" | {rs_sec}" if rs_sec else ""

            flags_cn = [
                _FLAG_LABELS.get(f, f)
                for f in (item.get("flags") or [])
                if f != FLAG_FETCH_FAILED
            ]
            flag_str = f" | 标签: {', '.join(flags_cn)}" if flags_cn else ""

            meta = item.get("market_meta") or {}
            extra_parts: list[str] = []
            if meta.get("min_lot_cost") is not None:
                extra_parts.append(f"一手约 {currency} {meta['min_lot_cost']:,.0f}")
            if meta.get("earnings_date"):
                extra_parts.append(f"财报 {meta['earnings_date']}")
            extra_str = f" | {' · '.join(extra_parts)}" if extra_parts else ""

            lines.append(
                f"**[{st_cn}] {d.ticker} {d.name}**{resonance_tag}{bypass_tag} — "
                f"`{price} {currency}` ({chg_s}){rs_sec_str}{flag_str}{extra_str}"
            )
            for reason in (item.get("reasons") or [])[:2]:
                lines.append(f"> {reason}")

    watch_items = sorted(
        [
            item
            for item in snapshot.get("items") or []
            if item.get("state") == STATE_WATCH_PULLBACK
            and FLAG_FETCH_FAILED not in (item.get("flags") or [])
        ],
        key=lambda it: (
            0 if FLAG_PULLBACK_READY in (it.get("flags") or []) else 1,
            str(it.get("ticker") or ""),
        ),
    )
    if watch_items:
        ready_cnt = sum(1 for it in watch_items if FLAG_PULLBACK_READY in (it.get("flags") or []))
        watch_str = "、".join(
            f"{'⚡' if FLAG_PULLBACK_READY in (it.get('flags') or []) else ''}{it['ticker']}({it['name']})"
            for it in watch_items[:6]
        )
        ready_suffix = f" · 含⚡企稳待启动 {ready_cnt}" if ready_cnt > 0 else ""
        lines.append("")
        lines.append(f"**回调观察 ({len(watch_items)}{ready_suffix})**: {watch_str}")

    link = _build_dashboard_link(dashboard_url, config)
    if link:
        lines.append("")
        lines.append(f"[打开交互式 K 线看板]({link})")

    return title, "\n".join(lines)


def format_plain_alert(
    snapshot: dict[str, Any],
    decisions: list[NotificationDecision],
    config: MarketConfig,
) -> tuple[str, str]:
    """Build concise plain-text (title, body) suitable for mobile push (e.g. Bark)."""
    as_of = str(snapshot.get("as_of") or "N/A")
    regime = str(snapshot.get("regime") or "UNKNOWN")
    regime_cn = _REGIME_LABELS.get(regime, regime)
    item_map = {item["ticker"]: item for item in snapshot.get("items") or []}
    sector_rank_map = _build_sector_rank_map(snapshot)

    to_notify = sorted(
        [d for d in decisions if d.should_notify],
        key=lambda d: _decision_sort_key(d, item_map),
    )

    if to_notify:
        title = f"[{config.market}] {len(to_notify)}个波段信号 (大盘{regime_cn})"
    else:
        title = f"[{config.market}] 今日无新增信号 ({as_of})"

    if not to_notify:
        return title, f"{as_of} 大盘{regime_cn}，无新触发买卖点或风控提醒。"

    lines: list[str] = []
    for d in to_notify:
        item = item_map.get(d.ticker, {})
        st_cn = (
            "右侧顺势回踩"
            if (d.state == STATE_RIGHT_BUY and item.get("signal_subtype") == SUBTYPE_TREND_PULLBACK)
            else _STATE_LABELS.get(d.state, d.state)
        )
        chg = item.get("daily_change_pct")
        chg_s = f"{chg:+.2f}%" if chg is not None else "N/A"
        resonance_tag = "[日周共振]" if _is_weekly_buy_resonance(d.state, item) else ""
        rs_sec = _format_rs_and_sector_tag(item, sector_rank_map)
        rs_sfx = f" {rs_sec}" if rs_sec else ""
        lines.append(
            f"[{st_cn}]{resonance_tag} {d.ticker} {d.name} {item.get('price_raw')} ({chg_s}){rs_sfx}"
        )
    return title, "\n".join(lines)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "…"
    suffix_bytes = suffix.encode("utf-8")
    if max_bytes < len(suffix_bytes):
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    budget = max_bytes - len(suffix_bytes)
    cut = encoded[:budget].decode("utf-8", errors="ignore")
    return cut + suffix


def _split_utf8_markdown(
    markdown_body: str,
    max_bytes: int,
    safe_chunk_bytes: int | None = None,
) -> list[str]:
    """Split markdown into UTF-8 byte-bounded chunks strictly within max_bytes."""
    if max_bytes <= 0:
        return [""]
    if len(markdown_body.encode("utf-8")) <= max_bytes:
        return [markdown_body]

    lines = markdown_body.splitlines()
    title_line = lines[0] if lines and lines[0].startswith("### ") else ""
    body_lines = lines[1:] if title_line else lines

    # Group each alert line with its immediately following "> reason" lines.
    blocks: list[str] = []
    for line in body_lines:
        if line.startswith("> ") and blocks:
            blocks[-1] = blocks[-1] + "\n" + line
        else:
            blocks.append(line)

    # Reserve room for a continuation header like "### ... (99/99)\n"
    cap = safe_chunk_bytes if safe_chunk_bytes is not None else max_bytes
    safe_limit = min(max_bytes, cap)
    header_reserve = (
        len(f"{title_line} (99/99)\n".encode("utf-8"))
        if title_line
        else len("(99/99)\n".encode("utf-8"))
    )
    if header_reserve >= safe_limit:
        # Extremely small max_bytes: drop repeating title prefix so body content still fits cleanly.
        title_line = ""
        body_lines = lines
        blocks = list(lines)
        header_reserve = len("(99/99)\n".encode("utf-8"))
    content_budget = max(1, safe_limit - header_reserve)

    raw_chunks: list[list[str]] = []
    current: list[str] = []
    current_bytes = 0

    for block in blocks:
        block_bytes = len(block.encode("utf-8"))
        if block_bytes > content_budget:
            if current:
                raw_chunks.append(current)
                current = []
                current_bytes = 0
            # Split oversized block line-by-line, truncating any single mega-line safely.
            for subline in block.splitlines():
                safe_line = _truncate_utf8(subline, content_budget)
                sl_bytes = len(safe_line.encode("utf-8"))
                add_bytes = sl_bytes + (1 if current else 0)
                if current and current_bytes + add_bytes > content_budget:
                    raw_chunks.append(current)
                    current = [safe_line]
                    current_bytes = sl_bytes
                else:
                    current.append(safe_line)
                    current_bytes += add_bytes
            continue

        add_bytes = block_bytes + (1 if current else 0)
        if current and current_bytes + add_bytes > content_budget:
            raw_chunks.append(current)
            current = [block]
            current_bytes = block_bytes
        else:
            current.append(block)
            current_bytes += add_bytes

    if current:
        raw_chunks.append(current)

    total = len(raw_chunks)
    final_chunks: list[str] = []
    for idx, chunk_blocks in enumerate(raw_chunks, start=1):
        body = "\n".join(chunk_blocks).strip("\n")
        if title_line:
            header = f"{title_line} ({idx}/{total})" if total > 1 else title_line
            composed = f"{header}\n{body}" if body else header
        elif total > 1:
            composed = f"({idx}/{total})\n{body}"
        else:
            composed = body
        if len(composed.encode("utf-8")) > max_bytes:
            composed = _truncate_utf8(composed, max_bytes)
        final_chunks.append(composed)

    return final_chunks


def split_wechat_work_markdown(
    markdown_body: str,
    max_bytes: int = _WECHAT_WORK_MAX_BYTES,
) -> list[str]:
    """Split markdown into UTF-8 byte-bounded chunks strictly within max_bytes (4096B for WeChat Work)."""
    return _split_utf8_markdown(
        markdown_body,
        max_bytes=max_bytes,
        safe_chunk_bytes=min(max_bytes, _WECHAT_WORK_SAFE_CHUNK_BYTES),
    )


def _format_dingtalk_markdown(markdown_body: str) -> str:
    """Adjust line breaks so DingTalk mobile/desktop clients render blockquotes and items cleanly."""
    src_lines = markdown_body.splitlines()
    out: list[str] = []
    for idx, line in enumerate(src_lines):
        if (
            out
            and out[-1].startswith("> ")
            and line.strip() != ""
            and not line.startswith("> ")
        ):
            # Insert a blank line to close the preceding blockquote cleanly in DingTalk.
            out.append("")
        elif (
            out
            and out[-1].startswith("**[")
            and line.startswith("**[")
        ):
            out.append("")

        next_line = src_lines[idx + 1] if idx + 1 < len(src_lines) else ""
        if line.startswith("> ") and next_line.startswith("> "):
            out.append(line + "  ")
        else:
            out.append(line)
    return "\n".join(out)


def sign_dingtalk_webhook(
    webhook_url: str,
    secret: str | None,
    timestamp_ms: int | None = None,
) -> str:
    """Append DingTalk HMAC-SHA256 timestamp and sign query params when secret is provided."""
    base = webhook_url.strip()
    sec = (secret or "").strip()
    if not sec:
        return base
    ts = str(int(time.time() * 1000) if timestamp_ms is None else int(timestamp_ms))
    string_to_sign = f"{ts}\n{sec}"
    digest = hmac.new(
        sec.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    sign = quote_plus(base64.b64encode(digest).decode("utf-8"))
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}timestamp={ts}&sign={sign}"


def has_configured_channels(env: Mapping[str, str] | None = None) -> bool:
    """Return True if at least one external push channel env var is configured."""
    source_env = env if env is not None else os.environ
    return any(
        (source_env.get(key) or "").strip()
        for key in (
            "WECHAT_WORK_WEBHOOK_URL",
            "DINGTALK_WEBHOOK_URL",
            "SERVERCHAN_SENDKEY",
            "BARK_URL",
        )
    )


def _is_exact_int(val: Any, expected: int) -> bool:
    return not isinstance(val, bool) and val == expected


def send_wechat_work(
    webhook_url: str,
    markdown_body: str,
    timeout: float = 10.0,
    http_post: HttpPostFn = _default_http_post_json,
) -> DeliveryResult:
    """Send markdown alert to WeChat Work webhook with 4096B chunking (at-least-once on partial failure)."""
    chunks = split_wechat_work_markdown(markdown_body, max_bytes=_WECHAT_WORK_MAX_BYTES)
    total = len(chunks)
    last_status = 200
    try:
        for idx, chunk in enumerate(chunks, start=1):
            payload = {
                "msgtype": "markdown",
                "markdown": {"content": chunk},
            }
            status, resp_text = http_post(webhook_url, payload, timeout)
            last_status = status
            if status < 200 or status >= 300:
                return DeliveryResult(
                    "wechat_work",
                    False,
                    f"chunk {idx}/{total} HTTP {status}: {resp_text[:160]}",
                )
            try:
                data = json.loads(resp_text)
            except json.JSONDecodeError:
                return DeliveryResult(
                    "wechat_work",
                    False,
                    f"chunk {idx}/{total} HTTP {status} invalid JSON response: {resp_text[:160]}",
                )
            if not isinstance(data, dict):
                return DeliveryResult(
                    "wechat_work",
                    False,
                    f"chunk {idx}/{total} HTTP {status} unexpected JSON type",
                )
            if "errcode" not in data or not _is_exact_int(data.get("errcode"), 0):
                return DeliveryResult(
                    "wechat_work",
                    False,
                    f"chunk {idx}/{total} errcode={data.get('errcode')} errmsg={data.get('errmsg')}",
                )
        detail = f"HTTP {last_status} ({total} chunks)" if total > 1 else f"HTTP {last_status}"
        return DeliveryResult("wechat_work", True, detail)
    except Exception as exc:
        return DeliveryResult("wechat_work", False, str(exc))


def send_dingtalk(
    webhook_url: str,
    title: str,
    markdown_body: str,
    *,
    secret: str | None = None,
    timeout: float = 10.0,
    http_post: HttpPostFn = _default_http_post_json,
) -> DeliveryResult:
    """Send markdown alert to DingTalk custom robot webhook (supports keyword & HMAC-SHA256 signing; at-least-once on partial failure)."""
    formatted_body = _format_dingtalk_markdown(markdown_body)
    chunks = _split_utf8_markdown(
        formatted_body,
        max_bytes=_DINGTALK_MAX_BYTES,
        safe_chunk_bytes=_DINGTALK_SAFE_CHUNK_BYTES,
    )
    total = len(chunks)
    last_status = 200
    try:
        for idx, chunk in enumerate(chunks, start=1):
            endpoint = sign_dingtalk_webhook(webhook_url, secret)
            suffix = f" ({idx}/{total})" if total > 1 else ""
            chunk_title = f"{title[: max(0, 100 - len(suffix))]}{suffix}"
            payload = {
                "msgtype": "markdown",
                "markdown": {
                    "title": chunk_title,
                    "text": chunk,
                },
            }
            status, resp_text = http_post(endpoint, payload, timeout)
            last_status = status
            if status < 200 or status >= 300:
                return DeliveryResult(
                    "dingtalk",
                    False,
                    f"chunk {idx}/{total} HTTP {status}: {resp_text[:160]}",
                )
            try:
                data = json.loads(resp_text)
            except json.JSONDecodeError:
                return DeliveryResult(
                    "dingtalk",
                    False,
                    f"chunk {idx}/{total} HTTP {status} invalid JSON response: {resp_text[:160]}",
                )
            if not isinstance(data, dict):
                return DeliveryResult(
                    "dingtalk",
                    False,
                    f"chunk {idx}/{total} HTTP {status} unexpected JSON type",
                )
            if "errcode" not in data or not _is_exact_int(data.get("errcode"), 0):
                return DeliveryResult(
                    "dingtalk",
                    False,
                    f"chunk {idx}/{total} errcode={data.get('errcode')} errmsg={data.get('errmsg')}",
                )
        detail = f"HTTP {last_status} ({total} chunks)" if total > 1 else f"HTTP {last_status}"
        return DeliveryResult("dingtalk", True, detail)
    except Exception as exc:
        return DeliveryResult("dingtalk", False, str(exc))


def resolve_serverchan_endpoint(sendkey: str) -> str:
    key = sendkey.strip()
    m = _SERVERCHAN3_RE.match(key)
    if m:
        uid = m.group(1)
        return f"https://{uid}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def send_serverchan(
    sendkey: str,
    title: str,
    desp: str,
    timeout: float = 10.0,
    http_post: HttpPostFn = _default_http_post_json,
) -> DeliveryResult:
    endpoint = resolve_serverchan_endpoint(sendkey)
    payload = {"title": title[:100], "desp": desp}
    try:
        status, resp_text = http_post(endpoint, payload, timeout)
        if status < 200 or status >= 300:
            return DeliveryResult("serverchan", False, f"HTTP {status}: {resp_text[:160]}")
        try:
            data = json.loads(resp_text)
        except json.JSONDecodeError:
            return DeliveryResult(
                "serverchan",
                False,
                f"HTTP {status} invalid JSON response: {resp_text[:160]}",
            )
        if not isinstance(data, dict):
            return DeliveryResult("serverchan", False, f"HTTP {status} unexpected JSON type")
        if "code" not in data or not _is_exact_int(data.get("code"), 0):
            return DeliveryResult(
                "serverchan",
                False,
                f"code={data.get('code')} message={data.get('message')}",
            )
        return DeliveryResult("serverchan", True, f"HTTP {status}")
    except Exception as exc:
        return DeliveryResult("serverchan", False, str(exc))


def send_bark(
    bark_url: str,
    title: str,
    body: str,
    click_url: str | None = None,
    timeout: float = 10.0,
    http_post: HttpPostFn = _default_http_post_json,
) -> DeliveryResult:
    endpoint = bark_url.strip().rstrip("/")
    payload: dict[str, Any] = {
        "title": title,
        "body": body,
        "group": "StockSwingRadar",
    }
    if click_url:
        payload["url"] = click_url
    try:
        status, resp_text = http_post(endpoint, payload, timeout)
        if status < 200 or status >= 300:
            return DeliveryResult("bark", False, f"HTTP {status}: {resp_text[:160]}")
        try:
            data = json.loads(resp_text)
        except json.JSONDecodeError:
            return DeliveryResult(
                "bark",
                False,
                f"HTTP {status} invalid JSON response: {resp_text[:160]}",
            )
        if not isinstance(data, dict):
            return DeliveryResult("bark", False, f"HTTP {status} unexpected JSON type")
        if "code" not in data or not _is_exact_int(data.get("code"), 200):
            return DeliveryResult(
                "bark",
                False,
                f"code={data.get('code')} message={data.get('message')}",
            )
        return DeliveryResult("bark", True, f"HTTP {status}")
    except Exception as exc:
        return DeliveryResult("bark", False, str(exc))


def dispatch_notifications(
    snapshot: dict[str, Any],
    decisions: list[NotificationDecision],
    config: MarketConfig,
    *,
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
    notify_on_empty: bool | None = None,
    http_post: HttpPostFn = _default_http_post_json,
) -> list[DeliveryResult]:
    """Dispatch alerts to configured external channels (WeChat Work, DingTalk, ServerChan, Bark).

    Never sends network requests during dry_run, and stays silent when there are no
    actionable notifications unless notify_on_empty is enabled.
    """
    if dry_run:
        return []

    source_env = env if env is not None else os.environ
    wechat_url = (source_env.get("WECHAT_WORK_WEBHOOK_URL") or "").strip()
    dingtalk_url = (source_env.get("DINGTALK_WEBHOOK_URL") or "").strip()
    dingtalk_secret = (source_env.get("DINGTALK_SECRET") or "").strip() or None
    serverchan_key = (source_env.get("SERVERCHAN_SENDKEY") or "").strip()
    bark_url = (source_env.get("BARK_URL") or "").strip()
    dashboard_url = (source_env.get("DASHBOARD_URL") or "").strip() or None

    if notify_on_empty is None:
        notify_on_empty = (source_env.get("NOTIFY_ON_EMPTY") or "").strip().lower() in (
            "1",
            "true",
            "yes",
        )

    to_notify = [d for d in decisions if d.should_notify]
    if not to_notify and not notify_on_empty:
        return []

    if not any((wechat_url, dingtalk_url, serverchan_key, bark_url)):
        return []

    title_md, body_md = format_markdown_alert(
        snapshot=snapshot,
        decisions=decisions,
        config=config,
        dashboard_url=dashboard_url,
    )
    title_plain, body_plain = format_plain_alert(
        snapshot=snapshot,
        decisions=decisions,
        config=config,
    )
    click_url = _build_dashboard_link(dashboard_url, config)

    results: list[DeliveryResult] = []
    if wechat_url:
        res = send_wechat_work(wechat_url, body_md, http_post=http_post)
        results.append(res)
    if dingtalk_url:
        res = send_dingtalk(
            dingtalk_url,
            title_md,
            body_md,
            secret=dingtalk_secret,
            http_post=http_post,
        )
        results.append(res)
    if serverchan_key:
        res = send_serverchan(serverchan_key, title_md, body_md, http_post=http_post)
        results.append(res)
    if bark_url:
        res = send_bark(
            bark_url,
            title_plain,
            body_plain,
            click_url=click_url,
            http_post=http_post,
        )
        results.append(res)

    for res in results:
        if res.success:
            logger.info("[%s] Notification delivered via %s (%s)", config.market, res.channel, res.detail)
        else:
            logger.warning("[%s] Notification failed via %s: %s", config.market, res.channel, res.detail)
    return results


def format_console_report(
    snapshot: dict[str, Any],
    decisions: list[NotificationDecision],
    config: MarketConfig,
    dry_run: bool = False,
) -> str:
    """Format a human-readable console preview report prefixed with [<market>]."""
    mode_tag = " (DRY-RUN)" if dry_run else ""
    as_of = snapshot.get("as_of") or "N/A"
    regime = snapshot.get("regime") or "UNKNOWN"
    currency = config.currency

    lines: list[str] = [
        f"[{config.market}] 波段回调扫描报告{mode_tag} | as_of={as_of} | regime={regime}",
        "-" * 72,
    ]

    benchmarks = snapshot.get("benchmarks") or []
    if benchmarks:
        bench_parts: list[str] = []
        for b in benchmarks:
            if b.get("fetch_failed"):
                bench_parts.append(f"{b['ticker']}: FETCH_FAILED")
            else:
                chg = b.get("daily_change_pct")
                chg_s = f"{chg:+.2f}%" if chg is not None else "N/A"
                status = "<MA60" if b.get("below_ma60") else ">=MA60"
                bench_parts.append(f"{b['ticker']} {b.get('price_raw')} ({chg_s}, {status})")
        lines.append("基准大盘: " + " | ".join(bench_parts))

    item_map = {item["ticker"]: item for item in snapshot.get("items") or []}
    sector_rank_map = _build_sector_rank_map(snapshot)
    to_notify = sorted(
        [d for d in decisions if d.should_notify],
        key=lambda d: _decision_sort_key(d, item_map),
    )
    suppressed = [
        d
        for d in decisions
        if not d.should_notify and d.state in set(config.notify_states)
    ]
    watch_items = sorted(
        [
            item
            for item in snapshot.get("items") or []
            if item.get("state") == STATE_WATCH_PULLBACK
            and FLAG_FETCH_FAILED not in (item.get("flags") or [])
        ],
        key=lambda it: (
            0 if FLAG_PULLBACK_READY in (it.get("flags") or []) else 1,
            str(it.get("ticker") or ""),
        ),
    )
    failed_items = [
        item
        for item in snapshot.get("items") or []
        if FLAG_FETCH_FAILED in (item.get("flags") or [])
    ]

    lines.append("")
    lines.append(f"【待推送提醒】({len(to_notify)})")
    if not to_notify:
        lines.append("  无新增触发提醒")
    else:
        for d in to_notify:
            item = item_map[d.ticker]
            chg = item.get("daily_change_pct")
            chg_s = f"{chg:+.2f}%" if chg is not None else "N/A"
            resonance_s = " [日周共振]" if _is_weekly_buy_resonance(d.state, item) else ""
            sub_s = (
                " [顺势回踩]"
                if (d.state == STATE_RIGHT_BUY and item.get("signal_subtype") == SUBTYPE_TREND_PULLBACK)
                else ""
            )
            rs_sec = _format_rs_and_sector_tag(item, sector_rank_map)
            rs_s = f" [{rs_sec}]" if rs_sec else ""
            flags_s = f" flags={item['flags']}" if item.get("flags") else ""
            bypass_s = " [突破冷却]" if d.bypassed_cooldown else ""
            lines.append(
                f"  - {d.ticker} ({d.name}) [{d.state}]{sub_s}{resonance_s}{bypass_s} "
                f"price={item.get('price_raw')} {currency} ({chg_s}){rs_s}{flags_s}"
            )
            for reason in (item.get("reasons") or [])[:3]:
                lines.append(f"      * {reason}")

    if suppressed:
        lines.append("")
        lines.append(f"【冷却/去重拦截】({len(suppressed)})")
        for d in suppressed:
            lines.append(f"  - {d.ticker} ({d.name}) [{d.state}] -> {d.reason}")

    if watch_items:
        lines.append("")
        lines.append(f"【回调观察池 WATCH_PULLBACK】({len(watch_items)})")
        for item in watch_items:
            metrics = item.get("metrics") or {}
            ready_s = " [⚡企稳待启动]" if FLAG_PULLBACK_READY in (item.get("flags") or []) else ""
            lines.append(
                f"  - {item['ticker']} ({item['name']}){ready_s} price={item.get('price_raw')} {currency} "
                f"RSI={metrics.get('rsi_14')} DD60={metrics.get('dd_60_pct')}%"
            )

    if failed_items:
        lines.append("")
        lines.append(f"【抓取失败 FETCH_FAILED】({len(failed_items)})")
        for item in failed_items:
            lines.append(f"  - {item['ticker']} ({item['name']})")

    return "\n".join(lines)
