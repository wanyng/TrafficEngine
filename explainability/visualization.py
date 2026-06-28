"""
检测结果可视化
"""

import numpy as np
import os
import logging

logger = logging.getLogger(__name__)


class TrafficVisualizer:
    """检测结果可视化组件"""

    def __init__(self, save_dir: str = "outputs/figures"):
        self.save_dir = save_dir
        os.makedirs(save_dir, exist_ok=True)

    def plot_confusion_matrix(self, cm: np.ndarray, class_names: list,
                              layer_name: str, title: str = None):
        """绘制混淆矩阵"""
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(max(8, len(class_names) * 0.6),
                                        max(6, len(class_names) * 0.5)))
        im = ax.imshow(cm, interpolation="nearest", cmap="Blues")
        ax.figure.colorbar(im, ax=ax)

        ax.set(xticks=np.arange(cm.shape[1]),
               yticks=np.arange(cm.shape[0]),
               xticklabels=class_names,
               yticklabels=class_names,
               ylabel="True label",
               xlabel="Predicted label")
        plt.setp(ax.get_xticklabels(), rotation=45, ha="right", rotation_mode="anchor")

        # 标注数值
        thresh = cm.max() / 2.
        for i in range(cm.shape[0]):
            for j in range(cm.shape[1]):
                ax.text(j, i, format(cm[i, j], "d"),
                       ha="center", va="center",
                       color="white" if cm[i, j] > thresh else "black",
                       fontsize=8)

        ax.set_title(title or f"Confusion Matrix - {layer_name}")
        fig.tight_layout()

        path = os.path.join(self.save_dir, f"confusion_matrix_{layer_name}.png")
        plt.savefig(path, dpi=150)
        plt.close()
        logger.info(f"Saved confusion matrix to {path}")

    def plot_training_history(self, history: dict):
        """绘制训练曲线"""
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, axes = plt.subplots(1, 2, figsize=(14, 5))

        # Loss曲线
        axes[0].plot(history["train_loss"], label="Train Loss")
        axes[0].plot(history["val_loss"], label="Val Loss")
        axes[0].set_xlabel("Epoch")
        axes[0].set_ylabel("Loss")
        axes[0].set_title("Training & Validation Loss")
        axes[0].legend()

        # F1曲线（从val_metrics提取）
        if "val_metrics" in history:
            f1_b = [m.get("layer_b", {}).get("macro_f1", 0)
                    for m in history["val_metrics"]]
            if any(f1_b):
                axes[1].plot(f1_b, label="Layer B Macro-F1")

            f1_a = [m.get("layer_a", {}).get("macro_f1", 0)
                    for m in history["val_metrics"]]
            if any(f1_a):
                axes[1].plot(f1_a, label="Layer A Macro-F1")

            axes[1].set_xlabel("Epoch")
            axes[1].set_ylabel("Macro F1")
            axes[1].set_title("Validation Macro-F1")
            axes[1].legend()

        fig.tight_layout()
        path = os.path.join(self.save_dir, "training_history.png")
        plt.savefig(path, dpi=150)
        plt.close()
        logger.info(f"Saved training history to {path}")

    def plot_feature_importance(self, feature_names: list, importance: list,
                                top_n: int = 20, title: str = "Feature Importance"):
        """绘制特征重要性条形图"""
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        n = min(top_n, len(feature_names))
        names = feature_names[:n]
        values = importance[:n]

        fig, ax = plt.subplots(figsize=(10, max(6, n * 0.3)))
        y_pos = np.arange(n)
        ax.barh(y_pos, values, align="center")
        ax.set_yticks(y_pos)
        ax.set_yticklabels(names)
        ax.invert_yaxis()
        ax.set_xlabel("Importance")
        ax.set_title(title)
        fig.tight_layout()

        path = os.path.join(self.save_dir, "feature_importance.png")
        plt.savefig(path, dpi=150)
        plt.close()
        logger.info(f"Saved feature importance to {path}")

    def plot_shap_summary(self, shap_values, X_sample, feature_names, layer_name):
        """SHAP汇总图"""
        try:
            import shap
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt

            if isinstance(shap_values, list):
                # 多类: 对所有类取平均绝对值
                shap_avg = np.mean([np.abs(sv) for sv in shap_values], axis=0)
            else:
                shap_avg = shap_values

            shap.summary_plot(shap_avg, X_sample,
                             feature_names=feature_names,
                             show=False, max_display=20)

            path = os.path.join(self.save_dir, f"shap_summary_{layer_name}.png")
            plt.savefig(path, dpi=150, bbox_inches="tight")
            plt.close()
            logger.info(f"Saved SHAP summary to {path}")
        except Exception as e:
            logger.warning(f"Failed to plot SHAP summary: {e}")
