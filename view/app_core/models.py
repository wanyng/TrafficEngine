from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class FeatureSpec:
    idx: int
    name: str
    status: str = "unknown"


@dataclass(frozen=True)
class TreePath:
    tree_index: int
    leaf_index: int | None
    leaf_value: float | None
    steps: list[dict[str, Any]]
    native_leaf_index: int | None = None
    verified: bool = True


@dataclass(frozen=True)
class LGBMModel:
    booster: Any
    dump: dict[str, Any]
    feature_names: list[str]
    num_tree_per_iteration: int
    trees: list[dict[str, Any]]


@dataclass(frozen=True)
class FlowFilters:
    start_time: datetime | None = None
    end_time: datetime | None = None
    flow_query: str = ""
    src_query: str = ""
    dst_query: str = ""
    port_query: str = ""
    protocols: tuple[str, ...] = ()
    decision_sources: tuple[str, ...] = ()
    decision_sources_a: tuple[str, ...] = ()
    decision_sources_b: tuple[str, ...] = ()
    labels_a: tuple[str, ...] = ()
    labels_b: tuple[str, ...] = ()
