from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import streamlit as st

from .config import lgb
from .features import feature_names
from .models import FeatureSpec, LGBMModel, TreePath
from .utils import _compact_number, _dot_escape, _is_missing, _safe_float, _safe_int


@st.cache_resource(show_spinner=False)
def load_lgbm_model(path_text: str) -> LGBMModel:
    if lgb is None:
        raise RuntimeError("需要安装 `lightgbm` 包才能进行官方决策路径追踪。")

    path = Path(path_text)
    booster = lgb.Booster(model_str=path.read_text(encoding="utf-8", errors="replace"))
    dump = booster.dump_model()
    model_names = list(booster.feature_name())
    num_per_iteration = _safe_int(
        dump.get("num_tree_per_iteration"),
        _safe_int(getattr(booster, "num_model_per_iteration", lambda: None)(), 1),
    )
    return LGBMModel(
        booster=booster,
        dump=dump,
        feature_names=model_names,
        num_tree_per_iteration=num_per_iteration,
        trees=list(dump.get("tree_info", [])),
    )



def model_matches_contract(model: LGBMModel, specs: list[FeatureSpec]) -> tuple[bool, str]:
    model_names = model.feature_names
    contract_names = feature_names(specs)
    if model_names == contract_names:
        return True, "LightGBM feature_names 与 feature_contract.yaml 一致。"
    missing = [
        f"{idx}: 契约={contract_names[idx] if idx < len(contract_names) else '-'} "
        f"模型={model_names[idx] if idx < len(model_names) else '-'}"
        for idx in range(max(len(model_names), len(contract_names)))
        if idx >= len(model_names) or idx >= len(contract_names) or model_names[idx] != contract_names[idx]
    ]
    preview = "; ".join(missing[:5])
    return False, f"特征顺序不一致。前几个差异：{preview}"


def predict_leaf_indices(model: LGBMModel, values: list[float]) -> list[int]:
    matrix = np.asarray([values], dtype=np.float64)
    leaves = model.booster.predict(matrix, pred_leaf=True, num_iteration=-1)
    return [int(item) for item in np.asarray(leaves).reshape(-1).tolist()]



def _is_leaf_node(node: dict[str, Any]) -> bool:
    return "leaf_index" in node


def _dump_node_ref(node: dict[str, Any]) -> int:
    if _is_leaf_node(node):
        return -int(node["leaf_index"]) - 1
    return int(node["split_index"])


def _format_split(decision_type: Any, threshold: Any) -> str:
    decision = str(decision_type or "<=")
    if "==" in decision:
        return f"in {_dot_escape(threshold)}"
    return f"{decision} {_compact_number(threshold)}"


def _go_left(actual: float, threshold: Any, decision_type: Any) -> bool:
    decision = str(decision_type or "<=")
    if "==" in decision:
        categories = {item.strip() for item in str(threshold).split("||")}
        actual_tokens = {str(actual)}
        if float(actual).is_integer():
            actual_tokens.add(str(int(actual)))
        return bool(categories.intersection(actual_tokens))
    return actual <= float(threshold)


def trace_tree(
    model: LGBMModel,
    tree_index: int,
    values: list[float],
    native_leaf_index: int | None = None,
    max_steps: int = 128,
) -> TreePath:
    trees = model.trees
    if tree_index < 0 or tree_index >= len(trees):
        return TreePath(
            tree_index=tree_index,
            leaf_index=None,
            leaf_value=None,
            steps=[],
            native_leaf_index=native_leaf_index,
            verified=False,
        )

    node = trees[tree_index]["tree_structure"]
    steps: list[dict[str, Any]] = []

    for depth in range(max_steps):
        if _is_leaf_node(node):
            leaf_index = int(node["leaf_index"])
            leaf_value = _safe_float(node.get("leaf_value"))
            return TreePath(
                tree_index=tree_index,
                leaf_index=leaf_index,
                leaf_value=leaf_value,
                steps=steps,
                native_leaf_index=native_leaf_index,
                verified=native_leaf_index is None or leaf_index == native_leaf_index,
            )

        split_index = int(node["split_index"])
        feature_idx = int(node["split_feature"])
        if feature_idx < 0 or feature_idx >= len(values):
            break

        threshold = node.get("threshold")
        decision_type = node.get("decision_type", "<=")
        default_left = bool(node.get("default_left", True))
        feature_name = model.feature_names[feature_idx] if 0 <= feature_idx < len(model.feature_names) else f"feature_{feature_idx}"
        actual = values[feature_idx]

        if _is_missing(actual):
            direction = "left" if default_left else "right"
            next_node = node["left_child"] if default_left else node["right_child"]
            decision = f"missing -> default {direction}"
        elif _go_left(float(actual), threshold, decision_type):
            direction = "left"
            next_node = node["left_child"]
            decision = f"{_compact_number(actual)} {_format_split(decision_type, threshold)}"
        else:
            direction = "right"
            next_node = node["right_child"]
            decision = f"{_compact_number(actual)} not {_format_split(decision_type, threshold)}"

        next_ref = _dump_node_ref(next_node)

        steps.append(
            {
                "depth": depth,
                "node": split_index,
                "feature_idx": feature_idx,
                "feature_name": feature_name,
                "actual": actual,
                "threshold": threshold,
                "decision_type": decision_type,
                "default_left": default_left,
                "direction": direction,
                "next_ref": next_ref,
                "decision": decision,
            }
        )

        node = next_node

    return TreePath(
        tree_index=tree_index,
        leaf_index=None,
        leaf_value=None,
        steps=steps,
        native_leaf_index=native_leaf_index,
        verified=False,
    )


def trace_class_paths(
    model: LGBMModel,
    class_idx: int,
    values: list[float],
    limit: int = 8,
) -> list[TreePath]:
    native_leaves = predict_leaf_indices(model, values)
    num_per_iteration = model.num_tree_per_iteration
    paths: list[TreePath] = []
    for tree_idx in range(class_idx, len(model.trees), num_per_iteration):
        native_leaf = native_leaves[tree_idx] if tree_idx < len(native_leaves) else None
        paths.append(trace_tree(model, tree_idx, values, native_leaf_index=native_leaf))

    paths.sort(key=lambda item: abs(item.leaf_value or 0.0), reverse=True)
    return paths[:limit]

