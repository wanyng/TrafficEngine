#!/usr/bin/env python3
"""
Train the multi-task CNN on the same preprocessed lab NPZ used by LightGBM.

The script keeps the model output dimensions aligned with configs/label_schema.yaml
and writes the usual CNN artifacts:
  - best_model.pth / final_model.pth
  - feature_pipeline.json
  - reports/cnn_test_report.json
  - reports/confusion_matrix_layer_*.png

Example:
  /data/YBJ/WY/env/TrafficC/bin/python tools/train_lab_cnn.py \
      --npz outputs/datasets/lab_integrated.npz \
      --out-dir outputs/models/cnn_lab_integrated \
      --epochs 40 --batch-size 256
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.label_utils import load_npz_arrays, schema_num_classes  # noqa: E402

import numpy as np
import torch

from data.augmentation import TrafficAugmentor
from data.dataset import create_dataloaders, make_split_indices
from features.pipeline import FeaturePipeline
from training.train import Trainer
from evaluation.metrics import MultiTaskEvaluator
from explainability.visualization import TrafficVisualizer


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("train_lab_cnn")


def load_npz(path: str, keep_no_payload: bool = False) -> dict:
    d = load_npz_arrays(path, keep_no_payload)
    data = {
        "flowstats": d["flowstats"].astype(np.float32),
        "pstats": d["pstats"].astype(np.float32) if "pstats" in d else None,
        "behavior": d["behavior"].astype(np.float32) if "behavior" in d else None,
        "labels": {
            "layer_a": d["layer_a"].astype(np.int64),
            "layer_b": d["layer_b"].astype(np.int64),
        },
        "feature_names": [str(x) for x in d["feature_names"]] if "feature_names" in d else None,
    }
    if "pcap_files" in d:
        data["pcap_files"] = d["pcap_files"]
    return data


def preprocess(data: dict, config: dict) -> dict:
    split_indices = make_split_indices(data, config)
    data["_split_indices"] = split_indices
    train_idx = split_indices["train"]

    pipeline = FeaturePipeline(config)
    pipeline.fit(data["flowstats"][train_idx], data.get("feature_names"))
    data["flowstats"] = pipeline.transform_flowstats(data["flowstats"])

    if data.get("pstats") is not None:
        _, pstats_stats = pipeline.pstats_extractor.normalize(data["pstats"][train_idx])
        data["pstats"], _ = pipeline.pstats_extractor.normalize(data["pstats"], pstats_stats)
        pipeline.pstats_stats = pstats_stats

    if data.get("behavior") is not None and data["behavior"].size > 0:
        behavior = data["behavior"].astype(np.float32)
        train_behavior = behavior[train_idx]
        mean = train_behavior.mean(axis=0, keepdims=True)
        std = np.maximum(train_behavior.std(axis=0, keepdims=True), 1e-8)
        data["behavior"] = (behavior - mean) / std

    model_dir = config["output"]["model_dir"]
    os.makedirs(model_dir, exist_ok=True)
    pipeline.save(os.path.join(model_dir, "feature_pipeline.json"))
    return data


def build_config(args: argparse.Namespace, data: dict) -> dict:
    behavior_dim = 0 if data.get("behavior") is None else int(data["behavior"].shape[1])
    report_dir = os.path.join(args.out_dir, "reports")
    return {
        "data": {
            "random_seed": args.seed,
            "train_ratio": args.train_ratio,
            "val_ratio": args.val_ratio,
            "split_method": args.split_method,
            "schema_path": "configs/label_schema.yaml",
        },
        "features": {
            "pstats": {"enabled": True, "seq_len": 30, "max_pkt_size": 1460, "max_ipt": 15.0},
            "flowstats": {"enabled": True, "robust_scaling": True, "clip_quantile": 0.99},
            "behavior": {"enabled": behavior_dim > 0, "window_sec": 10.0},
        },
        "model": {
            "type": "multi_task_cnn",
            "pstats_seq_len": 30,
            "pstats_channels": 3,
            "flowstats_dim": int(data["flowstats"].shape[1]),
            "behavior_dim": behavior_dim,
            "pstats_out_dim": args.pstats_out_dim,
            "flowstats_out_dim": args.flowstats_out_dim,
            "behavior_out_dim": args.behavior_out_dim,
            "shared_dim": args.shared_dim,
            "dropout": args.dropout,
            "num_classes_a": args.num_classes_a,
            "num_classes_b": args.num_classes_b,
        },
        "training": {
            "epochs": args.epochs,
            "batch_size": args.batch_size,
            "learning_rate": args.learning_rate,
            "weight_decay": args.weight_decay,
            "scheduler": "cosine",
            "scheduler_params": {"T_max": args.epochs},
            "early_stopping": {
                "enabled": True,
                "patience": args.patience,
                "monitor": "val_macro_f1_a",
                "mode": "max",
            },
            "loss_weights": {"alpha": args.alpha, "beta": args.beta},
            "use_focal_loss": args.use_focal_loss,
            "focal_gamma": args.focal_gamma,
            "class_balanced_sampling": args.class_balanced_sampling,
            "disable_class_weight": args.disable_class_weight,
            "class_weight_min_samples": args.class_weight_min_samples,
            "class_weight_max_ratio": args.class_weight_max_ratio,
        },
        "augmentation": {
            "enabled": args.augment,
            "time_jitter": 0.05,
            "size_perturb": 0.03,
            "packet_drop_rate": 0.05,
        },
        "output": {
            "save_dir": args.out_dir,
            "model_dir": args.out_dir,
            "log_dir": os.path.join(args.out_dir, "logs"),
            "report_dir": report_dir,
            "export_onnx": False,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Train CNN on lab NPZ")
    ap.add_argument("--npz", default="outputs/datasets/lab_integrated.npz")
    ap.add_argument("--out-dir", default="outputs/models/cnn_lab_integrated")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--learning-rate", type=float, default=1e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--patience", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--train-ratio", type=float, default=0.7)
    ap.add_argument("--val-ratio", type=float, default=0.15)
    ap.add_argument("--split-method", choices=["stratified", "random", "group"], default="stratified")
    ap.add_argument("--max-samples", type=int, default=0)
    ap.add_argument("--keep-no-payload", action="store_true",
                    help="保留无载荷流 (默认剔除, 与引擎在线口径一致)")
    ap.add_argument("--num-classes-a", type=int, default=schema_num_classes()[0])
    ap.add_argument("--num-classes-b", type=int, default=schema_num_classes()[1])
    ap.add_argument("--pstats-out-dim", type=int, default=128)
    ap.add_argument("--flowstats-out-dim", type=int, default=64)
    ap.add_argument("--behavior-out-dim", type=int, default=64)
    ap.add_argument("--shared-dim", type=int, default=256)
    ap.add_argument("--dropout", type=float, default=0.25)
    ap.add_argument("--alpha", type=float, default=0.8)
    ap.add_argument("--beta", type=float, default=0.2)
    ap.add_argument("--focal-gamma", type=float, default=1.0)
    ap.add_argument("--use-focal-loss", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--augment", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--class-balanced-sampling", action=argparse.BooleanOptionalAction, default=False)
    ap.add_argument("--disable-class-weight", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--class-weight-min-samples", type=int, default=50)
    ap.add_argument("--class-weight-max-ratio", type=float, default=5.0)
    args = ap.parse_args()

    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    data = load_npz(args.npz, args.keep_no_payload)
    if args.max_samples and len(data["flowstats"]) > args.max_samples:
        rng = np.random.default_rng(args.seed)
        idx = rng.choice(len(data["flowstats"]), size=args.max_samples, replace=False)
        data["flowstats"] = data["flowstats"][idx]
        if data.get("pstats") is not None:
            data["pstats"] = data["pstats"][idx]
        if data.get("behavior") is not None:
            data["behavior"] = data["behavior"][idx]
        data["labels"]["layer_a"] = data["labels"]["layer_a"][idx]
        data["labels"]["layer_b"] = data["labels"]["layer_b"][idx]
        if "pcap_files" in data:
            data["pcap_files"] = data["pcap_files"][idx]

    logger.info("NPZ: %s", args.npz)
    logger.info("Samples: %d", len(data["flowstats"]))
    logger.info("flowstats=%s pstats=%s behavior=%s",
                data["flowstats"].shape,
                None if data.get("pstats") is None else data["pstats"].shape,
                None if data.get("behavior") is None else data["behavior"].shape)
    for layer in ["layer_a", "layer_b"]:
        y = data["labels"][layer]
        labels, counts = np.unique(y, return_counts=True)
        logger.info("%s distribution: %s", layer, dict(zip(labels.tolist(), counts.tolist())))

    config = build_config(args, data)
    os.makedirs(config["output"]["model_dir"], exist_ok=True)
    os.makedirs(config["output"]["report_dir"], exist_ok=True)

    data = preprocess(data, config)
    aug_cfg = config["augmentation"]
    augmentor = None
    if aug_cfg["enabled"] and data.get("pstats") is not None:
        augmentor = TrafficAugmentor(
            time_jitter=aug_cfg["time_jitter"],
            size_perturb=aug_cfg["size_perturb"],
            packet_drop_rate=aug_cfg["packet_drop_rate"],
        )

    dataloaders = create_dataloaders(data, config, augmentor)
    trainer = Trainer(config)
    model = trainer.build_model(dataloaders["num_classes"], dataloaders["feature_dim"])
    history = trainer.train(model, dataloaders)

    best_path = os.path.join(config["output"]["model_dir"], "best_model.pth")
    if os.path.exists(best_path):
        ckpt = torch.load(best_path, map_location=trainer.device, weights_only=False)
        model.load_state_dict(ckpt["model_state_dict"])
        logger.info("Loaded best checkpoint from epoch %s", ckpt.get("epoch", "?"))

    metrics = trainer.evaluate_on_test(model, dataloaders["test"])
    evaluator = MultiTaskEvaluator()
    report_path = os.path.join(config["output"]["report_dir"], "cnn_test_report.json")
    evaluator.save_report(metrics, report_path)

    visualizer = TrafficVisualizer(save_dir=config["output"]["report_dir"])
    visualizer.plot_training_history(history)
    for layer in ["layer_a", "layer_b"]:
        if layer in metrics and not metrics[layer].get("skipped"):
            cm = np.array(metrics[layer]["confusion_matrix"])
            visualizer.plot_confusion_matrix(cm, [str(i) for i in range(cm.shape[0])], layer)

    logger.info("Report: %s", report_path)


if __name__ == "__main__":
    main()
