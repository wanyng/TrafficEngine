"""
LightGBM 基线训练流程
"""

import numpy as np
import os
import logging
from sklearn.model_selection import train_test_split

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

    # 划分数据
    train_ratio = data_cfg.get("train_ratio", 0.7)
    val_ratio = data_cfg.get("val_ratio", 0.15)

    indices = np.arange(len(flowstats))
    # 以层A (工具/家族, 核心任务) 做分层划分
    stratify = labels["layer_a"]

    # 对样本数过少的类别不做分层（避免split失败）
    min_count = np.bincount(stratify).min()
    use_stratify = stratify if min_count >= 3 else None

    train_idx, temp_idx = train_test_split(
        indices, train_size=train_ratio,
        stratify=use_stratify, random_state=seed
    )
    val_relative = val_ratio / (1 - train_ratio)
    strat_temp = stratify[temp_idx] if use_stratify is not None else None
    # 二次划分也可能因稀有类失败，做兜底
    try:
        val_idx, test_idx = train_test_split(
            temp_idx, train_size=val_relative,
            stratify=strat_temp, random_state=seed
        )
    except ValueError:
        val_idx, test_idx = train_test_split(
            temp_idx, train_size=val_relative, random_state=seed
        )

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
    }
