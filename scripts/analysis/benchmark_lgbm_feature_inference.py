#!/usr/bin/env python3
"""Benchmark LightGBM inference cost for different feature sets.

This measures Python-side LightGBM Booster.predict cost after training small
models with the same lab NPZ split. It is intended for relative comparison
between feature dimensions, not as a replacement for C++ engine throughput tests.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np
from sklearn.model_selection import train_test_split

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from data.label_utils import load_npz_arrays, schema_num_classes  # noqa: E402


FEATURE_SETS = {
    "flowstats_only": ("flowstats",),
    "flowstats_pstats": ("flowstats", "pstats"),
    "all_features": ("flowstats", "pstats", "behavior"),
}


def _load_features(z, parts):
    n = len(z["flowstats"])
    arrays = [np.asarray(z[name]).reshape(n, -1) for name in parts]
    X = np.concatenate(arrays, axis=1).astype(np.float32)
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)


def _feature_names(z, parts):
    names = []
    if "flowstats" in parts:
        names.extend([str(x) for x in z["feature_names"]] if "feature_names" in z
                     else [f"flowstats_{i}" for i in range(z["flowstats"].shape[1])])
    if "pstats" in parts:
        for i in range(z["pstats"].shape[1]):
            names.extend([f"pstats_pkt{i}_size", f"pstats_pkt{i}_direction", f"pstats_pkt{i}_ipt"])
    if "behavior" in parts:
        names.extend([f"behavior_{i}" for i in range(z["behavior"].shape[1])])
    return names


def _split(y, seed):
    idx = np.arange(len(y))
    train_idx, temp_idx = train_test_split(idx, train_size=0.7, stratify=y, random_state=seed)
    val_idx, test_idx = train_test_split(
        temp_idx, train_size=0.5, stratify=y[temp_idx], random_state=seed
    )
    return train_idx, val_idx, test_idx


def _train_model(X, y, train_idx, val_idx, feature_names, args):
    import lightgbm as lgb

    num_class = args.num_classes_a
    y_train = y[train_idx]
    counts = np.bincount(y_train, minlength=num_class).astype(np.float64)
    weights = 1.0 / np.maximum(counts[y_train], 1.0)
    weights /= weights.mean()
    dtrain = lgb.Dataset(
        X[train_idx], label=y_train, weight=weights,
        feature_name=feature_names, free_raw_data=False,
    )
    dval = lgb.Dataset(X[val_idx], label=y[val_idx], reference=dtrain, free_raw_data=False)
    params = {
        "objective": "multiclass",
        "boosting_type": "gbdt",
        "num_class": num_class,
        "metric": "multi_logloss",
        "num_leaves": args.num_leaves,
        "learning_rate": args.learning_rate,
        "feature_fraction": 0.8,
        "bagging_fraction": 0.8,
        "bagging_freq": 5,
        "max_bin": 63,
        "verbose": -1,
        "seed": args.seed,
        "n_jobs": args.n_jobs,
    }
    return lgb.train(
        params,
        dtrain,
        num_boost_round=args.num_boost_round,
        valid_sets=[dval],
        callbacks=[
            lgb.early_stopping(args.early_stopping_rounds, verbose=False),
            lgb.log_evaluation(0),
        ],
    )


def _bench(model, X, args):
    rng = np.random.default_rng(args.seed)
    if len(X) > args.max_eval_rows:
        idx = rng.choice(len(X), args.max_eval_rows, replace=False)
        X = X[idx]

    # Warmup.
    model.predict(X[: min(1024, len(X))])

    batch_times = []
    for _ in range(args.repeats):
        t0 = time.perf_counter()
        model.predict(X)
        batch_times.append(time.perf_counter() - t0)
    batch_s = min(batch_times)

    rows = X[: min(args.single_rows, len(X))]
    t0 = time.perf_counter()
    for i in range(len(rows)):
        model.predict(rows[i:i + 1])
    single_s = time.perf_counter() - t0

    return {
        "eval_rows": int(len(X)),
        "batch_total_ms": batch_s * 1000,
        "batch_us_per_flow": batch_s * 1e6 / len(X),
        "single_loop_rows": int(len(rows)),
        "single_loop_us_per_flow": single_s * 1e6 / len(rows),
    }


def main():
    ap = argparse.ArgumentParser(description="Benchmark LightGBM feature-set inference cost")
    ap.add_argument("--npz", default="outputs/datasets/lab_integrated.npz")
    ap.add_argument("--out", default="outputs/reports/lgbm_feature_inference_benchmark.json")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--keep-no-payload", action="store_true",
                    help="保留无载荷流 (默认剔除, 与引擎在线口径一致)")
    ap.add_argument("--num-classes-a", type=int, default=schema_num_classes()[0])
    ap.add_argument("--num-leaves", type=int, default=63)
    ap.add_argument("--learning-rate", type=float, default=0.05)
    ap.add_argument("--num-boost-round", type=int, default=160)
    ap.add_argument("--early-stopping-rounds", type=int, default=30)
    ap.add_argument("--n-jobs", type=int, default=8)
    ap.add_argument("--max-eval-rows", type=int, default=20000)
    ap.add_argument("--single-rows", type=int, default=2000)
    ap.add_argument("--repeats", type=int, default=5)
    args = ap.parse_args()

    z = load_npz_arrays(args.npz, args.keep_no_payload)
    y = z["layer_a"].astype(np.int64)
    train_idx, val_idx, test_idx = _split(y, args.seed)

    results = {
        "dataset": args.npz,
        "note": "Python LightGBM Booster.predict benchmark; use for relative comparison only.",
        "params": vars(args),
        "feature_sets": {},
    }
    for name, parts in FEATURE_SETS.items():
        print(f"[bench] training {name}", flush=True)
        X = _load_features(z, parts)
        model = _train_model(X, y, train_idx, val_idx, _feature_names(z, parts), args)
        bench = _bench(model, X[test_idx], args)
        bench["feature_dim"] = int(X.shape[1])
        bench["best_iteration"] = int(model.best_iteration or args.num_boost_round)
        results["feature_sets"][name] = bench

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print(json.dumps(results["feature_sets"], indent=2, ensure_ascii=False))
    print(f"[bench] wrote {args.out}")


if __name__ == "__main__":
    main()
