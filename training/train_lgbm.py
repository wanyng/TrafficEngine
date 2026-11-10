"""
LightGBM 基线训练流程
"""

import numpy as np
import os
import logging

from models.lgbm_baseline import LGBMBaseline
from evaluation.metrics import MultiTaskEvaluator

logger = logging.getLogger(__name__)


def train_lgbm_baseline(data: dict, config: dict) -> dict:
    """
    训练LightGBM基线模型

    Args:
        data: 适配器返回的数据字典
        config: 项目配置
    Returns:
        评估结果
    """
    data_cfg = config.get("data", {})
    seed = data_cfg.get("random_seed", 42)

    flowstats = data["flowstats"]
    labels = data["labels"]
    feature_names = data.get("feature_names")

    # 划分数据: 调用方可给出预先计算的划分 (training/split.py, 如按 pcap 文件划分);
    # 否则按层A分层的流级随机划分。
    if "split" in data:
        train_idx, val_idx, test_idx = (np.asarray(data["split"][k]) for k in ("train", "val", "test"))
    else:
        from training.split import make_split
        ratio = (data_cfg.get("train_ratio", 0.7), data_cfg.get("val_ratio", 0.15))
        split, _ = make_split(labels["layer_a"], labels["layer_b"], None, None, method="stratified",
                              ratios=(ratio[0], ratio[1], 1 - ratio[0] - ratio[1]), seed=seed)
        train_idx, val_idx, test_idx = split["train"], split["val"], split["test"]

    X_train, X_val, X_test = flowstats[train_idx], flowstats[val_idx], flowstats[test_idx]
    labels_train = {k: v[train_idx] for k, v in labels.items()}
    labels_val = {k: v[val_idx] for k, v in labels.items()}
    labels_test = {k: v[test_idx] for k, v in labels.items()}

    logger.info(f"LightGBM train/val/test: {len(train_idx)}/{len(val_idx)}/{len(test_idx)}")

    # 训练
    model = LGBMBaseline(config)
    model.train(X_train, labels_train, X_val, labels_val, feature_names)

    # 测试集评估
    logger.info("Evaluating LightGBM on test set...")
    test_results = model.predict(X_test)
    predictions = {k: v["predictions"] for k, v in test_results.items()}

    evaluator = MultiTaskEvaluator()
    metrics = evaluator.evaluate(predictions, labels_test)
    evaluator.print_summary(metrics)

    # 保存
    save_dir = config.get("output", {}).get("model_dir", "outputs/models")
    lgbm_dir = os.path.join(save_dir, "lgbm")
    model.save(lgbm_dir)

    # 特征重要性
    for layer in ["layer_a", "layer_b"]:
        importance = model.get_feature_importance(layer)
        if importance:
            logger.info(f"\nTop 10 features for {layer}:")
            for name, imp in zip(importance["feature_names"][:10],
                                importance["importance"][:10]):
                logger.info(f"  {name}: {imp:.4f}")

    # 保存评估报告
    report_dir = config.get("output", {}).get("report_dir", "outputs/reports")
    evaluator.save_report(metrics, os.path.join(report_dir, "lgbm_test_report.json"))

    return {
        "model": model,
        "metrics": metrics,
        "feature_importance": model.get_feature_importance("layer_a"),
        "split": {"train": train_idx, "val": val_idx, "test": test_idx},
    }
