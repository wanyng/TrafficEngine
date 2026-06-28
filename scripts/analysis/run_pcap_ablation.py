#!/usr/bin/env python3
"""公开 PCAP 小数据集消融实验。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

import numpy as np
import yaml
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.model_selection import train_test_split

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from data.label_utils import enforce_layer_b_hierarchy


FEATURE_SETS = {
    "flowstats_only": ("flowstats",),
    "pstats_only": ("pstats",),
    "behavior_only": ("behavior",),
    "flowstats_pstats": ("flowstats", "pstats"),
    "flowstats_behavior": ("flowstats", "behavior"),
    "all_features": ("flowstats", "pstats", "behavior"),
}


def _load_features(z, names: tuple[str, ...]) -> np.ndarray:
    parts = []
    n = len(z["flowstats"])
    for name in names:
        if name not in z.files:
            raise KeyError(f"Dataset has no feature array: {name}")
        x = z[name]
        parts.append(np.asarray(x).reshape(n, -1))
    x = np.concatenate(parts, axis=1).astype(np.float32)
    return np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)


def _balanced_indices(y: np.ndarray, max_per_class: int, seed: int) -> np.ndarray:
    if max_per_class <= 0:
        return np.arange(len(y))
    rng = np.random.default_rng(seed)
    picks = []
    for cls in np.unique(y):
        idx = np.flatnonzero(y == cls)
        if len(idx) > max_per_class:
            idx = rng.choice(idx, max_per_class, replace=False)
        picks.append(idx)
    out = np.concatenate(picks)
    rng.shuffle(out)
    return out


def _group_split_indices(y: np.ndarray, groups: np.ndarray, test_size: float,
                         seed: int) -> tuple[np.ndarray, np.ndarray]:
    """按 PCAP 文件分组切分，防止同一文件内的流跨训练/测试集合。"""
    rng = np.random.default_rng(seed)
    train_groups, test_groups = set(), set()
    unique_groups = np.array(sorted(set(groups.tolist())))

    group_labels = {}
    for g in unique_groups:
        gy = y[groups == g]
        vals, counts = np.unique(gy, return_counts=True)
        group_labels[g] = int(vals[np.argmax(counts)])

    for cls in sorted(set(group_labels.values())):
        cls_groups = [g for g, label in group_labels.items() if label == cls]
        rng.shuffle(cls_groups)
        if len(cls_groups) == 1:
            train_groups.update(cls_groups)
            continue
        n_test = max(1, int(round(len(cls_groups) * test_size)))
        n_test = min(n_test, len(cls_groups) - 1)
        test_groups.update(cls_groups[:n_test])
        train_groups.update(cls_groups[n_test:])

    all_idx = np.arange(len(y))
    train_idx = all_idx[np.isin(groups, list(train_groups))]
    test_idx = all_idx[np.isin(groups, list(test_groups))]
    return train_idx, test_idx


def _can_stratify(y: np.ndarray) -> bool:
    _, counts = np.unique(y, return_counts=True)
    return bool(len(counts) > 1 and counts.min() >= 3)


def _metric_block(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    labels = sorted(set(y_true.astype(int).tolist()) | set(y_pred.astype(int).tolist()))
    if len(np.unique(y_true)) <= 1:
        return {"skipped": True, "reason": "single_class"}
    return {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "macro_f1": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
        "weighted_f1": float(f1_score(y_true, y_pred, average="weighted", zero_division=0)),
        "macro_recall": float(recall_score(y_true, y_pred, average="macro", zero_division=0)),
        "macro_precision": float(precision_score(y_true, y_pred, average="macro", zero_division=0)),
        "per_class_f1": {
            str(label): float(score)
            for label, score in zip(
                labels,
                f1_score(y_true, y_pred, labels=labels, average=None, zero_division=0),
            )
        },
        "confusion_matrix_labels": labels,
        "confusion_matrix": confusion_matrix(y_true, y_pred, labels=labels).tolist(),
    }


def _train_eval(X: np.ndarray, labels: dict[str, np.ndarray],
                train_idx: np.ndarray, test_idx: np.ndarray,
                seed: int) -> dict:
    out = {}
    preds_for_path = {}
    for layer in ["layer_a", "layer_b"]:
        y = labels[layer]
        y_train = y[train_idx]
        y_test = y[test_idx]
        if len(np.unique(y_train)) <= 1:
            out[layer] = {"skipped": True, "reason": "single_class_train"}
            continue

        clf = RandomForestClassifier(
            n_estimators=120,
            max_depth=12,
            min_samples_leaf=2,
            class_weight="balanced_subsample",
            n_jobs=1,
            random_state=seed,
        )
        clf.fit(X[train_idx], y_train)
        pred = clf.predict(X[test_idx])
        preds_for_path[layer] = pred
        out[layer] = _metric_block(y_test, pred)

    usable = [k for k, v in out.items() if not v.get("skipped")]
    if usable:
        ok = np.ones(len(test_idx), dtype=bool)
        for layer in usable:
            ok &= preds_for_path[layer] == labels[layer][test_idx]
        out["path_accuracy"] = float(ok.mean())
    else:
        out["path_accuracy"] = 0.0
    return out


def _write_markdown(results: dict, out_md: str) -> None:
    lines = [
        "# PCAP Feature Ablation Report",
        "",
        f"Dataset: `{results['dataset']}`",
        f"Samples used: {results['n_samples_used']}",
        "",
        "| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, item in results["experiments"].items():
        a = item.get("layer_a", {})
        b = item.get("layer_b", {})
        lines.append(
            "| {name} | {a_acc:.4f} | {a_f1:.4f} | {a_wf1:.4f} | "
            "{b_acc:.4f} | {b_f1:.4f} | {path:.4f} |".format(
                name=name,
                a_acc=a.get("accuracy", 0.0),
                a_f1=a.get("macro_f1", 0.0),
                a_wf1=a.get("weighted_f1", 0.0),
                b_acc=b.get("accuracy", 0.0),
                b_f1=b.get("macro_f1", 0.0),
                path=item.get("path_accuracy", 0.0),
            )
        )
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="运行 PCAP 三路特征消融实验")
    parser.add_argument("npz_path")
    parser.add_argument("--out", default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--test-size", type=float, default=0.3)
    parser.add_argument("--max-samples-per-class", type=int, default=1500)
    parser.add_argument("--random-flow-split", action="store_true",
                        help="默认按 pcap_files 分组切分；该选项改为随机流切分")
    args = parser.parse_args()

    z = np.load(args.npz_path, allow_pickle=True)
    labels = {"layer_a": z["layer_a"], "layer_b": z["layer_b"]}
    schema_path = os.path.join(ROOT, "configs", "label_schema.yaml")
    with open(schema_path, "r", encoding="utf-8") as f:
        schema = yaml.safe_load(f)
    labels["layer_b"] = enforce_layer_b_hierarchy(
        labels["layer_a"], labels["layer_b"], schema
    )

    if (not args.random_flow_split) and "pcap_files" in z.files:
        train_idx, test_idx = _group_split_indices(
            labels["layer_a"], z["pcap_files"].astype(str), args.test_size, args.seed
        )
        if args.max_samples_per_class > 0:
            keep_train = _balanced_indices(labels["layer_a"][train_idx],
                                           args.max_samples_per_class, args.seed)
            keep_test = _balanced_indices(labels["layer_a"][test_idx],
                                          max(1, int(args.max_samples_per_class * args.test_size)),
                                          args.seed + 1)
            train_idx = train_idx[keep_train]
            test_idx = test_idx[keep_test]
        split_method = "pcap_group"
    else:
        idx = _balanced_indices(labels["layer_a"], args.max_samples_per_class, args.seed)
        stratify = labels["layer_a"][idx] if _can_stratify(labels["layer_a"][idx]) else None
        train_rel, test_rel = train_test_split(
            np.arange(len(idx)),
            test_size=args.test_size,
            random_state=args.seed,
            stratify=stratify,
        )
        train_idx = idx[train_rel]
        test_idx = idx[test_rel]
        split_method = "random_flow"

    results = {
        "dataset": args.npz_path,
        "n_samples_total": int(len(labels["layer_a"])),
        "n_samples_used": int(len(np.unique(np.concatenate([train_idx, test_idx])))),
        "split_method": split_method,
        "train_samples": int(len(train_idx)),
        "test_samples": int(len(test_idx)),
        "experiments": defaultdict(dict),
    }

    for name, feature_names in FEATURE_SETS.items():
        X = _load_features(z, feature_names)
        results["experiments"][name] = _train_eval(
            X, labels, train_idx, test_idx, args.seed
        )

    results["experiments"] = dict(results["experiments"])
    out = args.out or os.path.splitext(args.npz_path)[0] + "_ablation.json"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    out_md = os.path.splitext(out)[0] + ".md"
    _write_markdown(results, out_md)

    print(json.dumps({
        "out": out,
        "markdown": out_md,
        "n_samples_used": results["n_samples_used"],
        "summary": {
            k: {
                "layer_a_macro_f1": v.get("layer_a", {}).get("macro_f1", 0.0),
                "layer_a_accuracy": v.get("layer_a", {}).get("accuracy", 0.0),
                "path_accuracy": v.get("path_accuracy", 0.0),
            }
            for k, v in results["experiments"].items()
        },
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
