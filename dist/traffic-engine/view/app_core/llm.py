from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.request
from typing import Any

import pandas as pd
import streamlit as st

from .config import LAYER_A_CLASS_TO_IDX, LAYER_B_CLASS_TO_IDX, SEMANTIC_DIMENSIONS, SEMANTIC_MAPPING_PATH, load_llm_config
from .features import feature_names, feature_semantic, feature_vector, load_semantic_mappings
from .modeling import trace_class_paths
from .models import FeatureSpec, LGBMModel
from .utils import _as_list, _compact_number, _is_missing, _json_safe, _repair_mojibake, _safe_float


def shap_evidence_items(
    row: pd.Series,
    specs: list[FeatureSpec],
    field: str,
    semantic_map: dict[str, str],
    limit: int = 6,
) -> dict[str, list[dict[str, Any]]]:
    values = _as_list(row.get(field))
    feature_values = _as_list(row.get("feature_values"))
    items: list[dict[str, Any]] = []
    for spec in specs:
        shap_value = _safe_float(values[spec.idx]) if spec.idx < len(values) else None
        if shap_value is None or shap_value == 0:
            continue
        actual = _safe_float(feature_values[spec.idx]) if spec.idx < len(feature_values) else None
        semantic = feature_semantic(spec.name, semantic_map)
        items.append(
            {
                "feature": spec.name,
                "idx": spec.idx,
                "actual_value": actual,
                "actual_value_display": _compact_number(actual),
                "shap": shap_value,
                "abs_shap": abs(shap_value),
                "contribution": "supporting" if shap_value > 0 else "opposing",
                **semantic,
            }
        )

    positive = sorted((item for item in items if item["shap"] > 0), key=lambda item: item["abs_shap"], reverse=True)[:limit]
    negative = sorted((item for item in items if item["shap"] < 0), key=lambda item: item["abs_shap"], reverse=True)[:limit]
    return {"positive": positive, "negative": negative}


def decision_path_evidence(
    row: pd.Series,
    specs: list[FeatureSpec],
    semantic_map: dict[str, str],
    model: LGBMModel | None,
    class_idx: int | None,
    contract_ok: bool,
    limit: int = 3,
) -> list[dict[str, Any]]:
    if model is None or class_idx is None or not contract_ok:
        return []
    values = feature_vector(row, specs)
    if values is None:
        return []

    try:
        paths = trace_class_paths(model, class_idx, values, limit=limit)
    except Exception:
        return []

    evidence: list[dict[str, Any]] = []
    for path in paths:
        rules = []
        for step in path.steps:
            feature_name = str(step["feature_name"])
            semantic = feature_semantic(feature_name, semantic_map)
            rules.append(
                {
                    "feature": feature_name,
                    "condition": step["decision"],
                    "direction": step["direction"],
                    "threshold": step.get("threshold"),
                    "actual_value": step.get("actual"),
                    **semantic,
                }
            )
        evidence.append(
            {
                "tree_index": path.tree_index,
                "leaf_index": path.leaf_index,
                "leaf_value": path.leaf_value,
                "verified": path.verified,
                "rules": rules,
            }
        )
    return evidence


def _extract_feature_names(text: str, names: list[str]) -> list[str]:
    found = []
    for name in sorted(names, key=len, reverse=True):
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text):
            found.append(name)
    return found


def rule_evidence_items(
    row: pd.Series,
    specs: list[FeatureSpec],
    semantic_map: dict[str, str],
    rules_field: str = "matched_rules",
    evidence_field: str = "evidence",
) -> dict[str, Any]:
    spec_names = feature_names(specs)
    evidence_rows = []
    for item in _as_list(row.get(evidence_field)):
        text = _repair_mojibake(str(item))
        evidence_rows.append(
            {
                "text": text,
                "features": [feature_semantic(name, semantic_map) for name in _extract_feature_names(text, spec_names)],
            }
        )
    return {
        "matched_rules": [_repair_mojibake(str(item)) for item in _as_list(row.get(rules_field))],
        "evidence": evidence_rows,
    }


