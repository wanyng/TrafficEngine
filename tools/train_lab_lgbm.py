#!/usr/bin/env python3
"""
tools/train_lab_lgbm.py

用靶场 npz (由 tools/build_lab_dataset.py 生成, 与 configs/label_schema.yaml 对齐)
训练 LightGBM, 产出 layer_a / layer_b 模型。
关键点:
  - 直接用原始 flowstats 训练 (树模型对缩放不敏感), 阈值天然落在原始空间,
    与 C++ 引擎输出口径一致 -> 规则导出无需逆标准化。
  - class 索引 == schema layer_a id (标签即 schema id)。
  - 类数固定取自 schema (layer_a=16, layer_b=5); 数据集缺数据的类成为
    "死列"(模型有该输出维但无样本, 永不预测)。
    这保证输出维度跨重训稳定; 引擎启动时会校验模型类数与 schema 一致。

用法:
  python tools/train_lab_lgbm.py --npz outputs/datasets/lab_integrated.npz \
      --out-dir outputs/models/lgbm_integrated
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

logging.basicConfig(level=logging.INFO, format="%(message)s")


def main():
    ap = argparse.ArgumentParser(description="训练与 label_schema 对齐的靶场 LightGBM")
    ap.add_argument("--npz", required=True)
    ap.add_argument("--out-dir", default="outputs/models/lgbm_lab")
    ap.add_argument("--num-leaves", type=int, default=63)
    ap.add_argument("--num-boost-round", type=int, default=400)
    ap.add_argument("--learning-rate", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--split-method", choices=["group", "stratified"], default="group",
                    help="group: 按 pcap 文件划分 (文件不足的类按时间切分); stratified: 旧的流级随机划分")
    ap.add_argument("--min-files", type=int, default=10,
                    help="group 划分时, 某类 pcap 文件数不少于此值才按文件划分, 否则按时间切分")
    ap.add_argument("--keep-no-payload", action="store_true",
                    help="保留无载荷流 (默认剔除, 与引擎在线口径一致)")
    ap.add_argument("--ood-retain", type=float, default=0.97,
                    help="未知类别拒识阈值: 验证集已知流保留比例 (其余判为 unknown)")
    ap.add_argument("--ood-refs", type=int, default=1000, help="未知类别拒识: 每类参考样本数")
    ap.add_argument("--no-ood", action="store_true", help="不生成未知类别拒识文件 (引擎不做拒识)")
    args = ap.parse_args()

    from data.label_utils import load_npz_arrays
    from training.split import make_split
    from training.train_lgbm import train_lgbm_baseline

    d = load_npz_arrays(args.npz, args.keep_no_payload)
    data = {
        "flowstats": d["flowstats"],
        "pstats": d["pstats"],
        "behavior": d["behavior"],
        "labels": {"layer_a": d["layer_a"], "layer_b": d["layer_b"]},
        "feature_names": [str(x) for x in d["feature_names"]],
    }

    la = data["labels"]["layer_a"]
    print(f"[train] 样本 {len(la)} 条, layer_a 类别 {sorted(set(la.tolist()))}")

    if args.split_method == "group" and not all(k in d for k in ("pcap_files", "timestamps")):
        raise SystemExit("group 划分需要 npz 中的 pcap_files/timestamps, 请用 tools/build_lab_dataset.py 重建")
    split, split_info = make_split(d["layer_a"], d["layer_b"], d.get("pcap_files"), d.get("timestamps"),
                                   method=args.split_method, min_files=args.min_files, seed=args.seed)
    data["split"] = split
    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, "split_info.json"), "w", encoding="utf-8") as fh:
        json.dump(split_info, fh, ensure_ascii=False, indent=2)
    print(f"[train] 划分方式 {args.split_method}: train/val/test = "
          + "/".join(str(len(split[k])) for k in ("train", "val", "test")))
    time_strata = [k for k, v in split_info["strata"].items() if v["mode"] == "time"]
    if time_strata:
        print(f"[train] 文件数不足、按时间切分的 (层A/层B): {time_strata}")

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

    result = train_lgbm_baseline(data, config)

    # 测试集流的身份 (pcap 文件 + 五元组 + 首包时间), tools/evaluate_engine.py 用它
    # 只统计引擎在测试集流上的输出, 与模型级报告同口径。
    test_idx = result["split"]["test"]
    if all(k in d for k in ("pcap_files", "flow_keys", "timestamps")):
        split_path = os.path.join(args.out_dir, "split_test.npz")
        np.savez_compressed(split_path,
                            pcap_files=d["pcap_files"][test_idx],
                            flow_keys=d["flow_keys"][test_idx],
                            timestamps=d["timestamps"][test_idx],
                            layer_a=d["layer_a"][test_idx],
                            layer_b=d["layer_b"][test_idx])
        print(f"[train] 测试集划分 ({len(test_idx)} 条) -> {split_path}")
        # 验证集流的身份: tools/export_lgbm_rules.py 用它检验规则 (规则只在训练集上生成候选)
        val_idx = result["split"]["val"]
        np.savez_compressed(os.path.join(args.out_dir, "split_val.npz"),
                            pcap_files=d["pcap_files"][val_idx], flow_keys=d["flow_keys"][val_idx],
                            timestamps=d["timestamps"][val_idx], layer_a=d["layer_a"][val_idx],
                            layer_b=d["layer_b"][val_idx])

    # 未知类别拒识: 训练集建参考样本, 验证集校准阈值 (training/ood.py), 引擎加载 ood_knn.bin
    if not args.no_ood:
        import lightgbm as lgb
        import yaml
        from training.ood import fit_and_save
        with open("configs/label_schema.yaml", encoding="utf-8") as fh:
            classes = yaml.safe_load(fh)["layer_a"]["classes"]
        names = [classes[i] for i in sorted(classes)]
        tr_idx, va_idx = np.asarray(result["split"]["train"]), np.asarray(result["split"]["val"])
        lgbm_dir = os.path.join(args.out_dir, "lgbm")
        booster = lgb.Booster(model_file=os.path.join(lgbm_dir, "lgbm_layer_a.txt"))
        X, ya = d["flowstats"], d["layer_a"]
        pred_val = booster.predict(X[va_idx]).argmax(1)
        ood_rep = fit_and_save(X[tr_idx], ya[tr_idx], X[va_idx], pred_val, ya[va_idx], len(names), names,
                               os.path.join(lgbm_dir, "ood_knn.bin"), retain=args.ood_retain,
                               n_ref=args.ood_refs,
                               report_path=os.path.join(args.out_dir, "reports", "ood_report.json"))
        print(f"[train] 未知类别拒识: 阈值 {ood_rep['threshold']:.4f} (验证集保留 {args.ood_retain:.0%}, "
              f"验证集拒识 {ood_rep['val_reject_rate']:.2%}, 其中错判流被拒 {ood_rep['val_errors_rejected']}) "
              f"-> {lgbm_dir}/ood_knn.bin")
    print(f"\n[train] 完成 -> {os.path.join(args.out_dir, 'lgbm')}")


if __name__ == "__main__":
    main()
