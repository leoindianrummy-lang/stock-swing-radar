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

const FLAG_META = {
  OVERBOUGHT_RUN: { label: "高位强势·盯止盈线", severe: false },
  MARKET_WEAK: { label: "大盘偏弱", severe: false },
  EARNINGS_SOON: { label: "财报临近", severe: false },
  DATA_STALE: { label: "数据滞后", severe: true },
  FETCH_FAILED: { label: "抓取失败", severe: true },
};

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

const appState = {
  snapshots: { us: null, hk: null },
  chartCache: new Map(),
  market: "us",
  stateFilter: "ALL",
  sectorFilter: "ALL",
  riskFilter: "ALL",
  sortBy: "priority",
  search: "",
  viewMode: "cards",
  activeItem: null,
  activeChart: null,
  activeChartSeries: {},
  activeChartData: [],
  detailRequestSeq: 0,
  chartTimeframe: "daily",
  chartRange: "180",
};

const $ = (id) => document.getElementById(id);

function fmtNum(val, digits = 2, fallback = "-") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return fallback;
  return Number(val).toFixed(digits);
}

function fmtPct(val, showPlus = true) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  const sign = showPlus && num > 0 ? "+" : "";
  return `${sign}${num.toFixed(2)}%`;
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

function chgClass(val) {
  if (val === null || val === undefined) return "chg-flat";
  const num = Number(val);
  if (num > 0) return "chg-pos";
  if (num < 0) return "chg-neg";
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

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("ssr_theme", theme);
  $("btn-theme").textContent = theme === "dark" ? "浅色" : "深色";
  if (appState.activeItem && appState.activeChartData.length) {
    const prevRange = appState.activeChart?.timeScale().getVisibleLogicalRange() || null;
    renderDetailChart(appState.activeItem, appState.activeChartData, {
      preserveLogicalRange: prevRange,
    });
  }
}

