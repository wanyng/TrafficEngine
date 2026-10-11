from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:
    import lightgbm as lgb
except Exception:  # pragma: no cover - handled in the Streamlit UI
    lgb = None

try:
    import yaml
except Exception:  # pragma: no cover - runtime fallback for broken local envs
    yaml = None


ROOT = Path(__file__).parent.parent
CONFIG_PATH = ROOT / "config.yaml"

DEFAULT_LLM_CONFIG = {
    "base_url": "https://api.openai.com/v1",
    "model": "gpt-4.1-mini",
    "api_key": "",
    "timeout": 60,
}


def load_app_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    if yaml is None:
        raise RuntimeError("需要安装 PyYAML 才能读取 config.yaml。")
    with CONFIG_PATH.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise RuntimeError("config.yaml 根节点必须是 YAML 映射。")
    return data


def _resolve_path(env_key: str, default: Path) -> Path:
    env_val = os.environ.get(env_key)
    if env_val:
        return Path(env_val).expanduser()
    app_cfg = load_app_config()
    paths_cfg = app_cfg.get("paths", {}) or {}
    cfg_val = paths_cfg.get(env_key.lower())
    if cfg_val:
        p = Path(cfg_val).expanduser()
        return p if p.is_absolute() else ROOT / p
    return default

FEATURE_CONTRACT_PATH = _resolve_path("FEATURE_CONTRACT_PATH", ROOT / "feature_contract.yaml")
SEMANTIC_MAPPING_PATH = _resolve_path("SEMANTIC_MAPPING_PATH", ROOT / "flowstats_semantic_mappings.yaml")
LAYER_A_MODEL_PATH = _resolve_path("LAYER_A_MODEL_PATH", ROOT / "outputs" / "model" / "lgbm" / "lgbm_layer_a.txt")
LAYER_B_MODEL_PATH = _resolve_path("LAYER_B_MODEL_PATH", ROOT / "outputs" / "model" / "lgbm" / "lgbm_layer_b.txt")
DEFAULT_EXPLAIN_JSONL_PATTERNS = (ROOT / "real_data" / "explain.jsonl",)


def _normalize_project_path(path_text: str) -> str:
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        path = ROOT / path
    return str(path)


def _coerce_path_patterns(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None or value == "":
        return tuple(str(path) for path in DEFAULT_EXPLAIN_JSONL_PATTERNS)
    if isinstance(value, (str, os.PathLike)):
        return (_normalize_project_path(os.fspath(value)),)
    if isinstance(value, list):
        patterns = tuple(_normalize_project_path(os.fspath(item)) for item in value if item)
        if patterns:
            return patterns
    raise RuntimeError(f"config.yaml field `{field_name}` must be a path string or a non-empty path list.")


def load_explain_jsonl_patterns() -> tuple[str, ...]:
    env_path = os.environ.get("EXPLAIN_JSONL_PATH")
    if env_path:
        return _coerce_path_patterns(env_path, "EXPLAIN_JSONL_PATH")

    app_config = load_app_config()
    raw = app_config.get("data", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise RuntimeError("config.yaml field `data` must be a YAML mapping.")

    raw_patterns = raw.get("explain_jsonl", raw.get("explain_jsonl_patterns"))
    return _coerce_path_patterns(raw_patterns, "data.explain_jsonl")


def load_llm_config() -> dict[str, Any]:
    app_config = load_app_config()
    raw = app_config.get("llm", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise RuntimeError("config.yaml 字段 `llm` 必须是 YAML 映射。")

    config = DEFAULT_LLM_CONFIG.copy()
    config.update({key: value for key, value in raw.items() if value is not None})

    config["base_url"] = str(config.get("base_url") or "").strip()
    config["model"] = str(config.get("model") or "").strip()
    config["api_key"] = str(config.get("api_key") or "")
    try:
        config["timeout"] = int(config.get("timeout", DEFAULT_LLM_CONFIG["timeout"]))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("config.yaml 字段 `llm.timeout` 必须是整数。") from exc

    return config

SEMANTIC_DIMENSIONS = {
    "时间/节奏维度": "仅用于解释会话持续时间、报文间隔、活跃/空闲周期和通信节奏。",
    "负载/空间维度": "仅用于解释包长、字节量、段大小、上下行负载规模和空间分布。",
    "协议控制维度": "仅用于解释 TCP 标志位、头部、窗口、连接控制和协议栈实现差异。",
    "速率/吞吐维度": "仅用于解释包速率、字节速率、bulk 速率和吞吐强度。",
}

LAYER_A_CLASS_TO_IDX = {
    "clash": 0,
    "tor": 1,
    "v2ray": 2,
    "shadowsocks": 3,
    "cobalt_strike": 4,
    "behinder": 5,
    "antsword": 6,
    "godzilla": 7,
    "ligolo_ng": 8,
    "nikto": 9,
    "sidewinder": 10,
    "apt_c_23": 11,
    "apt32": 12,
    "lazarus": 13,
    "gallium": 14,
    "turla": 15,
    "hard_negative": 16,
    "normal": 17,
}

LAYER_B_CLASS_TO_IDX = {
    "B0_none": 0,
    "C1_tunnel": 1,
    "C2_control": 2,
    "C3_scan": 3,
    "C4_exfiltration": 4,
}
