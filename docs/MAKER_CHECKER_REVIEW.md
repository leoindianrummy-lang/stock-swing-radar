# Stock Swing Radar · 编写 / 独立复核（Maker-Checker）规范与 Review 检查清单

本项目采用 **“编写 / 独立复核（Maker-Checker）”** 工程协作模式：由主开发 Agent 负责方案设计与实现，由脱离上下文的独立复核 Agent 按项目定制清单执行只读独立审查，消除连续迭代产生的局部盲区，确保策略口径、数据契约、CI/CD 幂等性与前端交互质量。

---

## 一、角色分工与协作闭环

| 角色 | 默认模型 / 形态 | 核心职责 | 严格边界 |
| :--- | :--- | :--- | :--- |
| **Maker（主开发 / 方案负责）** | 主会话 Agent（如 **Neon**） | 需求拆解、架构与策略设计、编写代码/配置/前端/Actions/单测、运行本地验证、逐条核查 Review 意见并执行修复 | 不自审签收重大变更；必须如实记录每条 Checker 意见的采纳/调整/暂缓理由 |
| **Checker（独立复核）** | 独立子 Agent：**`Gemini Helium (XHigh)`** | 脱离主会话上下文，逐项按下方六大维度审查源码、配置、Diff 与验证输出，输出分级缺陷报告 | **严格只读**：绝不修改仓库内任何文件；只下基于代码或实跑证据的结论，不凭空臆测 |

### 标准五步闭环

1. **开发与自测（Maker）**
   - 完成实现与回归单测，执行 `pytest -v`、`node --check public/assets/app.js` 以及必要的数据快照/契约核验，确认工作区改动清晰聚焦。
2. **启动独立复核（Maker → Checker Subagent）**
   - 无需用户手动切换模型，主 Agent 可直接启动独立的 **`Gemini Helium (XHigh)`** 子 Agent，要求其严格对照本文档第二部分的检查清单逐维审查。
   - 支持两种派发模式（按改动风险选用）：
     - **模式 1 · 严格只读审查（默认推荐）**：使用只读 `research` 子 Agent（`Model: "Gemini Helium (XHigh)"`），沙盒无写权限和 Shell 权限，**物理保证零误改**。主 Agent 在派发任务时附上变更目标、`git diff --stat`、改动文件清单，以及完整的 `pytest` / `node --check` / 数据审计实跑日志；Checker 独立通读仓库真实文件进行逻辑、契约与边界核对。
     - **模式 2 · 深度动态复核（大版本发版 / 高风险改动可选）**：当需要 Checker 亲自执行 `pytest`、边界复现或离线脚本审计时，启动可运行命令的子 Agent（`Model: "Gemini Helium (XHigh)"`），在 Prompt 中硬性约束“**仅执行只读命令，严禁改动仓库内任何文件；临时审计脚本仅可写入系统 scratch 目录**”，审查完成后由主 Agent 用 `git status --short` 复验工作区零改动。
3. **核查与取舍（Maker）**
   - 主 Agent 逐条复核 Checker 报出的每个问题（必要时写最小复现验证），向用户呈现清晰的核查表：
     - **确认修复**（附修复方案）
     - **调整修复**（如权衡契约兼容或 CI 不丢数据后的改良做法）
     - **暂不采纳 / 延后**（说明工程权衡原因）
4. **集中修复与二次复核（Maker → Checker）**
   - 一次性修复全部确认的 `P0` / `P1` / `P2` 及选定 `P3` 问题，补齐回归单测并重跑全套验证。
   - 若本轮修复涉及 `P0` / `P1` 缺陷、策略核心逻辑或 CI 工作流，再启动一轮定向 **`Gemini Helium (XHigh)`** 复核确认闭环。
5. **签收与版本归档**
   - 确认 `pytest` 全绿、`node --check` 通过、`state/*_notify_state.json` 保持基线干净、`git status` 无残留文件后，提交版本/打 tag（未经用户明确指令不执行 `git push`）。

