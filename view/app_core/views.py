from __future__ import annotations

import html
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st

from .config import LAYER_A_CLASS_TO_IDX, LAYER_B_CLASS_TO_IDX
from .data import flow_filter_options, flow_time_bounds, shap_vector_frame
from .features import feature_vector
from .modeling import _dump_node_ref, _format_split, _is_leaf_node, trace_class_paths
from .models import FeatureSpec, FlowFilters, LGBMModel, TreePath
from .utils import _as_list, _compact_number, _dot_escape, _node_id, _safe_float


DECISION_SOURCE_LABELS = {
    "model": "模型",
    "rule": "规则",
    "hierarchy": "层级继承",
    "fast_normal": "安全端口",
    "no_payload": "无载荷(不判定)",
}


def source_label(value: Any) -> str:
    text = "" if value in (None, "") else str(value)
    if "+" in text:
        return "+".join(source_label(item) for item in text.split("+"))
    return DECISION_SOURCE_LABELS.get(text, text or "-")


def decision_source_display(row: pd.Series) -> str:
    source_a = row.get("decision_source_a")
    source_b = row.get("decision_source_b")
    if source_a not in (None, "") and source_b not in (None, ""):
        return f"A 层：{source_label(source_a)} / B 层：{source_label(source_b)}"
    return source_label(row.get("decision_source", "-"))


def apply_filters(df: pd.DataFrame, specs: list[FeatureSpec]) -> pd.DataFrame:
    st.sidebar.header("流量筛选")

    if df.empty:
        return df

    filtered = df.copy()

    min_time = filtered["ts_dt"].dropna().min()
    max_time = filtered["ts_dt"].dropna().max()
    if pd.notna(min_time) and pd.notna(max_time):
        if min_time == max_time:
            st.sidebar.caption(f"时间范围：{min_time.isoformat()}")
        else:
            selected_range = st.sidebar.slider(
                "时间范围",
                min_value=min_time.to_pydatetime(),
                max_value=max_time.to_pydatetime(),
                value=(min_time.to_pydatetime(), max_time.to_pydatetime()),
            )
            start, end = pd.to_datetime(selected_range[0], utc=True), pd.to_datetime(selected_range[1], utc=True)
            filtered = filtered[(filtered["ts_dt"].isna()) | ((filtered["ts_dt"] >= start) & (filtered["ts_dt"] <= end))]

    flow_query = st.sidebar.text_input("流量 ID 包含").strip()
    if flow_query:
        filtered = filtered[filtered["flow_id"].astype(str).str.contains(flow_query, case=False, na=False)]

    src_query = st.sidebar.text_input("源 IP 包含").strip()
    if src_query:
        filtered = filtered[filtered["src_ip"].astype(str).str.contains(src_query, case=False, na=False)]

    dst_query = st.sidebar.text_input("目的 IP 包含").strip()
    if dst_query:
        filtered = filtered[filtered["dst_ip"].astype(str).str.contains(dst_query, case=False, na=False)]

    port_query = st.sidebar.text_input("目的端口").strip()
    if port_query:
        filtered = filtered[filtered["dst_port"].astype(str).eq(port_query)]

    for col, label in [
        ("protocol", "协议"),
        ("decision_source", "判定来源（A+B）"),
        ("label_a", "A 层标签"),
        ("label_b", "B 层标签"),
    ]:
        if col not in filtered.columns:
            continue
        values = sorted(str(item) for item in filtered[col].dropna().unique())
        selected = st.sidebar.multiselect(label, values, format_func=source_label if col == "decision_source" else str)
        if selected:
            filtered = filtered[filtered[col].astype(str).isin(selected)]

    return filtered


