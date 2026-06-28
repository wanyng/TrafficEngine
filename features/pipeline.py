"""
整合PSTATS + FLOWSTATS + 行为特征
支持两阶段检测: stage1(前30包快速预警) / stage2(流结束精确分类)
"""

import numpy as np
import json
import os
from .pstats import PSTATSExtractor
from .flowstats import FLOWSTATSExtractor
from .behavior import BehaviorFeatureExtractor


class FeaturePipeline:

    STAGE1 = "stage1"  # 前30包
    STAGE2 = "stage2"  # 流结束

    def __init__(self, config: dict):
        feat_cfg = config.get("features", {})

        self.use_pstats = feat_cfg.get("pstats", {}).get("enabled", True)
        self.use_flowstats = feat_cfg.get("flowstats", {}).get("enabled", True)
        self.use_behavior = feat_cfg.get("behavior", {}).get("enabled", True)

        if self.use_pstats:
            pstats_cfg = feat_cfg.get("pstats", {})
            self.pstats_extractor = PSTATSExtractor(
                seq_len=pstats_cfg.get("seq_len", 30),
                max_pkt_size=pstats_cfg.get("max_pkt_size", 1460.0),
                max_ipt=pstats_cfg.get("max_ipt", 15.0),
            )

        if self.use_flowstats:
            flowstats_cfg = feat_cfg.get("flowstats", {})
            self.flowstats_extractor = FLOWSTATSExtractor(
                clip_quantile=flowstats_cfg.get("clip_quantile", 0.99),
                use_robust_scaling=flowstats_cfg.get("robust_scaling", True),
            )

        if self.use_behavior:
            beh_cfg = feat_cfg.get("behavior", {})
            self.behavior_extractor = BehaviorFeatureExtractor(
                window_sec=beh_cfg.get("window_sec", 10.0),
            )

        self.pstats_stats = None
        self.is_fitted = False

        # 两阶段置信度阈值，是否跳过阶段2
        two_stage_cfg = config.get("two_stage", {})
        self.stage1_high_conf = two_stage_cfg.get("high_conf_threshold", 0.95)
        self.stage1_low_conf = two_stage_cfg.get("low_conf_threshold", 0.60)

    def fit(self, flowstats_data: np.ndarray = None,
            feature_names: list = None):
        # 拟合预处理参数
        if self.use_flowstats and flowstats_data is not None:
            self.flowstats_extractor.fit(flowstats_data, feature_names)
        self.is_fitted = True

    def transform_flowstats(self, flowstats_data: np.ndarray) -> np.ndarray:
        if not self.use_flowstats:
            return flowstats_data
        return self.flowstats_extractor.transform(flowstats_data)

    def transform_pstats(self, pstats_data: np.ndarray) -> np.ndarray:
        if not self.use_pstats:
            return pstats_data
        normalized, self.pstats_stats = self.pstats_extractor.normalize(
            pstats_data, self.pstats_stats
        )
        return normalized

    def get_feature_dims(self) -> dict:
        dims = {}
        if self.use_pstats:
            dims["pstats"] = (self.pstats_extractor.seq_len, 3)
        if self.use_flowstats:
            dims["flowstats"] = self.flowstats_extractor.get_feature_dim()
        if self.use_behavior:
            dims["behavior"] = self.behavior_extractor.get_feature_dim()
        return dims

    def save(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        state = {
            "use_pstats": self.use_pstats,
            "use_flowstats": self.use_flowstats,
            "use_behavior": self.use_behavior,
            "pstats_stats": self.pstats_stats,
            "is_fitted": self.is_fitted,
            "stage1_high_conf": self.stage1_high_conf,
            "stage1_low_conf": self.stage1_low_conf,
        }
        if self.use_flowstats and self.flowstats_extractor.scaler is not None:
            state["flowstats_center"] = self.flowstats_extractor.scaler.center_.tolist()
            state["flowstats_scale"] = self.flowstats_extractor.scaler.scale_.tolist()
        with open(path, "w") as f:
            json.dump(state, f, indent=2)

    def load(self, path: str):
        with open(path, "r") as f:
            state = json.load(f)
        self.pstats_stats = state.get("pstats_stats")
        self.is_fitted = state.get("is_fitted", False)
        if "flowstats_center" in state and self.use_flowstats:
            from sklearn.preprocessing import RobustScaler
            if self.flowstats_extractor.scaler is None:
                self.flowstats_extractor.scaler = RobustScaler(quantile_range=(5.0, 95.0))
            self.flowstats_extractor.scaler.center_ = np.array(state["flowstats_center"])
            self.flowstats_extractor.scaler.scale_ = np.array(state["flowstats_scale"])
        self.stage1_high_conf = state.get("stage1_high_conf", 0.95)
        self.stage1_low_conf = state.get("stage1_low_conf", 0.60)

    def needs_stage2(self, stage1_label_a: int, stage1_conf_a: float,
                     normal_class_id: int = 16) -> bool:
        """
        - 高置信度正常流量，跳过阶段2
        - 任何疑似恶意工具，阶段2确认
        - 低置信度，阶段2
        """
        # 疑似恶意工具
        if stage1_label_a != normal_class_id:
            return True

        # 高置信度正常
        if stage1_conf_a >= self.stage1_high_conf:
            return False

        # 低置信度
        if stage1_conf_a < self.stage1_low_conf:
            return True

        # 中等置信度正常
        return True

    def format_two_stage_result(self, flow_id: str,
                                stage1_result: dict,
                                stage2_result: dict = None) -> dict:
        """
        整合两阶段检测结果

        Args:
            flow_id: 流标识
            stage1_result: {"label_a": int, "conf_a": float}
            stage2_result: {"label_a": int, "label_b": int,
                           "conf_a": float, "conf_b": float}
        """
        output = {
            "flow_id": flow_id,
            "stage1": {
                "label_a": stage1_result["label_a"],
                "conf_a": float(stage1_result["conf_a"]),
                "status": "preliminary",
            },
        }

        if stage2_result is not None:
            consistent = (stage1_result["label_a"] == stage2_result["label_a"])
            output["stage2"] = {
                "label_a": stage2_result["label_a"],
                "label_b": stage2_result["label_b"],
                "conf_a": float(stage2_result["conf_a"]),
                "conf_b": float(stage2_result["conf_b"]),
                "status": "confirmed",
                "stage1_consistent": consistent,
            }

            output["final_label_a"] = stage2_result["label_a"]
            output["final_label_b"] = stage2_result["label_b"]
            output["final_conf_a"] = float(stage2_result["conf_a"])
            output["final_conf_b"] = float(stage2_result["conf_b"])
        else:
            output["stage2"] = {"status": "skipped"}
            output["final_label_a"] = stage1_result["label_a"]
            output["final_conf_a"] = float(stage1_result["conf_a"])

        return output