### 何时必做 Review / 何时可跳过

- **必做独立 Review**：
  - `core/` 核心引擎、指标公式、状态机规则、回测统计或交易日历逻辑变更；
  - `markets/*/config.json`、`watchlist.json`、`adapter.py` 或输出 JSON 数据契约变更；
  - `scripts/scan.py`、通知冷却/渠道推送或 `.github/workflows/*.yml` 变更；
  - `public/` 看板核心交互、图表渲染、主题/离线资源加载变更；
  - 打版本 tag（如 `v1.0.x`、`v1.1.0`）发布前。
- **可跳过**：纯错别字修正、单行说明微调、仅放在会话 scratch 目录的一次性实验脚本。

---

## 二、`stock-swing-radar` 定制独立 Review 检查清单

> 本项目为 **Python 量化扫描引擎 + 静态 Web K 线看板 + GitHub Actions 自动化** 架构，请按以下 **6 大维度** 逐项检查，杜绝遗漏或套用无关领域模板。

### 维度 A：架构硬隔离与配置整洁度（Architecture & Config Hygiene）
- [ ] **核心零市场硬编码**：`core/` 下全部 `.py` 文件（含注释与 docstring）不存在 `"US"` / `"HK"` 字面量，不导入 `markets.*`。
- [ ] **差异全注入**：交易日历、时区、币种、风控组、美/港差异阈值与元数据均通过 `markets/{market}/config.json` 与 `adapter.py` 注入。
- [ ] **配置三端对齐**：`core/models.py`、`markets/*/config.json` 与 `core/signals.py` 字段完全一致——无无人读取的死配置键，也无未声明默认值的隐式依赖。
- [ ] **资源生命周期安全**：网络超时、线程/并发调用（如财报抓取）无每标的泄露线程池或阻塞进程退出的隐患。

### 维度 B：量化指标、复权双轨与策略无未来函数（Quant & Strategy Correctness）
- [ ] **复权双轨口径**：`yfinance` 保持 `auto_adjust=False`；`price_raw` 用于价格展示、港股 `min_lot_cost` 及持仓止损；前复权 OHLC 用于所有均线/指标及 `daily_change_pct`。
- [ ] **异常行情与除权防御**：防御 `Close <= 0`、缺失行与 Yahoo 尾行 `Adj Close = NaN`；除权/拆股日不产生假暴跌、不误触发 `LEFT_BUY` / `RISK_EXIT`。
- [ ] **量比与平滑公式**：`vol_ratio` 严格先 `shift(1)` 再对前 20 个有效非零成交日求均值（排除当日与零量日）；`rsi_14` / `atr_14` 采用一致的 Wilder 平滑口径。
- [ ] **状态机优先级与无未来函数**：互斥优先级严格保持 `RISK_EXIT > TAKE_PROFIT > RIGHT_BUY > LEFT_BUY > WATCH_PULLBACK > NEUTRAL`；逐日序列计算第 `i` 日仅依赖 `<= i` 的历史数据。
- [ ] **预热冷启动 vs 真次新股隔离**：成熟标的（总历史 K 线数 `>= 200`）前 200 根预热期 `MA200=null` 不得退化为仅凭 `MA60` 斜率触发买点；仅真正次新股（`< 200` 根）允许兜底。
- [ ] **持仓止损口径一致**：`core/signals.py` 止损判定与 `scripts/scan.py` 持仓输出使用同一原始价口径（按 `atr_14_raw = atr_14 / adj_factor` 换算），不混用复权价与原始成本。
- [ ] **标注与回测同源**：`chart_markers` 与 `backtest` 统计共享同一去重冷却与 `RISK_EXIT` 重新武装事件流，`signals_total` 与标注数量一致。
- [ ] **可解释性无漂移**：`reasons` / `unmet_checks` 展示的阈值与容差（如 `MA60 * 0.98`、`MA20 >= MA60 * 0.99`）与代码判断完全一致。