def feature_group_summary(
    shap_evidence: dict[str, list[dict[str, Any]]],
    decision_paths: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}

    for direction, items in shap_evidence.items():
        for item in items:
            dimension = str(item.get("dimension", "未归类维度"))
            group = groups.setdefault(
                dimension,
                {
                    "dimension": dimension,
                    "boundary": item.get("dimension_boundary", ""),
                    "supporting_features": [],
                    "opposing_features": [],
                    "path_conditions": [],
                },
            )
            feature_item = {
                "feature": item.get("feature"),
                "actual_value": item.get("actual_value_display"),
                "shap": item.get("shap"),
                "semantic": item.get("semantic"),
            }
            target = "supporting_features" if direction == "positive" else "opposing_features"
            group[target].append(feature_item)

    for path in decision_paths:
        for rule in path.get("rules", []):
            dimension = str(rule.get("dimension", "未归类维度"))
            group = groups.setdefault(
                dimension,
                {
                    "dimension": dimension,
                    "boundary": rule.get("dimension_boundary", ""),
                    "supporting_features": [],
                    "opposing_features": [],
                    "path_conditions": [],
                },
            )
            group["path_conditions"].append(
                {
                    "tree_index": path.get("tree_index"),
                    "leaf_value": path.get("leaf_value"),
                    "feature": rule.get("feature"),
                    "condition": rule.get("condition"),
                    "semantic": rule.get("semantic"),
                }
            )

    return sorted(
        groups.values(),
        key=lambda item: (
            len(item["supporting_features"]) + len(item["opposing_features"]) + len(item["path_conditions"])
        ),
        reverse=True,
    )


def build_llm_evidence_bundle(
    row: pd.Series,
    specs: list[FeatureSpec],
    semantic_map: dict[str, str],
    layer_a_model: LGBMModel | None,
    layer_b_model: LGBMModel | None,
    contract_ok: bool,
    shap_limit: int = 6,
    path_limit: int = 3,
) -> dict[str, Any]:
    layer_config = [
        ("layer_a", "Layer A", "工具/协议实现指纹", "label_a", "conf_a", "shap_a", "decision_source_a", layer_a_model, LAYER_A_CLASS_TO_IDX),
        ("layer_b", "Layer B", "行为阶段/业务行为", "label_b", "conf_b", "shap_b", "decision_source_b", layer_b_model, LAYER_B_CLASS_TO_IDX),
    ]

    layers = []
    for layer_key, title, focus, label_field, conf_field, shap_field, source_field, model, class_map in layer_config:
        label = row.get(label_field)
        has_label = label is not None and not _is_missing(label) and str(label).strip() not in {"", "None", "nan"}
        shap_values = _as_list(row.get(shap_field))
        if not has_label and not shap_values:
            continue

        class_idx = class_map.get(str(label)) if has_label else None
        shap_evidence = shap_evidence_items(row, specs, shap_field, semantic_map, limit=shap_limit)
        source = None if _is_missing(row.get(source_field)) else str(row.get(source_field))
        paths = []
        if source == "model":
            paths = decision_path_evidence(
                row,
                specs,
                semantic_map,
                model,
                class_idx,
                contract_ok,
                limit=path_limit,
            )
        layers.append(
            {
                "layer": layer_key,
                "title": title,
                "focus": focus,
                "prediction": {
                    "label": None if not has_label else str(label),
                    "confidence": _safe_float(row.get(conf_field)),
                },
                "decision_source": source,
                "shap_evidence": shap_evidence,
                "decision_paths": paths,
                "feature_groups": feature_group_summary(shap_evidence, paths),
            }
        )

    return {
        "flow": {
            "flow_id": str(row.get("flow_id", "")),
            "timestamp": str(row.get("ts", "")),
            "src_ip": str(row.get("src_ip", "")),
            "dst_ip": str(row.get("dst_ip", "")),
            "dst_port": None if _is_missing(row.get("dst_port")) else row.get("dst_port"),
            "protocol": None if _is_missing(row.get("protocol")) else row.get("protocol"),
            "decision_source": str(row.get("decision_source", "")),
            "decision_source_a": str(row.get("decision_source_a", "")),
            "decision_source_b": str(row.get("decision_source_b", "")),
        },
        "semantic_dimensions": SEMANTIC_DIMENSIONS,
        "input_constraints": [
            "只能基于本证据包中的预测、SHAP、决策路径、规则 evidence 与特征语义生成报告。",
            "不得引入证据包中未出现的流量指标、威胁情报、域名、载荷内容或外部事实。",
            "每个特征只能在其绑定的 semantic dimension 内解释，禁止跨维度推断。",
            "不要输出隐藏推理链；只输出面向审计的简明结论、证据摘要和建议。",
        ],
        "model_evidence": layers,
        "rule_evidence": {
            "layer_a": {
                "decision_source": str(row.get("decision_source_a", "")),
                **rule_evidence_items(row, specs, semantic_map, "matched_rules", "evidence"),
            },
            "layer_b": {
                "decision_source": str(row.get("decision_source_b", "")),
                **rule_evidence_items(row, specs, semantic_map, "matched_rules_b", "evidence_b"),
            },
        },
    }


