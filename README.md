# Stock Swing Radar · 美/港/A股板块龙头波段回调扫描雷达

面向波段交易者的**美/港/A股板块龙头技术面回调与买卖点辅助工具**，采用 **“同仓、分治”** 架构：

- **每日自动扫描（代码与数据解耦）**：GitHub Actions 在 A 股收盘后（北京时间 15:30）、港股收盘后（16:30）与美股收盘后（自动适配冬夏令时）定时拉取数据，并以**单提交孤立 `data` 分支**保存快照与冷却状态（`main` 代码分支零历史膨胀、永不冲突），自动合并发布至 GitHub Pages，零服务器成本。
- **交互式 K 线看板**：静态单页部署在 GitHub Pages（内置本地 TradingView Lightweight Charts，支持离线/内网服务器直接部署，Pages 发布自动注入 `?v=<commit>` 静态资源版本号，避免新版页面命中旧版 CSS/JS 缓存），支持**美/港/A 股三市场切换**、**一键切换「绿涨红跌 / 红涨绿跌」配色**、大盘状态灯、**按 20 日相对大盘强弱 (`RS20`) 自动排序的板块筛选栏**、**日/周线多头共振标签 (`周线多头`) 与首页「★ 关注 / 周线多头 / 今日新触发 / 仅看持仓」一键筛选**、**网页端「全池体检」弹窗**、**近 5 年零抖动日/周/月交互式 K 线** + **`MA5/10/20/30/60/120/200`** + **可选联动 `MACD` 与 `RS 相对强弱` 副图** + **历史买卖点/离场点标注** + **纯浏览器本地持仓成本/止损画线及星标/目标价/复盘笔记（统一 JSON 备份，不上传服务器）**。
- **低打扰手机推送 + 周末板块轮动周报**：支持钉钉群机器人（关键词 / 加签）、企业微信群机器人、Server酱（Turbo / Server酱³）、Bark，3 个交易日防刷屏冷却，新买点/风控离场可立即突破冷却，无信号不打扰；推送正文附带 `RS20` 相对强弱与板块强弱排位，并自动将「买点 + 周线多头」置顶标注 `[日周共振]`；每周六上午 09:30 自动推送「美/港/A 股板块轮动与未来 7 日财报预警周报」。
- **`core/` 零市场硬编码**：所有市场差异（交易日历、币种、时区、阈值、风控组与专属元数据）均通过 `markets/{market}/config.json` 与 `adapter.py` 注入。

---

## 目录结构

```text
stock-swing-radar/
├── .github/workflows/          # GitHub Actions 定时跑批、周报推送与 Pages 自动部署
│   ├── scan-us.yml             # 美股收盘扫描（自动适配冬夏令时）
│   ├── scan-hk.yml             # 港股收盘扫描（北京时间 16:30）
│   ├── scan-cn.yml             # A股收盘扫描（北京时间 15:30）
│   ├── scan-all.yml            # 手动一键顺序刷新美/港/A三市场（无需逐个点击）
│   ├── weekly-digest.yml       # 每周六 09:30 美/港/A股板块轮动与下周财报预警周报
│   └── deploy-pages.yml        # build → deploy 两段式发布 public/ 到 GitHub Pages
├── core/                       # 市场无关核心引擎（零 US/HK/CN 硬编码）
│   ├── models.py               # 数据模型与 BaseMarketAdapter
│   ├── indicators.py           # 纯 pandas/numpy 复权与技术指标
│   ├── signals.py              # 互斥状态机、历史标注与 5 年回溯体检
│   ├── calendar_guard.py       # exchange_calendars 交易日与收盘缓冲守卫
│   ├── storage.py              # NaN/Inf 递归清洗与原子 JSON 写入
│   └── notify.py               # 3 日冷却、控制台摘要与钉钉/微信/Bark 推送
├── docs/
│   └── MAKER_CHECKER_REVIEW.md # Maker-Checker 协作规范与项目定制 Review 检查清单
├── AGENTS.md                   # 项目级工程约束与独立 Review 自动触发规则
├── markets/
│   ├── us/                     # 美股 50 只板块龙头股票池（12 板块）、配置与适配器
│   ├── hk/                     # 港股 54 只板块龙头股票池（14 板块）、配置与适配器
│   └── cn/                     # A股 53 只零重复核心龙头与高股息池（13 板块）、配置与适配器
├── scripts/
│   ├── scan.py                 # 唯一 CLI 扫描入口
│   ├── backtest_report.py      # 美/港/A股全池 5 年历史信号胜率与板块 RS 强弱体检 CLI
│   ├── compare_params.py       # 策略参数对比沙盒 CLI（四类信号旧/新规则 5 年对照）
│   ├── weekly_report.py        # 美/港/A股周末板块轮动与未来 7 日财报预警周报 CLI
│   └── sync_data_branch.py     # 单提交孤立 data 分支同步、Pages 发布守卫与静态资源版本号注入
├── state/                      # 各市场推送去重冷却状态
├── public/                     # 静态看板 + 基线数据快照（线上自动扫描结果存放在孤立 data 分支，发布 Pages 时自动合并）
│   ├── index.html
│   ├── assets/{styles.css,app.js,lightweight-charts.standalone.production.js}
│   └── data/{us.json,hk.json,cn.json,charts/...}
└── tests/                      # pytest 单元测试
```

