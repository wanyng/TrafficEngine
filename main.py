#!/usr/bin/env python3
"""
加密流量分类项目 - 主入口
支持: 合成数据测试 / CIC-IDS2017 / 自定义数据

用法:
    # 使用合成数据快速测试整个pipeline
    python main.py --dataset synthetic --mode all

    # 只训练LightGBM基线
    python main.py --dataset synthetic --mode lgbm

    # 只训练多任务CNN
    python main.py --dataset synthetic --mode cnn

    # 使用CIC-IDS2017数据集
    python main.py --dataset cicIDS2017 --data_dir datasets/cicIDS2017 --mode all

    # 限制样本数（快速调试）
    python main.py --dataset synthetic --mode all --max_samples 5000
"""

import argparse
import os
import sys
import yaml
import logging
import numpy as np
import torch
import json

# 项目根目录
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT_DIR)

from data.adapters import CICIDSAdapter, SyntheticAdapter, PCAPAdapter
from data.dataset import create_dataloaders, make_split_indices
from data.augmentation import TrafficAugmentor
from features.pipeline import FeaturePipeline
from models.multi_task_classifier import MultiTaskClassifier
from models.lgbm_baseline import LGBMBaseline
from training.train import Trainer
from training.train_lgbm import train_lgbm_baseline
from evaluation.metrics import MultiTaskEvaluator
from explainability.explainer import TrafficExplainer
from explainability.visualization import TrafficVisualizer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("main")


def load_config(config_path: str) -> dict:
    with open(config_path, "r") as f:
        return yaml.safe_load(f)


def load_data(args, config: dict) -> dict:
    """加载数据集"""
    dataset = args.dataset or config.get("data", {}).get("dataset", "synthetic")
    data_dir = args.data_dir or config.get("data", {}).get("data_dir", "")
    max_samples = args.max_samples or config.get("data", {}).get("max_samples", 0)
    schema_path = config.get("data", {}).get("schema_path", "configs/label_schema.yaml")

    logger.info(f"Loading dataset: {dataset}")

    if dataset == "synthetic":
        adapter = SyntheticAdapter(
            n_samples=max_samples if max_samples > 0 else 10000,
            n_flowstats_features=76,
            schema_path=schema_path,
        )
    elif dataset == "cicIDS2017":
        if not data_dir:
            data_dir = "datasets/cicIDS2017"
        adapter = CICIDSAdapter(data_dir, schema_path=schema_path)
    elif dataset == "pcap":
        if not data_dir:
            data_dir = "datasets/pcaps"
        manifest_path = config.get("data", {}).get("manifest_path")
        seq_len = int(config.get("features", {}).get("pstats", {}).get("seq_len", 30))
        adapter = PCAPAdapter(
            data_dir,
            schema_path=schema_path,
            manifest_path=manifest_path,
            seq_len=seq_len,
        )
    else:
        raise ValueError(f"Unknown dataset: {dataset}. "
                        f"Supported: synthetic, cicIDS2017, iscx_vpn, pcap")

    data = adapter.load(max_samples=max_samples)

    # 打印数据摘要
    logger.info(f"Data loaded: {len(data['flowstats'])} samples")
    logger.info(f"Flowstats shape: {data['flowstats'].shape}")
    if data.get("pstats") is not None:
        logger.info(f"PSTATS shape: {data['pstats'].shape}")
    else:
        logger.info("PSTATS: not available (will use zero placeholder)")
    if data.get("behavior") is not None:
        logger.info(f"Behavior shape: {data['behavior'].shape}")
    else:
        logger.info("Behavior: not available")

    for layer in ["layer_a", "layer_b"]:
        labels = data["labels"][layer]
        unique, counts = np.unique(labels, return_counts=True)
        logger.info(f"  {layer}: {len(unique)} classes, distribution: "
                    f"{dict(zip(unique.tolist(), counts.tolist()))}")

    return data