async function fetchMarketSnapshot(market) {
  const res = await fetch(`./data/${market}.json?t=${Date.now()}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`加载 ${market}.json 失败 (HTTP ${res.status})`);
  return res.json();
}

function updateMarketBadges() {
  for (const m of ["us", "hk"]) {
    const snap = appState.snapshots[m];
    const badge = $(`badge-${m}`);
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
    if (q) {
      const hay = `${item.ticker} ${item.name} ${item.sector}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  filtered.sort((a, b) => {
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
    // Default: priority -> state_changed desc -> dd_60 deepest
    const pa = STATE_ORDER.indexOf(a.state);
    const pb = STATE_ORDER.indexOf(b.state);
    if (pa !== pb) return pa - pb;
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
  const sectors = ["ALL", ...new Set(items.map((it) => it.sector).filter(Boolean))];
  if (!sectors.includes(appState.sectorFilter)) {
    appState.sectorFilter = "ALL";
  }

  $("sector-pills").innerHTML = sectors
    .map((sec) => {
      const active = appState.sectorFilter === sec ? "active" : "";
      const label = sec === "ALL" ? "全部板块" : sec;
      return `<button class="sector-pill ${active}" data-sector="${escapeHtml(sec)}">${escapeHtml(label)}</button>`;
    })
    .join("");
}

function renderFlagChips(flags) {
  if (!flags || !flags.length) return "";
  return flags
    .map((f) => {
      const m = FLAG_META[f] || { label: f, severe: false };
      return `<span class="flag-chip ${m.severe ? "flag-severe" : ""}">${escapeHtml(m.label)}</span>`;
    })
    .join("");
}

function formatMarketMetaSummary(item, currency) {
  const meta = item.market_meta || {};
  const parts = [];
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
    banner.textContent = "当前筛选条件下没有匹配的标的，可切换板块或清空搜索词。";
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
        return `<article class="stock-card border-${item.state}" data-ticker="${escapeHtml(item.ticker)}">
          <div class="card-head">
            <div>
              <div class="card-ticker-row">
                <span class="card-ticker">${escapeHtml(item.ticker)}</span>
                <span class="card-name">${escapeHtml(item.name)}</span>
                ${item.state_changed ? '<span class="new-badge">新触发</span>' : ""}
              </div>
              <div class="card-tags">
                <span class="mini-tag">${escapeHtml(item.sector)}</span>
                <span class="mini-tag">${escapeHtml(RISK_GROUP_LABELS[item.risk_group] || item.risk_group)}</span>
              </div>
            </div>
            <span class="state-badge state-${item.state}">${st.label}</span>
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
              <div class="flags-inline">${renderFlagChips(item.flags)}</div>
              ${metaLine ? `<span class="meta-chip">${escapeHtml(metaLine)}</span>` : ""}
            </div>
            <div class="bt-chip">${escapeHtml(formatBacktestChip(item))}</div>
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
            return `<tr data-ticker="${escapeHtml(item.ticker)}">
              <td><strong>${escapeHtml(item.ticker)}</strong> <span class="card-name">${escapeHtml(item.name)}</span></td>
              <td>${escapeHtml(item.sector)}</td>
              <td><span class="state-badge state-${item.state}">${st.label}</span> ${item.state_changed ? '<span class="new-badge">新</span>' : ""}</td>
              <td><strong>${fmtNum(item.price_raw, 2)}</strong></td>
              <td class="${chgClass(item.daily_change_pct)}"><strong>${fmtPct(item.daily_change_pct)}</strong></td>
              <td>${fmtPct(m.dd_60_pct, false)}</td>
              <td>${fmtNum(m.rsi_14, 1)}</td>
              <td>${fmtNum(m.vol_ratio, 2)}</td>
              <td>${fmtPct(m.bias_ma20_pct)}</td>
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
  renderItems(snapshot);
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
  $("modal-state-badge").textContent = st.label;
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
  renderBacktestPanel(item.backtest);

  // Metrics
  renderMetricsPanel(item, currency);

  // Open modal then load chart
  $("chart-fallback").classList.add("hidden");
  $("chart-container").classList.remove("hidden");
  $("chart-legend").textContent = "前复权 K 线加载中...";
  $("detail-modal").classList.remove("hidden");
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

function renderBacktestPanel(backtest) {
  const el = $("modal-backtest");
  const barsEl = $("modal-backtest-bars");
  const titleEl = $("modal-backtest-title");
  if (!backtest || !backtest.lookback_bars) {
    if (titleEl) titleEl.textContent = "历史信号体检（无未来函数回溯）";
    barsEl.textContent = "";
    el.innerHTML = `<div class="bt-card">暂无历史回溯统计</div>`;
    return;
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
      return `<div class="bt-card">
        <div class="bt-title"><span>${c.title}</span><span>${s.signals_total ?? 0} 次</span></div>
        <div class="bt-row"><span>10日胜率 / 均益</span><strong>${s.evaluated_10d ? `${fmtNum(s.win_rate_10d_pct, 1)}% / ${fmtPct(s.avg_return_10d_pct)}` : "样本不足"}</strong></div>
        <div class="bt-row"><span>20日胜率 / 均益</span><strong>${s.evaluated_20d ? `${fmtNum(s.win_rate_20d_pct, 1)}% / ${fmtPct(s.avg_return_20d_pct)}` : "样本不足"}</strong></div>
        <div class="bt-row"><span>20日平均最大回撤</span><strong>${s.avg_max_dd_20d_pct !== null && s.avg_max_dd_20d_pct !== undefined ? fmtPct(s.avg_max_dd_20d_pct, false) : "-"}</strong></div>
      </div>`;
    })
    .join("");
}

function renderMetricsPanel(item, currency) {
  const m = item.metrics || {};
  const meta = item.market_meta || {};
  const holding = item.holding;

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
  ];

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
  const fb = $("chart-fallback");
  fb.textContent = msg;
  fb.classList.remove("hidden");
}

function destroyActiveChart() {
  if (appState.activeChart) {
    appState.activeChart.remove();
    appState.activeChart = null;
    appState.activeChartSeries = {};
  }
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
        dates: [b.time],
      };
      groups.set(k, g);
    } else {
      g.time = b.time; // Last trading day of the week/month
      g.high = Math.max(g.high, b.high);
      g.low = Math.min(g.low, b.low);
      g.close = b.close;
      g.volume += b.volume || 0;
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
      to: barCount + 3,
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
    rangeGrp.classList.toggle("hidden", appState.chartTimeframe !== "daily");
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
    },
    timeScale: {
      borderColor: isLight ? "#cbd5e1" : "#2b3b59",
      timeVisible: false,
    },
    crosshair: { mode: 1 },
  });

  const candleSeries = chart.addCandlestickSeries({
    upColor: "#10b981",
    downColor: "#f43f5e",
    borderUpColor: "#10b981",
    borderDownColor: "#f43f5e",
    wickUpColor: "#10b981",
    wickDownColor: "#f43f5e",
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
  });
  volSeries.priceScale().applyOptions({
    scaleMargins: { top: 0.82, bottom: 0 },
  });
  volSeries.setData(
    bars
      .filter((b) => b.volume != null)
      .map((b) => ({
        time: b.time,
        value: b.volume,
        color:
          b.close >= b.open
            ? "rgba(16, 185, 129, 0.28)"
            : "rgba(244, 63, 94, 0.28)",
      }))
  );

  const maSeriesMap = {};
  for (const ma of MA_CONFIGS) {
    const series = chart.addLineSeries({
      color: ma.color,
      lineWidth: ma.width,
      priceLineVisible: false,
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
  bars.forEach((b, idx) => {
    barMap.set(b.time, { bar: b, prev: idx > 0 ? bars[idx - 1] : null });
  });
  const markerByKey = new Map();
  for (const mk of item.chart_markers || []) {
    const mappedTime = timeToPeriod.get(mk.time);
    if (!mappedTime || !barMap.has(mappedTime) || !STATE_META[mk.state]) continue;
    const dedupKey = `${mappedTime}:${mk.state}`;
    if (!markerByKey.has(dedupKey)) {
      const m = STATE_META[mk.state];
      markerByKey.set(dedupKey, {
        time: mappedTime,
        position: m.pos,
        color: m.color,
        shape: m.shape,
        text: m.short,
      });
    }
  }
  const markers = [...markerByKey.values()].sort((a, b) => a.time.localeCompare(b.time));

  if ($("chk-markers").checked) {
    candleSeries.setMarkers(markers);
  }

  const tfLabel = { daily: "日线", weekly: "周线", monthly: "月线" }[appState.chartTimeframe] || "日线";
  let hoveredEntry = barMap.get(bars[bars.length - 1].time);
  const updateLegend = (entry) => {
    if (!entry || !entry.bar) return;
    hoveredEntry = entry;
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
  };
  updateLegend(hoveredEntry);

  chart.subscribeCrosshairMove((param) => {
    if (!param || !param.time) {
      updateLegend(barMap.get(bars[bars.length - 1].time));
      return;
    }
    const entry = barMap.get(String(param.time));
    if (entry) updateLegend(entry);
  });

  if (options.preserveLogicalRange) {
    chart.timeScale().setVisibleLogicalRange(options.preserveLogicalRange);
  } else {
    applyChartVisibleRange(chart, candleData.length);
  }
  appState.activeChart = chart;
  appState.activeChartSeries = {
    candleSeries,
    maSeriesMap,
    markers,
    barCount: candleData.length,
    refreshLegend: () => updateLegend(hoveredEntry),
  };
}

function closeDetailModal() {
  appState.detailRequestSeq += 1;
  $("detail-modal").classList.add("hidden");
  document.body.style.overflow = "";
  destroyActiveChart();
  appState.activeItem = null;
  appState.activeChartData = [];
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
  });
  $("btn-close-guide").addEventListener("click", () => {
    $("guide-modal").classList.add("hidden");
  });
  $("guide-modal").addEventListener("click", (e) => {
    if (e.target === $("guide-modal")) $("guide-modal").classList.add("hidden");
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
    localStorage.setItem("ssr_ma_prefs", JSON.stringify(prefs));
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

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("detail-modal").classList.contains("hidden")) closeDetailModal();
      if (!$("guide-modal").classList.contains("hidden")) $("guide-modal").classList.add("hidden");
    }
  });

  window.addEventListener("resize", () => {
    if (appState.activeChart) {
      const c = $("chart-container");
      appState.activeChart.applyOptions({ width: c.clientWidth, height: c.clientHeight });
    }
  });
}

