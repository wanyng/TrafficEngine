from __future__ import annotations

import ast
import glob
import html
import json
import os
import re
import urllib.error
import urllib.request
import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

try:
    import lightgbm as lgb
except Exception:  # pragma: no cover - handled in the Streamlit UI
    lgb = None

try:
    import yaml
except Exception:  # pragma: no cover - runtime fallback for broken local envs
    yaml = None

from app_core import *
from app_core.views import show_pagination

def main() -> None:
    st.set_page_config(page_title="流量模型解释", layout="wide")
    inject_css()

    st.title("流量模型解释")
    st.caption("查看 JSONL 流量记录、SHAP 证据和 LightGBM 决策路径。")

    specs, contract_warnings = load_feature_contract(str(FEATURE_CONTRACT_PATH))
    for warning in contract_warnings:
        st.warning(warning)

    layer_a_model: LGBMModel | None = None
    layer_b_model: LGBMModel | None = None
    try:
        layer_a_model = load_lgbm_model(str(LAYER_A_MODEL_PATH))
        layer_b_model = load_lgbm_model(str(LAYER_B_MODEL_PATH))
        layer_a_ok, layer_a_message = model_matches_contract(layer_a_model, specs)
        layer_b_ok, layer_b_message = model_matches_contract(layer_b_model, specs)
        contract_ok = layer_a_ok and layer_b_ok
    except Exception as exc:
        layer_a_message = f"A 层模型加载失败：{exc}"
        layer_b_message = f"B 层模型加载失败：{exc}"
        contract_ok = False

    with st.sidebar:
        st.header("数据源")
        st.caption("Explain JSONL")
        for pattern in EXPLAIN_JSONL_PATTERNS:
            st.caption(pattern)
        st.caption(f"特征契约：{len(specs)} 个 flowstats 字段")
        if contract_ok:
            st.success("模型特征顺序与契约一致。")
        else:
            st.error(layer_a_message)
            st.error(layer_b_message)
        refresh_data = st.button("刷新数据", use_container_width=True)

    if "flow_snapshot_signature" not in st.session_state:
        st.session_state["flow_snapshot_signature"] = jsonl_signature()
    if refresh_data:
        st.session_state["flow_snapshot_signature"] = jsonl_signature()
        st.session_state.pop("flow_snapshot_filters", None)
        st.session_state.pop("flow_snapshot_counts", None)
        st.session_state.pop("flow_snapshot_table", None)
        st.session_state.pop("flow_snapshot_table_key", None)
        st.session_state["flow_table_page"] = 1
        st.session_state.pop("flow_detail_row", None)
        st.session_state.pop("flow_detail_id", None)

    snapshot_signature = st.session_state["flow_snapshot_signature"]
    filters = collect_flow_filters(snapshot_signature)
    if (
        st.session_state.get("flow_snapshot_filters") != filters
        or "flow_snapshot_counts" not in st.session_state
    ):
        st.session_state["flow_snapshot_filters"] = filters
        st.session_state["flow_snapshot_counts"] = query_flow_counts(filters, snapshot_signature)
        st.session_state["flow_table_page"] = 1
        st.session_state.pop("flow_snapshot_table", None)
        st.session_state.pop("flow_snapshot_table_key", None)
        st.session_state.pop("flow_detail_row", None)
        st.session_state.pop("flow_detail_id", None)

    total_count, visible_count = st.session_state["flow_snapshot_counts"]
    page_size = 100
    max_page = max(1, (visible_count + page_size - 1) // page_size)
    current_page = min(max(int(st.session_state.get("flow_table_page", 1)), 1), max_page)
    show_realtime_metrics(total_count, visible_count)
    current_page = show_pagination(current_page, max_page, page_size, visible_count)
    st.session_state["flow_table_page"] = current_page
    page_offset = (current_page - 1) * page_size
    table_key = (filters, snapshot_signature, current_page, page_size)
    if (
        st.session_state.get("flow_snapshot_table_key") != table_key
        or "flow_snapshot_table" not in st.session_state
    ):
        st.session_state["flow_snapshot_table_key"] = table_key
        st.session_state["flow_snapshot_table"] = query_flow_table(
            filters,
            limit=page_size,
            offset=page_offset,
            signature=snapshot_signature,
        )
        st.session_state.pop("flow_detail_row", None)
        st.session_state.pop("flow_detail_id", None)
    filtered = st.session_state["flow_snapshot_table"]

    selected_flow_id = show_flow_table(filtered, visible_count, current_page, page_size)
    if selected_flow_id is None:
        return

    if st.session_state.get("flow_detail_id") != selected_flow_id or "flow_detail_row" not in st.session_state:
        st.session_state["flow_detail_id"] = selected_flow_id
        st.session_state["flow_detail_row"] = query_flow_detail(selected_flow_id, snapshot_signature)
    row = st.session_state["flow_detail_row"]
    if row is None:
        st.warning("选中的流量记录已不可用。请刷新表格后重新选择。")
        return

    st.divider()
    st.subheader(f"流量详情：{selected_flow_id}")
    route = f"{row.get('src_ip', '-')} -> {row.get('dst_ip', '-')}:{row.get('dst_port', '-')}"
    st.markdown(
        '<div class="detail-grid">'
        + render_detail_card("判定来源", decision_source_display(row))
        + render_detail_card("A 层", row.get("label_a", "-"), _compact_number(row.get("conf_a")))
        + render_detail_card("B 层", row.get("label_b", "-"), _compact_number(row.get("conf_b")))
        + render_detail_card("通信路径", route)
        + "</div>",
        unsafe_allow_html=True,
    )

    detail_view_options = {
        "SHAP 证据": "shap",
        "决策路径": "decision_path",
        "规则证据": "rule_evidence",
        "LLM 报告": "llm_report",
        "原始数据": "raw",
    }
    detail_view = st.segmented_control(
        "详情视图",
        list(detail_view_options.keys()),
        default="SHAP 证据",
        label_visibility="collapsed",
    )
    selected_detail_view = detail_view_options.get(detail_view, "shap")
    if selected_detail_view == "shap":
        show_shap(row, specs)
    elif selected_detail_view == "decision_path":
        if layer_a_model is None or layer_b_model is None:
            st.warning("LightGBM 模型未能加载，暂时无法追踪决策路径。")
        else:
            show_decision_paths(row, specs, layer_a_model, layer_b_model, contract_ok)
    elif selected_detail_view == "rule_evidence":
        show_rule_evidence(row)
    elif selected_detail_view == "llm_report":
        show_llm_report(row, specs, layer_a_model, layer_b_model, contract_ok)
    elif selected_detail_view == "raw":
        safe_raw = row.drop(labels=[col for col in ["ts_dt"] if col in row.index]).to_dict()
        st.json({key: str(value) if isinstance(value, (pd.Timestamp, pd.NaT.__class__)) else value for key, value in safe_raw.items()})


if __name__ == "__main__":
    main()