def build_llm_prompt(bundle: dict[str, Any]) -> str:
    schema = {
        "overall": {
            "verdict": "综合判定结论",
            "risk_level": "low|medium|high|critical|unknown",
            "confidence_assessment": "双层模型/规则证据的综合置信度解释",
        },
        "layer_a_explanation": {
            "label": "Layer A 标签",
            "summary": "工具指纹推导摘要",
            "supporting_evidence": ["支持该标签的微观控制指纹、SHAP 特征或路径规则"],
            "opposing_evidence": ["反向或削弱该标签的证据，没有则为空数组"],
        },
        "layer_b_explanation": {
            "label": "Layer B 标签；如果输入缺失则写未提供",
            "summary": "行为阶段推导摘要",
            "supporting_evidence": ["支持该行为阶段的时序、负载、速率或路径证据"],
            "opposing_evidence": ["反向或削弱该标签的证据，没有则为空数组"],
        },
        "correlation_audit": {
            "consistency": "consistent|partially_consistent|conflicting|insufficient_evidence",
            "analysis": "Layer A 与 Layer B 或规则证据的自洽性审计",
            "recommendations": ["处置、复核或补充观测建议"],
        },
        "limitations": ["证据边界与不能下结论的点"],
    }
    return (
        "你是网络安全模型可解释性报告生成器，职责是把确定性证据翻译成可审计的中文语义报告。\n"
        "严格遵守输入约束：只使用证据包内容，不补充外部指标；按特征绑定维度解释；输出必须是 JSON 对象。\n"
        "请按先 Layer A、再 Layer B、最后关联审计的顺序形成结论，但不要输出隐藏推理链。\n\n"
        "输出 JSON Schema：\n"
        f"{json.dumps(schema, ensure_ascii=False, indent=2)}\n\n"
        "证据包：\n"
        f"{json.dumps(_json_safe(bundle), ensure_ascii=False, indent=2)}"
    )


def normalize_llm_endpoint(endpoint: str) -> str:
    value = endpoint.strip().rstrip("/")
    if not value:
        return value
    suffix = "/chat/completions"
    if value.endswith(suffix):
        value = value[: -len(suffix)].rstrip("/")
    return f"{value}/chat/completions"


def call_llm_report(endpoint: str, api_key: str, model: str, prompt: str, timeout: int = 60) -> str:
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是严谨的网络安全可解释性审计专家。只输出符合用户 schema 的 JSON 对象。",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        error_text = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM 请求失败，HTTP {exc.code}：{error_text}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM 请求失败：{exc.reason}") from exc

    try:
        data = json.loads(response_text)
        return str(data["choices"][0]["message"]["content"])
    except Exception:
        return response_text


