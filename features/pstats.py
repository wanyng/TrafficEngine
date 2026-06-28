"""
PSTATS: 每条流前N个包的 (packet_size, direction, inter_packet_time) 序列
"""

import numpy as np


class PSTATSExtractor:
    def __init__(self, seq_len: int = 30, max_pkt_size: float = 1460.0,
                 max_ipt: float = 15.0):
        self.seq_len = seq_len
        self.max_pkt_size = max_pkt_size
        self.max_ipt = max_ipt

    def extract_from_packets(self, packets: list[dict]) -> np.ndarray:
        pstats = np.zeros((self.seq_len, 3), dtype=np.float32)
        n = min(len(packets), self.seq_len)

        for i in range(n):
            pkt = packets[i]
            pstats[i, 0] = min(pkt["size"], self.max_pkt_size)
            pstats[i, 1] = float(pkt["direction"])
            pstats[i, 2] = min(abs(pkt.get("ipt", 0.0)), self.max_ipt)

        return pstats

    def normalize(self, pstats: np.ndarray, fit_stats: dict = None) -> tuple:
        """
        Z-score标准化 size 和 ipt
        """
        single = pstats.ndim == 2
        if single:
            pstats = pstats[np.newaxis, :]

        result = pstats.copy()
        stats = {}

        for col, name in [(0, "size"), (2, "ipt")]:
            if fit_stats:
                mean = fit_stats[f"{name}_mean"]
                std = fit_stats[f"{name}_std"]
            else:
                mask = pstats[:, :, col] != 0
                vals = pstats[:, :, col][mask]
                mean = vals.mean() if len(vals) > 0 else 0.0
                std = vals.std() if len(vals) > 0 else 1.0
                std = max(std, 1e-8)

            stats[f"{name}_mean"] = float(mean)
            stats[f"{name}_std"] = float(std)
            result[:, :, col] = (result[:, :, col] - mean) / std
            # padding重置0
            result[:, :, col] *= (pstats[:, :, col] != 0).astype(np.float32)

        if single:
            result = result[0]

        return result, stats

    def from_flow_features(self, fwd_pkt_sizes: list, bwd_pkt_sizes: list,
                           fwd_ipts: list, bwd_ipts: list) -> np.ndarray:
        """
        简化版替代，交替放置fwd/bwd包
        """
        packets = []
        fi, bi = 0, 0
        while fi < len(fwd_pkt_sizes) or bi < len(bwd_pkt_sizes):
            if fi < len(fwd_pkt_sizes):
                packets.append({
                    "size": fwd_pkt_sizes[fi],
                    "direction": 1,
                    "ipt": fwd_ipts[fi] if fi < len(fwd_ipts) else 0.0,
                })
                fi += 1
            if bi < len(bwd_pkt_sizes):
                packets.append({
                    "size": bwd_pkt_sizes[bi],
                    "direction": -1,
                    "ipt": bwd_ipts[bi] if bi < len(bwd_ipts) else 0.0,
                })
                bi += 1

        return self.extract_from_packets(packets)

    @staticmethod
    def generate_synthetic(n_samples: int, seq_len: int = 30) -> np.ndarray:
        pstats = np.zeros((n_samples, seq_len, 3), dtype=np.float32)
        for i in range(n_samples):
            n_pkts = np.random.randint(5, seq_len + 1)
            pstats[i, :n_pkts, 0] = np.random.uniform(40, 1460, n_pkts)    # size
            pstats[i, :n_pkts, 1] = np.random.choice([-1, 1], n_pkts)      # direction
            pstats[i, :n_pkts, 2] = np.random.exponential(0.1, n_pkts)     # ipt
        return pstats
