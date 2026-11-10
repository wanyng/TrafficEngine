#!/usr/bin/env python3
"""LightGBM feature ablation on the lab NPZ dataset.

This script answers the production-design question directly: on the same lab
dataset, with the same tree-family model, how much do pstats/behavior add over
flowstats?
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import OrderedDict

import numpy as np
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from data.label_utils import load_npz_arrays, schema_num_classes  # noqa: E402


FEATURE_SETS = OrderedDict(
    [
        ("flowstats_only", ("flowstats",)),
        ("pstats_only", ("pstats",)),
        ("behavior_only", ("behavior",)),
        ("flowstats_pstats", ("flowstats", "pstats")),
        ("flowstats_behavior", ("flowstats", "behavior")),
        ("all_features", ("flowstats", "pstats", "behavior")),
    ]
)


def _feature_names(z, parts: tuple[str, ...]) -> list[str]:
    names: list[str] = []
    if "flowstats" in parts:
        if "feature_names" in z:
            names.extend([str(x) for x in z["feature_names"]])
        else:
            names.extend([f"flowstats_{i}" for i in range(z["flowstats"].shape[1])])
    if "pstats" in parts:
        fields = ["size", "direction", "ipt"]
        for i in range(z["pstats"].shape[1]):
            names.extend([f"pstats_pkt{i}_{field}" for field in fields])
    if "behavior" in parts:
        names.extend([f"behavior_{i}" for i in range(z["behavior"].shape[1])])
    return names


def _load_features(z, parts: tuple[str, ...]) -> np.ndarray:
    arrays = []
    n = len(z["flowstats"])
    for name in parts:
        if name not in z:
            raise KeyError(f"dataset has no feature array: {name}")
        arrays.append(np.asarray(z[name]).reshape(n, -1))
    X = np.concatenate(arrays, axis=1).astype(np.float32)
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)


def _can_stratify(y: np.ndarray, idx: np.ndarray) -> bool:
    _, counts = np.unique(y[idx], return_counts=True)
    return bool(len(counts) > 1 and counts.min() >= 3)


def _stratified_split(y: np.ndarray, train_ratio: float, val_ratio: float,
                      seed: int) -> dict[str, np.ndarray]:
    idx = np.arange(len(y))
    strat = y if _can_stratify(y, idx) else None
    train_idx, temp_idx = train_test_split(
        idx, train_size=train_ratio, random_state=seed, stratify=strat
    )
    val_relative = val_ratio / (1.0 - train_ratio)
    strat_temp = y[temp_idx] if _can_stratify(y, temp_idx) else None
    try:
        val_idx, test_idx = train_test_split(
            temp_idx, train_size=val_relative, random_state=seed, stratify=strat_temp
        )
    except ValueError:
        val_idx, test_idx = train_test_split(
            temp_idx, train_size=val_relative, random_state=seed
        )
    return {"train": train_idx, "val": val_idx, "test": test_idx}


def _group_split(y: np.ndarray, groups: np.ndarray, train_ratio: float,
                 val_ratio: float, seed: int) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    unique_groups = np.array(sorted(set(groups.astype(str).tolist())))
    group_label = {}
    for g in unique_groups:
        gy = y[groups == g]
        vals, counts = np.unique(gy, return_counts=True)
        group_label[g] = int(vals[np.argmax(counts)])

    train_groups, val_groups, test_groups = set(), set(), set()
    for cls in sorted(set(group_label.values())):
        cls_groups = [g for g, label in group_label.items() if label == cls]
        rng.shuffle(cls_groups)
        n = len(cls_groups)
        if n == 1:
            train_groups.update(cls_groups)
            continue
        n_train = max(1, int(round(n * train_ratio)))
        n_val = int(round(n * val_ratio))
        if n >= 3:
            n_val = max(1, n_val)
        n_train = min(n_train, n - n_val - 1 if n - n_val > 1 else n - 1)
        train_groups.update(cls_groups[:n_train])
        val_groups.update(cls_groups[n_train:n_train + n_val])
        test_groups.update(cls_groups[n_train + n_val:])

    all_idx = np.arange(len(y))
    return {
        "train": all_idx[np.isin(groups, list(train_groups))],
        "val": all_idx[np.isin(groups, list(val_groups))],
        "test": all_idx[np.isin(groups, list(test_groups))],
    }


def _metric(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    return {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "macro_f1": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
        "weighted_f1": float(f1_score(y_true, y_pred, average="weighted", zero_division=0)),
        "macro_recall": float(recall_score(y_true, y_pred, average="macro", zero_division=0)),
        "macro_precision": float(precision_score(y_true, y_pred, average="macro", zero_division=0)),
    }


def _train_one_layer(X: np.ndarray, y: np.ndarray, split: dict[str, np.ndarray],
                     num_class: int, feature_names: list[str], args) -> tuple[dict, list[dict], np.ndarray]:
    import lightgbm as lgb

    tr, va, te = split["train"], split["val"], split["test"]
    y_train, y_val, y_test = y[tr], y[va], y[te]

    counts = np.bincount(y_train, minlength=num_class).astype(np.float64)
    weights = 1.0 / np.maximum(counts[y_train], 1.0)
    weights = weights / weights.mean()

    params = {
        "objective": "multiclass",
        "boosting_type": "gbdt",
        "num_class": num_class,
        "metric": "multi_logloss",
        "num_leaves": args.num_leaves,
        "learning_rate": args.learning_rate,
        "feature_fraction": args.feature_fraction,
        "bagging_fraction": args.bagging_fraction,
        "bagging_freq": args.bagging_freq,
        "max_bin": args.max_bin,
        "verbose": -1,
        "seed": args.seed,
        "feature_fraction_seed": args.seed,
        "bagging_seed": args.seed,
        "data_random_seed": args.seed,
        "n_jobs": args.n_jobs,
    }

    dtrain = lgb.Dataset(
        X[tr],
        label=y_train,
        weight=weights,
        feature_name=feature_names,
        free_raw_data=False,
    )
    dval = lgb.Dataset(X[va], label=y_val, reference=dtrain, free_raw_data=False)
    model = lgb.train(
        params,
        dtrain,
        num_boost_round=args.num_boost_round,
        valid_sets=[dval],
        callbacks=[
            lgb.early_stopping(args.early_stopping_rounds, verbose=False),
            lgb.log_evaluation(args.log_period),
        ],
    )

    pred = np.argmax(model.predict(X[te]), axis=1)
    metrics = _metric(y_test, pred)
    metrics["best_iteration"] = int(model.best_iteration or args.num_boost_round)

    importance = model.feature_importance(importance_type="gain")
    order = np.argsort(importance)[::-1][: args.top_features]
    top = [
        {"feature": feature_names[i], "gain": float(importance[i])}
        for i in order
        if importance[i] > 0
    ]
    return metrics, top, pred


def _write_markdown(results: dict, path: str) -> None:
    lines = [
        "# LightGBM Lab Feature Ablation",
        "",
        f"Dataset: `{results['dataset']}`",
        f"Split: `{results['split_method']}`; train/val/test = "
        f"{results['split_sizes']['train']}/{results['split_sizes']['val']}/{results['split_sizes']['test']}",
        "",
        "| Feature Set | Dim | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, item in results["experiments"].items():
        a = item["layer_a"]
        b = item["layer_b"]
        lines.append(
            "| {name} | {dim} | {a_acc:.4f} | {a_f1:.4f} | {a_wf1:.4f} | "
            "{b_acc:.4f} | {b_f1:.4f} | {path:.4f} |".format(
                name=name,
                dim=item["feature_dim"],
                a_acc=a["accuracy"],
                a_f1=a["macro_f1"],
                a_wf1=a["weighted_f1"],
                b_acc=b["accuracy"],
                b_f1=b["macro_f1"],
                path=item["path_accuracy"],
            )
        )
    lines.extend(["", "## Top Features", ""])
    for name, item in results["experiments"].items():
        lines.append(f"### {name}")
        top = item["top_features"]["layer_a"][:10]
        if top:
            lines.append("")
            lines.append("| Rank | Layer A feature | Gain |")
            lines.append("|---:|---|---:|")
            for i, row in enumerate(top, 1):
                lines.append(f"| {i} | `{row['feature']}` | {row['gain']:.2f} |")
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LightGBM feature ablation on lab NPZ")
    parser.add_argument("--npz", default="outputs/datasets/lab_integrated.npz")
    parser.add_argument("--out", default="outputs/reports/lgbm_lab_feature_ablation.json")
    parser.add_argument("--split-method", choices=["stratified", "group"], default="stratified",
                        help="stratified matches the usual flow-level LGBM comparison; group is stricter by pcap_files")
    parser.add_argument("--train-ratio", type=float, default=0.7)
    parser.add_argument("--val-ratio", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--keep-no-payload", action="store_true",
                    help="保留无载荷流 (默认剔除, 与引擎在线口径一致)")
    parser.add_argument("--num-classes-a", type=int, default=schema_num_classes()[0])
    parser.add_argument("--num-classes-b", type=int, default=schema_num_classes()[1])
    parser.add_argument("--num-leaves", type=int, default=63)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--num-boost-round", type=int, default=400)
    parser.add_argument("--early-stopping-rounds", type=int, default=50)
    parser.add_argument("--feature-fraction", type=float, default=0.8)
    parser.add_argument("--bagging-fraction", type=float, default=0.8)
    parser.add_argument("--bagging-freq", type=int, default=5)
    parser.add_argument("--max-bin", type=int, default=63)
    parser.add_argument("--n-jobs", type=int, default=1)
    parser.add_argument("--log-period", type=int, default=0)
    parser.add_argument("--top-features", type=int, default=15)
    args = parser.parse_args()

    z = load_npz_arrays(args.npz, args.keep_no_payload)
    labels = {"layer_a": z["layer_a"].astype(np.int64),
              "layer_b": z["layer_b"].astype(np.int64)}

    if args.split_method == "group":
        if "pcap_files" not in z:
            raise ValueError("--split-method group requires pcap_files in npz")
        split = _group_split(labels["layer_a"], z["pcap_files"].astype(str),
                             args.train_ratio, args.val_ratio, args.seed)
    else:
        split = _stratified_split(labels["layer_a"], args.train_ratio, args.val_ratio, args.seed)

    results = {
        "dataset": args.npz,
        "split_method": args.split_method,
        "split_sizes": {k: int(len(v)) for k, v in split.items()},
        "num_classes": {"layer_a": args.num_classes_a, "layer_b": args.num_classes_b},
        "params": {
            "num_leaves": args.num_leaves,
            "learning_rate": args.learning_rate,
            "num_boost_round": args.num_boost_round,
            "early_stopping_rounds": args.early_stopping_rounds,
            "feature_fraction": args.feature_fraction,
            "bagging_fraction": args.bagging_fraction,
            "bagging_freq": args.bagging_freq,
            "max_bin": args.max_bin,
        },
        "experiments": OrderedDict(),
    }

    for name, parts in FEATURE_SETS.items():
        print(f"[ablation] {name}: {parts}", flush=True)
        X = _load_features(z, parts)
        names = _feature_names(z, parts)
        a_metrics, a_top, pred_a = _train_one_layer(
            X, labels["layer_a"], split, args.num_classes_a, names, args
        )
        b_metrics, b_top, pred_b = _train_one_layer(
            X, labels["layer_b"], split, args.num_classes_b, names, args
        )

        test_idx = split["test"]
        path_accuracy = float(
            ((pred_a == labels["layer_a"][test_idx]) &
             (pred_b == labels["layer_b"][test_idx])).mean()
        )

        results["experiments"][name] = {
            "features": list(parts),
            "feature_dim": int(X.shape[1]),
            "layer_a": a_metrics,
            "layer_b": b_metrics,
            "path_accuracy": float(path_accuracy),
            "top_features": {"layer_a": a_top, "layer_b": b_top},
        }

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    md_path = os.path.splitext(args.out)[0] + ".md"
    _write_markdown(results, md_path)

    print(json.dumps({
        "out": args.out,
        "markdown": md_path,
        "split_sizes": results["split_sizes"],
        "summary": {
            k: {
                "dim": v["feature_dim"],
                "layer_a_acc": v["layer_a"]["accuracy"],
                "layer_a_macro_f1": v["layer_a"]["macro_f1"],
                "layer_b_acc": v["layer_b"]["accuracy"],
                "layer_b_macro_f1": v["layer_b"]["macro_f1"],
            }
            for k, v in results["experiments"].items()
        },
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
