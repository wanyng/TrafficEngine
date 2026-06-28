#!/usr/bin/env python3
"""
tools/train_lab_lgbm.py

用 20260611 靶场 npz (18 类 schema 对齐) 训练 LightGBM, 产出 layer_a / layer_b 模型。
关键点:
  - 直接用原始 flowstats 训练 (树模型对缩放不敏感), 阈值天然落在原始空间,
    与 C++ 引擎输出口径一致 -> 规则导出无需逆标准化。
  - class 索引 == schema layer_a id (标签即 schema id)。
  - 类数固定取自 schema (layer_a=18, layer_b=5); 本数据集缺数据的类成为
    "死列"(模型有该输出维但无样本, 永不预测), 留待部署后重训补数据激活。
    这保证输出维度跨重训稳定, 与 C++ 后端 18 维契约一致。

用法:
  python tools/train_lab_lgbm.py --npz outputs/datasets/lab_20260611.npz \
      --out-dir outputs/models/lgbm_lab
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(message)s")


def main():
    ap = argparse.ArgumentParser(description="训练靶场 18 类对齐 LightGBM")
    ap.add_argument("--npz", required=True)
    ap.add_argument("--out-dir", default="outputs/models/lgbm_lab")
    ap.add_argument("--num-leaves", type=int, default=63)
    ap.add_argument("--num-boost-round", type=int, default=400)
    ap.add_argument("--learning-rate", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    from training.train_lgbm import train_lgbm_baseline

    d = np.load(args.npz, allow_pickle=True)
    data = {
        "flowstats": d["flowstats"],
        "pstats": d["pstats"],
        "behavior": d["behavior"],
        "labels": {"layer_a": d["layer_a"], "layer_b": d["layer_b"]},
        "feature_names": [str(x) for x in d["feature_names"]],
    }

    la = data["labels"]["layer_a"]
    print(f"[train] 样本 {len(la)} 条, layer_a 类别 {sorted(set(la.tolist()))}")

    config = {
        "data": {"random_seed": args.seed, "train_ratio": 0.7, "val_ratio": 0.15,
                 "schema_path": "configs/label_schema.yaml"},
        "lgbm": {
            "objective": "multiclass",
            "num_leaves": args.num_leaves,
            "learning_rate": args.learning_rate,
            "num_boost_round": args.num_boost_round,
            "early_stopping_rounds": 50,
            "verbose": -1,
        },
        "output": {
            "model_dir": args.out_dir,
            "report_dir": os.path.join(args.out_dir, "reports"),
        },
    }

    train_lgbm_baseline(data, config)
    print(f"\n[train] 完成 -> {os.path.join(args.out_dir, 'lgbm')}")


if __name__ == "__main__":
    main()