---

## 一、零成本上线指南（GitHub Pages + 手机推送）

只需 3 步即可全自动托管，无需买服务器：

### 第 1 步：把仓库推送到 GitHub
新建一个 GitHub 仓库（公开或私有均可；免费账号若使用 GitHub Pages 建议设为 Public），将本项目推送到 `main` 分支。

### 第 2 步：开启 GitHub Pages
进入 GitHub 仓库的 **Settings → Pages → Build and deployment → Source**，选择 **`GitHub Actions`**。
之后每次推送代码或每日定时扫描完成后，看板会自动部署上线（地址通常为 `https://<你的用户名>.github.io/<仓库名>/`）。

### 第 3 步：配置手机推送（任选其一，5 分钟搞定）
进入仓库 **Settings → Secrets and variables → Actions**：

1. 在 **Secrets** 中添加以下任意一个（支持同时配多个）：
   - **钉钉群机器人（免费稳定）**：新增 Secret `DINGTALK_WEBHOOK_URL`，填入自定义机器人的 Webhook 地址（`https://oapi.dingtalk.com/robot/send?access_token=...`）。安全设置任选其一：
     - 选「**自定义关键词**」时，关键词填 **`波段`**（每条推送均包含该关键词），无需配其他 Secret；
     - 选「**加签**」时，再新增一个 Secret `DINGTALK_SECRET`，填入 `SEC...` 密钥，系统自动完成 HMAC-SHA256 签名。
   - **企业微信群机器人（完全免费）**：新增 Secret `WECHAT_WORK_WEBHOOK_URL`，填入企业微信群机器人的 Webhook 地址。
   - **Server酱（微信直接收消息）**：新增 Secret `SERVERCHAN_SENDKEY`，填入 `SCT...`（Turbo）或 `sctp...`（Server酱³）的 SendKey。
   - **Bark（iOS 推送神器）**：新增 Secret `BARK_URL`，填入 `https://api.day.app/<你的DeviceKey>`。
2. 在 **Variables** 中添加（可选）：
   - `DASHBOARD_URL`：填入你的 GitHub Pages 网址（如 `https://你的用户名.github.io/stock-swing-radar/`），推送消息里会自动附带一键直达 K 线看板的链接。
   - `NOTIFY_ON_EMPTY`：默认不配置（无新增信号时不打扰）；设为 `true` 则每天收盘都发一条静默汇报。

> 提示：配置完后，可在 GitHub 仓库 **Actions** 页面直接点击 **`Scan All Markets`** → **Run workflow** 一键顺序刷新美/港/A 三个市场（或分别点击 `Scan US Market` / `Scan HK Market` / `Scan CN Market` 并发单独刷新；请尽量避开每日定时收盘跑批窗口同时触发强制全量刷新）。

---