def preprocess_data(data: dict, config: dict) -> dict:
    """预处理: 特征标准化"""
    pipeline = FeaturePipeline(config)
    split_indices = data.get("_split_indices")
    if split_indices is None:
        split_indices = make_split_indices(data, config)
        data["_split_indices"] = split_indices
    train_idx = split_indices["train"]

    # Fit + Transform flowstats
    pipeline.fit(data["flowstats"][train_idx], data.get("feature_names"))
    data["flowstats"] = pipeline.transform_flowstats(data["flowstats"])

    # Transform pstats (如果有)
    if data.get("pstats") is not None:
        _, pstats_stats = pipeline.pstats_extractor.normalize(data["pstats"][train_idx])
        data["pstats"], _ = pipeline.pstats_extractor.normalize(
            data["pstats"], pstats_stats
        )
        pipeline.pstats_stats = pstats_stats

    if data.get("behavior") is not None:
        beh = data["behavior"].astype(np.float32)
        train_beh = beh[train_idx]
        mean = train_beh.mean(axis=0, keepdims=True)
        std = np.maximum(train_beh.std(axis=0, keepdims=True), 1e-8)
        data["behavior"] = (beh - mean) / std

    # 保存pipeline参数
    save_dir = config.get("output", {}).get("model_dir", "outputs/models")
    os.makedirs(save_dir, exist_ok=True)
    pipeline.save(os.path.join(save_dir, "feature_pipeline.json"))

    return data


def run_lgbm(data: dict, config: dict):
    """运行LightGBM基线"""
    logger.info("\n" + "=" * 60)
    logger.info("  Phase 1: LightGBM Baseline")
    logger.info("=" * 60)

    results = train_lgbm_baseline(data, config)

    # 可解释性
    logger.info("\nGenerating SHAP explanations...")
    explainer = TrafficExplainer()
    # 取部分样本做SHAP分析
    sample_idx = np.random.choice(len(data["flowstats"]),
                                   min(500, len(data["flowstats"])),
                                   replace=False)
    X_sample = data["flowstats"][sample_idx]

    shap_results = explainer.explain_lgbm(
        results["model"], X_sample,
        feature_names=data.get("feature_names")
    )

    # 可视化
    visualizer = TrafficVisualizer(
        save_dir=config.get("output", {}).get("report_dir", "outputs/reports")
    )

    # 特征重要性图
    fi = results.get("feature_importance", {})
    if fi:
        visualizer.plot_feature_importance(
            fi["feature_names"], fi["importance"],
            title="LightGBM Feature Importance (Layer A: Tool/Family)"
        )

    return results


def run_cnn(data: dict, config: dict):
    """运行多任务CNN训练"""
    logger.info("\n" + "=" * 60)
    logger.info("  Phase 2: Multi-Task CNN")
    logger.info("=" * 60)

    # 数据增强
    aug_cfg = config.get("augmentation", {})
    augmentor = None
    if aug_cfg.get("enabled", True) and data.get("pstats") is not None:
        augmentor = TrafficAugmentor(
            time_jitter=aug_cfg.get("time_jitter", 0.1),
            size_perturb=aug_cfg.get("size_perturb", 0.05),
            packet_drop_rate=aug_cfg.get("packet_drop_rate", 0.1),
        )

    # 创建DataLoader
    dataloaders = create_dataloaders(data, config, augmentor)

    logger.info(f"Feature dim: {dataloaders['feature_dim']}")
    logger.info(f"Behavior dim: {dataloaders.get('behavior_dim', 0)}")
    logger.info(f"Num classes: {dataloaders['num_classes']}")

    if dataloaders.get("behavior_dim", 0) > 0:
        config.setdefault("model", {})["behavior_dim"] = dataloaders["behavior_dim"]

    # 构建模型
    trainer = Trainer(config)
    model = trainer.build_model(
        num_classes=dataloaders["num_classes"],
        feature_dim=dataloaders["feature_dim"],
    )

    # 训练
    history = trainer.train(model, dataloaders)

    # 加载最佳模型
    save_dir = config.get("output", {}).get("model_dir", "outputs/models")
    best_path = os.path.join(save_dir, "best_model.pth")
    if os.path.exists(best_path):
        checkpoint = torch.load(best_path, map_location=trainer.device, weights_only=False)
        model.load_state_dict(checkpoint["model_state_dict"])
        logger.info(f"Loaded best model from epoch {checkpoint.get('epoch', '?')}")

    # 测试集评估
    test_metrics = trainer.evaluate_on_test(model, dataloaders["test"])

    # 保存报告
    report_dir = config.get("output", {}).get("report_dir", "outputs/reports")
    os.makedirs(report_dir, exist_ok=True)
    evaluator = MultiTaskEvaluator()
    evaluator.save_report(test_metrics, os.path.join(report_dir, "cnn_test_report.json"))

    # 可视化
    visualizer = TrafficVisualizer(save_dir=report_dir)
    visualizer.plot_training_history(history)

    # 绘制混淆矩阵
    for layer in ["layer_a", "layer_b"]:
        if layer in test_metrics and not test_metrics[layer].get("skipped"):
            cm = np.array(test_metrics[layer]["confusion_matrix"])
            class_names = [str(i) for i in range(cm.shape[0])]
            visualizer.plot_confusion_matrix(cm, class_names, layer)

    # 导出ONNX
    if config.get("output", {}).get("export_onnx", True):
        try:
            from models.export_onnx import export_to_onnx
            onnx_path = os.path.join(save_dir, "model.onnx")
            model_cfg = config.get("model", {}).copy()
            model_cfg["flowstats_dim"] = dataloaders["feature_dim"]
            export_to_onnx(model, {"model": model_cfg}, onnx_path)
        except Exception as e:
            logger.warning(f"ONNX export failed: {e}")

    return {"model": model, "history": history, "metrics": test_metrics}


