"""Strict NaN-safe JSON serialization and atomic snapshot persistence."""

from __future__ import annotations

from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pandas as pd


class BatchFetchFailedError(RuntimeError):
    """Raised when every ticker in a batch fails to fetch, preventing snapshot overwrite."""


def sanitize_for_json(value: Any) -> Any:
    """Recursively replace NaN/Infinity with None and normalize numpy/date scalars."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, (pd.Timestamp, datetime)):
        if pd.isna(value):
            return None
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): sanitize_for_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_for_json(item) for item in value]
    if isinstance(value, np.ndarray):
        return [sanitize_for_json(item) for item in value.tolist()]
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def dumps_strict_json(data: Any, *, compact: bool = False) -> str:
    """Serialize data after NaN/Infinity cleanup with allow_nan=False enforcement."""
    cleaned = sanitize_for_json(data)
    if compact:
        return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    return json.dumps(cleaned, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def atomic_write_json(path: Path, data: Any, *, compact: bool = False) -> None:
    """Atomically write strict JSON using a same-directory temp file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = dumps_strict_json(data, compact=compact)

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def load_json_if_exists(path: Path, default: Any = None) -> Any:
    target = Path(path)
    if not target.exists():
        return default
    with target.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_market_snapshot(
    data_dir: Path,
    market_slug: str,
    snapshot: dict[str, Any],
    charts: dict[str, list[dict[str, Any]]],
    valid_stock_count: int,
) -> Path:
    """Atomically write market snapshot and per-ticker chart JSON files.

    Refuses to overwrite existing files if valid_stock_count <= 0.
    """
    if valid_stock_count <= 0:
        raise BatchFetchFailedError(
            f"All tickers failed for market '{market_slug}'; preserving previous snapshot"
        )

    charts_dir = Path(data_dir) / "charts" / market_slug
    for ticker, series in charts.items():
        chart_file = charts_dir / f"{ticker}.json"
        atomic_write_json(chart_file, series, compact=True)

    snapshot_path = Path(data_dir) / f"{market_slug}.json"
    atomic_write_json(snapshot_path, snapshot)
    return snapshot_path
