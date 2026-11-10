"""
LightGBM 强基线模型 (双任务: 层A 工具/家族 + 层B 行为/阶段)
为每层分别训练一个LightGBM分类器
"""

import numpy as np
import lightgbm as lgb
import joblib
import os
import logging
from sklearn.metrics import f1_score, accuracy_score

logger = logging.getLogger(__name__)


class LGBMBaseline:
    """LightGBM 多任务基线"""

    def __init__(self, config: dict):
        lgbm_cfg = config.get("lgbm", {})
        self.common_params = {
            "objective": lgbm_cfg.get("objective", "multiclass"),
            "boosting_type": lgbm_cfg.get("boosting_type", "gbdt"),
            "num_leaves": lgbm_cfg.get("num_leaves", 63),
            "learning_rate": lgbm_cfg.get("learning_rate", 0.05),
            "feature_fraction": lgbm_cfg.get("feature_fraction", 0.8),
            "bagging_fraction": lgbm_cfg.get("bagging_fraction", 0.8),
            "bagging_freq": lgbm_cfg.get("bagging_freq", 5),
            "verbose": lgbm_cfg.get("verbose", -1),
            "n_jobs": 1,
            "max_bin": 63,
        }
        self.num_boost_round = lgbm_cfg.get("num_boost_round", 1000)
        self.early_stopping_rounds = lgbm_cfg.get("early_stopping_rounds", 50)
        self.models = {}

        # 每层类数固定取自 schema, 不从数据推导 (否则输出维度随数据漂移,
        # 破坏与 C++ 后端/schema 的类数契约, 且无法预测训练集中缺席的类)。
        # 优先级: config["num_classes"] > config["lgbm"]["num_classes"] > schema 文件。
        self.num_classes = self._resolve_num_classes(config, lgbm_cfg)

    @staticmethod
    def _resolve_num_classes(config: dict, lgbm_cfg: dict) -> dict:
        nc = config.get("num_classes") or lgbm_cfg.get("num_classes")
        if nc:
            return {"layer_a": int(nc.get("layer_a") or nc.get("a")),
                    "layer_b": int(nc.get("layer_b") or nc.get("b"))}
        # 回退: 直接读 schema 文件
        schema_path = config.get("data", {}).get(
            "schema_path", "configs/label_schema.yaml")
        try:
            import yaml
            with open(schema_path, "r", encoding="utf-8") as f:
                schema = yaml.safe_load(f)
            return {"layer_a": int(schema["layer_a"]["num_classes"]),
                    "layer_b": int(schema["layer_b"]["num_classes"])}
        except Exception as e:
            logger.warning(f"无法从 schema 读取类数 ({e}); 将回退为数据推导(不推荐)")
            return {}

    def train(self, X_train: np.ndarray, labels_train: dict,
              X_val: np.ndarray, labels_val: dict,
              feature_names: list = None):
        """
        分别训练双层的LightGBM模型 (层A: 工具/家族, 层B: 行为/阶段)

        Args:
            X_train: (N, D) 特征矩阵
            labels_train: {"layer_a": ..., "layer_b": ...}
            X_val: 验证集特征
            labels_val: 验证集标签
            feature_names: 特征名列表
        """
        for layer_name in ["layer_a", "layer_b"]:
            y_train = labels_train[layer_name]
            y_val = labels_val[layer_name]

            # 类数固定取自 schema; 数据推导仅作回退。
            data_max = int(max(y_train.max(), y_val.max())) + 1
            schema_nc = self.num_classes.get(layer_name)
            if schema_nc:
                if data_max > schema_nc:
                    raise ValueError(
                        f"{layer_name}: 数据标签最大值 {data_max-1} 超出 schema "
                        f"类数 {schema_nc}; schema 与数据不一致, 拒绝训练。")
                num_class = schema_nc
                missing = sorted(set(range(num_class)) - set(np.unique(y_train)))
                if missing:
                    logger.warning(
                        f"{layer_name}: schema {num_class} 类, 但训练集缺失类 "
                        f"{missing} (无样本 -> 死列, 永不预测; 待重训补数据激活)。")
            else:
                num_class = data_max  # 回退路径(已告警)

            # 跳过只有一个类别的层
            if num_class <= 1:
                logger.info(f"Skipping {layer_name}: only 1 class")
                continue

            logger.info(f"Training LightGBM for {layer_name} ({num_class} classes)...")

            params = {
                **self.common_params,
                "num_class": num_class,
                "metric": "multi_logloss",
            }

            # 类别平衡权重
            class_counts = np.bincount(y_train, minlength=num_class).astype(float)
            class_counts = np.maximum(class_counts, 1)
            sample_weight = 1.0 / class_counts[y_train]
            sample_weight = sample_weight / sample_weight.mean()

            dtrain = lgb.Dataset(
                X_train, label=y_train, weight=sample_weight,
                feature_name=feature_names if feature_names else "auto",
            )
            dval = lgb.Dataset(X_val, label=y_val, reference=dtrain)

            model = lgb.train(
                params, dtrain,
                num_boost_round=self.num_boost_round,
                valid_sets=[dval],
                callbacks=[
                    lgb.early_stopping(self.early_stopping_rounds),
                    lgb.log_evaluation(100),
                ],
            )

            self.models[layer_name] = model

            # 验证集评估
            pred_proba = model.predict(X_val)
            pred = np.argmax(pred_proba, axis=1)
            acc = accuracy_score(y_val, pred)
            f1 = f1_score(y_val, pred, average="macro", zero_division=0)
            logger.info(f"  {layer_name}: accuracy={acc:.4f}, macro_f1={f1:.4f}")

    def predict(self, X: np.ndarray) -> dict:
        """预测双层标签"""
        results = {}
        for layer_name, model in self.models.items():
            proba = model.predict(X)
            pred = np.argmax(proba, axis=1)
            results[layer_name] = {
                "predictions": pred,
                "probabilities": proba,
            }
        return results

    def get_feature_importance(self, layer_name: str = "layer_a",
                               importance_type: str = "gain") -> dict:
        """获取特征重要性"""
        if layer_name not in self.models:
            return {}
        model = self.models[layer_name]
        importance = model.feature_importance(importance_type=importance_type)
        names = model.feature_name()
        sorted_idx = np.argsort(importance)[::-1]
        return {
            "feature_names": [names[i] for i in sorted_idx],
            "importance": importance[sorted_idx].tolist(),
        }

    def save(self, save_dir: str):
        """保存模型"""
        os.makedirs(save_dir, exist_ok=True)
        for layer_name, model in self.models.items():
            path = os.path.join(save_dir, f"lgbm_{layer_name}.txt")
            model.save_model(path)
            logger.info(f"Saved {layer_name} model to {path}")

    def load(self, save_dir: str):
        """加载模型"""
        for layer_name in ["layer_a", "layer_b"]:
            path = os.path.join(save_dir, f"lgbm_{layer_name}.txt")
            if os.path.exists(path):
                self.models[layer_name] = lgb.Booster(model_file=path)
                logger.info(f"Loaded {layer_name} model from {path}")