### 维度 C：交易日历、存储契约与容错（Calendar, Storage & Data Contract）
- [ ] **交易日历守卫**：`exchange_calendars`（`XNYS` / `XHKG`）正确覆盖冬夏令时、节假日、提前收盘半日市及日历边界越界兜底；非 `--force` 且未过收盘缓冲期时安全退出（exit 0），不覆写正式快照。
- [ ] **严格 JSON 与原子落盘**：递归清洗 `NaN` / `Infinity` 为 `null`，使用 `allow_nan=False` 严格校验，并通过临时文件 + `os.replace` 原子写入。
- [ ] **容错隔离**：单只标的失败仅标记 `FETCH_FAILED`（保留历史或空值），不中断同池其余标的；全池抓取失败触发 `BatchFetchFailedError`，**禁止覆写有效旧快照**并返回非零退出码。
- [ ] **输出契约完整**：`public/data/{us,hk}.json` 与 `public/data/charts/{us,hk}/{ticker}.json` Schema 齐备、日期严格升序、无 `null` OHLC、无孤儿图表文件；港股 `lot_size`、`lot_size_verified`、`min_lot_cost` 数值自洽。

### 维度 D：通知推送、冷却状态与 CI/CD 幂等安全（Notifications & GitHub Actions）
- [ ] **CLI 副作用隔离**：`--dry-run` 跳过真实推送且**不修改** `state/{market}_notify_state.json`；`--no-write` 不写任何快照、图表或状态文件。
- [ ] **冷却状态真实性**：未配置外部推送通道时**不得**写入 `last_notified_*` 消耗 3 日冷却；仅真实投递成功后才更新冷却时间。
- [ ] **通道健壮性与限长**：企业微信/Server酱/Bark 严格校验 HTTP 状态与 JSON 业务码（HTTP 200 非 JSON 判失败）；遵守各渠道单条载荷上限（如企业微信 Markdown `<= 4096` UTF-8 字节安全分片/截断）。
- [ ] **推送失败可观测且不丢数据**：全部通道推送失败时，不丢失已落盘快照，保留重试状态，并通过明确非零退出码让 CI 告警，不得静默返回 `0`。
- [ ] **GitHub Actions 安全与幂等**（`scan-us.yml` / `scan-hk.yml` / `scan-cn.yml` / `scan-all.yml` / `deploy-pages.yml`）：
  - `workflow_dispatch` 开启 `dry_run: true` 时**严禁**执行 `git commit / push`；
  - `inputs.*` 经 `env:` 注入，无 `${{ inputs.* }}` 直接拼接进 Shell 命令的风险；
  - 单提交孤立 `data` 分支配合 `actions/checkout` `fetch-depth: 1` 与显式 `fetch --depth=1` + `--force-with-lease` CAS 重试安全并发更新，且三市场各自独立 `concurrency.group` 互不取消；
  - 美股冬夏令时双 cron 具备同交易日幂等跳过逻辑，不重复拉取、不重复提交；
  - 数据无变更时不触发无谓的 GitHub Pages 空部署，且 `deploy` 阶段具备 `public-data-tree` 新鲜度校验防止乱序构建回滚线上快照。

### 维度 E：静态看板 DOM、JS 交互、CSS 布局与离线资源（Frontend & Assets）
- [ ] **DOM 与选择器一致**：`public/assets/app.js` 引用的全部元素 ID、选择器与 `public/index.html` 严格匹配；无未定义或废弃的死 CSS 类名。
- [ ] **异步竞态防护**：详情弹窗切换、图表 JSON 拉取、市场 Tab 切换均有请求序号或激活项校验，快速点击/关闭弹窗不会发生旧响应覆写新界面。
- [ ] **核心信息无遮挡**：卡片与表格正确呈现信号徽章、历史胜率及样本数 `n`、港股一手门槛（含 `lot_size_verified === false` 提示）、财报日、`OVERBOUGHT_RUN` 等状态，无错误短路逻辑遮挡。
- [ ] **图表交互与离线可用**：日/周/月切换、7 条均线开关与 `localStorage` 持久化、Hover 涨跌幅/振幅/成交量、暗亮主题切换保留缩放区间、K 线库支持本地静态资源加载（适配离线/内网 CentOS）、数据请求使用合理版本参数而非无脑破坏缓存。
- [ ] **响应式与布局**：不同视口下大盘状态灯、徽章、卡片与弹窗不出现异常换行、溢出或遮挡；`?ticker=` URL 深链大小写容错。

