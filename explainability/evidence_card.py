"""
证据卡片 (方案 §6): 单条流推理结果的可解释性输出

融合:
- 模型输出 (层A工具, 层B行为, OOD 能量分, 置信度)
- 特征归因 (SHAP 或 IntegratedGradients 的 top-k)
- 威胁情报 (configs/threat_intel.yaml: 工具 -> APT 组织)
- 层次约束检查 (层A 与层B 的允许关系)

调用方式:
    card = EvidenceCard(schema_path="configs/label_schema.yaml",
                        intel_path="configs/threat_intel.yaml")
    report = card.build(
        flow_key=("10.0.0.1", 443, "8.8.8.8", 50000, 6),
        logits_a=np.ndarray(16,),
        logits_b=np.ndarray(3,),
        energy_ood=float,
        ood_threshold=float,
        attributions={"flowstats": (names, values), "pstats": ndarray},
    )
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, asdict, field
from typing import Any, Optional

import numpy as np
import yaml

logger = logging.getLogger(__name__)


@dataclass
class EvidenceCardReport:
    flow_key: tuple
    timestamp_ms: int = 0

    # 层A / 层B 预测
    tool: str = ""
    tool_index: int = -1
    tool_confidence: float = 0.0
    behavior: str = ""
    behavior_index: int = -1
    behavior_confidence: float = 0.0

    # 层次约束 / 兜底
    hierarchy_valid: bool = True
    behavior_forced: bool = False

    # OOD
    energy_score: float = 0.0
    ood_threshold: float = 0.0
    is_ood: bool = False

    # 情报归因
    known_actors: list = field(default_factory=list)
    intel_note: str = ""

    # 特征归因
    top_flowstats_contribs: list = field(default_factory=list)
    top_pstats_positions: list = field(default_factory=list)

    # 最终判定
    verdict: str = ""    # NORMAL / SUSPICIOUS / MALICIOUS / UNKNOWN
    risk_score: float = 0.0

    def to_json(self, path: str = None) -> str:
        s = json.dumps(asdict(self), ensure_ascii=False, indent=2, default=_np_default)
        if path:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(s)
        return s


def _np_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def _softmax(logits: np.ndarray) -> np.ndarray:
    logits = np.asarray(logits, dtype=np.float64)
    m = logits.max()
    e = np.exp(logits - m)
    return e / (e.sum() + 1e-12)


class EvidenceCard:
    def __init__(self,
                 schema_path: str = "configs/label_schema.yaml",
                 intel_path: str = "configs/threat_intel.yaml"):
        with open(schema_path, "r", encoding="utf-8") as f:
            self.schema = yaml.safe_load(f)
        self.classes_a = self.schema["layer_a"]["classes"]
        self.classes_b = self.schema["layer_b"]["classes"]
        self.hierarchy = self.schema.get("hierarchy", {})
        groups = self.schema.get("layer_a_groups", {}) or {}
        self.vpn_set = set(groups.get("vpn_indices", []))
        self.benign_set = set(groups.get("benign_indices", []))
        self.attack_set = set(groups.get("attack_indices", []))

        self.intel = {}
        if intel_path and os.path.exists(intel_path):
            with open(intel_path, "r", encoding="utf-8") as f:
                self.intel = yaml.safe_load(f) or {}

    # ---------- 核心构造 ----------
    def build(self,
              flow_key: tuple,
              logits_a: np.ndarray,
              logits_b: np.ndarray,
              energy_ood: float = 0.0,
              ood_threshold: float = float("inf"),
              timestamp_ms: int = 0,
              attributions: Optional[dict] = None,
              top_k: int = 5) -> EvidenceCardReport:

        logits_a = np.asarray(logits_a).flatten()
        logits_b = np.asarray(logits_b).flatten()

        # 层A: 直接 softmax + argmax
        probs_a = _softmax(logits_a)
        tool_idx = int(np.argmax(probs_a))
        tool_conf = float(probs_a[tool_idx])
        tool_name = str(self.classes_a.get(tool_idx, f"class_{tool_idx}"))

        # 层B: 按层A的允许集合做 constrained decode
        allowed = self.hierarchy.get(tool_idx, list(self.classes_b.keys()))
        allowed = [int(x) for x in allowed]
        mask_b = np.full_like(logits_b, -np.inf, dtype=np.float64)
        for i in allowed:
            mask_b[i] = logits_b[i]
        probs_b = _softmax(mask_b)
        behavior_idx = int(np.argmax(probs_b))
        behavior_conf = float(probs_b[behavior_idx])
        behavior_name = str(self.classes_b.get(behavior_idx, f"beh_{behavior_idx}"))

        # raw-argmax 是否也落在允许集合内
        raw_b = int(np.argmax(logits_b))
        behavior_forced = raw_b not in allowed
        hierarchy_valid = behavior_idx in allowed

        # OOD
        is_ood = energy_ood > ood_threshold

        # 情报
        actors = self._lookup_actors(tool_name)

        # 归因 (特征)
        top_fs, top_ps = [], []
        if attributions:
            top_fs = self._extract_top_flowstats(attributions.get("flowstats"), top_k)
            top_ps = self._extract_top_pstats(attributions.get("pstats"), top_k)

        verdict, risk = self._classify(tool_idx, behavior_idx, is_ood,
                                        tool_conf, behavior_conf)

        note = self._intel_note(tool_name, tool_idx, is_ood)

        return EvidenceCardReport(
            flow_key=tuple(flow_key),
            timestamp_ms=timestamp_ms,
            tool=tool_name,
            tool_index=tool_idx,
            tool_confidence=tool_conf,
            behavior=behavior_name,
            behavior_index=behavior_idx,
            behavior_confidence=behavior_conf,
            hierarchy_valid=hierarchy_valid,
            behavior_forced=behavior_forced,
            energy_score=float(energy_ood),
            ood_threshold=float(ood_threshold),
            is_ood=bool(is_ood),
            known_actors=actors,
            intel_note=note,
            top_flowstats_contribs=top_fs,
            top_pstats_positions=top_ps,
            verdict=verdict,
            risk_score=risk,
        )

    # ---------- 辅助 ----------
    def _lookup_actors(self, tool_name: str) -> list:
        mapping = self.intel.get("tool_to_actors", {}) or {}
        return list(mapping.get(tool_name, []))

    def _intel_note(self, tool_name: str, tool_idx: int, is_ood: bool) -> str:
        if is_ood:
            return "OOD: 能量分超阈值, 可能为训练集外的新工具/实现, 建议人工复核"
        if tool_idx in self.attack_set:
            return f"{tool_name}: 已知攻击工具, 按情报关联 APT 组织"
        if tool_idx in self.vpn_set:
            return f"{tool_name}: VPN/翻墙工具, 本身不代表恶意, 关注上下文"
        return f"{tool_name}: 正常/良性流量特征"

    def _classify(self, a_idx: int, b_idx: int, is_ood: bool,
                  a_conf: float, b_conf: float) -> tuple[str, float]:
        """四档判决 + 风险分 [0,1]"""
        if is_ood:
            return "UNKNOWN", 0.7
        if a_idx in self.attack_set:
            # C4_exfiltration 表示回传, 风险最高
            severity = 1.0 if b_idx == 4 else 0.85
            return "MALICIOUS", float(severity * a_conf)
        if a_idx in self.vpn_set:
            return "SUSPICIOUS", 0.4 * a_conf
        return "NORMAL", 0.1

    def _extract_top_flowstats(self, fs: Any, top_k: int) -> list:
        """fs: (feature_names, contrib_values) 或 dict {name: val}"""
        if fs is None:
            return []
        if isinstance(fs, dict):
            items = list(fs.items())
        else:
            names, vals = fs
            items = list(zip(names, np.asarray(vals).flatten().tolist()))
        items.sort(key=lambda kv: abs(kv[1]), reverse=True)
        return [{"feature": n, "contribution": float(v)} for n, v in items[:top_k]]

    def _extract_top_pstats(self, ps: Any, top_k: int) -> list:
        """ps: ndarray (seq_len, 3) 归因 -> top-k 位置"""
        if ps is None:
            return []
        arr = np.abs(np.asarray(ps))
        if arr.ndim == 3:
            arr = arr[0]
        if arr.ndim != 2:
            return []
        per_pos = arr.sum(axis=1)
        order = np.argsort(per_pos)[::-1][:top_k]
        return [
            {"packet_index": int(i),
             "size_attr": float(np.abs(arr[i, 0])),
             "direction_attr": float(np.abs(arr[i, 1])),
             "ipt_attr": float(np.abs(arr[i, 2]))}
            for i in order.tolist()
        ]
