"""
多任务评估指标 (双任务: 层A 工具/家族 + 层B 行为/阶段)
"""

import numpy as np
from sklearn.metrics import (
    accuracy_score, f1_score, recall_score, precision_score,
    confusion_matrix, classification_report,
)
import json
import os
import logging

logger = logging.getLogger(__name__)


class MultiTaskEvaluator:
    """多任务评估器"""

    def __init__(self, label_schema: dict = None):
        self.label_schema = label_schema

    def evaluate(self, predictions: dict, targets: dict) -> dict:
        """
        计算多任务评估指标 (双任务)

        Args:
            predictions: {"layer_a": np.ndarray, "layer_b": np.ndarray}
            targets: 同上
        Returns:
            评估结果字典
        """
        results = {}

        for layer in ["layer_a", "layer_b"]:
            if layer not in predictions or layer not in targets:
                continue

            pred = np.asarray(predictions[layer])
            true = np.asarray(targets[layer])

            # 跳过只有单一类别的层
            unique_true = np.unique(true)
            if len(unique_true) <= 1:
                logger.info(f"Skipping {layer}: only {len(unique_true)} unique class(es)")
                results[layer] = {"skipped": True, "reason": "single_class"}
                continue

            layer_results = {
                "accuracy": float(accuracy_score(true, pred)),
                "macro_f1": float(f1_score(true, pred, average="macro", zero_division=0)),
                "micro_f1": float(f1_score(true, pred, average="micro", zero_division=0)),
                "macro_recall": float(recall_score(true, pred, average="macro", zero_division=0)),
                "macro_precision": float(precision_score(true, pred, average="macro", zero_division=0)),
                "weighted_f1": float(f1_score(true, pred, average="weighted", zero_division=0)),
            }

            # 每类指标
            per_class_f1 = f1_score(true, pred, average=None, zero_division=0)
            per_class_recall = recall_score(true, pred, average=None, zero_division=0)
            per_class_precision = precision_score(true, pred, average=None, zero_division=0)
            layer_results["per_class_f1"] = per_class_f1.tolist()
            layer_results["per_class_recall"] = per_class_recall.tolist()
            layer_results["per_class_precision"] = per_class_precision.tolist()

            # 混淆矩阵
            cm = confusion_matrix(true, pred)
            layer_results["confusion_matrix"] = cm.tolist()

            # 分类报告
            layer_results["classification_report"] = classification_report(
                true, pred, zero_division=0, output_dict=True
            )

            results[layer] = layer_results

        # 路径准确率（双层全对）
        all_layers = [l for l in ["layer_a", "layer_b"]
                      if l in predictions and l in targets
                      and not (isinstance(results.get(l), dict) and results[l].get("skipped"))]

        if len(all_layers) > 1:
            path_correct = np.ones(len(predictions[all_layers[0]]), dtype=bool)
            for layer in all_layers:
                path_correct &= (np.asarray(predictions[layer]) == np.asarray(targets[layer]))
            results["path_accuracy"] = float(path_correct.mean())
        else:
            results["path_accuracy"] = results.get(
                all_layers[0], {}).get("accuracy", 0.0) if all_layers else 0.0

        return results

    def print_summary(self, results: dict):
        """打印评估摘要"""
        print("\n" + "=" * 60)
        print("  Multi-Task Evaluation Summary")
        print("=" * 60)

        layer_names = {
            "layer_a": "Layer A (Tool/Family)",
            "layer_b": "Layer B (Behavior/Stage)",
        }

        for layer, display_name in layer_names.items():
            if layer not in results:
                continue
            r = results[layer]
            if r.get("skipped"):
                print(f"\n{display_name}: SKIPPED ({r.get('reason', '')})")
                continue
            print(f"\n{display_name}:")
            print(f"  Accuracy:        {r['accuracy']:.4f}")
            print(f"  Macro F1:        {r['macro_f1']:.4f}")
            print(f"  Macro Recall:    {r['macro_recall']:.4f}")
            print(f"  Macro Precision: {r['macro_precision']:.4f}")
            print(f"  Weighted F1:     {r['weighted_f1']:.4f}")

        if "path_accuracy" in results:
            print(f"\nPath Accuracy (all layers correct): {results['path_accuracy']:.4f}")
        print("=" * 60)

    def save_report(self, results: dict, save_path: str):
        """保存评估报告"""
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        with open(save_path, "w") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)
        logger.info(f"Report saved to {save_path}")
