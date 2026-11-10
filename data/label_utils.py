from __future__ import annotations

import os

import numpy as np

DEFAULT_SCHEMA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "configs", "label_schema.yaml",
)


def load_npz_arrays(npz_path: str, keep_no_payload: bool = False) -> dict:
    """读取数据集 npz 为 {字段: 数组}; 默认剔除无载荷流 (payload_bytes == 0)。

    无载荷流只有握手/断连/keepalive, 不携带工具证据, 训练、评估、规则导出统一剔除,
    与引擎 flow.no_payload_unclassified 的在线行为一致。
    """
    z = np.load(npz_path, allow_pickle=True)
    data = {k: z[k] for k in z.files}
    if keep_no_payload:
        return data
    if "payload_bytes" not in data:
        raise KeyError(f"{npz_path} 缺少 payload_bytes 字段, 请用 tools/build_lab_dataset.py 重建数据集")
    mask = data["payload_bytes"] > 0
    n = len(mask)
    out = {k: (v[mask] if k != "feature_names" and getattr(v, "ndim", 0) >= 1 and v.shape[0] == n else v)
           for k, v in data.items()}
    print(f"[data] 剔除无载荷流 {int(n - mask.sum())}/{n} 条, 保留 {int(mask.sum())} 条")
    return out


def schema_num_classes(schema_path: str = DEFAULT_SCHEMA_PATH) -> tuple[int, int]:
    """返回 schema 中 (layer_a, layer_b) 类数, 供各入口作为默认值, 避免硬编码。"""
    import yaml
    with open(schema_path, "r", encoding="utf-8") as fh:
        schema = yaml.safe_load(fh)
    return int(schema["layer_a"]["num_classes"]), int(schema["layer_b"]["num_classes"])


# 原Layer B: 0=T, 1=C1_beacon, 2=C2_tasking, 3=C3_staging,
# 4=C4_exfiltration, 5=C5_lateral/scan, 6=C6_keepalive.
# 当前合并: 0=B0_none, 1=C1_tunnel, 2=C2_control, 3=C3_scan, 4=C4_exfiltration.
LEGACY_LAYER_B_TO_FIVE = {
    0: 1,
    1: 2,
    2: 2,
    3: 2,
    4: 4,
    5: 3,
    6: 2,
}


def coerce_layer_b(labels_b: np.ndarray, num_classes_b: int) -> np.ndarray:
    out = np.asarray(labels_b, dtype=np.int64).copy()
    if num_classes_b == 5 and out.size and int(out.max()) >= num_classes_b:
        out = np.array(
            [LEGACY_LAYER_B_TO_FIVE.get(int(x), 2) for x in out],
            dtype=np.int64,
        )
    invalid = (out < 0) | (out >= num_classes_b)
    if invalid.any():
        out[invalid] = 2 if num_classes_b > 2 else 0
    return out


def enforce_layer_b_hierarchy(
    labels_a: np.ndarray,
    labels_b: np.ndarray,
    schema: dict,
) -> np.ndarray:
    num_classes_b = int(schema["layer_b"]["num_classes"])
    out = coerce_layer_b(labels_b, num_classes_b)

    groups = schema.get("layer_a_groups", {}) or {}
    forced_tunnel = set(groups.get("vpn_indices", []))
    forced_none = set(groups.get("benign_indices", []))
    out[np.isin(labels_a, list(forced_tunnel))] = 1
    out[np.isin(labels_a, list(forced_none))] = 0

    hierarchy = schema.get("hierarchy", {}) or {}
    for a_idx in np.unique(labels_a.astype(int)):
        allowed = hierarchy.get(int(a_idx), hierarchy.get(str(int(a_idx))))
        if not allowed:
            continue
        allowed = np.array([int(x) for x in allowed], dtype=np.int64)
        allowed = allowed[(allowed >= 0) & (allowed < num_classes_b)]
        if allowed.size == 0:
            continue
        mask = labels_a == a_idx
        bad = mask & ~np.isin(out, allowed)
        out[bad] = int(allowed[0])

    return out
