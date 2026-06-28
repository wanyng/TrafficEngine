#!/usr/bin/env python3
"""PCAP 特征体检报告: flowstats / pstats / behavior."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

import numpy as np
import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from features.behavior import BehaviorFeatureExtractor
from data.label_utils import enforce_layer_b_hierarchy


def _finite_summary(x: np.ndarray) -> dict:
    x = np.asarray(x)
    flat = x.reshape(-1)
    finite = np.isfinite(flat)
    vals = flat[finite]
    if len(vals) == 0:
        stats = {"mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0}
    else:
        stats = {
            "mean": float(vals.mean()),
            "std": float(vals.std()),
            "min": float(vals.min()),
            "max": float(vals.max()),
        }
    stats.update({
        "nan_count": int(np.isnan(flat).sum()),
        "inf_count": int(np.isinf(flat).sum()),
        "zero_ratio": float((flat == 0).mean()) if flat.size else 0.0,
    })
    return stats


def _row_zero_ratio(x: np.ndarray) -> float:
    if x is None or len(x) == 0:
        return 0.0
    return float(np.all(np.asarray(x).reshape(len(x), -1) == 0, axis=1).mean())


def _constant_feature_ratio(x: np.ndarray) -> float:
    if x is None or len(x) == 0:
        return 0.0
    flat = np.asarray(x).reshape(len(x), -1)
    return float((np.nanstd(flat, axis=0) < 1e-8).mean())


def _class_distribution(labels: np.ndarray, names: dict[int, str]) -> dict:
    counts = Counter(labels.astype(int).tolist())
    return {
        str(k): {"name": names.get(k, str(k)), "count": int(v)}
        for k, v in sorted(counts.items())
    }


def _class_mean_distance(x: np.ndarray, labels: np.ndarray) -> dict:
    if x is None or len(np.unique(labels)) < 2:
        return {}
    flat = np.asarray(x).reshape(len(x), -1)
    out = {}
    classes = sorted(np.unique(labels.astype(int)).tolist())
    for i, a in enumerate(classes):
        ma = flat[labels == a].mean(axis=0)
        for b in classes[i + 1:]:
            mb = flat[labels == b].mean(axis=0)
            out[f"{a}_vs_{b}"] = float(np.linalg.norm(ma - mb))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 PCAP 特征体检报告")
    parser.add_argument("npz_path")
    parser.add_argument("--schema", default="configs/label_schema.yaml")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    z = np.load(args.npz_path, allow_pickle=True)
    flowstats = z["flowstats"]
    pstats = z["pstats"] if "pstats" in z.files else None
    behavior = z["behavior"] if "behavior" in z.files else None
    layer_a = z["layer_a"]
    layer_b = z["layer_b"]

    with open(args.schema, "r", encoding="utf-8") as f:
        schema = yaml.safe_load(f)
    layer_b = enforce_layer_b_hierarchy(layer_a, layer_b, schema)
    names_a = {int(k): v for k, v in schema["layer_a"]["classes"].items()}
    names_b = {int(k): v for k, v in schema["layer_b"]["classes"].items()}

    report = {
        "dataset": args.npz_path,
        "n_samples": int(len(flowstats)),
        "shapes": {
            "flowstats": list(flowstats.shape),
            "pstats": list(pstats.shape) if pstats is not None else None,
            "behavior": list(behavior.shape) if behavior is not None else None,
        },
        "label_distribution": {
            "layer_a": _class_distribution(layer_a, names_a),
            "layer_b": _class_distribution(layer_b, names_b),
        },
        "sanity": {
            "flowstats": {
                **_finite_summary(flowstats),
                "all_zero_row_ratio": _row_zero_ratio(flowstats),
                "constant_feature_ratio": _constant_feature_ratio(flowstats),
            },
            "pstats": None,
            "behavior": None,
        },
        "class_mean_l2_distance": {
            "flowstats": _class_mean_distance(flowstats, layer_a),
            "pstats": _class_mean_distance(pstats, layer_a) if pstats is not None else {},
            "behavior": _class_mean_distance(behavior, layer_a) if behavior is not None else {},
        },
    }

    if pstats is not None:
        report["sanity"]["pstats"] = {
            **_finite_summary(pstats),
            "all_zero_row_ratio": _row_zero_ratio(pstats),
            "constant_feature_ratio": _constant_feature_ratio(pstats),
            "channels": {
                "size": _finite_summary(pstats[:, :, 0]),
                "direction": _finite_summary(pstats[:, :, 1]),
                "ipt": _finite_summary(pstats[:, :, 2]),
            },
        }

    if behavior is not None:
        names = BehaviorFeatureExtractor().get_feature_names()
        per_feature = {}
        for i, name in enumerate(names[:behavior.shape[1]]):
            per_feature[name] = _finite_summary(behavior[:, i])
        report["sanity"]["behavior"] = {
            **_finite_summary(behavior),
            "all_zero_row_ratio": _row_zero_ratio(behavior),
            "constant_feature_ratio": _constant_feature_ratio(behavior),
            "features": per_feature,
        }

    out = args.out or os.path.splitext(args.npz_path)[0] + "_feature_sanity.json"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print(json.dumps({
        "out": out,
        "n_samples": report["n_samples"],
        "shapes": report["shapes"],
        "layer_a": report["label_distribution"]["layer_a"],
        "pstats_all_zero_row_ratio": report["sanity"]["pstats"]["all_zero_row_ratio"]
        if report["sanity"]["pstats"] else None,
        "behavior_all_zero_row_ratio": report["sanity"]["behavior"]["all_zero_row_ratio"]
        if report["sanity"]["behavior"] else None,
        "behavior_constant_feature_ratio": report["sanity"]["behavior"]["constant_feature_ratio"]
        if report["sanity"]["behavior"] else None,
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
