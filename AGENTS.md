---
description: Stock Swing Radar project engineering invariants and Maker-Checker independent review workflow
---

# Stock Swing Radar · Workspace Rules

## Core Engineering Invariants
- **`core/` Hard Isolation**: Never introduce `"US"` / `"HK"` string literals (even in comments/docstrings) or `markets.*` imports anywhere under `core/`. Inject all market differences via `markets/{market}/config.json` and `adapter.py`.
- **Dual-Price Discipline**: Keep `yfinance` calls at `auto_adjust=False`; preserve unadjusted `price_raw` for display, HK `min_lot_cost`, and raw-scale holding stops, while computing all technical indicators and `daily_change_pct` on forward-adjusted OHLC.
- **Data & State Safety**: Sanitize `NaN`/`Infinity` with `allow_nan=False`, use atomic `os.replace` writes, never overwrite valid snapshots on total batch failure, keep `state/*_notify_state.json` clean in code commits, and never push to a remote unless explicitly asked by the user.

## Maker-Checker Review Workflow
- **Maker (Main Agent)**: Design solutions, implement changes, run `pytest -v`, `node --check public/assets/app.js`, and relevant snapshot/contract checks.
- **Checker (Independent Subagent — `Gemini Helium (XHigh)`)**: For any substantive change (core strategy/indicators, configs/adapters/contracts, CLI/notifications/Actions, frontend core logic, or before tagging a release), automatically launch an independent read-only Reviewer subagent using `invoke_subagent` with:
  - `Model`: `"Gemini Helium (XHigh)"`
  - `TypeName`: `"research"` (strict physical read-only sandbox; attach change scope, `git diff` summary, and Maker's full verification outputs in `Prompt`) — or a read-only-constrained executable subagent only when independent command re-execution is required (followed by verifying `git status --short` is unchanged).
  - `Prompt`: Instruct the reviewer to read and audit strictly against `docs/MAKER_CHECKER_REVIEW.md` (Dimensions A–F) and return graded `P0`/`P1`/`P2`/`P3` findings with exact file/symbol evidence.
- **Triage & Closure**: Verify every reported finding, present clear accept/adjust/defer decisions to the user, apply accepted fixes with regression tests, and run a targeted re-review on `P0`/`P1` or high-risk fixes before tagging.