## 二、本地运行与看板预览

以下命令在 **Windows PowerShell** 中直接复制运行即可（无需提前激活 `.venv`；macOS/Linux 将 `.\.venv\Scripts\` 替换为 `./.venv/bin/`）：

```powershell
# 1. 创建虚拟环境并安装依赖（首次运行）
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 2. 运行全部单元测试
.\.venv\Scripts\pytest

# 3. 本地核验扫描（写入 public/data/，不发外部推送、不改 state/）
.\.venv\Scripts\python -m scripts.scan --market us --dry-run --force
.\.venv\Scripts\python -m scripts.scan --market hk --dry-run --force
.\.venv\Scripts\python -m scripts.scan --market cn --dry-run --force

# 4. 生成美/港/A股全池 5 年历史胜率与板块 RS 强弱体检报告（可选）
.\.venv\Scripts\python -m scripts.backtest_report --market all

# 5. 策略参数对比沙盒：对比旧版本 git ref（如 v1.5.0）与当前配置的 5 年四类信号表现（可选）
.\.venv\Scripts\python -m scripts.compare_params --market all --baseline-git-ref v1.5.0

# 6. 本地演练预览周末板块轮动与财报预警周报（可选）
.\.venv\Scripts\python -m scripts.weekly_report --market all --dry-run

