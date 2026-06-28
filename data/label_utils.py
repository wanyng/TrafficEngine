from __future__ import annotations

import numpy as np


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
