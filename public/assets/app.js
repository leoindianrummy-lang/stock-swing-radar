/* Stock Swing Radar - Static Interactive Dashboard */

const STATE_ORDER = [
  "RISK_EXIT",
  "RIGHT_BUY",
  "LEFT_BUY",
  "TAKE_PROFIT",
  "WATCH_PULLBACK",
  "NEUTRAL",
];

const STATE_META = {
  RISK_EXIT: { label: "风控离场", short: "离场", color: "#f43f5e", shape: "arrowDown", pos: "aboveBar" },
  RIGHT_BUY: { label: "右侧买点", short: "右买", color: "#10b981", shape: "arrowUp", pos: "belowBar" },
  LEFT_BUY: { label: "左侧买点", short: "左买", color: "#0ea5e9", shape: "arrowUp", pos: "belowBar" },
  TAKE_PROFIT: { label: "止盈区", short: "止盈", color: "#f59e0b", shape: "arrowDown", pos: "aboveBar" },
  WATCH_PULLBACK: { label: "回调观察", short: "观察", color: "#a78bfa", shape: "circle", pos: "belowBar" },
  NEUTRAL: { label: "中性观望", short: "观望", color: "#94a3b8", shape: "circle", pos: "belowBar" },
};

const ACTIONABLE_STATES = new Set(["RISK_EXIT", "RIGHT_BUY", "LEFT_BUY", "TAKE_PROFIT"]);

const MARKER_PRIORITY = {
  RISK_EXIT: 0,
  TAKE_PROFIT: 1,
  RIGHT_BUY: 2,
  LEFT_BUY: 3,
};

const FLAG_META = {
  PULLBACK_READY: { label: "⚡ 企稳待启动", severe: false, ready: true },
  WEEKLY_UPTREND: { label: "周线多头", severe: false, positive: true },
  OVERBOUGHT_RUN: { label: "高位强势·盯止盈线", severe: false },
  MARKET_WEAK: { label: "大盘偏弱", severe: false },
  EARNINGS_SOON: { label: "财报临近", severe: false },
  DATA_STALE: { label: "数据滞后", severe: true },
  FETCH_FAILED: { label: "抓取失败", severe: true },
};

function getStateDisplayLabel(state, subtype) {
  if (state === "RIGHT_BUY" && subtype === "TREND_PULLBACK") return "顺势回踩";
  return (STATE_META[state] || STATE_META.NEUTRAL).label;
}

function getMarkerShortLabel(state, subtype) {
  if (state === "RIGHT_BUY" && subtype === "TREND_PULLBACK") return "回踩买";
  return (STATE_META[state] || STATE_META.NEUTRAL).short;
}

const REGIME_INFO = {
  NORMAL: {
    label: "大盘正常 (NORMAL)",
    tip: "基准指数均位于 MA60 上方，中期趋势健康，可按正常仓位执行波段买卖点计划。",
  },
  CAUTION: {
    label: "大盘谨慎 (CAUTION)",
    tip: "基准指数出现分化（部分跌破 MA60），建议适当放慢左侧抄底节奏，优选右侧确认信号。",
  },
  RISK_OFF: {
    label: "大盘偏弱 (RISK_OFF)",
    tip: "基准指数均位于 MA60 下方，系统性风险偏高；左侧买点务必分批控仓，优先看右侧放量企稳。",
  },
  UNKNOWN: {
    label: "大盘状态未知 (UNKNOWN)",
    tip: "基准指数行情缺失，暂无法判定大盘强弱。",
  },
};

const RISK_GROUP_LABELS = {
  defensive: "防守红利",
  growth_cyclical: "成长周期",
};

const MA_CONFIGS = [
  { key: "ma5", label: "MA5", chkId: "chk-ma5", color: "#ec4899", width: 1.2 },
  { key: "ma10", label: "MA10", chkId: "chk-ma10", color: "#06b6d4", width: 1.3 },
  { key: "ma20", label: "MA20", chkId: "chk-ma20", color: "#f59e0b", width: 1.5 },
  { key: "ma30", label: "MA30", chkId: "chk-ma30", color: "#84cc16", width: 1.3 },
  { key: "ma60", label: "MA60", chkId: "chk-ma60", color: "#3b82f6", width: 1.5 },
  { key: "ma120", label: "MA120", chkId: "chk-ma120", color: "#f97316", width: 1.6 },
  { key: "ma200", label: "MA200", chkId: "chk-ma200", color: "#a855f7", width: 1.8 },
];

const SUPPORTED_MARKETS = ["us", "hk", "cn"];
const LOCAL_HOLDINGS_KEY = "ssr_local_holdings_v1";
const LOCAL_NOTES_KEY = "ssr_local_notes_v1";
const SUBCHART_PREFS_KEY = "ssr_subchart_prefs";
const COLOR_SCHEME_KEY = "ssr_color_scheme";

function _emptyMarketBuckets() {
  const out = {};
  for (const m of SUPPORTED_MARKETS) out[m] = {};
  return out;
}

function _emptySnapshotsMap() {
  const out = {};
  for (const m of SUPPORTED_MARKETS) out[m] = null;
  return out;
}

const appState = {
  snapshots: _emptySnapshotsMap(),
  chartCache: new Map(),
  localHoldings: _emptyMarketBuckets(),
  localNotes: _emptyMarketBuckets(),
  market: "us",
  stateFilter: "ALL",
  sectorFilter: "ALL",
  riskFilter: "ALL",
  starredOnly: false,
  readyOnly: false,
  weeklyOnly: false,
  changedOnly: false,
  holdingsOnly: false,
  sortBy: "priority",
  search: "",
  viewMode: "cards",
  activeItem: null,
  activeChart: null,
  activeSubCharts: [],
  activeChartSeries: {},
  activeChartData: [],
  detailRequestSeq: 0,
  chartTimeframe: "daily",
  chartRange: "180",
};

const $ = (id) => document.getElementById(id);

function fmtNum(val, digits = 2, fallback = "-") {
  if (val === null || val === undefined) return fallback;
  const num = Number(val);
  if (!Number.isFinite(num)) return fallback;
  const rounded = Number(num.toFixed(digits));
  return (rounded === 0 ? 0 : num).toFixed(digits);
}

function fmtPct(val, showPlus = true, digits = 2) {
  if (val === null || val === undefined) return "-";
  let num = Number(val);
  if (!Number.isFinite(num)) return "-";
  const rounded = Number(num.toFixed(digits));
  if (rounded === 0) num = 0;
  const sign = showPlus && num > 0 ? "+" : "";
  return `${sign}${num.toFixed(digits)}%`;
}

function fmtMoney(val, currency) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  return `${currency} ${num.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}`;
}

function fmtVolume(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  if (num >= 1e8) return `${(num / 1e8).toFixed(2)}亿`;
  if (num >= 1e4) return `${(num / 1e4).toFixed(1)}万`;
  return String(Math.round(num));
}

function fmtSignedNum(val, digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  const sign = num > 0 ? "+" : "";
  return `${sign}${num.toFixed(digits)}`;
}