async function init() {
  const savedTheme = localStorage.getItem("ssr_theme") || "dark";
  setTheme(savedTheme);
  bindEvents();

  const params = new URLSearchParams(window.location.search);
  const reqMarket = (params.get("market") || "").toLowerCase();
  if (reqMarket === "us" || reqMarket === "hk") {
    appState.market = reqMarket;
    document.querySelectorAll(".market-tab").forEach((b) => {
      const isAct = b.dataset.market === reqMarket;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-selected", String(isAct));
    });
  }

  const results = await Promise.allSettled([
    fetchMarketSnapshot("us"),
    fetchMarketSnapshot("hk"),
  ]);

  if (results[0].status === "fulfilled") appState.snapshots.us = results[0].value;
  if (results[1].status === "fulfilled") appState.snapshots.hk = results[1].value;

  updateMarketBadges();

  if (!appState.snapshots[appState.market]) {
    const fallbackMarket = appState.market === "us" ? "hk" : "us";
    if (appState.snapshots[fallbackMarket]) {
      appState.market = fallbackMarket;
      document.querySelectorAll(".market-tab").forEach((b) => {
        const isAct = b.dataset.market === fallbackMarket;
        b.classList.toggle("active", isAct);
        b.setAttribute("aria-selected", String(isAct));
      });
    } else {
      const banner = $("status-banner");
      banner.textContent = "未能加载快照数据（public/data/us.json 与 hk.json）。请先运行扫描脚本生成数据，并通过 HTTP 服务器打开本页。";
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
