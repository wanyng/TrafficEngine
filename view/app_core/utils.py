from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, pd.Series):
        return value.tolist()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            return _as_list(parsed)
        except Exception:
            pass
        try:
            parsed = ast.literal_eval(text)
            return _as_list(parsed)
        except Exception:
            return []
    if hasattr(value, "tolist"):
        return value.tolist()
    return []


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    try:
        return float(value)
    except Exception:
        return None


def _compact_number(value: Any) -> str:
    number = _safe_float(value)
    if number is None:
        return "-"
    if number == 0:
        return "0"
    if abs(number) >= 10000 or abs(number) < 0.001:
        return f"{number:.3e}"
    return f"{number:.4g}"


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.isoformat()
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return None if np.isnan(value) else float(value)
    if isinstance(value, np.ndarray):
        return [_json_safe(item) for item in value.tolist()]
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    return value


def _read_jsonl_lines(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows



def _mojibake_score(text: str) -> int:
    markers = ["浼", "氭", "銆", "瀹", "涓", "鐢", "绋", "嗙", "堕", "棿", "傛", "紝"]
    return sum(text.count(marker) for marker in markers)


def _repair_mojibake(text: Any) -> str:
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    try:
        repaired = text.encode("gbk").decode("utf-8")
    except Exception:
        return text
    if _mojibake_score(repaired) < _mojibake_score(text):
        return repaired
    return text



def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _is_missing(value: Any) -> bool:
    try:
        return bool(pd.isna(value))
    except Exception:
        return value is None


def _dot_escape(value: Any) -> str:
    return str(value).replace('"', '\\"').replace("\n", "\\n")


def _node_id(ref: int) -> str:
    return f"n{ref}" if ref >= 0 else f"l{-ref - 1}"


