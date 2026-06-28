"""
流量特征数据增强
"""

import numpy as np


class TrafficAugmentor:
    """流量特征层面的数据增强"""

    def __init__(self, time_jitter: float = 0.1, size_perturb: float = 0.05,
                 packet_drop_rate: float = 0.1, flow_truncation_rate: float = 0.3,
                 enabled: bool = True):
        self.time_jitter = time_jitter
        self.size_perturb = size_perturb
        self.packet_drop_rate = packet_drop_rate
        self.flow_truncation_rate = flow_truncation_rate
        self.enabled = enabled

    def augment_pstats(self, pstats: np.ndarray) -> np.ndarray:
        """
        对PSTATS进行增强
        Args:
            pstats: shape (seq_len, 3), 列: [size, direction, ipt]
        """
        if not self.enabled:
            return pstats

        result = pstats.copy()
        # 找到非零行（实际有包的位置）
        nonzero = np.any(result != 0, axis=1)

        if not nonzero.any():
            return result

        # 随机选择一种增强
        aug_type = np.random.randint(0, 5)

        if aug_type == 0:
            result = self._time_jitter_aug(result, nonzero)
        elif aug_type == 1:
            result = self._size_perturb_aug(result, nonzero)
        elif aug_type == 2:
            result = self._packet_drop_aug(result, nonzero)
        elif aug_type == 3:
            result = self._flow_truncation_pstats_aug(result, nonzero)
        else:
            # 不增强
            pass

        return result

    def augment_flowstats(self, flowstats: np.ndarray) -> np.ndarray:
        """
        对FLOWSTATS进行增强, 模拟阶段1部分流统计条件

        两阶段检测中, 阶段1仅有前30包的统计量, 与全流统计存在差异。
        通过对部分特征添加噪声/衰减, 使模型学会在信息不完整时也能合理预测。

        Args:
            flowstats: shape (D,) 单条流的统计特征向量
        Returns:
            增强后的特征向量
        """
        if not self.enabled:
            return flowstats

        if np.random.random() > self.flow_truncation_rate:
            return flowstats

        result = flowstats.copy()

        # 策略1: 随机衰减部分统计特征 (模拟不完整的累积统计)
        # 选择约50%的特征维度进行扰动
        n_features = len(result)
        perturb_mask = np.random.random(n_features) < 0.5

        # 对选中的特征施加衰减因子 (0.5~1.0), 模拟统计量未充分收敛
        decay = np.random.uniform(0.5, 1.0, n_features)
        result[perturb_mask] *= decay[perturb_mask]

        # 策略2: 对方差/标准差类特征额外添加噪声 (部分流的方差估计不稳定)
        noise = np.random.normal(0, 0.05, n_features)
        result[perturb_mask] += noise[perturb_mask]

        return result

    def _time_jitter_aug(self, pstats: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """包间隔时间抖动"""
        noise = np.random.normal(0, self.time_jitter, mask.sum())
        pstats[mask, 2] *= (1 + noise)
        pstats[:, 2] = np.clip(pstats[:, 2], 0, 15.0)
        return pstats

    def _size_perturb_aug(self, pstats: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """包大小扰动"""
        noise = np.random.normal(0, self.size_perturb, mask.sum())
        pstats[mask, 0] *= (1 + noise)
        pstats[:, 0] = np.clip(pstats[:, 0], 0, 1460)
        return pstats

    def _packet_drop_aug(self, pstats: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """随机丢包"""
        n_active = mask.sum()
        keep = np.random.random(n_active) > self.packet_drop_rate
        active_rows = pstats[mask]
        kept_rows = active_rows[keep]
        result = np.zeros_like(pstats)
        result[:len(kept_rows)] = kept_rows
        return result

    def _flow_truncation_pstats_aug(self, pstats: np.ndarray,
                                     mask: np.ndarray) -> np.ndarray:
        """
        流截断增强: 从末尾截断包序列, 模拟短流/不完整捕获

        与 packet_drop 的区别:
        - packet_drop: 随机丢弃中间的包 (模拟网络丢包)
        - flow_truncation: 从末尾截断 (模拟流尚未结束就触发检测, 或抓包不完整)

        这对两阶段检测很重要: 阶段1触发时, 有些流可能刚好30个包,
        但也有些流的前30个包中有大量是padding(短流), 模型需要处理这种情况。
        """
        n_active = int(mask.sum())
        if n_active <= 3:
            return pstats

        # 保留 30%~80% 的包 (从头部保留, 截断尾部)
        keep_ratio = np.random.uniform(0.3, 0.8)
        n_keep = max(3, int(n_active * keep_ratio))

        result = np.zeros_like(pstats)
        result[:n_keep] = pstats[:n_keep]
        return result
