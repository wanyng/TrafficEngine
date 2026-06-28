#!/usr/bin/env python3
"""
OOD (Out-of-Distribution) 阈值校准脚本

使用验证集上的 Energy Score 分布确定阈值:
  E(x) = -logsumexp(logits_a)
  E > threshold => 判为 OOD (未知工具)

用法:
    # 使用合成数据快速校准
    python tools/calibrate_ood_threshold.py --dataset synthetic --max_samples 2000

    # 使用训练好的模型
    python tools/calibrate_ood_threshold.py --model outputs/models/best_model.pth

原理:
    - In-Distribution (已知类): 模型对某一类自信 -> energy 低 (负数绝对值大)
    - Out-of-Distribution (未知类): 模型对所有类不确定 -> energy 高
    - 阈值 = 验证集 energy 的 (1 - target_fpr) 分位数
"""

import argparse
import json
import os
import sys
import numpy as np
import torch
import yaml
import logging

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from data.adapters import SyntheticAdapter
from data.dataset import create_dataloaders
from features.pipeline import FeaturePipeline
from models.multi_task_classifier import MultiTaskClassifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("ood_calibration")


def collect_energy_scores(model, dataloader, device="cpu"):
    """收集验证集上所有样本的 energy 分数"""
    model.eval()
    all_energies = []
    all_labels_a = []
    all_confs = []

    with torch.no_grad():
        for batch in dataloader:
            pstats = batch["pstats"].to(device)
            flowstats = batch["flowstats"].to(device)
            outputs = model(pstats, flowstats)

            energy = outputs["energy_ood"].cpu().numpy()
            labels = batch["label_a"].numpy()
            probs = torch.softmax(outputs["logits_a"], dim=-1)
            conf = probs.max(dim=-1).values.cpu().numpy()

            all_energies.append(energy)
            all_labels_a.append(labels)
            all_confs.append(conf)

    return (np.concatenate(all_energies),
            np.concatenate(all_labels_a),
            np.concatenate(all_confs))


def calibrate(energies, target_fprs=(0.01, 0.05, 0.10)):
    """
    对不同 FPR 水平计算阈值

    target_fpr: 允许的误判率 (把 ID 样本误判为 OOD 的概率)
    threshold = energy 的 (1 - fpr) 分位数
    """
    results = {}
    for fpr in target_fprs:
        quantile = 1.0 - fpr
        threshold = float(np.quantile(energies, quantile))
        # 验证: 当前 FPR 对应的实际拒识率
        actual_fpr = float((energies > threshold).mean())
        results[f"fpr_{fpr}"] = {
            "threshold": threshold,
            "target_fpr": fpr,
            "actual_fpr": actual_fpr,
            "quantile": quantile,
        }
        logger.info(f"  FPR={fpr:.2f}: threshold={threshold:.4f}, "
                    f"actual reject rate={actual_fpr:.4f}")

    return results


