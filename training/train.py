"""
多任务深度模型训练流程 (2026-04 重构: 3层 -> 2层)

  层A: 工具/家族 (核心任务)
  层B: 行为/阶段
"""

import os
import time
import numpy as np
import torch
import torch.nn as nn
from torch.optim.lr_scheduler import CosineAnnealingLR, StepLR
from tqdm import tqdm
import logging
import json

from models.multi_task_classifier import MultiTaskClassifier, MultiTaskLoss
from evaluation.metrics import MultiTaskEvaluator

logger = logging.getLogger(__name__)


class Trainer:
    """多任务模型训练器 (双任务: 层A + 层B)"""

    def __init__(self, config: dict, device: str = None):
        self.config = config
        self.train_cfg = config.get("training", {})
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        logger.info(f"Using device: {self.device}")

        self.evaluator = MultiTaskEvaluator()
        self.best_metric = 0.0
        self.patience_counter = 0

    def build_model(self, num_classes: dict, feature_dim: int) -> MultiTaskClassifier:
        """构建模型"""
        model_cfg = self.config.get("model", {}).copy()

        # 根据实际数据更新维度
        model_cfg["flowstats_dim"] = feature_dim
        model_cfg["num_classes_a"] = num_classes.get("a", model_cfg.get("num_classes_a", 16))
        model_cfg["num_classes_b"] = num_classes.get("b", model_cfg.get("num_classes_b", 5))

        model = MultiTaskClassifier({"model": model_cfg})
        model = model.to(self.device)

        n_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
        logger.info(f"Model parameters: {n_params:,}")
        logger.info(f"Classes: A(tool/family)={model_cfg['num_classes_a']}, "
                    f"B(behavior)={model_cfg['num_classes_b']}")

        return model

    def train(self, model: MultiTaskClassifier, dataloaders: dict) -> dict:
        """
        训练模型

        Args:
            model: 多任务分类器
            dataloaders: {"train": ..., "val": ..., "test": ..., "class_weights": ...}
        Returns:
            训练历史
        """
        train_loader = dataloaders["train"]
        val_loader = dataloaders["val"]

        # 优化器
        lr = self.train_cfg.get("learning_rate", 0.001)
        wd = self.train_cfg.get("weight_decay", 0.0001)
        optimizer = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=wd)

        # 学习率调度
        scheduler = self._build_scheduler(optimizer)

        # 损失函数
        loss_weights = self.train_cfg.get("loss_weights", {})
        class_weights = dataloaders.get("class_weights", {})
        # 移动class_weights到device
        cw_device = {k: v.to(self.device) for k, v in class_weights.items()}

        criterion = MultiTaskLoss(
            alpha=loss_weights.get("alpha", 0.6),
            beta=loss_weights.get("beta", 0.4),
            class_weights=cw_device,
            use_focal=self.train_cfg.get("use_focal_loss", True),
            focal_gamma=self.train_cfg.get("focal_gamma", 2.0),
        ).to(self.device)

        epochs = self.train_cfg.get("epochs", 100)
        es_cfg = self.train_cfg.get("early_stopping", {})
        es_patience = es_cfg.get("patience", 15) if es_cfg.get("enabled", True) else epochs

        history = {
            "train_loss": [], "val_loss": [],
            "val_metrics": [],
        }

        save_dir = self.config.get("output", {}).get("model_dir", "outputs/models")
        os.makedirs(save_dir, exist_ok=True)

        # 默认监控指标改为层A (工具/家族, 核心任务)
        monitor_key = es_cfg.get("monitor", "val_macro_f1_a")

        epoch = 0
        for epoch in range(1, epochs + 1):
            # --- 训练 ---
            train_loss = self._train_epoch(model, train_loader, criterion, optimizer)
            history["train_loss"].append(train_loss)

            # --- 验证 ---
            val_loss, val_metrics = self._validate(model, val_loader, criterion)
            history["val_loss"].append(val_loss)
            history["val_metrics"].append(val_metrics)

            # 学习率调度
            if scheduler:
                scheduler.step()

            current_lr = optimizer.param_groups[0]["lr"]

            # 解析监控指标 (默认: 层A 的 macro_f1)
            monitor_layer = "layer_a" if monitor_key.endswith("_a") else "layer_b"
            current_metric = val_metrics.get(monitor_layer, {}).get("macro_f1", 0.0)
            f1_a = val_metrics.get("layer_a", {}).get("macro_f1", 0.0)
            f1_b = val_metrics.get("layer_b", {}).get("macro_f1", 0.0)

            # 打印进度
            logger.info(
                f"Epoch {epoch}/{epochs} | "
                f"Train Loss: {train_loss:.4f} | "
                f"Val Loss: {val_loss:.4f} | "
                f"F1(A): {f1_a:.4f} | F1(B): {f1_b:.4f} | "
                f"LR: {current_lr:.6f}"
            )

            # 早停检查
            if current_metric > self.best_metric:
                self.best_metric = current_metric
                self.patience_counter = 0
                # 保存最佳模型
                best_path = os.path.join(save_dir, "best_model.pth")
                torch.save({
                    "epoch": epoch,
                    "model_state_dict": model.state_dict(),
                    "optimizer_state_dict": optimizer.state_dict(),
                    "best_metric": self.best_metric,
                    "config": self.config,
                }, best_path)
                logger.info(f"  -> New best model saved ({monitor_key}={self.best_metric:.4f})")
            else:
                self.patience_counter += 1
                if self.patience_counter >= es_patience:
                    logger.info(f"Early stopping at epoch {epoch}")
                    break

        # 保存最终模型
        final_path = os.path.join(save_dir, "final_model.pth")
        torch.save({
            "epoch": epoch,
            "model_state_dict": model.state_dict(),
            "config": self.config,
        }, final_path)

        # 保存训练历史
        history_path = os.path.join(save_dir, "training_history.json")
        serializable_history = {
            "train_loss": history["train_loss"],
            "val_loss": history["val_loss"],
            "best_epoch": epoch - self.patience_counter,
            "best_metric": self.best_metric,
            "monitor": monitor_key,
        }
        with open(history_path, "w") as f:
            json.dump(serializable_history, f, indent=2)

        return history

    def _train_epoch(self, model, loader, criterion, optimizer):
        model.train()
        total_loss = 0.0
        n_batches = 0

        for batch in tqdm(loader, desc="Training", leave=False):
            pstats = batch["pstats"].to(self.device)
            flowstats = batch["flowstats"].to(self.device)
            behavior = batch.get("behavior")
            if behavior is not None and behavior.numel() > 0:
                behavior = behavior.to(self.device)
            else:
                behavior = None
            targets = {
                "label_a": batch["label_a"].to(self.device),
                "label_b": batch["label_b"].to(self.device),
            }

            optimizer.zero_grad()
            outputs = model(pstats, flowstats, behavior)
            loss, loss_dict = criterion(outputs, targets)
            loss.backward()

            # 梯度裁剪
            nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)

            optimizer.step()
            total_loss += loss.item()
            n_batches += 1

        return total_loss / max(n_batches, 1)

    @torch.no_grad()
    def _validate(self, model, loader, criterion):
        model.eval()
        total_loss = 0.0
        n_batches = 0
        all_preds = {"layer_a": [], "layer_b": []}
        all_targets = {"layer_a": [], "layer_b": []}

        for batch in loader:
            pstats = batch["pstats"].to(self.device)
            flowstats = batch["flowstats"].to(self.device)
            behavior = batch.get("behavior")
            if behavior is not None and behavior.numel() > 0:
                behavior = behavior.to(self.device)
            else:
                behavior = None
            targets = {
                "label_a": batch["label_a"].to(self.device),
                "label_b": batch["label_b"].to(self.device),
            }

            outputs = model(pstats, flowstats, behavior)
            loss, _ = criterion(outputs, targets)
            total_loss += loss.item()
            n_batches += 1

            for layer in ["layer_a", "layer_b"]:
                logits_key = f"logits_{layer[-1]}"
                preds = outputs[logits_key].argmax(dim=-1).cpu().numpy()
                trues = targets[f"label_{layer[-1]}"].cpu().numpy()
                all_preds[layer].append(preds)
                all_targets[layer].append(trues)

        avg_loss = total_loss / max(n_batches, 1)

        # 合并预测结果
        preds = {k: np.concatenate(v) for k, v in all_preds.items()}
        targets = {k: np.concatenate(v) for k, v in all_targets.items()}

        metrics = self.evaluator.evaluate(preds, targets)
        return avg_loss, metrics

    def evaluate_on_test(self, model, test_loader) -> dict:
        """在测试集上评估"""
        logger.info("Evaluating on test set...")

        # 创建一个临时的criterion用于计算loss
        loss_weights = self.train_cfg.get("loss_weights", {})
        criterion = MultiTaskLoss(
            alpha=loss_weights.get("alpha", 0.6),
            beta=loss_weights.get("beta", 0.4),
        )
        criterion = criterion.to(self.device)

        _, metrics = self._validate(model, test_loader, criterion)
        self.evaluator.print_summary(metrics)
        return metrics

    def _build_scheduler(self, optimizer):
        sched_type = self.train_cfg.get("scheduler", "cosine")
        sched_params = self.train_cfg.get("scheduler_params", {})
        epochs = self.train_cfg.get("epochs", 100)

        if sched_type == "cosine":
            return CosineAnnealingLR(optimizer, T_max=sched_params.get("T_max", epochs))
        elif sched_type == "step":
            return StepLR(optimizer,
                          step_size=sched_params.get("step_size", 30),
                          gamma=sched_params.get("gamma", 0.1))
        return None