function chgClass(val, digits = 2) {
  if (val === null || val === undefined) return "chg-flat";
  const num = Number(val);
  if (!Number.isFinite(num)) return "chg-flat";
  const rounded = Number(num.toFixed(digits));
  if (rounded > 0) return "chg-pos";
  if (rounded < 0) return "chg-neg";
  return "chg-flat";
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function formatUtcToLocal(utcStr) {
  if (!utcStr) return "-";
  const d = new Date(utcStr);
  if (Number.isNaN(d.getTime())) return utcStr;
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function _isPlainObject(v) {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function sanitizeHoldingRecord(raw) {
  if (!_isPlainObject(raw)) return null;
  const avgCost = _toFiniteOrNull(raw.avg_cost);
  if (avgCost === null || avgCost <= 0) return null;
  const sharesRaw = _toFiniteOrNull(raw.shares);
  const shares = sharesRaw !== null && sharesRaw > 0 ? sharesRaw : null;
  const stopRaw = _toFiniteOrNull(raw.custom_stop);
  const customStop = stopRaw !== null && stopRaw > 0 ? stopRaw : null;
  return { avg_cost: avgCost, shares, custom_stop: customStop };
}

function loadLocalHoldings() {
  const out = _emptyMarketBuckets();
  try {
    const raw = JSON.parse(localStorage.getItem(LOCAL_HOLDINGS_KEY) || "{}");
    if (_isPlainObject(raw)) {
      for (const m of SUPPORTED_MARKETS) {
        const bucket = raw[m];
        if (!_isPlainObject(bucket)) continue;
        for (const [tk, rec] of Object.entries(bucket)) {
          const clean = sanitizeHoldingRecord(rec);
          if (clean) out[m][String(tk).toUpperCase()] = clean;
        }
      }
    }
  } catch {
    // Ignore malformed localStorage payload.
  }
  appState.localHoldings = out;
}

function saveLocalHoldings() {
  try {
    localStorage.setItem(LOCAL_HOLDINGS_KEY, JSON.stringify(appState.localHoldings));
  } catch {
    // Ignore storage quota errors in restricted browsing modes.
  }
}

function sanitizeNoteRecord(raw) {
  if (!_isPlainObject(raw)) return null;
  const starred = Boolean(raw.starred);
  const tpRaw = _toFiniteOrNull(raw.target_price);
  const targetPrice = tpRaw !== null && tpRaw > 0 ? tpRaw : null;
  const note = typeof raw.note === "string" ? raw.note.trim().slice(0, 300) : "";
  if (!starred && targetPrice === null && !note) return null;
  return { starred, target_price: targetPrice, note };
}

function loadLocalNotes() {
  const out = _emptyMarketBuckets();
  try {
    const raw = JSON.parse(localStorage.getItem(LOCAL_NOTES_KEY) || "{}");
    if (_isPlainObject(raw)) {
      for (const m of SUPPORTED_MARKETS) {
        const bucket = raw[m];
        if (!_isPlainObject(bucket)) continue;
        for (const [tk, rec] of Object.entries(bucket)) {
          const clean = sanitizeNoteRecord(rec);
          if (clean) out[m][String(tk).toUpperCase()] = clean;
        }
      }
    }
  } catch {
    // Ignore malformed localStorage payload.
  }
  appState.localNotes = out;
}

function saveLocalNotes() {
  try {
    localStorage.setItem(LOCAL_NOTES_KEY, JSON.stringify(appState.localNotes));
  } catch {
    // Ignore storage quota errors in restricted browsing modes.
  }
}

function getNoteRecord(ticker, market = appState.market) {
  if (!ticker) return null;
  return appState.localNotes[market]?.[String(ticker).toUpperCase()] || null;
}

function setNoteRecord(ticker, record, market = appState.market) {
  const tkKey = String(ticker || "").toUpperCase();
  if (!tkKey) return;
  const clean = sanitizeNoteRecord(record);
  if (clean) {
    appState.localNotes[market][tkKey] = clean;
  } else {
    delete appState.localNotes[market][tkKey];
  }
  saveLocalNotes();
}

function getEffectiveHolding(item, market = appState.market, snapshot = appState.snapshots[market]) {
  if (!item) return null;
  const tkKey = String(item.ticker || "").toUpperCase();
  const browserRec = appState.localHoldings[market]?.[tkKey] || null;
  const baseRec = browserRec || (item.holding ? sanitizeHoldingRecord(item.holding) : null);
  if (!baseRec) return null;

  const priceRaw = item.price_raw !== null && item.price_raw !== undefined ? Number(item.price_raw) : null;
  const atr14 = item.metrics?.atr_14 !== null && item.metrics?.atr_14 !== undefined ? Number(item.metrics.atr_14) : null;
  const adjFactor = item.adj_factor !== null && item.adj_factor !== undefined ? Number(item.adj_factor) : null;
  const atrMult = Number(snapshot?.holding_atr_stop_mult) || 2.0;

  let atr14Raw = null;
  if (atr14 !== null && Number.isFinite(atr14) && atr14 > 0) {
    if (adjFactor !== null && Number.isFinite(adjFactor) && adjFactor > 0 && Math.abs(adjFactor - 1.0) > 0.01) {
      atr14Raw = atr14 / adjFactor;
    } else {
      atr14Raw = atr14;
    }
  }

  let atrStop = null;
  if (!browserRec && item.holding?.atr_stop !== null && item.holding?.atr_stop !== undefined) {
    atrStop = Number(item.holding.atr_stop);
  } else if (atr14Raw !== null) {
    atrStop = Number((baseRec.avg_cost - atrMult * atr14Raw).toFixed(4));
  }

  let pnlPct = null;
  if (priceRaw !== null && Number.isFinite(priceRaw) && baseRec.avg_cost > 0) {
    pnlPct = Number(((priceRaw / baseRec.avg_cost - 1) * 100).toFixed(2));
  }

  const stopBreached =
    priceRaw !== null &&
    Number.isFinite(priceRaw) &&
    ((baseRec.custom_stop !== null && priceRaw <= baseRec.custom_stop) ||
      (atrStop !== null && priceRaw <= atrStop));

  return {
    avg_cost: baseRec.avg_cost,
    shares: baseRec.shares,
    custom_stop: baseRec.custom_stop,
    atr_stop: atrStop,
    unrealized_pnl_pct: pnlPct,
    stop_breached: stopBreached,
    source: browserRec ? "browser" : "server",
  };
}

function updateHoldingsCounter() {
  const snap = appState.snapshots[appState.market];
  const items = Array.isArray(snap?.items) ? snap.items : [];
  let count = 0;
  for (const it of items) {
    if (getEffectiveHolding(it, appState.market, snap)) count += 1;
  }
  const el = $("holdings-count");
  if (el) el.textContent = String(count);
  const btn = $("btn-holdings-only");
  if (btn) {
    btn.classList.toggle("active", appState.holdingsOnly);
    btn.setAttribute("aria-pressed", String(appState.holdingsOnly));
  }
}

function updateQuickFilterCounters(snapshot = appState.snapshots[appState.market]) {
  const items = Array.isArray(snapshot?.items) ? snapshot.items : [];
  let starredCount = 0;
  let readyCount = 0;
  let weeklyCount = 0;
  let changedCount = 0;
  for (const it of items) {
    const flags = it.flags || [];
    if (getNoteRecord(it.ticker, appState.market)?.starred) starredCount += 1;
    if (flags.includes("FETCH_FAILED")) continue;
    if (it.state === "WATCH_PULLBACK" && flags.includes("PULLBACK_READY")) readyCount += 1;
    if (flags.includes("WEEKLY_UPTREND")) weeklyCount += 1;
    if (it.state_changed) changedCount += 1;
  }
  const starEl = $("starred-count");
  if (starEl) starEl.textContent = String(starredCount);
  const starBtn = $("btn-starred-only");
  if (starBtn) {
    starBtn.classList.toggle("active", appState.starredOnly);
    starBtn.setAttribute("aria-pressed", String(appState.starredOnly));
  }
  const readyEl = $("ready-count");
  if (readyEl) readyEl.textContent = String(readyCount);
  const readyBtn = $("btn-ready-only");
  if (readyBtn) {
    readyBtn.classList.toggle("active", appState.readyOnly);
    readyBtn.setAttribute("aria-pressed", String(appState.readyOnly));
  }
  const wkEl = $("weekly-count");
  if (wkEl) wkEl.textContent = String(weeklyCount);
  const wkBtn = $("btn-weekly-only");
  if (wkBtn) {
    wkBtn.classList.toggle("active", appState.weeklyOnly);
    wkBtn.setAttribute("aria-pressed", String(appState.weeklyOnly));
  }
  const chgEl = $("changed-count");
  if (chgEl) chgEl.textContent = String(changedCount);
  const chgBtn = $("btn-changed-only");
  if (chgBtn) {
    chgBtn.classList.toggle("active", appState.changedOnly);
    chgBtn.setAttribute("aria-pressed", String(appState.changedOnly));
  }
}

function getUpDownPalette(isLight) {
  const isCnRedUp = document.documentElement.getAttribute("data-color-scheme") === "cn";
  if (isCnRedUp) {
    return {
      up: isLight ? "#dc2626" : "#f43f5e",
      down: isLight ? "#047857" : "#10b981",
      volUp: isLight ? "rgba(220, 38, 38, 0.34)" : "rgba(244, 63, 94, 0.30)",
      volDown: isLight ? "rgba(4, 120, 87, 0.34)" : "rgba(16, 185, 129, 0.28)",
      macdUp: "rgba(244, 63, 94, 0.58)",
      macdDown: "rgba(16, 185, 129, 0.55)",
    };
  }
  return {
    up: "#10b981",
    down: "#f43f5e",
    volUp: isLight ? "rgba(4, 120, 87, 0.36)" : "rgba(16, 185, 129, 0.28)",
    volDown: isLight ? "rgba(225, 29, 72, 0.32)" : "rgba(244, 63, 94, 0.28)",
    macdUp: "rgba(16, 185, 129, 0.55)",
    macdDown: "rgba(244, 63, 94, 0.55)",
  };
}

function setColorScheme(scheme) {
  const norm = scheme === "cn" ? "cn" : "intl";
  document.documentElement.setAttribute("data-color-scheme", norm);
  try {
    localStorage.setItem(COLOR_SCHEME_KEY, norm);
  } catch {
    // Ignore storage errors in restricted browsing modes.
  }
  const btn = $("btn-color-scheme");
  if (btn) {
    const isCn = norm === "cn";
    btn.textContent = isCn ? "红涨绿跌" : "绿涨红跌";
    btn.setAttribute("aria-pressed", String(isCn));
    btn.title = isCn
      ? "当前：红涨绿跌（点击切换为绿涨红跌）"
      : "当前：绿涨红跌（点击切换为红涨绿跌）";
  }
  if (appState.activeItem && appState.activeChartData.length) {
    const prevRange = appState.activeChart?.timeScale().getVisibleLogicalRange() || null;
    const prevPinned = appState.activeChartSeries?.getPinnedTime?.() || null;
    renderDetailChart(appState.activeItem, appState.activeChartData, {
      preserveLogicalRange: prevRange,
      preservePinnedTime: prevPinned,
    });
  }
}

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  try {
    localStorage.setItem("ssr_theme", theme);
  } catch {
    // Ignore storage errors in restricted browsing modes.
  }
  $("btn-theme").textContent = theme === "dark" ? "浅色" : "深色";
  if (appState.activeItem && appState.activeChartData.length) {
    const prevRange = appState.activeChart?.timeScale().getVisibleLogicalRange() || null;
    const prevPinned = appState.activeChartSeries?.getPinnedTime?.() || null;
    renderDetailChart(appState.activeItem, appState.activeChartData, {
      preserveLogicalRange: prevRange,
      preservePinnedTime: prevPinned,
    });
  }
}

async function fetchMarketSnapshot(market) {
  const res = await fetch(`./data/${market}.json?t=${Date.now()}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`加载 ${market}.json 失败 (HTTP ${res.status})`);
  return res.json();
}

function updateMarketBadges() {
  for (const m of SUPPORTED_MARKETS) {
    const snap = appState.snapshots[m];
    const badge = $(`badge-${m}`);
    if (!badge) continue;
    if (!snap || !Array.isArray(snap.items)) {
      badge.textContent = "-";
      continue;
    }
    const count = snap.items.filter(
      (it) => ACTIONABLE_STATES.has(it.state) && !(it.flags || []).includes("FETCH_FAILED")
    ).length;
    badge.textContent = String(count);
  }
}

function getFilteredItems(snapshot) {
  const items = Array.isArray(snapshot?.items) ? [...snapshot.items] : [];
  const q = appState.search.trim().toLowerCase();

  const filtered = items.filter((item) => {
    if (appState.stateFilter !== "ALL" && item.state !== appState.stateFilter) return false;
    if (appState.sectorFilter !== "ALL" && item.sector !== appState.sectorFilter) return false;
    if (appState.riskFilter !== "ALL" && item.risk_group !== appState.riskFilter) return false;
    if (appState.starredOnly && !getNoteRecord(item.ticker, appState.market)?.starred) return false;
    if (appState.readyOnly && ((item.flags || []).includes("FETCH_FAILED") || item.state !== "WATCH_PULLBACK" || !(item.flags || []).includes("PULLBACK_READY"))) return false;
    if (appState.weeklyOnly && ((item.flags || []).includes("FETCH_FAILED") || !(item.flags || []).includes("WEEKLY_UPTREND"))) return false;
    if (appState.changedOnly && ((item.flags || []).includes("FETCH_FAILED") || !item.state_changed)) return false;
    if (appState.holdingsOnly && !getEffectiveHolding(item, appState.market, snapshot)) return false;
    if (q) {
      const hay = `${item.ticker} ${item.name} ${item.sector}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  filtered.sort((a, b) => {
    if (appState.sortBy === "rs20") {
      const ra = a.metrics?.rs_20_pct;
      const rb = b.metrics?.rs_20_pct;
      const va = typeof ra === "number" && Number.isFinite(ra) ? ra : -9999;
      const vb = typeof rb === "number" && Number.isFinite(rb) ? rb : -9999;
      if (vb !== va) return vb - va;
      const r60a = a.metrics?.rs_60_pct;
      const r60b = b.metrics?.rs_60_pct;
      return (typeof r60b === "number" && Number.isFinite(r60b) ? r60b : -9999) -
        (typeof r60a === "number" && Number.isFinite(r60a) ? r60a : -9999);
    }
    if (appState.sortBy === "dd60") {
      return (a.metrics?.dd_60_pct ?? 999) - (b.metrics?.dd_60_pct ?? 999);
    }
    if (appState.sortBy === "rsi") {
      return (a.metrics?.rsi_14 ?? 999) - (b.metrics?.rsi_14 ?? 999);
    }
    if (appState.sortBy === "change") {
      return (b.daily_change_pct ?? -999) - (a.daily_change_pct ?? -999);
    }
    if (appState.sortBy === "winrate") {
      const wa = a.backtest?.all_buys?.win_rate_20d_pct ?? -1;
      const wb = b.backtest?.all_buys?.win_rate_20d_pct ?? -1;
      return wb - wa;
    }
    // Default: priority -> PULLBACK_READY first inside WATCH_PULLBACK -> state_changed desc -> dd_60 deepest
    const pa = STATE_ORDER.indexOf(a.state);
    const pb = STATE_ORDER.indexOf(b.state);
    if (pa !== pb) return pa - pb;
    const raReady = a.state === "WATCH_PULLBACK" && (a.flags || []).includes("PULLBACK_READY");
    const rbReady = b.state === "WATCH_PULLBACK" && (b.flags || []).includes("PULLBACK_READY");
    if (rbReady !== raReady) return rbReady ? 1 : -1;
    if (Boolean(b.state_changed) !== Boolean(a.state_changed)) {
      return b.state_changed ? 1 : -1;
    }
    return (a.metrics?.dd_60_pct ?? 0) - (b.metrics?.dd_60_pct ?? 0);
  });

  return filtered;
}

function renderHeaderAndRegime(snapshot) {
  if (!snapshot) return;
  $("meta-clock").textContent = `交易日 ${snapshot.as_of || "-"} · 更新 ${formatUtcToLocal(snapshot.generated_at_utc)}`;

  const regime = snapshot.regime || "UNKNOWN";
  const info = REGIME_INFO[regime] || REGIME_INFO.UNKNOWN;
  const card = $("regime-card");
  card.className = `regime-card regime-${regime}`;
  $("regime-label").textContent = info.label;
  $("regime-tip").textContent = info.tip;

  const benchGrid = $("benchmark-grid");
  const benches = snapshot.benchmarks || [];
  benchGrid.innerHTML = benches
    .map((b) => {
      if (b.fetch_failed) {
        return `<div class="bench-card">
          <div class="bench-top">
            <div><span class="bench-ticker">${escapeHtml(b.ticker)}</span><span class="bench-name">${escapeHtml(b.name)}</span></div>
            <span class="bench-status below">抓取失败</span>
          </div>
          <div class="bench-nums"><span class="bench-price">-</span><span class="bench-ma">MA60 -</span></div>
        </div>`;
      }
      const below = Boolean(b.below_ma60);
      return `<div class="bench-card">
        <div class="bench-top">
          <div><span class="bench-ticker">${escapeHtml(b.ticker)}</span><span class="bench-name">${escapeHtml(b.name)}</span></div>
          <span class="bench-status ${below ? "below" : "above"}">${below ? "低于 MA60" : "站上 MA60"}</span>
        </div>
        <div class="bench-nums">
          <div>
            <span class="bench-price">${fmtNum(b.price_raw, 2)}</span>
            <span class="chg-val ${chgClass(b.daily_change_pct)}" style="margin-left:8px;font-size:13px">${fmtPct(b.daily_change_pct)}</span>
          </div>
          <span class="bench-ma">MA60 ${fmtNum(b.ma60, 2)}</span>
        </div>
      </div>`;
    })
    .join("");
}

function renderKpiStrip(snapshot) {
  const items = snapshot?.items || [];
  const counts = { ALL: items.length };
  for (const st of STATE_ORDER) counts[st] = 0;
  for (const it of items) {
    if (counts[it.state] !== undefined) counts[it.state] += 1;
  }

  const pills = [
    { key: "ALL", label: "全部标的", count: counts.ALL },
    ...STATE_ORDER.map((st) => ({
      key: st,
      label: STATE_META[st].label,
      count: counts[st],
    })),
  ];

  $("kpi-strip").innerHTML = pills
    .map((p) => {
      const active = appState.stateFilter === p.key ? "active" : "";
      const colorDot =
        p.key !== "ALL"
          ? `<span style="width:8px;height:8px;border-radius:50%;background:${STATE_META[p.key].color};display:inline-block"></span>`
          : "";
      return `<button class="kpi-pill ${active}" data-state="${p.key}">
        ${colorDot}
        <span>${p.label}</span>
        <span class="kpi-count">${p.count}</span>
      </button>`;
    })
    .join("");
}

function renderSectorPills(snapshot) {
  const items = snapshot?.items || [];
  const summaryList = Array.isArray(snapshot?.sector_summary) ? snapshot.sector_summary : [];
  const summaryMap = new Map();
  for (const row of summaryList) {
    if (row && row.sector) summaryMap.set(row.sector, row);
  }

  const orderedSectors = [];
  for (const row of summaryList) {
    if (row && row.sector && !orderedSectors.includes(row.sector)) {
      orderedSectors.push(row.sector);
    }
  }
  for (const it of items) {
    if (it.sector && !orderedSectors.includes(it.sector)) {
      orderedSectors.push(it.sector);
    }
  }

  const sectors = ["ALL", ...orderedSectors];
  if (!sectors.includes(appState.sectorFilter)) {
    appState.sectorFilter = "ALL";
  }

  const bench = snapshot?.primary_benchmark || "基准指数";

  $("sector-pills").innerHTML = sectors
    .map((sec) => {
      const active = appState.sectorFilter === sec ? "active" : "";
      if (sec === "ALL") {
        return `<button class="sector-pill ${active}" data-sector="ALL">全部板块</button>`;
      }
      const sum = summaryMap.get(sec);
      const tierCls =
        sum?.strength_tier === "STRONG"
          ? "sector-strong"
          : sum?.strength_tier === "WEAK"
            ? "sector-weak"
            : "";
      const rs20 = sum?.avg_rs_20_pct;
      const rsHtml =
        typeof rs20 === "number" && Number.isFinite(rs20)
          ? `<span class="sector-rs ${chgClass(rs20, 1)}">${fmtPct(rs20, true, 1)}</span>`
          : "";
      const tipParts = [];
      if (sum) {
        if (typeof rs20 === "number" && Number.isFinite(rs20)) {
          tipParts.push(`近20日相对${bench}: ${fmtPct(rs20)}`);
        }
        if (typeof sum.avg_rs_60_pct === "number" && Number.isFinite(sum.avg_rs_60_pct)) {
          tipParts.push(`60日: ${fmtPct(sum.avg_rs_60_pct)}`);
        }
        const denom = sum.valid_count ?? sum.count ?? 0;
        tipParts.push(`周线多头 ${sum.weekly_uptrend_count ?? 0}/${denom}`);
        if (sum.actionable_buy_count > 0) tipParts.push(`买点 ${sum.actionable_buy_count}`);
        if (sum.risk_exit_count > 0) tipParts.push(`离场 ${sum.risk_exit_count}`);
      }
      const titleAttr = tipParts.length ? ` title="${escapeHtml(tipParts.join(" · "))}"` : "";
      return `<button class="sector-pill ${tierCls} ${active}" data-sector="${escapeHtml(sec)}"${titleAttr}><span>${escapeHtml(sec)}</span>${rsHtml}</button>`;
    })
    .join("");
}

function renderFlagChips(flags) {
  if (!flags || !flags.length) return "";
  return flags
    .map((f) => {
      const m = FLAG_META[f] || { label: f, severe: false, positive: false, ready: false };
      const cls = m.severe ? "flag-severe" : m.ready ? "flag-ready" : m.positive ? "flag-positive" : "";
      return `<span class="flag-chip ${cls}">${escapeHtml(m.label)}</span>`;
    })
    .join("");
}

function formatMarketMetaSummary(item, currency) {
  const meta = item.market_meta || {};
  const parts = [];
  if (meta.board) {
    parts.push(String(meta.board));
  }
  if (meta.min_lot_cost !== null && meta.min_lot_cost !== undefined) {
    const unverifiedTag = meta.lot_size_verified === false ? "·未核验" : "";
    parts.push(`一手 ${fmtMoney(meta.min_lot_cost, currency)} (${meta.lot_size}股${unverifiedTag})`);
  } else if ("lot_size" in meta) {
    if (meta.lot_size) {
      const unverifiedTag = meta.lot_size_verified === false ? "·未核验" : "";
      parts.push(`每手 ${meta.lot_size}股${unverifiedTag}`);
    } else {
      parts.push("每手股数待核验");
    }
  }
  if (meta.earnings_date) {
    parts.push(`财报 ${meta.earnings_date}`);
  }
  if (meta.adr) {
    parts.push("ADR");
  }
  return parts.join(" · ");
}

function formatBacktestChip(item) {
  const all = item.backtest?.all_buys;
  if (!all || !all.evaluated_20d) return "历史买点样本不足";
  return `历史买点(${all.evaluated_20d}次) 20日胜率 ${fmtNum(all.win_rate_20d_pct, 0)}% / 均益 ${fmtPct(all.avg_return_20d_pct)}`;
}

function renderItems(snapshot) {
  const items = getFilteredItems(snapshot);
  const currency = snapshot.currency || "";
  const banner = $("status-banner");
  const cardsGrid = $("cards-grid");
  const tableWrap = $("table-wrap");

  if (!items.length) {
    if (appState.starredOnly) {
      banner.textContent = "当前市场尚未标星关注任何标的，点开任意股票详情页点击「☆ 关注」即可加入自选星标。";
    } else if (appState.holdingsOnly) {
      banner.textContent = "当前筛选条件下没有匹配的本地持仓标的，可在详情弹窗录入成本价或关闭其他筛选。";
    } else if (appState.changedOnly) {
      banner.textContent = "当前筛选条件下今日暂无新触发状态切换的标的，可取消「今日新触发」查看全部存量信号。";
    } else if (appState.readyOnly) {
      banner.textContent = "当前筛选条件下暂无满足「⚡ 企稳待启动」的回调标的，可取消该筛选查看完整观察池。";
    } else if (appState.weeklyOnly) {
      banner.textContent = "当前筛选条件下暂无满足「周线多头」共振的标的，可切换板块或取消该筛选。";
    } else {
      banner.textContent = "当前筛选条件下没有匹配的标的，可切换板块或清空搜索词。";
    }
    banner.classList.remove("hidden");
    cardsGrid.classList.add("hidden");
    tableWrap.classList.add("hidden");
    return;
  }

  banner.classList.add("hidden");

  if (appState.viewMode === "cards") {
    cardsGrid.classList.remove("hidden");
    tableWrap.classList.add("hidden");
    cardsGrid.innerHTML = items
      .map((item) => {
        const st = STATE_META[item.state] || STATE_META.NEUTRAL;
        const m = item.metrics || {};
        const reasons = (item.reasons || []).slice(0, 2);
        const metaLine = formatMarketMetaSummary(item, currency);
        const holding = getEffectiveHolding(item, appState.market, snapshot);
        const noteRec = getNoteRecord(item.ticker, appState.market);
        const starTag = noteRec?.starred ? '<span class="star-badge" title="已标星重点关注">★</span>' : "";
        const priceNum = _toFiniteOrNull(item.price_raw);
        const targetHit =
          Boolean(noteRec?.target_price) &&
          !(item.flags || []).includes("FETCH_FAILED") &&
          priceNum !== null &&
          priceNum <= noteRec.target_price;
        const targetTag = noteRec?.target_price
          ? `<span class="${targetHit ? "target-hit-pill" : "target-pill"}" title="浏览器本地目标关注价">${targetHit ? "已到目标 " : "目标 "}${fmtNum(noteRec.target_price, 2)}</span>`
          : "";
        const noteLineHtml = noteRec?.note
          ? `<div class="card-note-preview" title="${escapeHtml(noteRec.note)}">📝 ${escapeHtml(noteRec.note)}</div>`
          : "";
        const holdingTag = holding
          ? `<span class="holding-pill ${chgClass(holding.unrealized_pnl_pct)}">持仓 ${fmtPct(holding.unrealized_pnl_pct)}</span>`
          : "";
        const stopTag = holding?.stop_breached
          ? '<span class="flag-chip flag-severe">触及持仓止损</span>'
          : "";
        const bench = snapshot.primary_benchmark || "基准";
        const rs20Val = m.rs_20_pct;
        const rs20Tag =
          typeof rs20Val === "number" && Number.isFinite(rs20Val)
            ? `<span class="rs-chip ${chgClass(rs20Val, 1)}" title="相对 ${escapeHtml(bench)} 近20日超额强弱">RS20 ${fmtPct(rs20Val, true, 1)}</span>`
            : "";
        return `<article class="stock-card border-${item.state}" data-ticker="${escapeHtml(item.ticker)}">
          <div class="card-head">
            <div>
              <div class="card-ticker-row">
                ${starTag}
                <span class="card-ticker">${escapeHtml(item.ticker)}</span>
                <span class="card-name">${escapeHtml(item.name)}</span>
                ${item.state_changed ? '<span class="new-badge">新触发</span>' : ""}
                ${holdingTag}
                ${targetTag}
              </div>
              <div class="card-tags">
                <span class="mini-tag">${escapeHtml(item.sector)}</span>
                <span class="mini-tag">${escapeHtml(RISK_GROUP_LABELS[item.risk_group] || item.risk_group)}</span>
                ${rs20Tag}
              </div>
            </div>
            <span class="state-badge state-${item.state}">${escapeHtml(getStateDisplayLabel(item.state, item.signal_subtype))}</span>
          </div>

          <div class="card-price-row">
            <div>
              <span class="price-main">${fmtNum(item.price_raw, 2)}</span>
              <span class="price-currency">${escapeHtml(currency)}</span>
            </div>
            <span class="chg-val ${chgClass(item.daily_change_pct)}">${fmtPct(item.daily_change_pct)}</span>
          </div>

          <div class="card-metrics">
            <div class="cm-item"><span class="cm-label">60日回撤</span><span class="cm-val">${fmtPct(m.dd_60_pct, false)}</span></div>
            <div class="cm-item"><span class="cm-label">RSI(14)</span><span class="cm-val">${fmtNum(m.rsi_14, 1)}</span></div>
            <div class="cm-item"><span class="cm-label">量比</span><span class="cm-val">${fmtNum(m.vol_ratio, 2)}</span></div>
            <div class="cm-item"><span class="cm-label">MA20乖离</span><span class="cm-val">${fmtPct(m.bias_ma20_pct)}</span></div>
          </div>

          <ul class="card-reasons">
            ${reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}
          </ul>

          <div class="card-footer">
            <div class="card-footer-top">
              <div class="flags-inline">${renderFlagChips(item.flags)}${stopTag}</div>
              ${metaLine ? `<span class="meta-chip">${escapeHtml(metaLine)}</span>` : ""}
            </div>
            <div class="bt-chip">${escapeHtml(formatBacktestChip(item))}</div>
            ${noteLineHtml}
          </div>
        </article>`;
      })
      .join("");
  } else {
    cardsGrid.classList.add("hidden");
    tableWrap.classList.remove("hidden");
    tableWrap.innerHTML = `<table class="data-table">
      <thead>
        <tr>
          <th>标的</th>
          <th>板块</th>
          <th>状态</th>
          <th>最新价 (${escapeHtml(currency)})</th>
          <th>涨跌幅</th>
          <th>60日回撤</th>
          <th>RSI(14)</th>
          <th>量比</th>
          <th>MA20乖离</th>
          <th>RS20</th>
          <th>20日胜率</th>
          <th>补充信息</th>
        </tr>
      </thead>
      <tbody>
        ${items
          .map((item) => {
            const st = STATE_META[item.state] || STATE_META.NEUTRAL;
            const m = item.metrics || {};
            const btAll = item.backtest?.all_buys;
            const wr = btAll?.win_rate_20d_pct;
            const n20 = btAll?.evaluated_20d;
            const wrText = wr !== null && wr !== undefined && n20 ? `${fmtNum(wr, 0)}% (${n20})` : "-";
            const holding = getEffectiveHolding(item, appState.market, snapshot);
            const noteRec = getNoteRecord(item.ticker, appState.market);
            const starBadge = noteRec?.starred ? '<span class="star-badge">★</span> ' : "";
            const holdBadge = holding
              ? ` <span class="holding-pill ${chgClass(holding.unrealized_pnl_pct)}">持仓 ${fmtPct(holding.unrealized_pnl_pct)}</span>`
              : "";
            const stopBadge = holding?.stop_breached
              ? ' <span class="flag-chip flag-severe">触及止损</span>'
              : "";
            const readyBadge =
              item.state === "WATCH_PULLBACK" && (item.flags || []).includes("PULLBACK_READY")
                ? ' <span class="flag-chip flag-ready">⚡ 待启动</span>'
                : "";
            const wkBadge = (item.flags || []).includes("WEEKLY_UPTREND")
              ? ' <span class="flag-chip flag-positive">周线多头</span>'
              : "";
            return `<tr data-ticker="${escapeHtml(item.ticker)}">
              <td>${starBadge}<strong>${escapeHtml(item.ticker)}</strong> <span class="card-name">${escapeHtml(item.name)}</span>${holdBadge}${stopBadge}</td>
              <td>${escapeHtml(item.sector)}</td>
              <td><span class="state-badge state-${item.state}">${escapeHtml(getStateDisplayLabel(item.state, item.signal_subtype))}</span> ${item.state_changed ? '<span class="new-badge">新</span>' : ""}${readyBadge}${wkBadge}</td>
              <td><strong>${fmtNum(item.price_raw, 2)}</strong></td>
              <td class="${chgClass(item.daily_change_pct)}"><strong>${fmtPct(item.daily_change_pct)}</strong></td>
              <td>${fmtPct(m.dd_60_pct, false)}</td>
              <td>${fmtNum(m.rsi_14, 1)}</td>
              <td>${fmtNum(m.vol_ratio, 2)}</td>
              <td>${fmtPct(m.bias_ma20_pct)}</td>
              <td class="${chgClass(m.rs_20_pct, 1)}"><strong>${fmtPct(m.rs_20_pct, true, 1)}</strong></td>
              <td>${wrText}</td>
              <td style="color:var(--text-muted)">${escapeHtml(formatMarketMetaSummary(item, currency))}</td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>`;
  }
}

function renderAll() {
  const snapshot = appState.snapshots[appState.market];
  if (!snapshot) return;
  renderHeaderAndRegime(snapshot);
  renderKpiStrip(snapshot);
  renderSectorPills(snapshot);
  updateQuickFilterCounters(snapshot);
  updateHoldingsCounter();
  renderItems(snapshot);
}

function populateHoldingEditor(item, snapshot) {
  const currency = snapshot?.currency || "";
  const holding = getEffectiveHolding(item, appState.market, snapshot);
  $("hold-avg-cost").value = holding ? String(holding.avg_cost) : "";
  $("hold-shares").value = holding && holding.shares !== null ? String(holding.shares) : "";
  $("hold-custom-stop").value = holding && holding.custom_stop !== null ? String(holding.custom_stop) : "";

  const summary = $("holding-live-summary");
  if (!holding) {
    summary.className = "holding-live-summary";
    summary.textContent = "未录入持仓（保存后可在 K 线图自动画出成本线与止损线）";
    return;
  }

  const parts = [`成本 ${fmtNum(holding.avg_cost, 2)} ${currency}`];
  if (holding.unrealized_pnl_pct !== null) {
    parts.push(`浮盈 ${fmtPct(holding.unrealized_pnl_pct)}`);
  }
  if (holding.custom_stop !== null) {
    parts.push(`自定义止损 ${fmtNum(holding.custom_stop, 2)}`);
  }
  if (holding.atr_stop !== null) {
    parts.push(`ATR止损 ${fmtNum(holding.atr_stop, 2)}`);
  }
  if (holding.stop_breached) {
    parts.push("⚠️ 已触及止损");
    summary.className = "holding-live-summary text-danger";
  } else {
    summary.className = `holding-live-summary ${chgClass(holding.unrealized_pnl_pct)}`;
  }
  summary.textContent = parts.join(" · ");
}

function populateNoteEditor(item, snapshot) {
  const currency = snapshot?.currency || "";
  const rec = getNoteRecord(item?.ticker, appState.market);
  const starred = Boolean(rec?.starred);
  const starBtn = $("btn-toggle-star");
  if (starBtn) {
    starBtn.classList.toggle("active", starred);
    starBtn.setAttribute("aria-pressed", String(starred));
    starBtn.textContent = starred ? "★ 已关注" : "☆ 关注";
  }
  $("note-target-price").value = rec?.target_price != null ? String(rec.target_price) : "";
  $("note-text").value = rec?.note || "";

  const summary = $("note-live-summary");
  if (!rec || (rec.target_price === null && !rec.note)) {
    summary.className = "holding-live-summary";
    summary.textContent = starred ? "已加入星标关注（可补充目标关注价与复盘备忘）" : "未设置目标价或笔记";
    return;
  }
  const parts = [];
  let hit = false;
  if (rec.target_price !== null) {
    const p = _toFiniteOrNull(item?.price_raw);
    hit = p !== null && p <= rec.target_price;
    parts.push(`目标价 ${fmtNum(rec.target_price, 2)} ${currency}${hit ? " (已触达)" : ""}`);
  }
  if (rec.note) parts.push("已记录备忘");
  summary.className = `holding-live-summary ${hit ? "text-ok" : ""}`;
  summary.textContent = parts.join(" · ");
}

async function openDetailModal(ticker) {
  const snapshot = appState.snapshots[appState.market];
  if (!snapshot) return;
  const target = String(ticker || "").trim().toUpperCase();
  const item = (snapshot.items || []).find((it) => String(it.ticker || "").toUpperCase() === target);
  if (!item) return;

  const reqSeq = ++appState.detailRequestSeq;
  appState.activeItem = item;
  appState.activeChartData = [];
  destroyActiveChart();
  const st = STATE_META[item.state] || STATE_META.NEUTRAL;
  const currency = snapshot.currency || "";

  $("modal-title").textContent = `${item.ticker} · ${item.name}`;
  $("modal-state-badge").className = `state-badge state-${item.state}`;
  $("modal-state-badge").textContent = getStateDisplayLabel(item.state, item.signal_subtype);
  $("modal-changed-badge").classList.toggle("hidden", !item.state_changed);
  $("modal-subtitle").textContent = `${item.sector} · ${RISK_GROUP_LABELS[item.risk_group] || item.risk_group} · 数据日 ${snapshot.as_of}`;
  $("modal-price").textContent = `${fmtNum(item.price_raw, 2)} ${currency}`;
  $("modal-change").className = `modal-change ${chgClass(item.daily_change_pct)}`;
  $("modal-change").textContent = fmtPct(item.daily_change_pct);

  // Flags + meta chips
  const flagHtml = renderFlagChips(item.flags);
  const metaLine = formatMarketMetaSummary(item, currency);
  $("modal-flags").innerHTML = `${flagHtml}${metaLine ? `<span class="mini-tag">${escapeHtml(metaLine)}</span>` : ""}`;

  // Reasons & unmet checks
  const reasons = item.reasons || [];
  $("modal-reasons").innerHTML = reasons.length
    ? reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("")
    : "<li>无</li>";

  const unmet = item.unmet_checks || [];
  $("modal-unmet").innerHTML = unmet.length
    ? unmet.map((u) => `<li>${escapeHtml(u)}</li>`).join("")
    : "<li>当前已直接触发高优先级状态，无额外未满足项。</li>";

  // Backtest
  renderBacktestPanel(item, snapshot);

  // Local holding & note editors + Metrics
  populateHoldingEditor(item, snapshot);
  populateNoteEditor(item, snapshot);
  renderMetricsPanel(item, currency, snapshot);

  // Open modal then load chart (always reset scroll to top)
  $("chart-fallback").classList.add("hidden");
  $("chart-marker-banner").classList.add("hidden");
  $("marker-history-bar").classList.add("hidden");
  $("chart-container").classList.remove("hidden");
  $("chart-legend").textContent = "前复权 K 线加载中...";
  $("detail-modal").classList.remove("hidden");
  const detailBody = $("detail-modal").querySelector(".modal-body");
  if (detailBody) detailBody.scrollTop = 0;
  document.body.style.overflow = "hidden";

  const chartPath = item.chart_path;
  if (!chartPath) {
    showChartFallback("该标的暂无可用图表数据。");
    return;
  }

  const version = snapshot.generated_at_utc || snapshot.as_of || "";
  const cacheKey = `${chartPath}@${version}`;

  try {
    let data = appState.chartCache.get(cacheKey);
    if (!data) {
      const query = version ? `?v=${encodeURIComponent(version)}` : "";
      const res = await fetch(`./data/${chartPath}${query}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
      appState.chartCache.set(cacheKey, data);
    }
    if (
      reqSeq !== appState.detailRequestSeq ||
      appState.activeItem?.ticker !== item.ticker ||
      $("detail-modal").classList.contains("hidden")
    ) {
      return;
    }
    appState.activeChartData = data;
    renderDetailChart(item, data);
  } catch (err) {
    if (
      reqSeq !== appState.detailRequestSeq ||
      appState.activeItem?.ticker !== item.ticker ||
      $("detail-modal").classList.contains("hidden")
    ) {
      return;
    }
    showChartFallback(`K 线数据加载失败：${err.message}`);
  }
}

function hasSubtypePoolBuckets(pool) {
  if (!pool || typeof pool !== "object") return false;
  const rev = pool.right_reversal;
  const tp = pool.trend_pullback;
  if (!rev || typeof rev !== "object" || !tp || typeof tp !== "object") return false;
  const rightTotal = Number(pool.right_buy?.signals_total || 0);
  const subTotal = Number(rev.signals_total || 0) + Number(tp.signals_total || 0);
  return subTotal === rightTotal;
}

function formatBacktestCountLabel(bucket) {
  const total = Number(bucket?.signals_total ?? 0);
  const eval20 = Number(bucket?.evaluated_20d ?? 0);
  if (total <= 0) return { text: "0 次", title: "" };
  if (eval20 < total) {
    return {
      text: `共 ${total} 次 · 满20日 ${eval20} 次`,
      title: "含近 20 个交易日内尚未满期的新触发信号，仅满期样本计入胜率",
    };
  }
  return { text: `${total} 次`, title: "" };
}

function formatPoolBriefWinRate(bucket) {
  const n20 = Number(bucket?.evaluated_20d ?? 0);
  if (!n20 || bucket?.win_rate_20d_pct === null || bucket?.win_rate_20d_pct === undefined) {
    return "样本不足";
  }
  return `${fmtNum(bucket.win_rate_20d_pct, 1)}% (${n20}次)`;
}

function renderBacktestPanel(item, snapshot = appState.snapshots[appState.market]) {
  const el = $("modal-backtest");
  const barsEl = $("modal-backtest-bars");
  const titleEl = $("modal-backtest-title");
  const benchEl = $("modal-backtest-bench");
  const backtest = item?.backtest;

  if (!backtest || !backtest.lookback_bars) {
    if (benchEl) {
      benchEl.className = "bt-bench-bar hidden";
      benchEl.innerHTML = "";
    }
    if (titleEl) titleEl.textContent = "历史信号体检（无未来函数回溯）";
    barsEl.textContent = "";
    el.innerHTML = `<div class="bt-card">暂无历史回溯统计</div>`;
    return;
  }

  const summary = snapshot ? getOrComputePoolSummary(snapshot, 3) : null;
  const pool = summary?.pool || null;
  const minSamples = Number(summary?.min_samples ?? 3);

  if (benchEl) {
    const marketCode = escapeHtml(snapshot?.market || appState.market.toUpperCase());
    const subtypePoolReady = hasSubtypePoolBuckets(pool);
    let activeTarget = null;
    if (item?.state === "RIGHT_BUY" && item?.signal_subtype === "TREND_PULLBACK") {
      activeTarget =
        subtypePoolReady && pool?.trend_pullback
          ? { key: "trend_pullback", label: "顺势回踩", tone: "right" }
          : { key: "right_buy", label: "右侧买点", tone: "right" };
    } else if (item?.state === "RIGHT_BUY") {
      activeTarget =
        subtypePoolReady && pool?.right_reversal
          ? { key: "right_reversal", label: "经典右买", tone: "right" }
          : { key: "right_buy", label: "右侧买点", tone: "right" };
    } else if (item?.state === "LEFT_BUY") {
      activeTarget = { key: "left_buy", label: "左侧买点", tone: "left" };
    }

    if (pool && activeTarget) {
      const b = pool[activeTarget.key] || {};
      const n10 = Number(b.evaluated_10d ?? 0);
      const n20 = Number(b.evaluated_20d ?? 0);
      const has10 =
        n10 > 0 && b.win_rate_10d_pct !== null && b.win_rate_10d_pct !== undefined;
      const has20 =
        n20 > 0 && b.win_rate_20d_pct !== null && b.win_rate_20d_pct !== undefined;
      const stat10 = has10
        ? `${fmtNum(b.win_rate_10d_pct, 1)}% / ${fmtPct(b.avg_return_10d_pct)}`
        : "样本不足";
      const stat20 = has20
        ? `${fmtNum(b.win_rate_20d_pct, 1)}% / ${fmtPct(b.avg_return_20d_pct)}`
        : "样本不足";
      const statMdd =
        b.avg_max_dd_20d_pct !== null && b.avg_max_dd_20d_pct !== undefined
          ? fmtPct(b.avg_max_dd_20d_pct, false)
          : "-";
      benchEl.className = `bt-bench-bar bt-bench-active bt-bench-${activeTarget.tone}`;
      benchEl.innerHTML = `
        <div class="bt-bench-head">
          <span class="bt-bench-badge">${marketCode} 全池参考</span>
          <strong>当前命中「${activeTarget.label}」大样本表现</strong>
          <span class="bt-bench-count">满20日 ${n20} 次</span>
        </div>
        <div class="bt-bench-stats">
          <span class="bt-bench-stat"><span>10日</span><strong>${stat10}</strong></span>
          <span class="bt-bench-stat"><span>20日</span><strong>${stat20}</strong></span>
          <span class="bt-bench-stat"><span>20日均回撤</span><strong>${statMdd}</strong></span>
        </div>
      `;
    } else if (pool && Number(pool.all_buys?.evaluated_20d ?? 0) > 0) {
      const parts = subtypePoolReady
        ? [
            `<span>左买 <strong>${formatPoolBriefWinRate(pool.left_buy)}</strong></span>`,
            `<span>经典右买 <strong>${formatPoolBriefWinRate(pool.right_reversal)}</strong></span>`,
            `<span>顺势回踩 <strong>${formatPoolBriefWinRate(pool.trend_pullback)}</strong></span>`,
          ]
        : [
            `<span>左买 <strong>${formatPoolBriefWinRate(pool.left_buy)}</strong></span>`,
            `<span>右买 <strong>${formatPoolBriefWinRate(pool.right_buy)}</strong></span>`,
            `<span>全部合并 <strong>${formatPoolBriefWinRate(pool.all_buys)}</strong></span>`,
          ];
      benchEl.className = "bt-bench-bar bt-bench-neutral";
      benchEl.innerHTML = `
        <div class="bt-bench-head">
          <span class="bt-bench-badge bt-bench-badge-muted">${marketCode} 全池 20日基准</span>
        </div>
        <div class="bt-bench-stats">${parts.join("")}</div>
      `;
    } else {
      benchEl.className = "bt-bench-bar hidden";
      benchEl.innerHTML = "";
    }
  }

  const approxYears = Math.max(1, Math.round(backtest.lookback_bars / 250));
  if (titleEl) titleEl.textContent = `近 ${approxYears} 年历史信号体检（无未来函数回溯）`;
  barsEl.textContent = `回溯样本：最近 ${backtest.lookback_bars} 个交易日（与图表一致，同类信号 12 日去重）`;
  const cards = [
    { key: "left_buy", title: "左侧买点 (LEFT_BUY)" },
    { key: "right_buy", title: "右侧买点 (RIGHT_BUY)" },
    { key: "all_buys", title: "全部买点合并" },
  ];

  el.innerHTML = cards
    .map((c) => {
      const s = backtest[c.key] || {};
      const eval10 = Number(s.evaluated_10d ?? 0);
      const eval20 = Number(s.evaluated_20d ?? 0);
      const low10 = eval10 > 0 && eval10 < minSamples;
      const low20 = eval20 > 0 && eval20 < minSamples;
      const isLowSample = low20 || (eval20 === 0 && low10);
      const cls10 = low10 ? ' class="bt-val-muted"' : "";
      const cls20 = low20 ? ' class="bt-val-muted"' : "";
      const cnt = formatBacktestCountLabel(s);
      const lowTagHtml = isLowSample
        ? `<span class="bt-low-tag" title="有效样本少于 ${minSamples} 次，单股胜率易受偶然行情影响，建议结合上方全池大样本参考">样本偏少</span>`
        : "";
      const eval10Suffix = eval10 > 0 && eval10 !== eval20 ? ` (${eval10}次)` : "";

      let subFootHtml = "";
      if (c.key === "right_buy" && Number(s.signals_total ?? 0) > 0) {
        const revObj = backtest.right_reversal;
        const tpObj = backtest.trend_pullback;
        if (revObj && typeof revObj === "object" && tpObj && typeof tpObj === "object") {
          const revTot = Number(revObj.signals_total ?? 0);
          const tpTot = Number(tpObj.signals_total ?? 0);
          if (revTot + tpTot === Number(s.signals_total ?? 0)) {
            subFootHtml = `<div class="bt-subfoot">构成：经典右买 ${revTot} 次 · 顺势回踩 ${tpTot} 次</div>`;
          }
        }
      }

      return `<div class="bt-card">
        <div class="bt-title">
          <span>${c.title}</span>
          <span class="bt-title-meta">
            <span${cnt.title ? ` title="${escapeHtml(cnt.title)}"` : ""}>${cnt.text}</span>
            ${lowTagHtml}
          </span>
        </div>
        <div class="bt-row"><span>10日胜率 / 均益</span><strong${cls10}>${eval10 ? `${fmtNum(s.win_rate_10d_pct, 1)}% / ${fmtPct(s.avg_return_10d_pct)}${eval10Suffix}` : "样本不足"}</strong></div>
        <div class="bt-row"><span>20日胜率 / 均益</span><strong${cls20}>${eval20 ? `${fmtNum(s.win_rate_20d_pct, 1)}% / ${fmtPct(s.avg_return_20d_pct)}` : "样本不足"}</strong></div>
        <div class="bt-row"><span>20日平均最大回撤</span><strong${cls20}>${s.avg_max_dd_20d_pct !== null && s.avg_max_dd_20d_pct !== undefined ? fmtPct(s.avg_max_dd_20d_pct, false) : "-"}</strong></div>
        ${subFootHtml}
      </div>`;
    })
    .join("");
}

function renderMetricsPanel(item, currency, snapshot = appState.snapshots[appState.market]) {
  const m = item.metrics || {};
  const meta = item.market_meta || {};
  const holding = getEffectiveHolding(item, appState.market, snapshot);

  const benchSuffix = snapshot?.primary_benchmark ? ` vs ${snapshot.primary_benchmark}` : "";
  const hasWeeklyMa20 = m.weekly_ma20 !== null && m.weekly_ma20 !== undefined;
  const weeklyTrendLabel = !hasWeeklyMa20
    ? "样本不足"
    : (item.flags || []).includes("WEEKLY_UPTREND")
      ? "周线多头"
      : item.state === "RISK_EXIT"
        ? "风控优先"
        : "非多头";

  const cells = [
    ["MA5", fmtNum(m.ma5, 2)],
    ["MA10", fmtNum(m.ma10, 2)],
    ["MA20", fmtNum(m.ma20, 2)],
    ["MA30", fmtNum(m.ma30, 2)],
    ["MA60", fmtNum(m.ma60, 2)],
    ["MA120", fmtNum(m.ma120, 2)],
    ["MA200", fmtNum(m.ma200, 2)],
    ["RSI(14)", fmtNum(m.rsi_14, 2)],
    ["ATR(14)", fmtNum(m.atr_14, 3)],
    ["60日回撤", fmtPct(m.dd_60_pct, false)],
    ["20日量比", fmtNum(m.vol_ratio, 2)],
    ["MA20乖离", fmtPct(m.bias_ma20_pct)],
    [`RS(20)${benchSuffix}`, fmtPct(m.rs_20_pct)],
    [`RS(60)${benchSuffix}`, fmtPct(m.rs_60_pct)],
    ["周线 MA20", fmtNum(m.weekly_ma20, 2)],
    ["周线趋势", weeklyTrendLabel],
  ];

  if (meta.board) {
    cells.push(["交易板块", String(meta.board)]);
  }
  if ("lot_size" in meta) {
    const lotLabel = meta.lot_size
      ? `${meta.lot_size} 股${meta.lot_size_verified === false ? " (未核验)" : ""}`
      : "待核验";
    cells.push(["每手股数", lotLabel]);
    cells.push(["一手门槛", fmtMoney(meta.min_lot_cost, currency)]);
  }
  if ("earnings_date" in meta) {
    cells.push(["下次财报日", meta.earnings_date || "未知"]);
    cells.push(["ADR", meta.adr ? "是" : "否"]);
  }
  if (holding) {
    cells.push(["持仓成本", `${fmtNum(holding.avg_cost, 2)} ${currency}`]);
    cells.push(["持仓浮动盈亏", fmtPct(holding.unrealized_pnl_pct)]);
    cells.push(["ATR 动态止损", fmtNum(holding.atr_stop, 2)]);
    if (holding.custom_stop !== null && holding.custom_stop !== undefined) {
      cells.push(["自定义止损", fmtNum(holding.custom_stop, 2)]);
    }
  }

  $("modal-metrics").innerHTML = cells
    .map(
      ([k, v]) => `<div class="metric-cell">
        <div class="metric-cell-label">${escapeHtml(k)}</div>
        <div class="metric-cell-val">${escapeHtml(v)}</div>
      </div>`
    )
    .join("");
}

function showChartFallback(msg) {
  destroyActiveChart();
  $("chart-container").classList.add("hidden");
  $("chart-marker-banner").classList.add("hidden");
  $("marker-history-bar").classList.add("hidden");
  const fb = $("chart-fallback");
  fb.textContent = msg;
  fb.classList.remove("hidden");
}

function destroyActiveChart() {
  for (const sub of appState.activeSubCharts || []) {
    try {
      sub.chart.remove();
    } catch {
      // Ignore already-removed sub-charts.
    }
  }
  appState.activeSubCharts = [];
  if (appState.activeChart) {
    appState.activeChart.remove();
    appState.activeChart = null;
    appState.activeChartSeries = {};
  }
  $("macd-pane")?.classList.add("hidden");
  $("rs-pane")?.classList.add("hidden");
}

function _computeMacd(bars, palette = null) {
  const closes = bars.map((b) => _toFiniteOrNull(b.close));
  const ema = (vals, period) => {
    const out = new Array(vals.length).fill(null);
    const k = 2 / (period + 1);
    let seedSum = 0;
    let seedCnt = 0;
    let prev = null;
    for (let i = 0; i < vals.length; i++) {
      const v = vals[i];
      if (v === null) continue;
      if (prev === null) {
        seedSum += v;
        seedCnt += 1;
        if (seedCnt === period) {
          prev = seedSum / period;
          out[i] = prev;
        }
      } else {
        prev = v * k + prev * (1 - k);
        out[i] = prev;
      }
    }
    return out;
  };

  const ema12 = ema(closes, 12);
  const ema26 = ema(closes, 26);
  const dif = bars.map((_, i) =>
    ema12[i] !== null && ema26[i] !== null ? ema12[i] - ema26[i] : null
  );
  const dea = ema(dif, 9);
  const byTime = new Map();
  const difData = [];
  const deaData = [];
  const histData = [];
  const macdUpColor = palette?.macdUp || "rgba(16, 185, 129, 0.55)";
  const macdDownColor = palette?.macdDown || "rgba(244, 63, 94, 0.55)";
  for (let i = 0; i < bars.length; i++) {
    const t = bars[i].time;
    const d = dif[i];
    const e = dea[i];
    const h = d !== null && e !== null ? (d - e) * 2 : null;
    // Emit Lightweight Charts whitespace { time } on warmup bars so sub-pane logical
    // indices match the primary candlestick chart 1:1 with zero horizontal offset.
    difData.push(d !== null ? { time: t, value: Number(d.toFixed(4)) } : { time: t });
    deaData.push(e !== null ? { time: t, value: Number(e.toFixed(4)) } : { time: t });
    histData.push(
      h !== null
        ? {
            time: t,
            value: Number(h.toFixed(4)),
            color: h >= 0 ? macdUpColor : macdDownColor,
          }
        : { time: t }
    );
    byTime.set(t, { dif: d, dea: e, hist: h });
  }
  return { difData, deaData, histData, byTime };
}

function _computeRsSeries(bars) {
  const rsVals = bars.map((b) => _toFiniteOrNull(b.rs));
  const rsData = [];
  const rsMa20Data = [];
  const byTime = new Map();
  let sum = 0;
  let validCnt = 0;
  let hasValidRs = false;
  let hasValidRsMa20 = false;
  for (let i = 0; i < bars.length; i++) {
    const t = bars[i].time;
    const v = rsVals[i];
    if (v !== null) {
      sum += v;
      validCnt += 1;
      hasValidRs = true;
      rsData.push({ time: t, value: Number(v.toFixed(3)) });
    } else {
      rsData.push({ time: t });
    }
    if (i >= 20) {
      const old = rsVals[i - 20];
      if (old !== null) {
        sum -= old;
        validCnt -= 1;
      }
    }
    // Allow up to 2 benchmark holiday gaps in a 20-bar window so RS_MA20 stays continuous.
    const ma20 = i + 1 >= 20 && validCnt >= 18 ? Number((sum / validCnt).toFixed(3)) : null;
    if (ma20 !== null) {
      hasValidRsMa20 = true;
      rsMa20Data.push({ time: t, value: ma20 });
    } else {
      rsMa20Data.push({ time: t });
    }
    byTime.set(t, { rs: v, rsMa20: ma20 });
  }
  return { rsData, rsMa20Data, byTime, hasValidRs, hasValidRsMa20 };
}

function _isoWeekKey(dateStr) {
  const [y, m, d] = dateStr.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  const dayNum = dt.getUTCDay() || 7;
  dt.setUTCDate(dt.getUTCDate() + 4 - dayNum);
  const yearStart = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
  const weekNo = Math.ceil(((dt - yearStart) / 86400000 + 1) / 7);
  return `${dt.getUTCFullYear()}-W${String(weekNo).padStart(2, "0")}`;
}

function _computeSmasForBars(bars) {
  const periods = [5, 10, 20, 30, 60, 120, 200];
  const closes = bars.map((b) => (b.close != null ? Number(b.close) : NaN));
  for (const p of periods) {
    let sum = 0;
    let validCount = 0;
    for (let i = 0; i < bars.length; i++) {
      const c = closes[i];
      if (Number.isFinite(c)) {
        sum += c;
        validCount += 1;
      }
      if (i >= p) {
        const old = closes[i - p];
        if (Number.isFinite(old)) {
          sum -= old;
          validCount -= 1;
        }
      }
      bars[i][`ma${p}`] = i + 1 >= p && validCount === p ? Number((sum / p).toFixed(4)) : null;
    }
  }
  return bars;
}

function resampleBars(dailyBars, timeframe) {
  if (timeframe === "daily" || !Array.isArray(dailyBars) || !dailyBars.length) {
    const timeToPeriod = new Map(dailyBars.map((b) => [b.time, b.time]));
    return { bars: dailyBars, timeToPeriod };
  }

  const keyFn = timeframe === "weekly" ? _isoWeekKey : (t) => t.slice(0, 7);
  const groups = new Map();
  for (const b of dailyBars) {
    if (b.open == null || b.high == null || b.low == null || b.close == null) continue;
    const k = keyFn(b.time);
    let g = groups.get(k);
    if (!g) {
      g = {
        time: b.time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
        volume: b.volume || 0,
        rs: _toFiniteOrNull(b.rs),
        dates: [b.time],
      };
      groups.set(k, g);
    } else {
      g.time = b.time; // Last trading day of the week/month
      g.high = Math.max(g.high, b.high);
      g.low = Math.min(g.low, b.low);
      g.close = b.close;
      g.volume += b.volume || 0;
      const curRs = _toFiniteOrNull(b.rs);
      if (curRs !== null) g.rs = curRs;
      g.dates.push(b.time);
    }
  }

  const aggBars = [];
  const timeToPeriod = new Map();
  for (const g of groups.values()) {
    for (const dt of g.dates) {
      timeToPeriod.set(dt, g.time);
    }
    aggBars.push({
      time: g.time,
      open: Number(g.open.toFixed(4)),
      high: Number(g.high.toFixed(4)),
      low: Number(g.low.toFixed(4)),
      close: Number(g.close.toFixed(4)),
      volume: Math.round(g.volume),
      rs: g.rs,
    });
  }

  _computeSmasForBars(aggBars);
  return { bars: aggBars, timeToPeriod };
}

function applyChartVisibleRange(chart, barCount) {
  if (!chart || !barCount) return;
  if (appState.chartTimeframe !== "daily" || appState.chartRange === "all") {
    chart.timeScale().fitContent();
    return;
  }
  const win = Number(appState.chartRange) || 180;
  if (barCount <= win) {
    chart.timeScale().fitContent();
  } else {
    chart.timeScale().setVisibleLogicalRange({
      from: barCount - win,
      to: barCount + 5,
    });
  }
}

function renderDetailChart(item, dailyBars, options = {}) {
  destroyActiveChart();
  const container = $("chart-container");
  const fallback = $("chart-fallback");

  if (!window.LightweightCharts) {
    showChartFallback("无法加载 TradingView Lightweight Charts 图表库（请检查网络连接）。");
    return;
  }
  if (!Array.isArray(dailyBars) || !dailyBars.length) {
    showChartFallback("该标的暂无足够 K 线数据。");
    return;
  }

  fallback.classList.add("hidden");
  container.classList.remove("hidden");

  const { bars, timeToPeriod } = resampleBars(dailyBars, appState.chartTimeframe);
  const rangeGrp = $("range-group");
  if (rangeGrp) {
    rangeGrp.classList.toggle("is-invisible", appState.chartTimeframe !== "daily");
    rangeGrp.setAttribute("aria-hidden", String(appState.chartTimeframe !== "daily"));
  }

  const isLight = document.documentElement.getAttribute("data-theme") === "light";
  const chart = window.LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height: container.clientHeight,
    layout: {
      background: { type: "solid", color: isLight ? "#f8fafd" : "#182235" },
      textColor: isLight ? "#334155" : "#93a4be",
    },
    grid: {
      vertLines: { color: isLight ? "#e2e8f0" : "#223049" },
      horzLines: { color: isLight ? "#e2e8f0" : "#223049" },
    },
    rightPriceScale: {
      borderColor: isLight ? "#cbd5e1" : "#2b3b59",
      minimumWidth: 68,
      scaleMargins: { top: 0.08, bottom: 0.22 },
    },
    timeScale: {
      borderColor: isLight ? "#cbd5e1" : "#2b3b59",
      timeVisible: false,
      rightOffset: 5,
    },
    crosshair: {
      mode: 0, // CrosshairMode.Normal: smooth free-gliding crosshair without vertical snapping flicker
      vertLine: {
        color: isLight ? "rgba(71, 85, 105, 0.42)" : "rgba(148, 163, 184, 0.36)",
        width: 1,
        style: 2,
        labelBackgroundColor: isLight ? "#334155" : "#25334d",
      },
      horzLine: {
        color: isLight ? "rgba(71, 85, 105, 0.34)" : "rgba(148, 163, 184, 0.28)",
        width: 1,
        style: 2,
        labelBackgroundColor: isLight ? "#334155" : "#25334d",
      },
    },
  });

  const palette = getUpDownPalette(isLight);
  const candleSeries = chart.addCandlestickSeries({
    upColor: palette.up,
    downColor: palette.down,
    borderUpColor: palette.up,
    borderDownColor: palette.down,
    wickUpColor: palette.up,
    wickDownColor: palette.down,
  });

  const candleData = bars
    .filter((b) => b.open != null && b.high != null && b.low != null && b.close != null)
    .map((b) => ({
      time: b.time,
      open: b.open,
      high: b.high,
      low: b.low,
      close: b.close,
    }));
  candleSeries.setData(candleData);

  const volSeries = chart.addHistogramSeries({
    priceFormat: { type: "volume" },
    priceScaleId: "",
    lastValueVisible: false,
    priceLineVisible: false,
  });
  volSeries.priceScale().applyOptions({
    scaleMargins: { top: 0.82, bottom: 0 },
  });
  const volUpColor = palette.volUp;
  const volDownColor = palette.volDown;
  volSeries.setData(
    bars
      .filter((b) => b.volume != null)
      .map((b) => ({
        time: b.time,
        value: b.volume,
        color: b.close >= b.open ? volUpColor : volDownColor,
      }))
  );

  const maSeriesMap = {};
  for (const ma of MA_CONFIGS) {
    const series = chart.addLineSeries({
      color: ma.color,
      lineWidth: ma.width,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      visible: $(ma.chkId).checked,
    });
    series.setData(
      bars
        .filter((b) => b[ma.key] != null)
        .map((b) => ({ time: b.time, value: b[ma.key] }))
    );
    maSeriesMap[ma.key] = series;
  }

  const barMap = new Map();
  const barIndexByTime = new Map();
  bars.forEach((b, idx) => {
    barMap.set(b.time, { bar: b, prev: idx > 0 ? bars[idx - 1] : null });
    barIndexByTime.set(b.time, idx);
  });
  // Keep full per-period signal details for the bottom info bar, while deduplicating
  // same-side markers per bar (and merging adjacent-month same-side labels by priority
  // on monthly bars) so marker text never overlaps on canvas.
  const markerBySide = new Map();
  const markerInfoByTime = new Map();
  for (const mk of item.chart_markers || []) {
    const mappedTime = timeToPeriod.get(mk.time);
    if (!mappedTime || !barMap.has(mappedTime) || !STATE_META[mk.state]) continue;
    const m = STATE_META[mk.state];
    const sideKey = `${mappedTime}:${m.pos}`;
    const existing = markerBySide.get(sideKey);
    const curPrio = MARKER_PRIORITY[mk.state] ?? 99;
    const prevPrio = existing ? (MARKER_PRIORITY[existing.state] ?? 99) : 999;
    if (!existing || curPrio < prevPrio) {
      markerBySide.set(sideKey, {
        state: mk.state,
        subtype: mk.subtype || null,
        time: mappedTime,
        position: m.pos,
        color: m.color,
        shape: m.shape,
        text: getMarkerShortLabel(mk.state, mk.subtype),
      });
    }
    const list = markerInfoByTime.get(mappedTime) || [];
    list.push({
      state: mk.state,
      subtype: mk.subtype || null,
      mappedTime,
      originalTime: mk.time,
      price: mk.price,
      reason: mk.reason || "",
    });
    markerInfoByTime.set(mappedTime, list);
  }
  const rawMarkers = [...markerBySide.values()].sort((a, b) => a.time.localeCompare(b.time));
  const markers = [];
  const lastMarkerByPos = new Map();
  for (const mk of rawMarkers) {
    if (appState.chartTimeframe === "monthly") {
      const idx = barIndexByTime.get(mk.time);
      const prev = lastMarkerByPos.get(mk.position);
      if (idx !== undefined && prev && idx - prev.idx <= 1) {
        const curPrio = MARKER_PRIORITY[mk.state] ?? 99;
        if (curPrio < prev.prio) {
          markers[prev.outIdx] = {
            time: mk.time,
            position: mk.position,
            color: mk.color,
            shape: mk.shape,
            text: mk.text,
          };
          lastMarkerByPos.set(mk.position, { idx, prio: curPrio, outIdx: prev.outIdx });
        }
        continue;
      }
      if (idx !== undefined) {
        lastMarkerByPos.set(mk.position, {
          idx,
          prio: MARKER_PRIORITY[mk.state] ?? 99,
          outIdx: markers.length,
        });
      }
    }
    markers.push({
      time: mk.time,
      position: mk.position,
      color: mk.color,
      shape: mk.shape,
      text: mk.text,
    });
  }
  markers.sort((a, b) => a.time.localeCompare(b.time));

  if ($("chk-markers").checked) {
    candleSeries.setMarkers(markers);
  }

  // Dynamic holding cost / stop horizontal price lines on chart.
  const snapshot = appState.snapshots[appState.market];
  const lastBarClose = bars[bars.length - 1]?.close;
  const chartScale =
    item.price_raw && item.price_raw > 0 && lastBarClose && lastBarClose > 0
      ? lastBarClose / item.price_raw
      : 1.0;
  let activeHoldingLines = [];
  const syncHoldingPriceLines = () => {
    for (const line of activeHoldingLines) {
      try {
        candleSeries.removePriceLine(line);
      } catch {
        // Ignore already-removed lines.
      }
    }
    activeHoldingLines = [];
    if (!$("chk-holding-lines").checked) return;
    const holding = getEffectiveHolding(item, appState.market, snapshot);
    const noteRec = getNoteRecord(item.ticker, appState.market);

    const addLine = (rawPrice, title, color, lineStyle) => {
      if (rawPrice === null || rawPrice === undefined || !Number.isFinite(rawPrice) || rawPrice <= 0) {
        return;
      }
      const pl = candleSeries.createPriceLine({
        price: Number((rawPrice * chartScale).toFixed(4)),
        color,
        lineWidth: 1.5,
        lineStyle,
        axisLabelVisible: true,
        title,
      });
      activeHoldingLines.push(pl);
    };

    if (holding) {
      addLine(holding.avg_cost, `成本 ${fmtNum(holding.avg_cost, 2)}`, "#38bdf8", 2);
      if (holding.custom_stop !== null) {
        addLine(holding.custom_stop, `止损 ${fmtNum(holding.custom_stop, 2)}`, "#f43f5e", 0);
      }
      if (holding.atr_stop !== null && holding.atr_stop > 0) {
        addLine(holding.atr_stop, `ATR止损 ${fmtNum(holding.atr_stop, 2)}`, "#f59e0b", 1);
      }
    }
    if (noteRec?.target_price && noteRec.target_price > 0) {
      addLine(noteRec.target_price, `目标 ${fmtNum(noteRec.target_price, 2)}`, "#a855f7", 2);
    }
  };
  syncHoldingPriceLines();

  // Render clickable recent marker pills so users can jump straight to any historical signal.
  const historyBar = $("marker-history-bar");
  const allMarkersDesc = [...(item.chart_markers || [])]
    .filter((mk) => {
      const mt = timeToPeriod.get(mk.time);
      return mt && barMap.has(mt) && STATE_META[mk.state];
    })
    .reverse()
    .slice(0, 10);
  if (allMarkersDesc.length) {
    historyBar.innerHTML =
      `<span class="marker-history-label">历史信号（点击定位查看原因）：</span>` +
      allMarkersDesc
        .map((mk) => {
          const mt = timeToPeriod.get(mk.time);
          const sm = STATE_META[mk.state];
          const shortLbl = getMarkerShortLabel(mk.state, mk.subtype);
          return `<button type="button" class="marker-pill marker-pill-${mk.state}" data-bar-time="${escapeHtml(mt)}" title="${escapeHtml(mk.reason || sm.label)}">${escapeHtml(mk.time)} ${escapeHtml(shortLbl)}</button>`;
        })
        .join("");
    historyBar.classList.remove("hidden");
  } else {
    historyBar.classList.add("hidden");
    historyBar.innerHTML = "";
  }

  let pinnedMarkerTime =
    options.preservePinnedTime && barMap.has(options.preservePinnedTime)
      ? options.preservePinnedTime
      : null;
  if (pinnedMarkerTime) {
    historyBar.querySelectorAll(".marker-pill").forEach((p) => {
      p.classList.toggle("active", p.dataset.barTime === pinnedMarkerTime);
    });
  }
  let lastBannerKey = "";
  const renderMarkerBanner = (barTime, force = false) => {
    const bannerEl = $("chart-marker-banner");
    if (!allMarkersDesc.length) {
      bannerEl.classList.add("hidden");
      bannerEl.innerHTML = "";
      lastBannerKey = "";
      return;
    }
    bannerEl.classList.remove("hidden");
    const hoveredInfos = markerInfoByTime.get(barTime) || [];
    const activeInfos = hoveredInfos.length
      ? hoveredInfos
      : pinnedMarkerTime
        ? markerInfoByTime.get(pinnedMarkerTime) || []
        : [];
    const nextKey = activeInfos.length
      ? activeInfos.map((i) => `${i.originalTime}:${i.state}`).join("|")
      : "__placeholder__";
    if (!force && nextKey === lastBannerKey) return;
    lastBannerKey = nextKey;

    if (!activeInfos.length) {
      bannerEl.classList.remove("has-marker");
      bannerEl.innerHTML =
        '<div class="marker-banner-placeholder">移动十字线到带标注 K 线，或点击下方历史信号查看当天触发原因</div>';
      return;
    }
    bannerEl.classList.add("has-marker");
    bannerEl.innerHTML = activeInfos
      .map((info) => {
        const sm = STATE_META[info.state] || STATE_META.NEUTRAL;
        const dispLabel = getStateDisplayLabel(info.state, info.subtype);
        const reasonTxt = info.reason || `当日触发 ${dispLabel} 信号`;
        return `<div class="marker-banner-line">
          <span class="state-badge state-${info.state}">${escapeHtml(dispLabel)}</span>
          <span class="marker-banner-date">${escapeHtml(info.originalTime)}</span>
          <span class="marker-banner-reason">${escapeHtml(reasonTxt)}</span>
        </div>`;
      })
      .join("");
  };

  // Optional synchronized MACD & RS sub-panes (default OFF for uncluttered primary chart).
  const showMacd = Boolean($("chk-macd")?.checked);
  const showRs = Boolean($("chk-rs")?.checked);
  const subChartEntries = [];
  const makeSubChartOptions = (el) => ({
    width: el.clientWidth,
    height: el.clientHeight,
    layout: {
      background: { type: "solid", color: isLight ? "#f8fafd" : "#182235" },
      textColor: isLight ? "#334155" : "#93a4be",
    },
    grid: {
      vertLines: { color: isLight ? "#e2e8f0" : "#223049" },
      horzLines: { color: isLight ? "#e2e8f0" : "#223049" },
    },
    rightPriceScale: {
      borderColor: isLight ? "#cbd5e1" : "#2b3b59",
      minimumWidth: 68,
    },
    timeScale: {
      borderColor: isLight ? "#cbd5e1" : "#2b3b59",
      timeVisible: false,
      rightOffset: 5,
    },
    crosshair: {
      mode: 0,
      vertLine: {
        color: isLight ? "rgba(71, 85, 105, 0.42)" : "rgba(148, 163, 184, 0.36)",
        width: 1,
        style: 2,
        labelVisible: false,
      },
      horzLine: {
        color: isLight ? "rgba(71, 85, 105, 0.3)" : "rgba(148, 163, 184, 0.25)",
        width: 1,
        style: 2,
        labelBackgroundColor: isLight ? "#334155" : "#25334d",
      },
    },
  });

  let macdModel = null;
  if (showMacd) {
    $("macd-pane").classList.remove("hidden");
    const mcEl = $("macd-container");
    macdModel = _computeMacd(bars, palette);
    const macdChart = window.LightweightCharts.createChart(mcEl, makeSubChartOptions(mcEl));
    const histS = macdChart.addHistogramSeries({
      priceLineVisible: false,
      lastValueVisible: false,
    });
    histS.setData(macdModel.histData);
    const difS = macdChart.addLineSeries({
      color: "#38bdf8",
      lineWidth: 1.5,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    difS.setData(macdModel.difData);
    const deaS = macdChart.addLineSeries({
      color: "#f59e0b",
      lineWidth: 1.4,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    deaS.setData(macdModel.deaData);
    subChartEntries.push({ chart: macdChart, el: mcEl });
  } else {
    $("macd-pane").classList.add("hidden");
  }

  let rsModel = null;
  const benchName = snapshot?.primary_benchmark || "基准指数";
  if (showRs) {
    $("rs-pane").classList.remove("hidden");
    const rsEl = $("rs-container");
    rsModel = _computeRsSeries(bars);
    if (rsModel.hasValidRs) {
      rsEl.classList.remove("hidden");
      const rsChart = window.LightweightCharts.createChart(rsEl, makeSubChartOptions(rsEl));
      const rsLineS = rsChart.addLineSeries({
        color: "#06b6d4",
        lineWidth: 1.7,
        priceLineVisible: false,
        lastValueVisible: true,
        crosshairMarkerVisible: false,
      });
      rsLineS.setData(rsModel.rsData);
      if (rsModel.hasValidRsMa20) {
        const rsMaS = rsChart.addLineSeries({
          color: "#f59e0b",
          lineWidth: 1.3,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        rsMaS.setData(rsModel.rsMa20Data);
      }
      subChartEntries.push({ chart: rsChart, el: rsEl });
    } else {
      rsEl.classList.add("hidden");
      $("rs-legend").textContent = `RS 相对强弱曲线 (vs ${benchName})：当前历史图表暂未包含 RS 序列，重新扫描后自动展示`;
    }
  } else {
    $("rs-pane").classList.add("hidden");
  }
  appState.activeSubCharts = subChartEntries;

  const updateSubLegends = (barTime) => {
    if (macdModel) {
      const mv = macdModel.byTime.get(barTime);
      if (mv && mv.dif !== null) {
        const hCls = chgClass(mv.hist);
        $("macd-legend").innerHTML =
          `<strong>MACD(12,26,9)</strong> &nbsp; <span style="color:#38bdf8">DIF ${fmtNum(mv.dif, 3)}</span> &nbsp; <span style="color:#f59e0b">DEA ${fmtNum(mv.dea, 3)}</span> &nbsp; <span class="${hCls}">柱 ${fmtSignedNum(mv.hist, 3)}</span>`;
      } else {
        $("macd-legend").textContent = "MACD(12,26,9) 数据预热中";
      }
    }
    if (rsModel && rsModel.hasValidRs) {
      const rv = rsModel.byTime.get(barTime);
      if (rv && rv.rs !== null) {
        const maPart =
          rv.rsMa20 !== null
            ? ` &nbsp; <span style="color:#f59e0b">RS_MA20 ${fmtNum(rv.rsMa20, 2)}</span> (${rv.rs >= rv.rsMa20 ? '<span class="chg-pos">强于均线</span>' : '<span class="chg-neg">弱于均线</span>'})`
            : "";
        $("rs-legend").innerHTML =
          `<strong>RS 相对强弱 (vs ${escapeHtml(benchName)}，起点=100)</strong> &nbsp; <span style="color:#06b6d4">RS ${fmtNum(rv.rs, 2)}</span>${maPart}`;
      } else {
        $("rs-legend").textContent = `RS 相对强弱 (vs ${benchName})：该交易日基准缺失`;
      }
    }
  };

  const tfLabel = { daily: "日线", weekly: "周线", monthly: "月线" }[appState.chartTimeframe] || "日线";
  let hoveredEntry =
    (pinnedMarkerTime && barMap.get(pinnedMarkerTime)) || barMap.get(bars[bars.length - 1].time);
  let lastLegendTime = null;
  const updateLegend = (entry, force = false) => {
    if (!entry || !entry.bar) return;
    hoveredEntry = entry;
    if (!force && entry.bar.time === lastLegendTime) return;
    lastLegendTime = entry.bar.time;
    const { bar, prev } = entry;
    const refClose = prev && prev.close != null && prev.close > 0 ? prev.close : bar.open;
    let chgHtml = "";
    if (refClose != null && refClose > 0 && bar.close != null) {
      const diff = bar.close - refClose;
      const pct = (diff / refClose) * 100;
      const amp =
        bar.high != null && bar.low != null ? ((bar.high - bar.low) / refClose) * 100 : null;
      const cls = chgClass(pct);
      const ampStr = amp !== null ? ` 振幅 ${amp.toFixed(2)}%` : "";
      chgHtml = ` <span class="legend-chg ${cls}">${fmtSignedNum(diff, 2)} (${fmtPct(pct)})</span>${ampStr}`;
    }
    const volHtml = bar.volume != null ? ` · 量 ${fmtVolume(bar.volume)}` : "";
    const activeMas = MA_CONFIGS.filter((ma) => $(ma.chkId).checked).map(
      (ma) => `<span style="color:${ma.color}">${ma.label} ${fmtNum(bar[ma.key], 2)}</span>`
    );
    const maHtml = activeMas.length
      ? `<div class="legend-ma-row">${activeMas.join(" &nbsp; ")}</div>`
      : "";
    $("chart-legend").innerHTML =
      `<div class="legend-ohlc-row"><strong>[${tfLabel}] ${escapeHtml(bar.time)}</strong> &nbsp; 开 ${fmtNum(bar.open, 2)} 高 ${fmtNum(bar.high, 2)} 低 ${fmtNum(bar.low, 2)} 收 <strong>${fmtNum(bar.close, 2)}</strong>${chgHtml}${volHtml}</div>${maHtml}`;
    renderMarkerBanner(bar.time, force);
    updateSubLegends(bar.time);
  };
  updateLegend(hoveredEntry, true);

  const allCharts = [chart, ...subChartEntries.map((s) => s.chart)];
  let syncingRange = false;
  for (const c of allCharts) {
    c.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (syncingRange || !range) return;
      syncingRange = true;
      for (const other of allCharts) {
        if (other !== c) {
          try {
            other.timeScale().setVisibleLogicalRange(range);
          } catch {
            // Ignore transient range mismatch on sparse series.
          }
        }
      }
      syncingRange = false;
    });
    c.subscribeCrosshairMove((param) => {
      if (!param || !param.time) {
        updateLegend(barMap.get(bars[bars.length - 1].time));
        return;
      }
      const entry = barMap.get(String(param.time));
      if (entry) updateLegend(entry);
    });
  }

  if (options.preserveLogicalRange) {
    chart.timeScale().setVisibleLogicalRange(options.preserveLogicalRange);
  } else {
    applyChartVisibleRange(chart, candleData.length);
  }
  const initRange = chart.timeScale().getVisibleLogicalRange();
  if (initRange) {
    for (const s of subChartEntries) {
      try {
        s.chart.timeScale().setVisibleLogicalRange(initRange);
      } catch {
        // Ignore sparse initial range.
      }
    }
  }
  appState.activeChart = chart;
  appState.activeChartSeries = {
    candleSeries,
    maSeriesMap,
    markers,
    barCount: candleData.length,
    refreshLegend: () => updateLegend(hoveredEntry, true),
    syncHoldingPriceLines,
    getPinnedTime: () => pinnedMarkerTime,
    clearPinnedTime: () => {
      pinnedMarkerTime = null;
      const latest = barMap.get(bars[bars.length - 1].time);
      updateLegend(latest, true);
    },
    focusBarTime: (barTime) => {
      const idx = barIndexByTime.get(barTime);
      const entry = barMap.get(barTime);
      if (idx === undefined || !entry) return;
      pinnedMarkerTime = barTime;
      const half = appState.chartTimeframe === "daily" ? 45 : 20;
      const from = Math.max(0, idx - half);
      const to = Math.min(bars.length + 5, idx + half);
      chart.timeScale().setVisibleLogicalRange({ from, to });
      updateLegend(entry, true);
    },
  };
}

function closeDetailModal() {
  appState.detailRequestSeq += 1;
  $("detail-modal").classList.add("hidden");
  if ($("pool-audit-modal").classList.contains("hidden")) {
    document.body.style.overflow = "";
  }
  destroyActiveChart();
  appState.activeItem = null;
  appState.activeChartData = [];
}

function renderHoldingsManagerList() {
  const container = $("holdings-list");
  const holdingRows = [];
  const noteRows = [];
  for (const m of SUPPORTED_MARKETS) {
    const snap = appState.snapshots[m];
    const currency = snap?.currency || m.toUpperCase();
    const itemMap = new Map((snap?.items || []).map((it) => [String(it.ticker).toUpperCase(), it]));
    for (const [tk, rec] of Object.entries(appState.localHoldings[m] || {})) {
      const item = itemMap.get(tk);
      const eff = item ? getEffectiveHolding(item, m, snap) : null;
      holdingRows.push({ market: m, ticker: tk, name: item?.name || tk, currency, rec, eff });
    }
    for (const [tk, rec] of Object.entries(appState.localNotes[m] || {})) {
      const item = itemMap.get(tk);
      noteRows.push({ market: m, ticker: tk, name: item?.name || tk, currency, rec, item });
    }
  }
  if (!holdingRows.length && !noteRows.length) {
    container.innerHTML = `<div class="status-banner">尚未录入任何本地持仓、星标关注或复盘笔记。点击任意股票卡片后，在详情页即可维护并自动在 K 线画线。</div>`;
    return;
  }

  const sections = [];
  if (holdingRows.length) {
    sections.push(
      `<div class="local-mgr-heading">我的持仓 (${holdingRows.length})</div>` +
        holdingRows
          .map((r) => {
            const pnlHtml =
              r.eff?.unrealized_pnl_pct != null
                ? `<span class="chg-val ${chgClass(r.eff.unrealized_pnl_pct)}">${fmtPct(r.eff.unrealized_pnl_pct)}</span>`
                : "";
            const stopTxt = r.rec.custom_stop ? ` · 止损 ${fmtNum(r.rec.custom_stop, 2)}` : "";
            const sharesTxt = r.rec.shares ? ` · ${r.rec.shares}股` : "";
            return `<div class="holding-row-item" data-market="${r.market}" data-ticker="${escapeHtml(r.ticker)}">
              <div>
                <strong>[${r.market.toUpperCase()}] ${escapeHtml(r.ticker)}</strong>
                <span class="card-name">${escapeHtml(r.name)}</span>
                <div class="hint-text">成本 ${fmtNum(r.rec.avg_cost, 2)} ${escapeHtml(r.currency)}${sharesTxt}${stopTxt}</div>
              </div>
              <div class="holding-row-right">
                ${pnlHtml}
                <button type="button" class="icon-btn holding-jump-btn" data-market="${r.market}" data-ticker="${escapeHtml(r.ticker)}">看图</button>
              </div>
            </div>`;
          })
          .join("")
    );
  }

  if (noteRows.length) {
    sections.push(
      `<div class="local-mgr-heading">星标关注与复盘笔记 (${noteRows.length})</div>` +
        noteRows
          .map((r) => {
            const starHtml = r.rec.starred ? '<span class="star-badge">★</span> ' : "";
            const tpTxt = r.rec.target_price
              ? `目标关注价 ${fmtNum(r.rec.target_price, 2)} ${escapeHtml(r.currency)}`
              : "";
            const noteTxt = r.rec.note ? `📝 ${escapeHtml(r.rec.note)}` : "";
            const metaLine = [tpTxt, noteTxt].filter(Boolean).join(" · ") || "已标星重点关注";
            return `<div class="holding-row-item" data-market="${r.market}" data-ticker="${escapeHtml(r.ticker)}">
              <div>
                ${starHtml}<strong>[${r.market.toUpperCase()}] ${escapeHtml(r.ticker)}</strong>
                <span class="card-name">${escapeHtml(r.name)}</span>
                <div class="hint-text">${metaLine}</div>
              </div>
              <div class="holding-row-right">
                <button type="button" class="icon-btn holding-jump-btn" data-market="${r.market}" data-ticker="${escapeHtml(r.ticker)}">看图</button>
              </div>
            </div>`;
          })
          .join("")
    );
  }

  container.innerHTML = sections.join("");
}

function showHoldingsIoStatus(msg, isError = false) {
  const el = $("holdings-io-status");
  el.textContent = msg;
  el.className = `hint-text ${isError ? "text-danger" : "text-ok"}`;
  el.classList.remove("hidden");
}

function _toFiniteOrNull(v) {
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function _aggregateBacktestBucketJs(items, bucketKey) {
  let sigTotal = 0;
  let eval10 = 0;
  let eval20 = 0;
  let win10Num = 0;
  let ret10Num = 0;
  let win20Num = 0;
  let ret20Num = 0;
  let mdd20Num = 0;
  let mdd20Den = 0;

  for (const it of items) {
    if ((it.flags || []).includes("FETCH_FAILED")) continue;
    const bt = it.backtest?.[bucketKey] || {};
    sigTotal += Number(bt.signals_total || 0);

    const n10 = Number(bt.evaluated_10d || 0);
    const wr10 = _toFiniteOrNull(bt.win_rate_10d_pct);
    const ar10 = _toFiniteOrNull(bt.avg_return_10d_pct);
    if (n10 > 0 && wr10 !== null && ar10 !== null) {
      eval10 += n10;
      win10Num += wr10 * n10;
      ret10Num += ar10 * n10;
    }

    const n20 = Number(bt.evaluated_20d || 0);
    const wr20 = _toFiniteOrNull(bt.win_rate_20d_pct);
    const ar20 = _toFiniteOrNull(bt.avg_return_20d_pct);
    const mdd20 = _toFiniteOrNull(bt.avg_max_dd_20d_pct);
    if (n20 > 0 && wr20 !== null && ar20 !== null) {
      eval20 += n20;
      win20Num += wr20 * n20;
      ret20Num += ar20 * n20;
      if (mdd20 !== null) {
        mdd20Num += mdd20 * n20;
        mdd20Den += n20;
      }
    }
  }

  return {
    signals_total: sigTotal,
    evaluated_10d: eval10,
    win_rate_10d_pct: eval10 > 0 ? Number((win10Num / eval10).toFixed(1)) : null,
    avg_return_10d_pct: eval10 > 0 ? Number((ret10Num / eval10).toFixed(2)) : null,
    evaluated_20d: eval20,
    win_rate_20d_pct: eval20 > 0 ? Number((win20Num / eval20).toFixed(1)) : null,
    avg_return_20d_pct: eval20 > 0 ? Number((ret20Num / eval20).toFixed(2)) : null,
    avg_max_dd_20d_pct: mdd20Den > 0 ? Number((mdd20Num / mdd20Den).toFixed(2)) : null,
  };
}

function getOrComputePoolSummary(snapshot, minSamples = 3) {
  if (snapshot?.pool_summary && snapshot.pool_summary.pool) {
    return snapshot.pool_summary;
  }
  const items = Array.isArray(snapshot?.items) ? snapshot.items : [];
  const validItems = items.filter((it) => !(it.flags || []).includes("FETCH_FAILED"));
  const hasSubtypes =
    validItems.length > 0 &&
    validItems.every(
      (it) =>
        it.backtest &&
        typeof it.backtest.right_reversal === "object" &&
        it.backtest.right_reversal !== null &&
        typeof it.backtest.trend_pullback === "object" &&
        it.backtest.trend_pullback !== null
    );
  const pool = {
    left_buy: _aggregateBacktestBucketJs(validItems, "left_buy"),
    right_buy: _aggregateBacktestBucketJs(validItems, "right_buy"),
    ...(hasSubtypes
      ? {
          right_reversal: _aggregateBacktestBucketJs(validItems, "right_reversal"),
          trend_pullback: _aggregateBacktestBucketJs(validItems, "trend_pullback"),
        }
      : {}),
    all_buys: _aggregateBacktestBucketJs(validItems, "all_buys"),
  };

  const bySec = new Map();
  for (const it of validItems) {
    const sec = it.sector || "未分类";
    if (!bySec.has(sec)) bySec.set(sec, []);
    bySec.get(sec).push(it);
  }
  const secSource =
    Array.isArray(snapshot?.sector_summary) && snapshot.sector_summary.length
      ? snapshot.sector_summary
      : [...bySec.keys()].map((sec) => ({
          sector: sec,
          count: bySec.get(sec).length,
          valid_count: bySec.get(sec).length,
          avg_rs_20_pct: null,
          avg_rs_60_pct: null,
          weekly_uptrend_count: bySec
            .get(sec)
            .filter((x) => (x.flags || []).includes("WEEKLY_UPTREND")).length,
          strength_tier: "UNKNOWN",
        }));

  const sectors = secSource.map((row) => {
    const secItems = bySec.get(row.sector) || [];
    const agg = _aggregateBacktestBucketJs(secItems, "all_buys");
    return {
      sector: row.sector,
      count: row.count ?? secItems.length,
      valid_count: row.valid_count ?? secItems.length,
      avg_rs_20_pct: _toFiniteOrNull(row.avg_rs_20_pct),
      avg_rs_60_pct: _toFiniteOrNull(row.avg_rs_60_pct),
      weekly_uptrend_count: row.weekly_uptrend_count ?? 0,
      strength_tier: row.strength_tier || "UNKNOWN",
      evaluated_20d: agg.evaluated_20d,
      win_rate_20d_pct: agg.win_rate_20d_pct,
      avg_return_20d_pct: agg.avg_return_20d_pct,
      avg_max_dd_20d_pct: agg.avg_max_dd_20d_pct,
    };
  });

  const stockRows = validItems.map((it) => {
    const btAll = it.backtest?.all_buys || {};
    const m = it.metrics || {};
    return {
      ticker: it.ticker,
      name: it.name || it.ticker,
      sector: it.sector || "",
      state: it.state || "",
      rs_20_pct: _toFiniteOrNull(m.rs_20_pct),
      rs_60_pct: _toFiniteOrNull(m.rs_60_pct),
      weekly_uptrend: (it.flags || []).includes("WEEKLY_UPTREND"),
      evaluated_20d: Number(btAll.evaluated_20d || 0),
      win_rate_20d_pct: _toFiniteOrNull(btAll.win_rate_20d_pct),
      avg_return_20d_pct: _toFiniteOrNull(btAll.avg_return_20d_pct),
      avg_max_dd_20d_pct: _toFiniteOrNull(btAll.avg_max_dd_20d_pct),
    };
  });

  const ranked = stockRows
    .filter((r) => r.evaluated_20d >= minSamples && r.win_rate_20d_pct !== null)
    .sort((a, b) => {
      if (b.win_rate_20d_pct !== a.win_rate_20d_pct) return b.win_rate_20d_pct - a.win_rate_20d_pct;
      const ra = a.avg_return_20d_pct ?? -Infinity;
      const rb = b.avg_return_20d_pct ?? -Infinity;
      if (rb !== ra) return rb - ra;
      if (b.evaluated_20d !== a.evaluated_20d) return b.evaluated_20d - a.evaluated_20d;
      return String(a.ticker).localeCompare(String(b.ticker));
    });

  const lowSample = stockRows.filter(
    (r) => r.evaluated_20d < minSamples || r.win_rate_20d_pct === null
  );

  return {
    stock_count: items.length,
    valid_stock_count: validItems.length,
    min_samples: minSamples,
    pool,
    sectors,
    ranked_stocks: ranked,
    low_sample_stocks: lowSample,
  };
}

function renderPoolAuditModal(snapshot) {
  if (!snapshot) return;
  const summary = getOrComputePoolSummary(snapshot, 3);
  const marketLabel = snapshot.market || appState.market.toUpperCase();
  const bench = snapshot.primary_benchmark || "-";
  $("pool-audit-title").textContent = `[${marketLabel}] 全池 5 年历史体检与板块强弱榜`;
  $("pool-audit-subtitle").textContent =
    `数据日 ${snapshot.as_of || "-"} · 基准 ${bench} · 有效标的 ${summary.valid_stock_count}/${summary.stock_count} · 全部胜率/均益按样本数严格加权`;

  const bucketCards = [
    { key: "left_buy", title: "左侧买点 (LEFT_BUY)" },
    { key: "right_buy", title: "右侧买点 (RIGHT_BUY)" },
    { key: "all_buys", title: "全部买点合并" },
  ];

  const renderPoolBucketCard = (c, extraCls = "") => {
    const b = summary.pool?.[c.key] || {};
    const cnt = formatBacktestCountLabel(b);
    const n10 = Number(b.evaluated_10d ?? 0);
    const n20 = Number(b.evaluated_20d ?? 0);
    const n10Suffix = n10 > 0 && n10 !== n20 ? ` (${n10}次)` : "";
    return `<div class="bt-card${extraCls ? ` ${extraCls}` : ""}">
      <div class="bt-title"><span>${c.title}</span><span${cnt.title ? ` title="${escapeHtml(cnt.title)}"` : ""}>${cnt.text}</span></div>
      <div class="bt-row"><span>10日胜率 / 均益</span><strong>${n10 ? `${fmtNum(b.win_rate_10d_pct, 1)}% / ${fmtPct(b.avg_return_10d_pct)}${n10Suffix}` : "样本不足"}</strong></div>
      <div class="bt-row"><span>20日胜率 / 均益</span><strong>${n20 ? `${fmtNum(b.win_rate_20d_pct, 1)}% / ${fmtPct(b.avg_return_20d_pct)} (${n20}次)` : "样本不足"}</strong></div>
      <div class="bt-row"><span>20日平均最大回撤</span><strong>${b.avg_max_dd_20d_pct !== null && b.avg_max_dd_20d_pct !== undefined ? fmtPct(b.avg_max_dd_20d_pct, false) : "-"}</strong></div>
    </div>`;
  };

  const poolCardsHtml = bucketCards.map((c) => renderPoolBucketCard(c)).join("");

  const subtypeCardsHtml = hasSubtypePoolBuckets(summary.pool)
    ? `<div class="backtest-subtype-grid">
        ${[
          { key: "right_reversal", title: "↳ 经典右买 (RIGHT_REVERSAL)" },
          { key: "trend_pullback", title: "↳ 顺势回踩 (TREND_PULLBACK)" },
        ]
          .map((c) => renderPoolBucketCard(c, "bt-card-subtype"))
          .join("")}
      </div>`
    : "";

  const sectors = summary.sectors || [];
  const sectorRowsHtml = sectors
    .map((s) => {
      const denom = s.valid_count ?? s.count ?? 0;
      const wrText =
        s.win_rate_20d_pct !== null && s.win_rate_20d_pct !== undefined
          ? `${fmtNum(s.win_rate_20d_pct, 1)}% (${s.evaluated_20d})`
          : `- (${s.evaluated_20d ?? 0})`;
      const tierBadge =
        s.strength_tier === "STRONG"
          ? '<span class="flag-chip flag-positive">强</span>'
          : s.strength_tier === "WEAK"
            ? '<span class="flag-chip flag-severe">弱</span>'
            : s.strength_tier === "NEUTRAL"
              ? '<span class="mini-tag">中</span>'
              : '<span class="mini-tag">未知</span>';
      return `<tr data-audit-sector="${escapeHtml(s.sector)}" tabindex="0" role="button" title="点击筛选该板块">
        <td><strong>${escapeHtml(s.sector)}</strong> ${tierBadge}</td>
        <td>${s.count ?? 0}</td>
        <td class="${chgClass(s.avg_rs_20_pct, 1)}"><strong>${fmtPct(s.avg_rs_20_pct, true, 1)}</strong></td>
        <td class="${chgClass(s.avg_rs_60_pct, 1)}">${fmtPct(s.avg_rs_60_pct, true, 1)}</td>
        <td>${s.weekly_uptrend_count ?? 0}/${denom}</td>
        <td><strong>${wrText}</strong></td>
        <td class="${chgClass(s.avg_return_20d_pct)}">${fmtPct(s.avg_return_20d_pct)}</td>
        <td>${s.avg_max_dd_20d_pct !== null && s.avg_max_dd_20d_pct !== undefined ? fmtPct(s.avg_max_dd_20d_pct, false) : "-"}</td>
      </tr>`;
    })
    .join("");

  const topN = 8;
  const ranked = summary.ranked_stocks || [];
  const topList = ranked.slice(0, topN);
  const remaining = ranked.slice(topN);
  const bottomList = remaining.length ? remaining.slice(-Math.min(topN, remaining.length)).reverse() : [];

  const renderRankRow = (r) => {
    const wkTag = r.weekly_uptrend ? '<span class="flag-chip flag-positive">周线多头</span>' : "";
    const rsHtml =
      typeof r.rs_20_pct === "number" && Number.isFinite(r.rs_20_pct)
        ? `<span class="rs-chip ${chgClass(r.rs_20_pct, 1)}">RS20 ${fmtPct(r.rs_20_pct, true, 1)}</span>`
        : "";
    const scoreCls = Number(r.win_rate_20d_pct) >= 50 ? "chg-pos" : "chg-neg";
    return `<button type="button" class="pool-rank-row" data-audit-ticker="${escapeHtml(r.ticker)}">
      <div class="pool-rank-main">
        <div class="pool-rank-title">
          <strong>${escapeHtml(r.ticker)}</strong>
          <span class="card-name">${escapeHtml(r.name)}</span>
          <span class="mini-tag">${escapeHtml(r.sector)}</span>
          ${wkTag}
        </div>
        <div class="pool-rank-meta">
          <span>20日均益 <strong class="${chgClass(r.avg_return_20d_pct)}">${fmtPct(r.avg_return_20d_pct)}</strong></span>
          <span>回撤 ${r.avg_max_dd_20d_pct !== null && r.avg_max_dd_20d_pct !== undefined ? fmtPct(r.avg_max_dd_20d_pct, false) : "-"}</span>
          ${rsHtml}
        </div>
      </div>
      <div class="pool-rank-score ${scoreCls}">
        <strong>${fmtNum(r.win_rate_20d_pct, 1)}%</strong>
        <span>${r.evaluated_20d}次样本</span>
      </div>
    </button>`;
  };

  const lowSamples = summary.low_sample_stocks || [];
  const lowSampleHtml = lowSamples.length
    ? `<div class="pool-low-sample">
        <strong>样本不足 (&lt;${summary.min_samples ?? 3}次) 暂未参与排名（点击看图）：</strong>
        <div class="pool-low-pills">
          ${lowSamples
            .map(
              (r) =>
                `<button type="button" class="marker-pill" data-audit-ticker="${escapeHtml(r.ticker)}">${escapeHtml(r.ticker)} ${escapeHtml(r.name)} (${r.evaluated_20d}次)</button>`
            )
            .join("")}
        </div>
      </div>`
    : "";

  $("pool-audit-body").innerHTML = `
    <div class="detail-box pool-audit-section">
      <h3>1. 市场总览（近 5 年无未来函数回溯，按样本数加权）</h3>
      <div class="backtest-grid">${poolCardsHtml}</div>
      ${subtypeCardsHtml}
    </div>

    <div class="detail-box pool-audit-section">
      <div class="section-head-row">
        <h3>2. 板块强弱 × 历史胜率对照（按 RS20 降序，点击行筛选板块）</h3>
        <span class="hint-text">相对基准 ${escapeHtml(bench)}</span>
      </div>
      <div class="table-wrap">
        <table class="data-table pool-sector-table">
          <thead>
            <tr>
              <th>板块</th>
              <th>家数</th>
              <th>RS20</th>
              <th>RS60</th>
              <th>周线多头</th>
              <th>20日胜率(样本)</th>
              <th>20日均益</th>
              <th>20日均回撤</th>
            </tr>
          </thead>
          <tbody>${sectorRowsHtml}</tbody>
        </table>
      </div>
    </div>

    <div class="detail-two-col">
      <div class="detail-box">
        <h3>3. 个股历史胜率 Top ${topList.length}（点击直达 K 线）</h3>
        <div class="pool-rank-list">
          ${topList.length ? topList.map((r) => renderRankRow(r)).join("") : '<div class="hint-text">暂无满足样本门槛的标的</div>'}
        </div>
      </div>
      <div class="detail-box">
        <h3>4. 历史胜率偏低观察 Bottom ${bottomList.length}（评估替换/调参）</h3>
        <div class="pool-rank-list">
          ${bottomList.length ? bottomList.map((r) => renderRankRow(r)).join("") : '<div class="hint-text">所有达标标的均已在 Top 榜展示</div>'}
        </div>
      </div>
    </div>

    ${lowSampleHtml}
  `;
}

function closePoolAuditModal() {
  $("pool-audit-modal").classList.add("hidden");
  if ($("detail-modal").classList.contains("hidden")) {
    document.body.style.overflow = "";
  }
}

function bindEvents() {
  document.querySelectorAll(".market-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.market;
      if (!target || target === appState.market) return;
      appState.market = target;
      appState.stateFilter = "ALL";
      appState.sectorFilter = "ALL";
      document.querySelectorAll(".market-tab").forEach((b) => {
        const isAct = b.dataset.market === target;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", String(isAct));
      });
      renderAll();
    });
  });

  $("kpi-strip").addEventListener("click", (e) => {
    const btn = e.target.closest(".kpi-pill");
    if (!btn) return;
    appState.stateFilter = btn.dataset.state || "ALL";
    renderKpiStrip(appState.snapshots[appState.market]);
    renderItems(appState.snapshots[appState.market]);
  });

  $("sector-pills").addEventListener("click", (e) => {
    const btn = e.target.closest(".sector-pill");
    if (!btn) return;
    appState.sectorFilter = btn.dataset.sector || "ALL";
    renderSectorPills(appState.snapshots[appState.market]);
    renderItems(appState.snapshots[appState.market]);
  });

  $("search-input").addEventListener("input", (e) => {
    appState.search = e.target.value || "";
    renderItems(appState.snapshots[appState.market]);
  });

  $("risk-filter").addEventListener("change", (e) => {
    appState.riskFilter = e.target.value;
    renderItems(appState.snapshots[appState.market]);
  });

  $("sort-select").addEventListener("change", (e) => {
    appState.sortBy = e.target.value;
    renderItems(appState.snapshots[appState.market]);
  });

  $("btn-starred-only").addEventListener("click", () => {
    appState.starredOnly = !appState.starredOnly;
    updateQuickFilterCounters(appState.snapshots[appState.market]);
    renderItems(appState.snapshots[appState.market]);
  });

  $("btn-ready-only").addEventListener("click", () => {
    appState.readyOnly = !appState.readyOnly;
    updateQuickFilterCounters(appState.snapshots[appState.market]);
    renderItems(appState.snapshots[appState.market]);
  });

  $("btn-weekly-only").addEventListener("click", () => {
    appState.weeklyOnly = !appState.weeklyOnly;
    updateQuickFilterCounters(appState.snapshots[appState.market]);
    renderItems(appState.snapshots[appState.market]);
  });

  $("btn-changed-only").addEventListener("click", () => {
    appState.changedOnly = !appState.changedOnly;
    updateQuickFilterCounters(appState.snapshots[appState.market]);
    renderItems(appState.snapshots[appState.market]);
  });

  $("btn-holdings-only").addEventListener("click", () => {
    appState.holdingsOnly = !appState.holdingsOnly;
    updateHoldingsCounter();
    renderItems(appState.snapshots[appState.market]);
  });

  $("btn-pool-audit").addEventListener("click", () => {
    const snap = appState.snapshots[appState.market];
    if (!snap) return;
    renderPoolAuditModal(snap);
    $("pool-audit-modal").classList.remove("hidden");
    $("pool-audit-body").scrollTop = 0;
    document.body.style.overflow = "hidden";
  });
  $("btn-close-pool-audit").addEventListener("click", closePoolAuditModal);
  $("pool-audit-modal").addEventListener("click", (e) => {
    if (e.target === $("pool-audit-modal")) closePoolAuditModal();
  });
  const handlePoolAuditSelect = (target) => {
    const tkEl = target.closest("[data-audit-ticker]");
    if (tkEl?.dataset.auditTicker) {
      closePoolAuditModal();
      openDetailModal(tkEl.dataset.auditTicker);
      return;
    }
    const secEl = target.closest("[data-audit-sector]");
    if (secEl?.dataset.auditSector) {
      closePoolAuditModal();
      appState.stateFilter = "ALL";
      appState.riskFilter = "ALL";
      appState.starredOnly = false;
      appState.readyOnly = false;
      appState.weeklyOnly = false;
      appState.changedOnly = false;
      appState.holdingsOnly = false;
      appState.search = "";
      appState.sectorFilter = secEl.dataset.auditSector;
      if ($("risk-filter")) $("risk-filter").value = "ALL";
      if ($("search-input")) $("search-input").value = "";
      renderAll();
      $("sector-pills")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  };
  $("pool-audit-body").addEventListener("click", (e) => {
    handlePoolAuditSelect(e.target);
  });
  $("pool-audit-body").addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      const row = e.target.closest("tr[data-audit-sector]");
      if (row) {
        e.preventDefault();
        handlePoolAuditSelect(row);
      }
    }
  });

  $("btn-holdings-backup").addEventListener("click", () => {
    $("holdings-io-status").classList.add("hidden");
    renderHoldingsManagerList();
    $("holdings-modal").classList.remove("hidden");
    const hBody = $("holdings-modal").querySelector(".modal-body");
    if (hBody) hBody.scrollTop = 0;
  });
  $("btn-close-holdings").addEventListener("click", () => {
    $("holdings-modal").classList.add("hidden");
  });
  $("holdings-modal").addEventListener("click", (e) => {
    if (e.target === $("holdings-modal")) $("holdings-modal").classList.add("hidden");
  });

  $("holdings-list").addEventListener("click", (e) => {
    const btn = e.target.closest(".holding-jump-btn");
    if (!btn) return;
    const targetMkt = btn.dataset.market;
    const targetTk = btn.dataset.ticker;
    if (!targetMkt || !appState.snapshots[targetMkt]) return;
    $("holdings-modal").classList.add("hidden");
    if (targetMkt !== appState.market) {
      appState.market = targetMkt;
      appState.stateFilter = "ALL";
      appState.sectorFilter = "ALL";
      document.querySelectorAll(".market-tab").forEach((b) => {
        const isAct = b.dataset.market === targetMkt;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", String(isAct));
      });
      renderAll();
    }
    if (targetTk) openDetailModal(targetTk);
  });

  $("btn-export-holdings").addEventListener("click", () => {
    const payload = JSON.stringify(
      {
        version: 2,
        exported_at: new Date().toISOString(),
        holdings: appState.localHoldings,
        notes: appState.localNotes,
      },
      null,
      2
    );
    const blob = new Blob([payload], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `stock-swing-radar-backup-${new Date().toISOString().slice(0, 10)}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showHoldingsIoStatus("已导出本地持仓与复盘笔记 JSON 备份文件。");
  });

  $("btn-import-holdings").addEventListener("click", () => {
    $("holdings-import-file").value = "";
    $("holdings-import-file").click();
  });

  $("holdings-import-file").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text());
      if (!_isPlainObject(parsed)) {
        showHoldingsIoStatus("导入失败：JSON 根节点必须为对象。", true);
        return;
      }
      const srcHoldings = _isPlainObject(parsed.holdings) ? parsed.holdings : parsed;
      const srcNotes = _isPlainObject(parsed.notes) ? parsed.notes : null;
      const mergedHoldings = _emptyMarketBuckets();
      const mergedNotes = _emptyMarketBuckets();
      for (const m of SUPPORTED_MARKETS) {
        mergedHoldings[m] = { ...(appState.localHoldings[m] || {}) };
        mergedNotes[m] = { ...(appState.localNotes[m] || {}) };
      }
      let importedHoldings = 0;
      let importedNotes = 0;
      for (const m of SUPPORTED_MARKETS) {
        if (_isPlainObject(srcHoldings?.[m])) {
          for (const [tk, rec] of Object.entries(srcHoldings[m])) {
            const clean = sanitizeHoldingRecord(rec);
            if (clean) {
              mergedHoldings[m][String(tk).toUpperCase()] = clean;
              importedHoldings += 1;
            }
          }
        }
        if (_isPlainObject(srcNotes?.[m])) {
          for (const [tk, rec] of Object.entries(srcNotes[m])) {
            const clean = sanitizeNoteRecord(rec);
            if (clean) {
              mergedNotes[m][String(tk).toUpperCase()] = clean;
              importedNotes += 1;
            }
          }
        }
      }
      if (!importedHoldings && !importedNotes) {
        showHoldingsIoStatus("未在文件中找到有效的持仓或笔记记录。", true);
        return;
      }
      appState.localHoldings = mergedHoldings;
      appState.localNotes = mergedNotes;
      saveLocalHoldings();
      saveLocalNotes();
      renderHoldingsManagerList();
      updateQuickFilterCounters(appState.snapshots[appState.market]);
      updateHoldingsCounter();
      renderItems(appState.snapshots[appState.market]);
      if (appState.activeItem) {
        const snap = appState.snapshots[appState.market];
        populateHoldingEditor(appState.activeItem, snap);
        populateNoteEditor(appState.activeItem, snap);
        renderMetricsPanel(appState.activeItem, snap?.currency || "", snap);
        appState.activeChartSeries.syncHoldingPriceLines?.();
      }
      showHoldingsIoStatus(`成功导入 ${importedHoldings} 条持仓与 ${importedNotes} 条星标/笔记记录。`);
    } catch (err) {
      showHoldingsIoStatus(`导入失败：${err.message}`, true);
    }
  });

  $("btn-clear-all-holdings").addEventListener("click", () => {
    const hasAny = SUPPORTED_MARKETS.some(
      (m) =>
        Object.keys(appState.localHoldings[m] || {}).length > 0 ||
        Object.keys(appState.localNotes[m] || {}).length > 0
    );
    if (
      hasAny &&
      !window.confirm(
        "确定要清空浏览器中保存的全部本地持仓、星标关注、目标关注价和复盘笔记吗？此操作不可撤销（建议先导出 JSON 备份）。"
      )
    ) {
      return;
    }
    appState.localHoldings = _emptyMarketBuckets();
    appState.localNotes = _emptyMarketBuckets();
    saveLocalHoldings();
    saveLocalNotes();
    renderHoldingsManagerList();
    updateQuickFilterCounters(appState.snapshots[appState.market]);
    updateHoldingsCounter();
    renderItems(appState.snapshots[appState.market]);
    if (appState.activeItem) {
      const snap = appState.snapshots[appState.market];
      populateHoldingEditor(appState.activeItem, snap);
      populateNoteEditor(appState.activeItem, snap);
      renderMetricsPanel(appState.activeItem, snap?.currency || "", snap);
      appState.activeChartSeries.syncHoldingPriceLines?.();
    }
    showHoldingsIoStatus("已清空全部浏览器本地持仓与复盘笔记。");
  });

  $("btn-toggle-star").addEventListener("click", () => {
    const item = appState.activeItem;
    const snap = appState.snapshots[appState.market];
    if (!item || !snap) return;
    const cur = getNoteRecord(item.ticker, appState.market) || {
      starred: false,
      target_price: null,
      note: "",
    };
    setNoteRecord(item.ticker, { ...cur, starred: !cur.starred }, appState.market);
    populateNoteEditor(item, snap);
    updateQuickFilterCounters(snap);
    renderItems(snap);
  });

  $("btn-save-note").addEventListener("click", () => {
    const item = appState.activeItem;
    const snap = appState.snapshots[appState.market];
    if (!item || !snap) return;
    const rawTp = $("note-target-price").value;
    if (rawTp !== "" && (!Number.isFinite(Number(rawTp)) || Number(rawTp) <= 0)) {
      const summary = $("note-live-summary");
      summary.className = "holding-live-summary text-danger";
      summary.textContent = "目标关注价须大于 0（留空则不画线）";
      return;
    }
    const cur = getNoteRecord(item.ticker, appState.market);
    setNoteRecord(
      item.ticker,
      {
        starred: Boolean(cur?.starred),
        target_price: rawTp === "" ? null : Number(rawTp),
        note: $("note-text").value,
      },
      appState.market
    );
    populateNoteEditor(item, snap);
    updateQuickFilterCounters(snap);
    renderItems(snap);
    appState.activeChartSeries.syncHoldingPriceLines?.();
  });

  $("btn-clear-note").addEventListener("click", () => {
    const item = appState.activeItem;
    const snap = appState.snapshots[appState.market];
    if (!item || !snap) return;
    const cur = getNoteRecord(item.ticker, appState.market);
    setNoteRecord(
      item.ticker,
      { starred: Boolean(cur?.starred), target_price: null, note: "" },
      appState.market
    );
    populateNoteEditor(item, snap);
    updateQuickFilterCounters(snap);
    renderItems(snap);
    appState.activeChartSeries.syncHoldingPriceLines?.();
  });

  $("btn-save-holding").addEventListener("click", () => {
    const item = appState.activeItem;
    const snap = appState.snapshots[appState.market];
    if (!item || !snap) return;
    const clean = sanitizeHoldingRecord({
      avg_cost: $("hold-avg-cost").value,
      shares: $("hold-shares").value,
      custom_stop: $("hold-custom-stop").value,
    });
    if (!clean) {
      const summary = $("holding-live-summary");
      summary.className = "holding-live-summary text-danger";
      summary.textContent = "请输入大于 0 的有效持仓成本价";
      return;
    }
    const tkKey = String(item.ticker).toUpperCase();
    appState.localHoldings[appState.market][tkKey] = clean;
    saveLocalHoldings();
    populateHoldingEditor(item, snap);
    renderMetricsPanel(item, snap.currency || "", snap);
    updateHoldingsCounter();
    renderItems(snap);
    appState.activeChartSeries.syncHoldingPriceLines?.();
  });

  $("btn-clear-holding").addEventListener("click", () => {
    const item = appState.activeItem;
    const snap = appState.snapshots[appState.market];
    if (!item || !snap) return;
    const tkKey = String(item.ticker).toUpperCase();
    delete appState.localHoldings[appState.market][tkKey];
    saveLocalHoldings();
    populateHoldingEditor(item, snap);
    renderMetricsPanel(item, snap.currency || "", snap);
    updateHoldingsCounter();
    renderItems(snap);
    appState.activeChartSeries.syncHoldingPriceLines?.();
  });

  $("marker-history-bar").addEventListener("click", (e) => {
    const pill = e.target.closest(".marker-pill");
    if (!pill?.dataset.barTime) return;
    const wasActive = pill.classList.contains("active");
    $("marker-history-bar").querySelectorAll(".marker-pill").forEach((p) => {
      p.classList.toggle("active", !wasActive && p === pill);
    });
    if (wasActive) {
      appState.activeChartSeries.clearPinnedTime?.();
    } else {
      appState.activeChartSeries.focusBarTime?.(pill.dataset.barTime);
    }
  });

  document.querySelectorAll(".view-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.viewMode = btn.dataset.view;
      document.querySelectorAll(".view-btn").forEach((b) =>
        b.classList.toggle("active", b.dataset.view === appState.viewMode)
      );
      renderItems(appState.snapshots[appState.market]);
    });
  });

  $("cards-grid").addEventListener("click", (e) => {
    const card = e.target.closest(".stock-card");
    if (card?.dataset.ticker) openDetailModal(card.dataset.ticker);
  });

  $("table-wrap").addEventListener("click", (e) => {
    const row = e.target.closest("tr[data-ticker]");
    if (row?.dataset.ticker) openDetailModal(row.dataset.ticker);
  });

  $("btn-close-detail").addEventListener("click", closeDetailModal);
  $("detail-modal").addEventListener("click", (e) => {
    if (e.target === $("detail-modal")) closeDetailModal();
  });

  $("btn-guide").addEventListener("click", () => {
    $("guide-modal").classList.remove("hidden");
    const gBody = $("guide-modal").querySelector(".modal-body");
    if (gBody) gBody.scrollTop = 0;
  });
  $("btn-close-guide").addEventListener("click", () => {
    $("guide-modal").classList.add("hidden");
  });
  $("guide-modal").addEventListener("click", (e) => {
    if (e.target === $("guide-modal")) $("guide-modal").classList.add("hidden");
  });

  $("btn-color-scheme")?.addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-color-scheme") || "intl";
    setColorScheme(cur === "cn" ? "intl" : "cn");
  });

  $("btn-theme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    setTheme(cur === "dark" ? "light" : "dark");
  });

  const saveMaPrefs = () => {
    const prefs = {};
    for (const ma of MA_CONFIGS) {
      prefs[ma.key] = $(ma.chkId).checked;
    }
    try {
      localStorage.setItem("ssr_ma_prefs", JSON.stringify(prefs));
    } catch {
      // Ignore storage errors in restricted browsing modes.
    }
  };

  try {
    const saved = JSON.parse(localStorage.getItem("ssr_ma_prefs") || "{}");
    for (const ma of MA_CONFIGS) {
      if (typeof saved[ma.key] === "boolean") {
        $(ma.chkId).checked = saved[ma.key];
      }
    }
  } catch {
    // Ignore malformed localStorage entries.
  }

  for (const ma of MA_CONFIGS) {
    $(ma.chkId).addEventListener("change", (e) => {
      const s = appState.activeChartSeries.maSeriesMap?.[ma.key];
      if (s) s.applyOptions({ visible: e.target.checked });
      if (appState.activeChartSeries.refreshLegend) {
        appState.activeChartSeries.refreshLegend();
      }
      saveMaPrefs();
    });
  }

  document.querySelectorAll(".tf-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tf = btn.dataset.tf;
      if (!tf || tf === appState.chartTimeframe) return;
      appState.chartTimeframe = tf;
      document.querySelectorAll(".tf-btn").forEach((b) =>
        b.classList.toggle("active", b.dataset.tf === tf)
      );
      if (appState.activeItem && appState.activeChartData.length) {
        renderDetailChart(appState.activeItem, appState.activeChartData);
      }
    });
  });

  document.querySelectorAll(".range-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rng = btn.dataset.range;
      if (!rng) return;
      appState.chartRange = rng;
      document.querySelectorAll(".range-btn").forEach((b) =>
        b.classList.toggle("active", b.dataset.range === rng)
      );
      if (appState.activeChart && appState.activeChartSeries.barCount) {
        applyChartVisibleRange(appState.activeChart, appState.activeChartSeries.barCount);
      }
    });
  });

  $("chk-markers").addEventListener("change", (e) => {
    const { candleSeries, markers } = appState.activeChartSeries;
    if (candleSeries) {
      candleSeries.setMarkers(e.target.checked ? markers || [] : []);
    }
  });

  $("chk-holding-lines").addEventListener("change", () => {
    appState.activeChartSeries.syncHoldingPriceLines?.();
  });

  const saveSubchartPrefs = () => {
    try {
      localStorage.setItem(
        SUBCHART_PREFS_KEY,
        JSON.stringify({
          macd: Boolean($("chk-macd")?.checked),
          rs: Boolean($("chk-rs")?.checked),
        })
      );
    } catch {
      // Ignore storage errors.
    }
  };
  try {
    const savedSub = JSON.parse(localStorage.getItem(SUBCHART_PREFS_KEY) || "{}");
    if (typeof savedSub.macd === "boolean") $("chk-macd").checked = savedSub.macd;
    if (typeof savedSub.rs === "boolean") $("chk-rs").checked = savedSub.rs;
  } catch {
    // Ignore malformed localStorage entries.
  }

  for (const subId of ["chk-macd", "chk-rs"]) {
    $(subId).addEventListener("change", () => {
      saveSubchartPrefs();
      if (appState.activeItem && appState.activeChartData.length) {
        const prevRange = appState.activeChart?.timeScale().getVisibleLogicalRange() || null;
        const prevPinned = appState.activeChartSeries?.getPinnedTime?.() || null;
        renderDetailChart(appState.activeItem, appState.activeChartData, {
          preserveLogicalRange: prevRange,
          preservePinnedTime: prevPinned,
        });
      }
    });
  }

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("detail-modal").classList.contains("hidden")) {
        closeDetailModal();
      } else if (!$("pool-audit-modal").classList.contains("hidden")) {
        closePoolAuditModal();
      } else if (!$("holdings-modal").classList.contains("hidden")) {
        $("holdings-modal").classList.add("hidden");
      } else if (!$("guide-modal").classList.contains("hidden")) {
        $("guide-modal").classList.add("hidden");
      }
    }
  });

  window.addEventListener("resize", () => {
    if (appState.activeChart) {
      const c = $("chart-container");
      appState.activeChart.applyOptions({ width: c.clientWidth, height: c.clientHeight });
    }
    for (const sub of appState.activeSubCharts || []) {
      if (sub.chart && sub.el && sub.el.clientWidth > 0) {
        sub.chart.applyOptions({ width: sub.el.clientWidth, height: sub.el.clientHeight });
      }
    }
  });
}

async function init() {
  loadLocalHoldings();
  loadLocalNotes();
  let savedTheme = "dark";
  let savedColorScheme = "intl";
  try {
    savedTheme = localStorage.getItem("ssr_theme") || "dark";
    savedColorScheme = localStorage.getItem(COLOR_SCHEME_KEY) || "intl";
  } catch {
    // Ignore storage errors in restricted browsing modes.
  }
  setTheme(savedTheme);
  setColorScheme(savedColorScheme);
  bindEvents();

  const params = new URLSearchParams(window.location.search);
  const reqMarket = (params.get("market") || "").toLowerCase();
  if (SUPPORTED_MARKETS.includes(reqMarket)) {
    appState.market = reqMarket;
    document.querySelectorAll(".market-tab").forEach((b) => {
      const isAct = b.dataset.market === reqMarket;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-selected", String(isAct));
    });
  }

  const results = await Promise.allSettled(
    SUPPORTED_MARKETS.map((m) => fetchMarketSnapshot(m))
  );
  SUPPORTED_MARKETS.forEach((m, idx) => {
    if (results[idx].status === "fulfilled") appState.snapshots[m] = results[idx].value;
  });

  updateMarketBadges();

  if (!appState.snapshots[appState.market]) {
    const fallbackMarket = SUPPORTED_MARKETS.find((m) => Boolean(appState.snapshots[m]));
    if (fallbackMarket) {
      appState.market = fallbackMarket;
      document.querySelectorAll(".market-tab").forEach((b) => {
        const isAct = b.dataset.market === fallbackMarket;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", String(isAct));
      });
    } else {
      const banner = $("status-banner");
      banner.textContent =
        "未能加载快照数据（public/data/us.json、hk.json 与 cn.json）。请先运行扫描脚本生成数据，并通过 HTTP 服务器打开本页。";
      banner.classList.remove("hidden");
      return;
    }
  }

  renderAll();

  const reqTicker = params.get("ticker");
  if (reqTicker) {
    openDetailModal(reqTicker);
  }
}

init();
