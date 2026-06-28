"""
FLOWSTATS流级统计特征提取
"""

import numpy as np
from sklearn.preprocessing import RobustScaler


class FLOWSTATSExtractor:
    # 与CIC-IDS2017等数据集的列名对应
    STANDARD_FEATURES = [
        "flow_duration",
        "total_fwd_packets", "total_bwd_packets",
        "total_length_fwd_packets", "total_length_bwd_packets",
        "fwd_packet_length_max", "fwd_packet_length_min",
        "fwd_packet_length_mean", "fwd_packet_length_std",
        "bwd_packet_length_max", "bwd_packet_length_min",
        "bwd_packet_length_mean", "bwd_packet_length_std",
        "flow_bytes_per_sec", "flow_packets_per_sec",
        "flow_iat_mean", "flow_iat_std", "flow_iat_max", "flow_iat_min",
        "fwd_iat_total", "fwd_iat_mean", "fwd_iat_std", "fwd_iat_max", "fwd_iat_min",
        "bwd_iat_total", "bwd_iat_mean", "bwd_iat_std", "bwd_iat_max", "bwd_iat_min",
        "fwd_psh_flags", "bwd_psh_flags",
        "fwd_urg_flags", "bwd_urg_flags",
        "fwd_header_length", "bwd_header_length",
        "fwd_packets_per_sec", "bwd_packets_per_sec",
        "min_packet_length", "max_packet_length",
        "packet_length_mean", "packet_length_std", "packet_length_variance",
        "fin_flag_count", "syn_flag_count", "rst_flag_count",
        "psh_flag_count", "ack_flag_count", "urg_flag_count",
        "cwe_flag_count", "ece_flag_count",
        "down_up_ratio",
        "average_packet_size",
        "avg_fwd_segment_size", "avg_bwd_segment_size",
        "fwd_avg_bytes_per_bulk", "fwd_avg_packets_per_bulk", "fwd_avg_bulk_rate",
        "bwd_avg_bytes_per_bulk", "bwd_avg_packets_per_bulk", "bwd_avg_bulk_rate",
        "subflow_fwd_packets", "subflow_fwd_bytes",
        "subflow_bwd_packets", "subflow_bwd_bytes",
        "init_win_bytes_fwd", "init_win_bytes_bwd",
        "act_data_pkt_fwd", "min_seg_size_forward",
        "active_mean", "active_std", "active_max", "active_min",
        "idle_mean", "idle_std", "idle_max", "idle_min",
    ]

    def __init__(self, clip_quantile: float = 0.99, use_robust_scaling: bool = True):
        self.clip_quantile = clip_quantile
        self.use_robust_scaling = use_robust_scaling
        self.scaler = None
        self.feature_names = None

    def fit(self, X: np.ndarray, feature_names: list = None):
        self.feature_names = feature_names
        if self.use_robust_scaling:
            self.scaler = RobustScaler(quantile_range=(5.0, 95.0))
            X_clipped = self._clip(X)
            self.scaler.fit(X_clipped)
        return self

    def transform(self, X: np.ndarray) -> np.ndarray:
        X = self._clean(X)
        X = self._clip(X)
        if self.scaler is not None:
            X = self.scaler.transform(X)
        return X.astype(np.float32)

    def fit_transform(self, X: np.ndarray, feature_names: list = None) -> np.ndarray:
        self.fit(X, feature_names)
        return self.transform(X)

    def _clean(self, X: np.ndarray) -> np.ndarray:
        X = np.where(np.isinf(X), 0, X)
        X = np.where(np.isnan(X), 0, X)
        return X

    def _clip(self, X: np.ndarray) -> np.ndarray:
        if self.clip_quantile < 1.0:
            upper = np.quantile(X, self.clip_quantile, axis=0)
            lower = np.quantile(X, 1.0 - self.clip_quantile, axis=0)
            X = np.clip(X, lower, upper)
        return X

    def get_feature_dim(self) -> int:
        if self.feature_names:
            return len(self.feature_names)
        return len(self.STANDARD_FEATURES)

    @staticmethod
    def generate_synthetic(n_samples: int, n_features: int = 76) -> np.ndarray:
        return np.random.randn(n_samples, n_features).astype(np.float32)
