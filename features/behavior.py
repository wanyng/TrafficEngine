"""
行为特征提取
"""

import numpy as np
from scipy import signal


def _safe_div(a, b, default=0.0):
    return a / b if b != 0 else default


def _autocorrelation_peak(series: np.ndarray) -> float:
    """计算自相关主峰位置（检测周期性）"""
    if len(series) < 4:
        return 0.0
    series = series - series.mean()
    if series.std() < 1e-10:
        return 0.0
    autocorr = np.correlate(series, series, mode='full')
    autocorr = autocorr[len(autocorr) // 2:]
    autocorr = autocorr / (autocorr[0] + 1e-10)
    peaks, properties = signal.find_peaks(autocorr, height=0.1)
    if len(peaks) > 0:
        return float(autocorr[peaks[0]])
    return 0.0


def _spectral_entropy(series: np.ndarray) -> float:
    """频谱熵: 衡量频率分布的均匀性"""
    if len(series) < 4:
        return 0.0
    f, psd = signal.welch(series, nperseg=min(len(series), 256))
    psd = psd / (psd.sum() + 1e-10)
    psd = psd[psd > 0]
    return float(-np.sum(psd * np.log2(psd + 1e-10)))


class BehaviorFeatureExtractor:
    """多尺度行为特征提取器"""

    def __init__(self, window_sec: list = [10.0, 30.0, 120.0]):
        # 多尺度窗口提取，防止长周期 Beacon 被单一切片截断
        self.window_sec = window_sec

    def extract(self, pkt_sizes: np.ndarray, directions: np.ndarray,
                timestamps: np.ndarray) -> np.ndarray:
        """
        从包级序列提取行为特征
        """
        features = []

        # 包间隔
        if len(timestamps) > 1:
            ipts = np.diff(timestamps)
            ipts = ipts[ipts >= 0]  # 过滤异常
        else:
            ipts = np.array([0.0])

        # === 1. 周期性/心跳特征 (8维) ===
        features.extend(self._periodicity_features(ipts))

        # === 2. 小包模式特征 (6维) ===
        features.extend(self._small_packet_features(pkt_sizes))

        # === 3. 上下行结构特征 (6维) ===
        features.extend(self._direction_features(pkt_sizes, directions))

        # === 4. 突发性特征 (6维) ===
        features.extend(self._burst_features(pkt_sizes, timestamps))

        # === 5. 会话状态特征 (4维) ===
        features.extend(self._session_features(timestamps))

        return np.array(features, dtype=np.float32)

    def _periodicity_features(self, ipts: np.ndarray) -> list:
        """周期性/心跳特征"""
        if len(ipts) == 0:
            return [0.0] * 8

        mean_ipt = float(np.mean(ipts))
        std_ipt = float(np.std(ipts))
        cv = _safe_div(std_ipt, mean_ipt)  # 变异系数, 越小越规律
        mad = float(np.median(np.abs(ipts - np.median(ipts))))
        autocorr = _autocorrelation_peak(ipts)
        entropy = _spectral_entropy(ipts)
        # 主周期估计
        if len(ipts) >= 4:
            autocorr_full = np.correlate(ipts - ipts.mean(), ipts - ipts.mean(), mode='full')
            autocorr_half = autocorr_full[len(autocorr_full) // 2:]
            peaks, _ = signal.find_peaks(autocorr_half)
            dominant_period = float(peaks[0]) * mean_ipt if len(peaks) > 0 else 0.0
        else:
            dominant_period = 0.0
        # 规律性评分: 1 - CV (裁剪到[0,1])
        regularity = max(0.0, min(1.0, 1.0 - cv))

        return [cv, mad, autocorr, entropy, dominant_period, regularity, mean_ipt, std_ipt]

    def _small_packet_features(self, pkt_sizes: np.ndarray) -> list:
        """小包模式特征"""
        if len(pkt_sizes) == 0:
            return [0.0] * 6

        small_mask = pkt_sizes <= 200
        small_ratio = float(small_mask.mean())

        # 最长连续小包数
        max_consec = 0
        current = 0
        for is_small in small_mask:
            if is_small:
                current += 1
                max_consec = max(max_consec, current)
            else:
                current = 0

        small_sizes = pkt_sizes[small_mask]
        small_std = float(np.std(small_sizes)) if len(small_sizes) > 1 else 0.0
        tiny_ratio = float((pkt_sizes <= 100).mean())
        large_ratio = float((pkt_sizes >= 1000).mean())

        # 大小包交替率
        if len(pkt_sizes) > 1:
            transitions = np.sum(np.abs(np.diff(small_mask.astype(int))))
            transition_rate = _safe_div(float(transitions), len(pkt_sizes) - 1)
        else:
            transition_rate = 0.0

        return [small_ratio, float(max_consec), small_std,
                tiny_ratio, large_ratio, transition_rate]

    def _direction_features(self, pkt_sizes: np.ndarray,
                            directions: np.ndarray) -> list:
        """上下行结构特征"""
        if len(directions) == 0:
            return [0.0] * 6

        fwd_mask = directions > 0
        bwd_mask = directions < 0
        n_fwd = float(fwd_mask.sum())
        n_bwd = float(bwd_mask.sum())
        pkt_ratio = _safe_div(n_fwd, n_bwd)

        bytes_fwd = float(pkt_sizes[fwd_mask].sum()) if fwd_mask.any() else 0.0
        bytes_bwd = float(pkt_sizes[bwd_mask].sum()) if bwd_mask.any() else 0.0
        byte_ratio = _safe_div(bytes_fwd, bytes_bwd)

        # 方向熵
        p_fwd = _safe_div(n_fwd, n_fwd + n_bwd)
        p_bwd = 1.0 - p_fwd
        dir_entropy = 0.0
        if 0 < p_fwd < 1:
            dir_entropy = -(p_fwd * np.log2(p_fwd) + p_bwd * np.log2(p_bwd))

        # 上行突发: 连续上行包的字节占总上行的比例
        burst_up = 0.0
        if fwd_mask.any() and bytes_fwd > 0:
            max_burst = 0
            current_burst = 0
            for i, d in enumerate(directions):
                if d > 0:
                    current_burst += pkt_sizes[i]
                    max_burst = max(max_burst, current_burst)
                else:
                    current_burst = 0
            burst_up = _safe_div(max_burst, bytes_fwd)

        # 最长单方向连续
        max_same = 0
        current = 1
        for i in range(1, len(directions)):
            if directions[i] == directions[i - 1]:
                current += 1
                max_same = max(max_same, current)
            else:
                current = 1

        # 方向切换率
        if len(directions) > 1:
            changes = np.sum(np.diff(directions) != 0)
            change_rate = _safe_div(float(changes), len(directions) - 1)
        else:
            change_rate = 0.0

        return [pkt_ratio, byte_ratio, dir_entropy,
                burst_up, float(max_same), change_rate]

    def _burst_features(self, pkt_sizes: np.ndarray,
                        timestamps: np.ndarray) -> list:
        """突发性特征"""
        if len(timestamps) < 2:
            return [0.0] * 6

        ipts = np.diff(timestamps)
        # 定义burst: 连续多个包间隔 < 0.1秒
        burst_threshold = 0.1
        bursts = []
        current_burst_bytes = float(pkt_sizes[0])
        current_burst_pkts = 1
        current_burst_start = 0

        for i, ipt in enumerate(ipts):
            if ipt < burst_threshold:
                current_burst_bytes += float(pkt_sizes[i + 1])
                current_burst_pkts += 1
            else:
                if current_burst_pkts >= 3:
                    duration = float(timestamps[i] - timestamps[current_burst_start])
                    bursts.append({
                        "bytes": current_burst_bytes,
                        "pkts": current_burst_pkts,
                        "duration": max(duration, 1e-6),
                    })
                current_burst_bytes = float(pkt_sizes[i + 1]) if i + 1 < len(pkt_sizes) else 0
                current_burst_pkts = 1
                current_burst_start = i + 1

        n_bursts = len(bursts)
        if n_bursts == 0:
            return [0.0] * 6

        avg_duration = np.mean([b["duration"] for b in bursts])
        avg_bytes = np.mean([b["bytes"] for b in bursts])
        max_bytes = np.max([b["bytes"] for b in bursts])
        avg_pkts = np.mean([b["pkts"] for b in bursts])

        # 峰均比
        total_bytes = float(pkt_sizes.sum())
        peak_avg = _safe_div(max_bytes, _safe_div(total_bytes, n_bursts))

        return [float(n_bursts), float(avg_duration), float(avg_bytes),
                float(max_bytes), float(avg_pkts), float(peak_avg)]

    def _session_features(self, timestamps: np.ndarray) -> list:
        """会话状态特征"""
        if len(timestamps) < 2:
            return [0.0] * 4

        duration = float(timestamps[-1] - timestamps[0])
        ipts = np.diff(timestamps)

        # 段数（以较长空闲为分界）
        idle_threshold = max(np.median(ipts) * 5, 1.0)
        n_segments = int(np.sum(ipts > idle_threshold)) + 1

        # 状态转移次数（活跃↔空闲）
        is_active = ipts <= idle_threshold
        if len(is_active) > 1:
            transitions = int(np.sum(np.diff(is_active.astype(int)) != 0))
        else:
            transitions = 0

        # 最长空闲
        max_idle = float(np.max(ipts)) if len(ipts) > 0 else 0.0

        # 活跃比例
        active_time = float(ipts[ipts <= idle_threshold].sum())
        active_ratio = _safe_div(active_time, duration)

        return [float(n_segments), float(transitions), max_idle, active_ratio]

    def get_feature_dim(self) -> int:
        return 30

    def get_feature_names(self) -> list:
        return [
            "ipt_cv", "ipt_mad", "autocorr_peak", "spectral_entropy",
            "dominant_period", "regularity_score", "mean_ipt", "std_ipt",
            "small_pkt_ratio", "max_consec_small", "small_pkt_std",
            "tiny_pkt_ratio", "large_pkt_ratio", "size_transition_rate",
            "pkt_direction_ratio", "byte_direction_ratio", "direction_entropy",
            "burst_up_ratio", "max_same_direction", "direction_change_rate",
            "n_bursts", "avg_burst_duration", "avg_burst_bytes",
            "max_burst_bytes", "avg_burst_pkts", "peak_avg_ratio",
            "n_segments", "state_transitions", "max_idle", "active_ratio",
        ]

    @staticmethod
    def generate_synthetic(n_samples: int) -> np.ndarray:
        """生成合成行为特征用于测试"""
        return np.random.randn(n_samples, 30).astype(np.float32)
