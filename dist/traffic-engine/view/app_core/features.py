from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from .config import SEMANTIC_DIMENSIONS, yaml
from .models import FeatureSpec
from .utils import _as_list, _repair_mojibake, _safe_float


@st.cache_data(show_spinner=False)
def load_feature_contract(path_text: str) -> tuple[list[FeatureSpec], list[str]]:
    path = Path(path_text)
    warnings: list[str] = []
    text = path.read_text(encoding="utf-8", errors="replace")

    if yaml is not None:
        try:
            data = yaml.safe_load(text)
            fields = data["flowstats"]["fields"]
            specs = [
                FeatureSpec(int(item["idx"]), str(item["name"]), str(item.get("status", "unknown")))
                for item in fields
            ]
            return sorted(specs, key=lambda item: item.idx), warnings
        except Exception as exc:
            warnings.append(f"feature_contract.yaml YAML 解析失败，改用字段正则兜底：{exc}")

    specs = []
    pattern = re.compile(r"idx:\s*(\d+),\s*name:\s*\"([^\"]+)\"(?:,\s*status:\s*([^,\}]+))?")
    for match in pattern.finditer(text):
        status = (match.group(3) or "unknown").strip().strip("\"'")
        specs.append(FeatureSpec(int(match.group(1)), match.group(2), status))

    specs = sorted(specs, key=lambda item: item.idx)
    if not specs:
        raise ValueError("feature_contract.yaml 中没有找到 flowstats 字段")
    expected = list(range(len(specs)))
    actual = [item.idx for item in specs]
    if actual != expected:
        warnings.append("feature_contract.yaml 的 idx 值不是从 0 开始连续编号；feature_values 校验将严格执行。")
    return specs, warnings



@st.cache_data(show_spinner=False)
def load_semantic_mappings(path_text: str) -> dict[str, str]:
    path = Path(path_text)
    if not path.exists():
        return {}

    text = path.read_text(encoding="utf-8", errors="replace")
    mappings: dict[str, Any] = {}
    if yaml is not None:
        try:
            data = yaml.safe_load(text) or {}
            mappings = data.get("flowstats_semantic_mappings", {}) or {}
        except Exception:
            mappings = {}

    if not mappings:
        pattern = re.compile(r"^\s{2}([a-zA-Z0-9_]+):\s*\"?(.*?)\"?\s*$", re.MULTILINE)
        mappings = {match.group(1): match.group(2) for match in pattern.finditer(text)}

    return {str(key): _repair_mojibake(value) for key, value in mappings.items()}


def semantic_dimension(feature_name: str) -> str:
    name = feature_name.lower()
    if any(token in name for token in ["per_sec", "bulk_rate", "_rate", "throughput"]):
        return "速率/吞吐维度"
    if any(token in name for token in ["flag", "header", "init_win", "protocol", "act_data"]):
        return "协议控制维度"
    if any(token in name for token in ["duration", "iat", "active", "idle"]):
        return "时间/节奏维度"
    if any(token in name for token in ["length", "packet", "bytes", "segment", "bulk", "subflow", "down_up_ratio", "size"]):
        return "负载/空间维度"
    return "未归类维度"


def feature_semantic(feature_name: str, semantic_map: dict[str, str]) -> dict[str, str]:
    dimension = semantic_dimension(feature_name)
    semantic = semantic_map.get(feature_name) or f"{feature_name} 属于{dimension}，请只在该维度边界内解释。"
    return {
        "name": feature_name,
        "dimension": dimension,
        "dimension_boundary": SEMANTIC_DIMENSIONS.get(dimension, "仅能按输入证据解释，不得扩展到未出现的指标。"),
        "semantic": semantic,
    }


def feature_names(specs: list[FeatureSpec]) -> list[str]:
    return [item.name for item in specs]


def feature_vector(row: pd.Series, specs: list[FeatureSpec]) -> list[float] | None:
    values = _as_list(row.get("feature_values"))
    if len(values) != len(specs):
        return None
    vector: list[float] = [0.0] * len(specs)
    for spec in specs:
        value = _safe_float(values[spec.idx])
        if value is None:
            return None
        vector[spec.idx] = value
    return vector


def feature_value_map(row: pd.Series, specs: list[FeatureSpec]) -> dict[str, float] | None:
    values = feature_vector(row, specs)
    if values is None:
        return None
    return {spec.name: values[spec.idx] for spec in specs}