def main():
    parser = argparse.ArgumentParser(description="OOD Energy Score 阈值校准")
    parser.add_argument("--model", type=str, default=None,
                       help="训练好的模型路径 (.pth)")
    parser.add_argument("--config", type=str, default="configs/default_config.yaml")
    parser.add_argument("--dataset", type=str, default="synthetic",
                       choices=["synthetic", "cicIDS2017", "iscx_vpn"])
    parser.add_argument("--max_samples", type=int, default=5000)
    parser.add_argument("--target_fpr", type=float, default=0.05,
                       help="默认 FPR 水平 (保存到 threshold 文件)")
    parser.add_argument("--output", type=str, default="outputs/models/ood_threshold.json")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    np.random.seed(args.seed)
    torch.manual_seed(args.seed)

    # 加载配置
    with open(args.config, "r") as f:
        config = yaml.safe_load(f)

    device = "cuda" if torch.cuda.is_available() else "cpu"

    # 加载数据
    logger.info("Loading data for calibration...")
    if args.dataset == "synthetic":
        adapter = SyntheticAdapter(
            n_samples=args.max_samples,
            n_flowstats_features=config.get("model", {}).get("flowstats_dim", 76),
        )
    else:
        from data.adapters import CICIDSAdapter
        data_dir = config.get("data", {}).get("data_dir", f"datasets/{args.dataset}")
        if args.dataset == "cicIDS2017":
            adapter = CICIDSAdapter(data_dir)

    data = adapter.load(max_samples=args.max_samples)

    # 预处理
    pipeline = FeaturePipeline(config)
    pipeline.fit(data["flowstats"], data.get("feature_names"))
    data["flowstats"] = pipeline.transform_flowstats(data["flowstats"])
    if data.get("pstats") is not None:
        data["pstats"], _ = pipeline.pstats_extractor.normalize(data["pstats"])

    # 创建 dataloader (只用验证集)
    dataloaders = create_dataloaders(data, config)
    val_loader = dataloaders["val"]

    # 加载或创建模型
    model_cfg = config.get("model", {}).copy()
    model_cfg["flowstats_dim"] = dataloaders["feature_dim"]
    model_cfg["num_classes_a"] = dataloaders["num_classes"]["a"]
    model_cfg["num_classes_b"] = dataloaders["num_classes"]["b"]

    model = MultiTaskClassifier({"model": model_cfg}).to(device)

    if args.model and os.path.exists(args.model):
        checkpoint = torch.load(args.model, map_location=device, weights_only=False)
        model.load_state_dict(checkpoint["model_state_dict"])
        logger.info(f"Loaded model from {args.model}")
    else:
        logger.warning("No trained model provided, using random weights "
                      "(calibration results for testing only)")

    # 收集 energy 分数
    logger.info("Collecting energy scores on validation set...")
    energies, labels_a, confs = collect_energy_scores(model, val_loader, device)
    logger.info(f"Collected {len(energies)} samples")
    logger.info(f"Energy stats: mean={energies.mean():.4f}, "
               f"std={energies.std():.4f}, "
               f"min={energies.min():.4f}, max={energies.max():.4f}")

    # 校准
    logger.info("\nCalibrating thresholds:")
    results = calibrate(energies, target_fprs=(0.01, 0.05, 0.10))

    # 保存默认阈值
    default_key = f"fpr_{args.target_fpr}"
    if default_key not in results:
        # 如果用户指定了非标准 FPR, 单独计算
        extra = calibrate(energies, target_fprs=(args.target_fpr,))
        results.update(extra)
        default_key = f"fpr_{args.target_fpr}"

    output_data = {
        "threshold": results[default_key]["threshold"],
        "target_fpr": args.target_fpr,
        "actual_fpr": results[default_key]["actual_fpr"],
        "energy_stats": {
            "mean": float(energies.mean()),
            "std": float(energies.std()),
            "min": float(energies.min()),
            "max": float(energies.max()),
            "p5": float(np.percentile(energies, 5)),
            "p50": float(np.percentile(energies, 50)),
            "p95": float(np.percentile(energies, 95)),
            "p99": float(np.percentile(energies, 99)),
        },
        "all_thresholds": results,
        "n_samples": len(energies),
        "model_path": args.model or "random_weights",
    }

    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w") as f:
        json.dump(output_data, f, indent=2)
    logger.info(f"\nSaved OOD threshold to {args.output}")
    logger.info(f"Default threshold (FPR={args.target_fpr}): {output_data['threshold']:.4f}")

    # 打印使用说明
    print(f"""
=== OOD Detection Usage ===

在推理代码中:

    import json
    ood_cfg = json.load(open("{args.output}"))
    threshold = ood_cfg["threshold"]

    out = model(pstats, flowstats)
    energy = out["energy_ood"]  # shape: (batch,)

    is_ood = energy > threshold  # True = unknown tool
    # is_ood 的样本输出 "UNKNOWN_OOD", 其余正常分类
""")


if __name__ == "__main__":
    main()
