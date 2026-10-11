from __future__ import annotations

import glob
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import streamlit as st

from .config import load_explain_jsonl_patterns
from .features import feature_names
from .models import FeatureSpec, FlowFilters
from .utils import _as_list, _safe_float


EXPLAIN_JSONL_PATTERNS = load_explain_jsonl_patterns()
MODEL_JSONL_PATTERNS: tuple[str, ...] = ()
RULE_JSONL_PATTERNS = EXPLAIN_JSONL_PATTERNS
FLOW_TABLE_COLUMNS = [
    "ts",
    "flow_id",
    "src_ip",
    "dst_ip",
    "dst_port",
    "protocol",
    "decision_source",
    "decision_source_a",
    "decision_source_b",
    "label_a",
    "conf_a",
    "label_b",
    "conf_b",
]
FLOW_DETAIL_COLUMNS = FLOW_TABLE_COLUMNS + [
    "shap_a",
    "shap_b",
    "feature_values",
    "b_only",
    "matched_rules",
    "evidence",
    "matched_rules_b",
    "evidence_b",
]


@st.cache_data(ttl=3, show_spinner=False)
def load_jsonl_frame(patterns: tuple[str, ...]) -> pd.DataFrame:
    files: list[str] = []
    for pattern in patterns:
        files.extend(glob.glob(pattern))
    files = sorted(set(files))
    if not files:
        return pd.DataFrame()

    quoted = ", ".join("'" + file.replace("'", "''") + "'" for file in files)
    query = f"SELECT * FROM read_json_auto([{quoted}], union_by_name=true, ignore_errors=true)"
    return duckdb.query(query).df()


def _json_auto_source(patterns: tuple[str, ...]) -> str | None:
    files: list[str] = []
    for pattern in patterns:
        files.extend(glob.glob(pattern))
    files = sorted(set(files))
    if not files:
        return None
    quoted = ", ".join("'" + file.replace("'", "''") + "'" for file in files)
    return f"read_json_auto([{quoted}], union_by_name=true, ignore_errors=true)"


def jsonl_signature() -> tuple[tuple[str, int, int], ...]:
    files: list[str] = []
    for pattern in EXPLAIN_JSONL_PATTERNS:
        files.extend(glob.glob(pattern))
    signature = []
    for file in sorted(set(files)):
        path = Path(file)
        try:
            stat = path.stat()
        except OSError:
            continue
        signature.append((str(path), stat.st_size, stat.st_mtime_ns))
    return tuple(signature)