# 7. 本地浏览器打开交互式看板
.\.venv\Scripts\python -m http.server 8000 --directory public
# 访问 http://127.0.0.1:8000
```

### CLI 参数说明

| 参数 | 说明 |
| :--- | :--- |
| `--market us\|hk\|cn` | **必选**，目标市场代码 |
| `--dry-run` | 跳过外部推送（钉钉/企微/Server酱/Bark）、**不修改 `state/{market}_notify_state.json`**，但仍写入 `public/data/{market}.json` 与图表供本地核验。<br>**注意**：盘中配合 `--force` 运行会写入盘中价；若只想终端预览而不动数据文件，请改用 `--no-write`。 |
| `--no-write` | 纯终端输出预览，不写快照、图表或状态文件 |
| `--force` | 跳过交易日与收盘后缓冲时间检查（仅本地调试用） |
| `--offline-fixture <path>` | 从离线 JSON 文件读取测试行情，跳过网络请求 |

> **CLI 退出码约定**：`0` = 正常完成 / 未到收盘窗口安全跳过 / 当日正式快照已存在且无失败标的时幂等跳过；`2` = 全池标的抓取失败（保留旧快照不覆写）；`3` = 行情快照已落盘，但所有已配置外部推送渠道均发送失败（保留上次冷却时间戳以便重试，CI 先提交快照再标红告警）。

---

## 三、自定义股票池与可选本地持仓

### 增删龙头标的
直接编辑 [markets/us/watchlist.json](markets/us/watchlist.json)、[markets/hk/watchlist.json](markets/hk/watchlist.json) 或 [markets/cn/watchlist.json](markets/cn/watchlist.json)：
- 美股标明 `ticker`、`name`、`sector`、`risk_group`（`defensive` 或 `growth_cyclical`）、`adr`。
- 港股标明 `ticker`（4 位数字 + `.HK`，如 `0700.HK`）、`name`、`sector`、`risk_group`、`lot_size`（每手股数，正整数，或填 `null` 暂不计算一手门槛）、`lot_size_verified`。
- A 股标明 `ticker`（6 位代码 + `.SS`/`.SZ`，如 `600900.SS`、`300750.SZ`）、`name`、`sector`、`risk_group`、`board`（沪/深主板、创业板、科创板）、`lot_size`（主板/创业板 100 股，科创板 200 股）、`lot_size_verified`；大盘基准采用场内 ETF（`510300.SS` 沪深300 ETF + `159915.SZ` 创业板 ETF）以确保完整 5 年前复权与成交量数据。
- 港股池当前 54 只与 A 股池 53 只标的均已核查 `lot_size` 且两池零公司重叠；如日后新增标的或修改每手股数，请同步更新对应字段。

### 个人持仓画线与止损（两种方式）
1. **看板浏览器本地持仓（推荐，线上 GitHub Pages 直接可用）**：点开任意标的详情页，在「我的持仓与 K 线成本/止损画线」输入成本价、可选股数与自定义止损，即可在 K 线图上自动叠加**成本线 / 自定义止损线 / ATR 止损线**，首页支持一键「仅看持仓」筛选，顶部「持仓与笔记」支持 JSON 导出/导入备份。数据仅存于你本机浏览器 `localStorage`，绝不上传至 GitHub。
2. **命令行本地持仓文件（`holdings.local.json`，适合本地 CLI 触发 `RISK_EXIT` 推送）**：如需引擎端在跑批推送时纳入持仓止损，可在 `markets/us/holdings.local.json`、`markets/hk/holdings.local.json` 或 `markets/cn/holdings.local.json` 创建本地持仓文件（已被 `.gitignore` 忽略，绝不会上传到 GitHub）：

```json
{
  "NVDA": {
    "avg_cost": 120.5,
    "shares": 100,
    "custom_stop": 105.0,
    "dividend_adjusted": true
  }
}
```

> **除息/拆股成本提醒**：持仓止损统一采用最新实盘原始价 `price_raw` 与 `custom_stop` / `avg_cost - 2 * ATR14_raw` 比较（若最新日 `adj_factor` 偏离 `1.0`，系统自动将前复权 `ATR14` 换算为原始价量纲 `ATR14_raw = ATR14 / adj_factor`）。高股息红利股除息或拆股后，请按除权除息后的实际成本同步更新 `avg_cost` 与 `custom_stop`。

---

## 四、技术指标、状态机与历史体检口径

- **复权双轨**：`yfinance` 统一传 `auto_adjust=False` 批量拉取；原始收盘价保留为 `price_raw`（用于价格展示及港/A股 `min_lot_cost = price_raw * lot_size`），以 `adj_factor = Adj Close / Close` 计算前复权 OHLC 用于所有技术指标与 `daily_change_pct`，彻底规避除权/拆股假暴跌。
- **纯 `pandas`/`numpy` 指标**：
  - `MA5/10/20/30/60/120/200`（前复权简单移动平均）
  - `rsi_14`（标准 Wilder 平滑）
  - `atr_14`（标准 Wilder 平滑 14 日真实波幅）
  - `dd_60_pct`：`(adj_close / rolling_60_max_high_adj - 1) * 100`
  - `vol_ratio`：当日成交量 / 前 20 个有效非零成交日均值（严格排除当日与零成交量日）
  - `bias_ma20_pct`：`(adj_close / ma20 - 1) * 100`
  - `rs_20_pct` / `rs_60_pct`：在严格对齐的共同交易日上，个股相对该市场主基准指数（美股 `SPY`、港股 `2800.HK`、A股 `510300.SS`）近 20 / 60 个交易日的几何超额强弱百分比，并按板块聚合排序（`sector_summary`）
  - `weekly_ma20` 与 `WEEKLY_UPTREND`（`周线多头`）：按周五收盘重采样周线，当周线收盘 `>= weekly_ma20`、周线 `MA20` 近 3 周走平向上且 `weekly_ma10 >= weekly_ma20 * 0.99`（且当前未处于 `RISK_EXIT`）时自动附加共振标签
- **互斥主状态优先级（v2.3.0 美/港/A 股双通道精频率分治参数，零 `core/` 硬编码，全部通过 `markets/{us,hk,cn}/config.json` 注入）**：
  1. `RISK_EXIT`（风控离场）：美/港/A 股统一要求连续 3 日收盘 `< MA200 * 0.97` 且均线空头排列（`MA20 < MA60 < MA200`）；或触发持仓止损。图表标注引入严格牛熊重装机制：触发一次后必须重新站稳 `MA200 * 1.05` 且 `MA60 > MA200`（且间隔 ≥ 30 交易日）才重新武装，彻底消除年线震荡期的反复刷屏。
  2. `TAKE_PROFIT`（右侧确认移动止盈）：必须处于多头趋势（`close > MA200` 且 `MA60 > MA200`，杜绝熊市反弹乱弹止盈），先走出主升加速远离 `MA60`（≥ 2× 乖离阈值，期间挂 `OVERBOUGHT_RUN`「高位强势·盯止盈线」），当**连续 2 日收盘跌破 `MA20` 且 `MA5 < MA10`** 时确认止盈（冷却 30 交易日）。
  3. `RIGHT_BUY`（右侧买点 · 双通道确认）：统一要求中期多头 + **无未来函数逐日周线多头共振**（`weekly_uptrend`）+ 防主升末期高位接盘（美股 `bias_ma200 <= 38%` & `run_120 <= 85%`，港/A 股 `<= 34%` & `<= 75%`），包含两条互补通道：
     - **经典右侧反转**（`RIGHT_REVERSAL` / 图注`右买`）：回调观察后放量强势收阳站回均线——美股站上 `MA10`（量比 `>= 1.2`、RSI `>= 50`、`bias_ma20 <= 4.5%`），港股站上 `MA20`（量比 `>= 1.2`、RSI `>= 52`、`bias_ma20 <= 3.2%`、单日涨幅 `<= 4.5%`，解除 MA20 拐头滞后死锁），A 股站上 `MA20`（量比 `>= 1.25`、RSI `>= 52`、`bias_ma20 <= 2.5%`、单日涨幅 `<= 4.0%`，同样解除 MA20 拐头死锁）。
     - **强势多头顺势回踩**（`TREND_PULLBACK` / 图注`回踩买`）：捕捉牛市龙头不深跌直接轻触 `MA20` 的高胜率再启动机会——要求 `MA20 > MA60 > MA200`、近 5 日盘中触及 `MA20` 且全程守稳 `MA60`，当日放量强势阳线站稳 `MA10/MA20`（低乖离 `<= 2.2%~2.5%`、RSI `49~64`）。
  4. `LEFT_BUY`（左侧买点）：同样要求日/周线多头共振、`MA20 >= MA60 * 0.99`、未处主升末期高位，回调至 `MA20` 下方并守住 `MA60` 生命线（美股 `>= MA60 * 0.99`，港/A 股 `>= MA60 * 0.985`），位置到位（A 股成长股 60 日回撤上限放宽至 `-9%`）、`RSI` 降温（防守 `<= 42~43` / 成长 `<= 38~39`）且无恐慌长阴/一字跌停砸盘。美股在实盘扫描时，距已知财报前 5 个交易日内的买点自动降级为 `WATCH_PULLBACK` 防财报踩雷（注：5 年历史回测缓存不含全量历史财报日，故该保护仅作用于最新实盘判定与推送）。
  5. `WATCH_PULLBACK`（回调观察 · 含 `⚡ 企稳待启动` 预警）：`< MA20` 且（`RSI <= 45` 或 `dd_60 <= -5%`）；其中多头趋势完好、守住 `MA60` 且出现止跌信号的标的附加 `PULLBACK_READY`（`⚡ 企稳待启动`）标签并在看板/推送中置顶，提前锁定距离触发右侧买点仅差一步的候选标的。
  6. `NEUTRAL`（中性观望）。
- **历史信号体检（`backtest`）与参数对比沙盒（`scripts/compare_params.py`）**：基于近 5 年（约 1,250 个交易日）无未来函数逐日状态序列，与 K 线图使用完全一致的分状态冷却与严格重装事件流；支持一键将任意历史版本或候选参数集与当前配置做四类信号胜率/收益/频率/最长空窗期全指标对照。

---

## 五、工程协作与独立 Review 规范

本项目采用 **Maker-Checker（编写 / 独立复核）** 开发流程：主开发完成方案设计与自测后，直接启动独立只读子 Agent（`Gemini Helium (XHigh)`）对照定制清单执行审查。详见：
- 完整流程与六大维度检查清单：[docs/MAKER_CHECKER_REVIEW.md](docs/MAKER_CHECKER_REVIEW.md)
- 仓库级自动加载工作区规则：[AGENTS.md](AGENTS.md)