def collect_flow_filters(signature: tuple[tuple[str, int, int], ...] | None = None) -> FlowFilters:
    st.sidebar.header("流量筛选")

    start_time = None
    end_time = None
    min_time, max_time = flow_time_bounds(signature)
    if min_time is not None and max_time is not None:
        st.sidebar.caption(f"可用范围：{min_time:%Y-%m-%d %H:%M:%S} - {max_time:%Y-%m-%d %H:%M:%S}")
        start_text = st.sidebar.text_input("开始时间", placeholder="YYYY-MM-DD HH:MM:SS").strip()
        end_text = st.sidebar.text_input("结束时间", placeholder="YYYY-MM-DD HH:MM:SS").strip()

        if start_text:
            parsed_start = pd.to_datetime(start_text, errors="coerce")
            if pd.isna(parsed_start):
                st.sidebar.error("开始时间格式无效。")
            else:
                start_time = parsed_start.to_pydatetime()
        if end_text:
            end_value = f"{end_text} 23:59:59" if len(end_text) == 10 else end_text
            parsed_end = pd.to_datetime(end_value, errors="coerce")
            if pd.isna(parsed_end):
                st.sidebar.error("结束时间格式无效。")
            else:
                end_time = parsed_end.to_pydatetime()
        if start_time is not None and end_time is not None and start_time > end_time:
            st.sidebar.error("开始时间必须早于结束时间。")
            start_time = None
            end_time = None

    flow_query = st.sidebar.text_input("流量 ID 包含").strip()
    src_query = st.sidebar.text_input("源 IP 包含").strip()
    dst_query = st.sidebar.text_input("目的 IP 包含").strip()
    port_query = st.sidebar.text_input("目的端口").strip()

    options = flow_filter_options(signature)
    protocols = tuple(st.sidebar.multiselect("协议", options.get("protocol", [])))
    decision_sources = tuple(
        st.sidebar.multiselect(
            "判定来源（A+B）",
            options.get("decision_source", []),
            format_func=source_label,
        )
    )
    labels_a = tuple(st.sidebar.multiselect("A 层标签", options.get("label_a", [])))
    labels_b = tuple(st.sidebar.multiselect("B 层标签", options.get("label_b", [])))

    return FlowFilters(
        start_time=start_time,
        end_time=end_time,
        flow_query=flow_query,
        src_query=src_query,
        dst_query=dst_query,
        port_query=port_query,
        protocols=protocols,
        decision_sources=decision_sources,
        labels_a=labels_a,
        labels_b=labels_b,
    )


def show_realtime_metrics(total: int, visible: int) -> None:
    c1, c2 = st.columns(2)
    c1.metric("总流量数", total)
    c2.metric("当前可见", visible)


def show_pagination(page: int, max_page: int, page_size: int, visible_total: int) -> int:
    start = (page - 1) * page_size + 1 if visible_total else 0
    end = min(page * page_size, visible_total)
    left, prev_col, page_col, next_col, right = st.columns([4, 0.8, 1.2, 0.8, 4])
    with left:
        st.caption(f"正在显示 {start}-{end}，共 {visible_total} 条匹配流量")
    with prev_col:
        previous_clicked = st.button("上一页", disabled=page <= 1, use_container_width=True)
    with page_col:
        selected_page = st.number_input(
            "页码",
            min_value=1,
            max_value=max_page,
            value=page,
            step=1,
            label_visibility="collapsed",
        )
    with next_col:
        next_clicked = st.button("下一页", disabled=page >= max_page, use_container_width=True)
    with right:
        st.caption(f"第 {page} / {max_page} 页")

    if previous_clicked:
        return max(1, page - 1)
    if next_clicked:
        return min(max_page, page + 1)
    return int(selected_page)



def show_metrics(df: pd.DataFrame, filtered: pd.DataFrame) -> None:
    c1, c2 = st.columns(2)
    c1.metric("总流量数", len(df))
    c2.metric("当前可见", len(filtered))