def main():
    parser = argparse.ArgumentParser(description="加密流量分类系统")
    parser.add_argument("--config", type=str, default="configs/default_config.yaml",
                       help="配置文件路径")
    parser.add_argument("--dataset", type=str, default=None,
                       choices=["synthetic", "cicIDS2017", "iscx_vpn", "pcap"],
                       help="数据集名称 (默认使用配置文件中的设置)")
    parser.add_argument("--data_dir", type=str, default=None,
                       help="数据集目录")
    parser.add_argument("--mode", type=str, default="all",
                       choices=["lgbm", "cnn", "all"],
                       help="运行模式: lgbm/cnn/all")
    parser.add_argument("--max_samples", type=int, default=0,
                       help="最大样本数 (0=不限制)")
    parser.add_argument("--epochs", type=int, default=None,
                       help="覆盖配置中的epoch数")
    parser.add_argument("--batch_size", type=int, default=None,
                       help="覆盖配置中的batch size")
    parser.add_argument("--seed", type=int, default=42,
                       help="随机种子")

    args = parser.parse_args()

    # 设置随机种子
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    # 加载配置
    config = load_config(args.config)

    # 命令行参数覆盖
    if args.epochs:
        config["training"]["epochs"] = args.epochs
    if args.batch_size:
        config["training"]["batch_size"] = args.batch_size

    # 创建输出目录
    for key in ["model_dir", "log_dir", "report_dir"]:
        dir_path = config.get("output", {}).get(key, f"outputs/{key}")
        os.makedirs(dir_path, exist_ok=True)

    logger.info("=" * 60)
    logger.info("  Encrypted Traffic Classification System")
    logger.info("=" * 60)
    logger.info(f"Config: {args.config}")
    logger.info(f"Dataset: {args.dataset or config.get('data', {}).get('dataset', 'synthetic')}")
    logger.info(f"Mode: {args.mode}")

    # 加载数据
    data = load_data(args, config)

    # 预处理
    data = preprocess_data(data, config)

    # 运行
    if args.mode in ["lgbm", "all"]:
        lgbm_results = run_lgbm(data, config)

    if args.mode in ["cnn", "all"]:
        cnn_results = run_cnn(data, config)

    logger.info("\n" + "=" * 60)
    logger.info("  All done!")
    logger.info("=" * 60)
    logger.info(f"Results saved to: {config.get('output', {}).get('report_dir', 'outputs/reports')}")
    logger.info(f"Models saved to: {config.get('output', {}).get('model_dir', 'outputs/models')}")


if __name__ == "__main__":
    main()