def _sql_string(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _source_columns(source: str) -> set[str]:
    frame = duckdb.query(f"DESCRIBE SELECT * FROM {source}").df()
    if "column_name" not in frame.columns:
        return set()
    return set(frame["column_name"].astype(str).tolist())


def _select_or_null(columns: set[str], column: str, sql_type: str | None = None, source_column: str | None = None) -> str:
    source = source_column or column
    if source in columns:
        return f"{source} AS {column}" if source != column else column
    cast = f"::{sql_type}" if sql_type else ""
    return f"NULL{cast} AS {column}"


def _first_existing_column(columns: set[str], candidates: list[str]) -> str | None:
    return next((column for column in candidates if column in columns), None)


def _select_first_or_null(columns: set[str], column: str, candidates: list[str], sql_type: str | None = None) -> str:
    source = _first_existing_column(columns, candidates)
    if source is None:
        cast = f"::{sql_type}" if sql_type else ""
        return f"NULL{cast} AS {column}"
    return f"{source} AS {column}" if source != column else column


def _flow_base_query() -> str | None:
    explain_source = _json_auto_source(EXPLAIN_JSONL_PATTERNS)
    if explain_source is None:
        return None

    columns = _source_columns(explain_source)
    feature_value_expr = (
        "COALESCE(feature_values, flowstats) AS feature_values"
        if "feature_values" in columns and "flowstats" in columns
        else _select_or_null(columns, "feature_values", "JSON", "feature_values")
        if "feature_values" in columns
        else _select_or_null(columns, "feature_values", "JSON", "flowstats")
    )
    decision_source_a_expr = _select_first_or_null(
        columns,
        "decision_source_a",
        ["decision_source_a", "descion_source_a", "source_a"],
        "VARCHAR",
    )
    decision_source_b_expr = _select_first_or_null(
        columns,
        "decision_source_b",
        ["decision_source_b", "descion_source_b", "source_b"],
        "VARCHAR",
    )
    decision_source_expr = (
        "CASE "
        "WHEN decision_source_a IS NOT NULL AND decision_source_b IS NOT NULL "
        "THEN decision_source_a || '+' || decision_source_b "
        "ELSE decision_source_legacy END AS decision_source"
    )
    return f"""
        WITH raw AS (
            SELECT
                {_select_or_null(columns, "flow_id", "VARCHAR")},
                {_select_or_null(columns, "ts", "TIMESTAMP")},
                {_select_or_null(columns, "src_ip", "VARCHAR")},
                {_select_or_null(columns, "dst_ip", "VARCHAR")},
                {_select_or_null(columns, "dst_port", "VARCHAR")},
                {_select_or_null(columns, "protocol", "VARCHAR")},
                {_select_first_or_null(columns, "decision_source_legacy", ["decision_source", "descion_source"], "VARCHAR")},
                {decision_source_a_expr},
                {decision_source_b_expr},
                {_select_or_null(columns, "label_a", "VARCHAR")},
                {_select_or_null(columns, "conf_a", "DOUBLE")},
                {_select_or_null(columns, "label_b", "VARCHAR")},
                {_select_or_null(columns, "conf_b", "DOUBLE")},
                {_select_or_null(columns, "shap_a", "JSON")},
                {_select_or_null(columns, "shap_b", "JSON")},
                {feature_value_expr},
                {_select_or_null(columns, "b_only", "BOOLEAN")},
                {_select_or_null(columns, "matched_rules", "JSON")},
                {_select_or_null(columns, "evidence", "JSON")},
                {_select_or_null(columns, "matched_rules_b", "JSON")},
                {_select_or_null(columns, "evidence_b", "JSON")}
            FROM {explain_source}
        ),
        normalized AS (
            SELECT
                ts,
                flow_id,
                src_ip,
                dst_ip,
                dst_port,
                protocol,
                {decision_source_expr},
                decision_source_a,
                decision_source_b,
                label_a,
                conf_a,
                label_b,
                conf_b,
                shap_a,
                shap_b,
                feature_values,
                b_only,
                matched_rules,
                evidence,
                matched_rules_b,
                evidence_b,
                TRY_CAST(ts AS TIMESTAMP) AS ts_dt
            FROM raw
        )
        SELECT
            * EXCLUDE (rn)
            FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY flow_id ORDER BY ts_dt DESC NULLS LAST) AS rn
                FROM normalized
            )
            WHERE rn = 1
    """


def _where_clause(filters: FlowFilters) -> str:
    clauses = []
    if filters.start_time is not None and filters.end_time is not None:
        clauses.append(
            f"(ts_dt IS NULL OR (ts_dt >= {_sql_string(filters.start_time.isoformat())}::TIMESTAMP "
            f"AND ts_dt <= {_sql_string(filters.end_time.isoformat())}::TIMESTAMP))"
        )
    elif filters.start_time is not None:
        clauses.append(f"(ts_dt IS NULL OR ts_dt >= {_sql_string(filters.start_time.isoformat())}::TIMESTAMP)")
    elif filters.end_time is not None:
        clauses.append(f"(ts_dt IS NULL OR ts_dt <= {_sql_string(filters.end_time.isoformat())}::TIMESTAMP)")
    if filters.flow_query:
        clauses.append(f"flow_id ILIKE '%' || {_sql_string(filters.flow_query)} || '%'")
    if filters.src_query:
        clauses.append(f"src_ip ILIKE '%' || {_sql_string(filters.src_query)} || '%'")
    if filters.dst_query:
        clauses.append(f"dst_ip ILIKE '%' || {_sql_string(filters.dst_query)} || '%'")
    if filters.port_query:
        clauses.append(f"CAST(dst_port AS VARCHAR) = {_sql_string(filters.port_query)}")
    for column, values in [
        ("protocol", filters.protocols),
        ("decision_source", filters.decision_sources),
        ("decision_source_a", filters.decision_sources_a),
        ("decision_source_b", filters.decision_sources_b),
        ("label_a", filters.labels_a),
        ("label_b", filters.labels_b),
    ]:
        if values:
            clauses.append(f"CAST({column} AS VARCHAR) IN ({', '.join(_sql_string(value) for value in values)})")
    return " AND ".join(clauses) if clauses else "TRUE"


def _flow_query(filters: FlowFilters) -> str | None:
    base_query = _flow_base_query()
    if base_query is None:
        return None
    return f"SELECT * FROM ({base_query}) AS flows WHERE {_where_clause(filters)}"


@st.cache_data(show_spinner=False)
def _cached_flow_filter_options(signature: tuple[tuple[str, int, int], ...]) -> dict[str, list[str]]:
    base_query = _flow_base_query()
    if base_query is None:
        return {
            "protocol": [],
            "decision_source": [],
            "decision_source_a": [],
            "decision_source_b": [],
            "label_a": [],
            "label_b": [],
        }
    options: dict[str, list[str]] = {}
    for column in ["protocol", "decision_source", "decision_source_a", "decision_source_b", "label_a", "label_b"]:
        frame = duckdb.query(
            f"""
            SELECT DISTINCT CAST({column} AS VARCHAR) AS value
            FROM ({base_query}) AS flows
            WHERE {column} IS NOT NULL
            ORDER BY value
            """
        ).df()
        options[column] = frame["value"].astype(str).tolist() if "value" in frame.columns else []
    return options


def flow_filter_options(signature: tuple[tuple[str, int, int], ...] | None = None) -> dict[str, list[str]]:
    return _cached_flow_filter_options(jsonl_signature() if signature is None else signature)


@st.cache_data(show_spinner=False)
def _cached_flow_time_bounds(signature: tuple[tuple[str, int, int], ...]) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    base_query = _flow_base_query()
    if base_query is None:
        return None, None
    frame = duckdb.query(
        f"""
        SELECT MIN(ts_dt) AS min_time, MAX(ts_dt) AS max_time
        FROM ({base_query}) AS flows
        """
    ).df()
    if frame.empty:
        return None, None
    min_time = pd.to_datetime(frame.loc[0, "min_time"], errors="coerce")
    max_time = pd.to_datetime(frame.loc[0, "max_time"], errors="coerce")
    min_time = None if pd.isna(min_time) else min_time
    max_time = None if pd.isna(max_time) else max_time
    return min_time, max_time


def flow_time_bounds(
    signature: tuple[tuple[str, int, int], ...] | None = None,
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    return _cached_flow_time_bounds(jsonl_signature() if signature is None else signature)


@st.cache_data(show_spinner=False)
def _cached_query_flow_counts(
    signature: tuple[tuple[str, int, int], ...],
    filters: FlowFilters,
) -> tuple[int, int]:
    base_query = _flow_base_query()
    filtered_query = _flow_query(filters)
    if base_query is None or filtered_query is None:
        return 0, 0
    total = int(duckdb.query(f"SELECT COUNT(*) AS count FROM ({base_query}) AS flows").df().loc[0, "count"])
    metrics = duckdb.query(
        f"""
        SELECT
            COUNT(*) AS visible
        FROM ({filtered_query}) AS flows
        """
    ).df()
    visible = int(metrics.loc[0, "visible"]) if not metrics.empty else 0
    return total, visible


def query_flow_counts(
    filters: FlowFilters,
    signature: tuple[tuple[str, int, int], ...] | None = None,
) -> tuple[int, int]:
    return _cached_query_flow_counts(jsonl_signature() if signature is None else signature, filters)


def _localize_flow_times(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty or "ts" not in frame.columns:
        return frame
    frame = frame.copy()
    frame["ts"] = pd.to_datetime(frame["ts"], errors="coerce").dt.strftime("%Y-%m-%d %H:%M:%S")
    return frame


@st.cache_data(show_spinner=False)
def _cached_query_flow_table(
    signature: tuple[tuple[str, int, int], ...],
    filters: FlowFilters,
    limit: int,
    offset: int,
) -> pd.DataFrame:
    filtered_query = _flow_query(filters)
    if filtered_query is None:
        return pd.DataFrame(columns=FLOW_TABLE_COLUMNS)
    frame = duckdb.query(
        f"""
        SELECT {", ".join(FLOW_TABLE_COLUMNS)}
        FROM ({filtered_query}) AS flows
        ORDER BY ts_dt DESC NULLS LAST
        LIMIT {int(limit)}
        OFFSET {int(offset)}
        """
    ).df()
    return _localize_flow_times(frame)


def query_flow_table(
    filters: FlowFilters,
    limit: int = 500,
    offset: int = 0,
    signature: tuple[tuple[str, int, int], ...] | None = None,
) -> pd.DataFrame:
    return _cached_query_flow_table(
        jsonl_signature() if signature is None else signature,
        filters,
        int(limit),
        max(int(offset), 0),
    )


@st.cache_data(show_spinner=False)
def _cached_query_flow_detail(
    signature: tuple[tuple[str, int, int], ...],
    flow_id: str,
) -> pd.Series | None:
    base_query = _flow_base_query()
    if base_query is None:
        return None
    frame = duckdb.query(
        f"""
        SELECT {", ".join(FLOW_DETAIL_COLUMNS)}, ts_dt
        FROM ({base_query}) AS flows
        WHERE flow_id = {_sql_string(flow_id)}
        ORDER BY ts_dt DESC NULLS LAST
        LIMIT 1
        """
    ).df()
    if frame.empty:
        return None
    frame = _localize_flow_times(frame)
    return frame.iloc[0]


def query_flow_detail(
    flow_id: str,
    signature: tuple[tuple[str, int, int], ...] | None = None,
) -> pd.Series | None:
    return _cached_query_flow_detail(jsonl_signature() if signature is None else signature, flow_id)


def shap_vector_frame(value: Any, specs: list[FeatureSpec], layer: str, limit: int | None = 20) -> pd.DataFrame:
    values = _as_list(value)
    rows: list[dict[str, Any]] = []
    for spec in specs:
        shap_value = _safe_float(values[spec.idx]) if spec.idx < len(values) else None
        if shap_value is None:
            continue
        rows.append({"name": spec.name, "idx": spec.idx, "shap": shap_value, "layer": layer})

    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["abs_shap"] = frame["shap"].abs()
    frame = frame.sort_values("abs_shap", ascending=False)
    if limit is not None:
        frame = frame.head(limit)
    return frame.sort_values("abs_shap", ascending=True)


def shap_feature_names(row: pd.Series, specs: list[FeatureSpec]) -> set[str]:
    names: set[str] = set()
    for column in ["shap_a", "shap_b"]:
        frame = shap_vector_frame(row.get(column), specs, column, limit=None)
        if not frame.empty and frame["abs_shap"].gt(0).any():
            names.update(frame.loc[frame["abs_shap"].gt(0), "name"].astype(str).tolist())
    return names


def merge_result_frames(model: pd.DataFrame, rule: pd.DataFrame, specs: list[FeatureSpec]) -> pd.DataFrame:
    base = pd.DataFrame()
    if not model.empty:
        model = model.copy()
        if "feature_values" not in model.columns and "flowstats" in model.columns:
            model["feature_values"] = model["flowstats"]
        model_cols = ["flow_id", "shap_a", "shap_b", "feature_values"]
        model_cols += ["ts", "src_ip", "dst_ip", "dst_port", "protocol", "decision_source", "label_a", "conf_a", "label_b", "conf_b"]
        keep = [col for col in model_cols if col in model.columns and (base.empty or col == "flow_id" or col not in base.columns)]
        model_keep = model[keep].drop_duplicates("flow_id", keep="last") if keep else model
        base = model_keep if base.empty else base.merge(model_keep, on="flow_id", how="left")
        if "flow_id" in base.columns:
            only_model = model[~model["flow_id"].isin(base["flow_id"])] if "flow_id" in model.columns else pd.DataFrame()
            if not only_model.empty:
                base = pd.concat([base, only_model], ignore_index=True, sort=False)

    if not rule.empty:
        rule_cols = ["flow_id", "matched_rules", "evidence"]
        rule_cols += ["ts", "src_ip", "dst_ip", "dst_port", "protocol", "decision_source", "label_a", "conf_a", "label_b", "conf_b"]
        keep = [col for col in rule_cols if col in rule.columns and (base.empty or col == "flow_id" or col not in base.columns)]
        rule_keep = rule[keep].drop_duplicates("flow_id", keep="last") if keep else rule
        base = rule_keep if base.empty else base.merge(rule_keep, on="flow_id", how="left")
        if "flow_id" in base.columns:
            only_rule = rule[~rule["flow_id"].isin(base["flow_id"])] if "flow_id" in rule.columns else pd.DataFrame()
            if not only_rule.empty:
                base = pd.concat([base, only_rule], ignore_index=True, sort=False)

    if base.empty:
        return base

    for col in ["ts", "flow_id", "src_ip", "dst_ip", "dst_port", "protocol", "decision_source", "label_a", "label_b"]:
        if col not in base.columns:
            base[col] = None
    for col in ["conf_a", "conf_b"]:
        if col not in base.columns:
            base[col] = None

    base["ts_dt"] = pd.to_datetime(base["ts"], errors="coerce", utc=True)
    return base.sort_values("ts_dt", ascending=False, na_position="last")


def path_traceable(row: pd.Series, specs: list[FeatureSpec]) -> bool:
    return len(_as_list(row.get("feature_values"))) == len(specs)



def _feature_value_in_range(
    row: pd.Series,
    feature_idx: int,
    feature_min: float,
    feature_max: float,
) -> bool:
    values = _as_list(row.get("feature_values"))
    if feature_idx >= len(values):
        return False
    value = _safe_float(values[feature_idx])
    return value is not None and feature_min <= value <= feature_max



def load_all_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    return (
        load_jsonl_frame(EXPLAIN_JSONL_PATTERNS),
        pd.DataFrame(),
    )


@st.cache_data(show_spinner=False)
def load_merged_data(specs: list[FeatureSpec]) -> pd.DataFrame:
    model_df, rule_df = load_all_data()
    return merge_result_frames(model_df, rule_df, specs)