def show_flow_table(
    filtered: pd.DataFrame,
    visible_total: int | None = None,
    page: int = 1,
    page_size: int | None = None,
) -> str | None:
    if filtered.empty:
        st.warning("当前筛选条件下没有匹配的流量。")
        return None

    table_cols = [
        "ts",
        "flow_id",
        "src_ip",
        "dst_ip",
        "dst_port",
        "protocol",
        "decision_source_a",
        "decision_source_b",
        "label_a",
        "conf_a",
        "label_b",
        "conf_b",
    ]
    table_cols = [col for col in table_cols if col in filtered.columns]
    if visible_total is not None and page_size is None and visible_total > len(filtered):
        st.caption(f"正在显示最新 {len(filtered)} 条，共 {visible_total} 条匹配流量。")

    display = filtered[table_cols].copy()
    for column in ["conf_a", "conf_b"]:
        if column in display.columns:
            display[column] = pd.to_numeric(display[column], errors="coerce").round(4)
    table_height = min(720, max(360, 38 * (len(display) + 1)))
    st.dataframe(
        display,
        width="stretch",
        hide_index=True,
        height=table_height,
        column_config={
            "ts": st.column_config.TextColumn("时间", width="medium"),
            "flow_id": st.column_config.TextColumn("流量 ID", width="large"),
            "src_ip": st.column_config.TextColumn("源 IP", width="medium"),
            "dst_ip": st.column_config.TextColumn("目的 IP", width="medium"),
            "dst_port": st.column_config.NumberColumn("端口", width="small"),
            "protocol": st.column_config.TextColumn("协议", width="small"),
            "decision_source_a": st.column_config.TextColumn("A 来源", width="small"),
            "decision_source_b": st.column_config.TextColumn("B 来源", width="small"),
            "label_a": st.column_config.TextColumn("A 层", width="small"),
            "conf_a": st.column_config.NumberColumn("A 置信度", format="%.4f", width="small"),
            "label_b": st.column_config.TextColumn("B 层", width="small"),
            "conf_b": st.column_config.NumberColumn("B 置信度", format="%.4f", width="small"),
        },
    )

    options = filtered["flow_id"].dropna().astype(str).tolist()
    if not options:
        return None
    return st.selectbox("选择流量", options)