### 维度 F：测试覆盖、文档同步与仓库卫生（Tests, Docs & Git Hygiene）
- [ ] **回归单测完备**：本轮新增的策略参数、边界保护、推送容错和修复点均补齐对应 `pytest` 测试；全量 `pytest -v` 全部通过，`node --check public/assets/app.js` 退出码为 `0`。
- [ ] **文档与 UI 说明同步**：`README.md` 与 `public/index.html` 策略说明弹窗与实际代码/配置完全一致（无过期周期、旧均线数或旧规则文案）。
- [ ] **仓库卫生**：`git status` 无临时/调试垃圾文件、无本地持仓或密钥文件（`*.local.json`、`.env`）；非线上自动跑批提交中 `state/*_notify_state.json` 保持基线干净。

---

## 三、严重级别定义与标准 Review 汇报模板

### 严重级别定义
- **`P0`（阻断）**：数据损坏、策略严重未来函数/方向反错、密钥泄露、`core/` 违反隔离约束、单测失败或页面无法加载。**必须修复后才能合并/发版。**
- **`P1`（高优先）**：线上可靠性隐患、CI 误提交/静默吞错、推送超限失效、冷启动回测显著偏差等。**发版前优先修复。**
- **`P2`（中优先）**：前端竞态/信息遮挡、口径局部不一致、资源泄露、关键新参数缺失单测。**建议同批次一并修复。**
- **`P3`（优化与清理）**：死配置键、文档/UI 文案漂移、缓存优化、可维护性或性能微调。**由 Maker 评估取舍后处理或登记延后。**

### Checker 标准输出结构

```markdown
### 1. 审查范围与验证基线
- 目标基线：<commit / branch / 改动文件范围>
- 审查模式：<严格只读代码审查 / 深度动态复核>
- 验证结果：<pytest 通过数 / node --check / 静态与契约检查结论>

### 2. 总体结论
- 结论：<通过 / 有条件通过（需先修 P1）/ 需返工（存在 P0）>
- 简评：1-3 句概括架构、核心逻辑与主要风险。

### 3. 分级问题清单
#### P0（阻断）
- 无 / 逐条列出：[维度] 问题描述 → 精确位置（文件:行号/符号）→ 实证依据 → 影响 → 建议修复

#### P1（高优先）
- ...

#### P2（中优先）
- ...

#### P3（优化与清理）
- ...

### 4. 已核对无异常的维度确认
- 逐一列出维度 A–F 中已核查且通过的要点，确认无漏检。
```

---

## 四、主 Agent 派发独立 Review 的标准 Prompt 模板

主 Agent 在需要启动独立复核时，调用子 Agent 工具指定 **`Model: "Gemini Helium (XHigh)"`**（默认 `TypeName: "research"` 物理只读；需要运行只读命令时按模式 2 约束），并套用以下任务说明：

```text
请作为独立代码审查员（Checker），对 stock-swing-radar 仓库本次变更执行严格只读独立 Review：
1. 先阅读 docs/MAKER_CHECKER_REVIEW.md，严格按其中「维度 A–F」检查清单与「标准输出结构」逐项审查。
2. 本次变更目标与范围：<填写需求背景、修复点列表、改动文件或 git diff 摘要>
3. 主开发自测实跑输出：<贴入 pytest -v、node --check、快照/契约校验关键输出>
4. 约束：严禁修改仓库内任何文件；所有缺陷必须给出精确文件路径/符号与实证依据，区分 P0/P1/P2/P3，并确认已核对无异常的维度。
```