def parse_llm_json(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _render_report_list(items: Any) -> None:
    values = items if isinstance(items, list) else ([] if items in (None, "") else [items])
    if not values:
        st.caption("无")
        return
    for item in values:
        st.markdown(f"- {item}")


def _render_report_summary(verdict: Any, risk_level: Any, consistency: Any) -> None:
    items = [
        ("判定", verdict),
        ("风险", risk_level),
        ("一致性", consistency),
    ]
    cards = "".join(
        (
            '<div class="llm-summary-card">'
            f'<div class="llm-summary-label">{html.escape(label)}</div>'
            f'<div class="llm-summary-value">{html.escape(str(value if value not in (None, "") else "-"))}</div>'
            "</div>"
        )
        for label, value in items
    )
    st.markdown(
        """
        <style>
        .llm-summary-grid {
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: 1rem;
            margin: 0.25rem 0 1rem;
        }
        .llm-summary-card {
            border-bottom: 1px solid #e6e8ef;
            padding: 0 0.25rem 0.75rem 0;
            min-width: 0;
        }
        .llm-summary-label {
            color: #333846;
            font-size: 1rem;
            line-height: 1.25;
            margin-bottom: 0.45rem;
        }
        .llm-summary-value {
            color: #2f3340;
            font-size: clamp(1.35rem, 2.4vw, 2.4rem);
            line-height: 1.18;
            overflow-wrap: anywhere;
            word-break: break-word;
            white-space: normal;
        }
        @media (max-width: 760px) {
            .llm-summary-grid { grid-template-columns: 1fr; }
        }
        </style>
        """
        f'<div class="llm-summary-grid">{cards}</div>',
        unsafe_allow_html=True,
    )


def render_llm_report(report: dict[str, Any] | None, raw: str) -> None:
    if report is None:
        st.warning("LLM 返回内容不是可解析 JSON，下面展示原始文本。")
        st.markdown(raw)
        return

    overall = report.get("overall", {}) if isinstance(report.get("overall"), dict) else {}
    _render_report_summary(
        overall.get("verdict", "-"),
        overall.get("risk_level", "-"),
        (report.get("correlation_audit") or {}).get("consistency", "-") if isinstance(report.get("correlation_audit"), dict) else "-",
    )
    st.markdown(str(overall.get("confidence_assessment", "")))

    tabs = st.tabs(["A 层", "B 层", "关联审计", "限制"])
    layer_a = report.get("layer_a_explanation", {}) if isinstance(report.get("layer_a_explanation"), dict) else {}
    layer_b = report.get("layer_b_explanation", {}) if isinstance(report.get("layer_b_explanation"), dict) else {}
    audit = report.get("correlation_audit", {}) if isinstance(report.get("correlation_audit"), dict) else {}

    with tabs[0]:
        st.markdown(f"**标签：** `{layer_a.get('label', '-')}`")
        st.markdown(str(layer_a.get("summary", "")))
        st.markdown("**支持证据**")
        _render_report_list(layer_a.get("supporting_evidence"))
        st.markdown("**反向证据**")
        _render_report_list(layer_a.get("opposing_evidence"))

    with tabs[1]:
        st.markdown(f"**标签：** `{layer_b.get('label', '-')}`")
        st.markdown(str(layer_b.get("summary", "")))
        st.markdown("**支持证据**")
        _render_report_list(layer_b.get("supporting_evidence"))
        st.markdown("**反向证据**")
        _render_report_list(layer_b.get("opposing_evidence"))

    with tabs[2]:
        st.markdown(str(audit.get("analysis", "")))
        st.markdown("**处置建议**")
        _render_report_list(audit.get("recommendations"))

    with tabs[3]:
        _render_report_list(report.get("limitations"))


def build_llm_prompt(bundle: dict[str, Any]) -> str:
    schema = {
        "overall": {
            "verdict": "综合判定结论",
            "risk_level": "low|medium|high|critical|unknown",
            "confidence_assessment": "基于 Layer A、Layer B、规则证据的一段综合置信度评估",
        },
        "layer_a_explanation": {
            "label": "Layer A 标签",
            "summary": "用 1 段话解释工具/协议实现指纹，不要逐项罗列特征",
            "semantic_chains": [
                {
                    "title": "组合语义链名称",
                    "combined_features": ["至少两个共同形成该语义链的特征或路径条件"],
                    "synthesis": "说明这些特征组合后如何共同支持或削弱 Layer A 判定",
                    "evidence_points": ["只列关键证据点，避免把全部特征逐条复述"],
                }
            ],
            "counter_evidence_analysis": "用一段话综合解释反向证据是否足以削弱判定；没有则说明证据不足",
        },
        "layer_b_explanation": {
            "label": "Layer B 标签；如果输入缺失则写未提供",
            "summary": "用 1 段话解释行为阶段/业务行为，不要逐项罗列特征",
            "semantic_chains": [
                {
                    "title": "组合语义链名称",
                    "combined_features": ["至少两个共同形成该语义链的特征或路径条件"],
                    "synthesis": "说明这些特征组合后如何共同支持或削弱 Layer B 判定",
                    "evidence_points": ["只列关键证据点，避免把全部特征逐条复述"],
                }
            ],
            "counter_evidence_analysis": "用一段话综合解释反向证据是否足以削弱判定；没有则说明证据不足",
        },
        "correlation_audit": {
            "consistency": "consistent|partially_consistent|conflicting|insufficient_evidence",
            "analysis": "只分析 Layer A 与 Layer B/规则证据之间是否自洽，不输出处置建议",
        },
    }
    return (
        "你是网络安全模型可解释性报告生成器，职责是把确定性证据翻译成可审计的中文语义报告。\n"
        "严格约束：只使用证据包内容；不得引入未出现的流量指标、外部威胁情报、载荷内容或主观猜测；"
        "每个特征只能在其绑定的 semantic dimension 内解释；不要输出隐藏推理链。\n\n"
        "写作要求：\n"
        "1. Layer A 和 Layer B 必须做组合语义解释，不能把 SHAP 特征逐条改写成清单。\n"
        "2. 每个 semantic_chains[].synthesis 至少结合两个特征、一个特征组，或一个路径条件集合来说明共同语义。\n"
        "3. 优先使用 evidence_bundle.model_evidence[].feature_groups 中的维度聚合证据，"
        "把同维度或跨维度的证据组织成“节奏 + 负载 + 协议控制”等组合模式。\n"
        "4. evidence_points 只保留最关键的数值或路径规则，不要复述所有输入特征。\n"
        "5. correlation_audit 只做自洽性审计，不给处置建议，也不输出额外限制板块。\n\n"
        "输出必须是 JSON 对象，且遵循此 Schema：\n"
        f"{json.dumps(schema, ensure_ascii=False, indent=2)}\n\n"
        "evidence_bundle:\n"
        f"{json.dumps(_json_safe(bundle), ensure_ascii=False, indent=2)}"
    )


def _render_report_list(items: Any) -> None:
    values = items if isinstance(items, list) else ([] if items in (None, "") else [items])
    if not values:
        st.caption("无")
        return
    for item in values:
        st.markdown(f"- {item}")


def _render_semantic_chains(items: Any) -> None:
    chains = items if isinstance(items, list) else []
    if not chains:
        st.caption("无组合语义链")
        return
    for idx, chain in enumerate(chains, start=1):
        if not isinstance(chain, dict):
            st.markdown(f"{idx}. {chain}")
            continue
        title = chain.get("title") or f"组合语义链 {idx}"
        st.markdown(f"**{idx}. {title}**")
        combined = chain.get("combined_features")
        if combined:
            st.caption("组合证据：" + "、".join(str(item) for item in combined))
        synthesis = chain.get("synthesis")
        if synthesis:
            st.markdown(str(synthesis))
        points = chain.get("evidence_points")
        if points:
            _render_report_list(points)


def _render_layer_explanation(layer: dict[str, Any]) -> None:
    st.markdown(f"**标签：** `{layer.get('label', '-')}`")
    summary = layer.get("summary")
    if summary:
        st.markdown(str(summary))
    st.markdown("**组合语义推导**")
    chains = layer.get("semantic_chains")
    if chains:
        _render_semantic_chains(chains)
    else:
        _render_report_list(layer.get("supporting_evidence"))
    counter = layer.get("counter_evidence_analysis")
    if counter is None:
        counter = layer.get("opposing_evidence")
    st.markdown("**反向/削弱证据综合**")
    if isinstance(counter, list):
        _render_report_list(counter)
    elif counter:
        st.markdown(str(counter))
    else:
        st.caption("无")


def render_llm_report(report: dict[str, Any] | None, raw: str) -> None:
    if report is None:
        st.warning("LLM 返回内容不是可解析 JSON，下面展示原始文本。")
        st.markdown(raw)
        return

    overall = report.get("overall", {}) if isinstance(report.get("overall"), dict) else {}
    audit = report.get("correlation_audit", {}) if isinstance(report.get("correlation_audit"), dict) else {}
    _render_report_summary(overall.get("verdict", "-"), overall.get("risk_level", "-"), audit.get("consistency", "-"))
    if overall.get("confidence_assessment"):
        st.markdown(str(overall.get("confidence_assessment")))

    tabs = st.tabs(["A 层", "B 层", "关联审计"])
    layer_a = report.get("layer_a_explanation", {}) if isinstance(report.get("layer_a_explanation"), dict) else {}
    layer_b = report.get("layer_b_explanation", {}) if isinstance(report.get("layer_b_explanation"), dict) else {}

    with tabs[0]:
        _render_layer_explanation(layer_a)

    with tabs[1]:
        _render_layer_explanation(layer_b)

    with tabs[2]:
        st.markdown(str(audit.get("analysis", "")))


def show_llm_report(
    row: pd.Series,
    specs: list[FeatureSpec],
    layer_a_model: LGBMModel | None,
    layer_b_model: LGBMModel | None,
    contract_ok: bool,
) -> None:
    semantic_map = load_semantic_mappings(str(SEMANTIC_MAPPING_PATH))
    bundle = build_llm_evidence_bundle(
        row,
        specs,
        semantic_map,
        layer_a_model,
        layer_b_model,
        contract_ok,
    )
    prompt = build_llm_prompt(bundle)
    report_key = f"llm_report_v2_{row.get('flow_id', '')}"

    try:
        llm_config = load_llm_config()
    except RuntimeError as exc:
        st.error(str(exc))
        return

    base_url = str(llm_config.get("base_url", ""))
    endpoint = normalize_llm_endpoint(base_url)
    model = str(llm_config.get("model", ""))
    api_key = str(llm_config.get("api_key", ""))
    timeout = int(llm_config.get("timeout", 60))

    st.caption(f"LLM：`{model or '-'}` | 基础 URL：`{base_url or '-'}` | 请求 URL：`{endpoint or '-'}` | 来源：`config.yaml`")

    with st.expander("提示词预览", expanded=False):
        st.code(prompt, language="text")

    c1, c2 = st.columns([1, 4])
    with c1:
        generate = st.button("生成语义化报告", type="primary", use_container_width=True)
    with c2:
        st.caption("按钮会把当前流的模型、规则和语义边界证据发送到 config.yaml 配置的大模型接口。")

    if generate:
        if not endpoint or not model.strip():
            st.error("请先在 config.yaml 配置 llm.base_url 和 llm.model。")
            return
        with st.spinner("正在生成可解释性报告..."):
            try:
                raw = call_llm_report(endpoint, api_key.strip(), model.strip(), prompt, timeout=timeout)
                st.session_state[report_key] = {"raw": raw, "parsed": parse_llm_json(raw)}
            except Exception as exc:
                st.error(str(exc))
                return

    cached = st.session_state.get(report_key)
    if cached:
        render_llm_report(cached.get("parsed"), str(cached.get("raw", "")))