def show_shap(row: pd.Series, specs: list[FeatureSpec]) -> None:
    layers = [
        ("A 层", "shap_a", "decision_source_a", str(row.get("label_a", "-"))),
        ("B 层", "shap_b", "decision_source_b", str(row.get("label_b", "-"))),
    ]

    for title, field, source_field, label in layers:
        source = str(row.get(source_field, "-"))
        st.markdown(f"**{title}: `{label}`**")
        st.caption(f"判定来源：`{source_label(source)}`")
        shap_df = shap_vector_frame(row.get(field), specs, title)
        if shap_df.empty:
            if source == "rule":
                st.info(f"{title}由规则判定；除非数据文件额外提供，否则不会有 {field} 向量。")
            elif source == "hierarchy":
                st.info(f"{title}由层级关系推导；当前流量没有独立的 {field} 向量。")
            else:
                st.info(f"当前流量没有找到 {field} 值。")
            continue

        shap_df["direction"] = shap_df["shap"].apply(lambda value: "positive" if value >= 0 else "negative")
        fig = px.bar(
            shap_df,
            x="shap",
            y="name",
            color="direction",
            orientation="h",
            color_discrete_map={"positive": "#d64545", "negative": "#246b8f"},
            labels={"name": "Feature", "shap": "SHAP"},
            height=460,
        )
        fig.update_layout(showlegend=False, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(fig, use_container_width=True)


def _show_rule_block(title: str, source: Any, rules_value: Any, evidence_value: Any) -> None:
    source_text = "" if source in (None, "") else str(source)
    matched_rules = _as_list(rules_value)
    evidence = _as_list(evidence_value)

    st.markdown(f"**{title}**")
    if source_text:
        st.caption(f"判定来源：`{source_label(source_text)}`")

    if source_text == "hierarchy":
        st.info(f"{title}类别由另一层的层级关系推导，通常没有独立规则证据。")
        return
    if source_text == "model" and not matched_rules and not evidence:
        st.info(f"{title}由模型推理判定；请在 SHAP 证据页查看模型依据。")
        return
    if not matched_rules and not evidence:
        st.info(f"当前流量没有找到 {title} 规则证据。")
        return

    if matched_rules:
        st.markdown("命中规则：" + ", ".join(f"`{item}`" for item in matched_rules))
    for item in evidence:
        st.info(str(item))


def show_rule_evidence(row: pd.Series) -> None:
    tabs = st.tabs(["A 层", "B 层"])
    with tabs[0]:
        _show_rule_block("A 层", row.get("decision_source_a"), row.get("matched_rules"), row.get("evidence"))
    with tabs[1]:
        _show_rule_block("B 层", row.get("decision_source_b"), row.get("matched_rules_b"), row.get("evidence_b"))



def tree_to_dot(tree: dict[str, Any], path: TreePath, model: LGBMModel) -> str:
    path_nodes = {step["node"] for step in path.steps}
    path_edges = {(step["node"], step["next_ref"]) for step in path.steps}
    if path.leaf_index is not None:
        path_nodes.add(-path.leaf_index - 1)

    lines = [
        "digraph Tree {",
        '  graph [rankdir=TB, bgcolor="transparent", nodesep="0.35", ranksep="0.55"];',
        '  node [shape=box, style="rounded,filled", fontname="Arial", fontsize=10, color="#cfd7e6", fillcolor="#f8fafc"];',
        '  edge [fontname="Arial", fontsize=9, color="#94a3b8", arrowsize=0.7];',
    ]

    def emit_node(node: dict[str, Any]) -> None:
        if _is_leaf_node(node):
            leaf_idx = int(node["leaf_index"])
            leaf_ref = -leaf_idx - 1
            is_path = leaf_ref in path_nodes
            fill = "#ecfdf5" if is_path else "#f1f5f9"
            color = "#059669" if is_path else "#cfd7e6"
            penwidth = "2.4" if is_path else "1.0"
            label = f"leaf {leaf_idx}\\nvalue {_compact_number(node.get('leaf_value'))}"
            lines.append(
                f'  {_node_id(leaf_ref)} [label="{_dot_escape(label)}", fillcolor="{fill}", color="{color}", penwidth="{penwidth}"];'
            )
            return

        split_index = int(node["split_index"])
        feature_idx = int(node["split_feature"])
        feature_name = model.feature_names[feature_idx] if 0 <= feature_idx < len(model.feature_names) else f"feature_{feature_idx}"
        is_path = split_index in path_nodes
        fill = "#fff7ed" if is_path else "#f8fafc"
        color = "#ea580c" if is_path else "#cfd7e6"
        penwidth = "2.4" if is_path else "1.0"
        label = f"node {split_index}\\n{feature_name}\\n{_format_split(node.get('decision_type'), node.get('threshold'))}"
        lines.append(
            f'  {_node_id(split_index)} [label="{_dot_escape(label)}", fillcolor="{fill}", color="{color}", penwidth="{penwidth}"];'
        )

        for edge_label, child in [("left", node["left_child"]), ("right", node["right_child"])]:
            child_ref = _dump_node_ref(child)
            is_path_edge = (split_index, child_ref) in path_edges
            edge_color = "#ea580c" if is_path_edge else "#94a3b8"
            edge_penwidth = "2.4" if is_path_edge else "1.0"
            lines.append(
                f'  {_node_id(split_index)} -> {_node_id(child_ref)} [label="{edge_label}", color="{edge_color}", penwidth="{edge_penwidth}"];'
            )
            emit_node(child)

    emit_node(tree)

    lines.append("}")
    return "\n".join(lines)


def path_to_dot(path: TreePath) -> str:
    lines = [
        "digraph Path {",
        '  graph [rankdir=LR, bgcolor="transparent", nodesep="0.35", ranksep="0.55"];',
        '  node [shape=box, style="rounded,filled", fontname="Arial", fontsize=10, color="#ea580c", fillcolor="#fff7ed", penwidth=2.2];',
        '  edge [fontname="Arial", fontsize=9, color="#ea580c", penwidth=2.2, arrowsize=0.7];',
    ]

    for step in path.steps:
        label = (
            f"node {step['node']}\\n"
            f"{step['feature_name']}\\n"
            f"{step['decision']}"
        )
        lines.append(f'  n{step["node"]} [label="{_dot_escape(label)}"];')

    if path.leaf_index is not None:
        leaf_ref = -path.leaf_index - 1
        verified = "verified" if path.verified else f"native leaf {path.native_leaf_index}"
        leaf_label = f"leaf {path.leaf_index}\\nvalue {_compact_number(path.leaf_value)}\\n{verified}"
        lines.append(
            f'  {_node_id(leaf_ref)} [label="{_dot_escape(leaf_label)}", color="#059669", fillcolor="#ecfdf5"];'
        )

    for step in path.steps:
        lines.append(
            f'  n{step["node"]} -> {_node_id(step["next_ref"])} [label="{_dot_escape(step["direction"])}"];'
        )

    lines.append("}")
    return "\n".join(lines)


def render_zoomable_graphviz(dot: str, key: str) -> None:
    c1, c2 = st.columns([1, 1])
    with c1:
        zoom = st.slider(
            "缩放",
            min_value=0.4,
            max_value=3.0,
            value=1.0,
            step=0.1,
            key=f"{key}_zoom",
        )
    with c2:
        viewport_height = st.slider(
            "视窗高度",
            min_value=320,
            max_value=1200,
            value=680,
            step=40,
            key=f"{key}_height",
        )

    st.markdown(
        f"""
        <style>
        div[data-testid="stGraphVizChart"],
        .stGraphVizChart {{
            height: {viewport_height}px;
            overflow: auto;
            border: 1px solid #e6e8ef;
            border-radius: 8px;
            background: #ffffff;
            padding: 12px;
        }}
        div[data-testid="stGraphVizChart"] svg,
        .stGraphVizChart svg {{
            zoom: {zoom};
            max-width: none !important;
            width: auto !important;
            height: auto !important;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.graphviz_chart(dot, use_container_width=False)


def show_decision_paths(
    row: pd.Series,
    specs: list[FeatureSpec],
    layer_a_model: LGBMModel,
    layer_b_model: LGBMModel,
    contract_ok: bool,
) -> None:
    if not contract_ok:
        st.warning("模型特征顺序与 feature_contract.yaml 不一致，已禁用决策路径追踪。")
        return

    values = feature_vector(row, specs)
    if values is None:
        st.warning(f"feature_values 缺失或无效。需要 {len(specs)} 个按 feature_contract.yaml 排序的数值。")
        return

    layer_specs = [
        ("A 层", layer_a_model, LAYER_A_CLASS_TO_IDX.get(str(row.get("label_a"))), str(row.get("label_a")), row.get("decision_source_a")),
        ("B 层", layer_b_model, LAYER_B_CLASS_TO_IDX.get(str(row.get("label_b"))), str(row.get("label_b")), row.get("decision_source_b")),
    ]
    traceable_layers = [item for item in layer_specs if str(item[4]).lower() == "model"]
    skipped_layers = [item for item in layer_specs if str(item[4]).lower() != "model"]

    if skipped_layers:
        skipped_text = ", ".join(f"{title}: `{source_label(source)}`" for title, _, _, _, source in skipped_layers)
        st.caption(f"{skipped_text} 没有最终模型决策路径；可按需查看 SHAP 证据或规则证据。")
    if not traceable_layers:
        st.info("当前流量没有任何层最终由模型推理判定，因此没有可展示的权威决策路径。")
        return

    layer_options = [item[0] for item in traceable_layers]
    selected_layer = st.selectbox("层级", layer_options, key="decision_path_layer")
    title, model, class_idx, label, source = next(item for item in traceable_layers if item[0] == selected_layer)
    st.caption(f"判定来源：`{source_label(source)}`")

    if class_idx is None:
        st.info(f"标签 `{label}` 没有对应的类别索引映射。")
        return

    paths = trace_class_paths(model, class_idx, values, limit=8)
    if not paths:
        st.info("没有找到决策路径。")
        return

    mismatch_count = sum(not item.verified for item in paths)
    if mismatch_count:
        st.warning(f"有 {mismatch_count} 条展示路径与 LightGBM `pred_leaf=True` 叶子索引不一致，请视为无效。")
    else:
        st.success("展示路径已通过 LightGBM `pred_leaf=True` 叶子索引验证。")

    tree_options = {
        f"树 {path.tree_index} -> 叶子 {path.leaf_index}，取值 {_compact_number(path.leaf_value)}": path
        for path in paths
    }
    selected_tree = st.selectbox("树", list(tree_options.keys()), key=f"decision_path_tree_{selected_layer}")
    path = tree_options[selected_tree]
    render_mode_options = {"仅路径": "path_only", "完整树": "full_tree"}
    render_mode = st.radio("渲染方式", list(render_mode_options.keys()), horizontal=True)

    summary_rows = [
        {
            "排序": idx + 1,
            "树索引": item.tree_index,
            "叶子索引": item.leaf_index,
            "LightGBM 叶子索引": item.native_leaf_index,
            "已验证": item.verified,
            "叶子取值": item.leaf_value,
            "步数": len(item.steps),
            "叶子取值绝对值": abs(item.leaf_value or 0),
        }
        for idx, item in enumerate(paths)
    ]
    st.dataframe(pd.DataFrame(summary_rows), use_container_width=True, hide_index=True)

    tree = model.trees[path.tree_index]["tree_structure"]
    st.markdown(f"**{title}: `{label}` | 树 {path.tree_index} -> 叶子 {path.leaf_index}，取值 {_compact_number(path.leaf_value)}**")
    dot = path_to_dot(path) if render_mode_options[render_mode] == "path_only" else tree_to_dot(tree, path, model)
    render_zoomable_graphviz(dot, f"decision_path_graph_{selected_layer}_{render_mode}")



def inject_css() -> None:
    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.5rem; }
        .detail-grid {
            display: grid;
            grid-template-columns: repeat(4, minmax(0, 1fr));
            gap: 1.5rem;
            align-items: stretch;
            margin-bottom: 1rem;
        }
        .detail-card {
            border: 1px solid #e6e8ef;
            border-radius: 8px;
            padding: 16px 20px;
            background: #fbfcfe;
            min-height: 118px;
            display: flex;
            flex-direction: column;
            justify-content: flex-start;
        }
        .detail-label {
            color: #333846;
            font-size: 1rem;
            line-height: 1.25;
            margin-bottom: 16px;
        }
        .detail-value {
            color: #2f3340;
            font-size: 2.25rem;
            line-height: 1.1;
            overflow-wrap: anywhere;
            word-break: break-word;
        }
        .detail-delta {
            align-self: flex-start;
            margin-top: 14px;
            padding: 2px 8px;
            border-radius: 999px;
            background: #e9f7ed;
            color: #2e7d32;
            font-size: 0.9rem;
            line-height: 1.4;
        }
        @media (max-width: 900px) {
            .detail-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        }
        @media (max-width: 560px) {
            .detail-grid { grid-template-columns: 1fr; }
            .detail-value { font-size: 1.85rem; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_detail_card(label: str, value: Any, delta: Any | None = None) -> str:
    delta_html = ""
    if delta not in (None, "-"):
        delta_html = f'<div class="detail-delta">&uarr; {html.escape(str(delta))}</div>'
    return (
        '<div class="detail-card">'
        f'<div class="detail-label">{html.escape(label)}</div>'
        f'<div class="detail-value">{html.escape(str(value))}</div>'
        f"{delta_html}"
        "</div>"
    )
