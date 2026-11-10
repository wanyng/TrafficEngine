"""
PCAP -> 特征 处理管线 (基于 nfstream)

输入: .pcap / .pcapng 文件 (单个或目录)
输出: 与项目标准格式对齐的 dict
  {
    "flowstats":  np.ndarray (N, 76)   # 对齐 FLOWSTATSExtractor.STANDARD_FEATURES
    "pstats":     np.ndarray (N, 30, 3) # (size, direction±1, ipt_sec)
    "labels":     {"layer_a": ndarray, "layer_b": ndarray}
    "feature_names": [...]               # 76 个 flowstats 列名
    "flow_keys":  list of 5-tuple        # (src_ip, src_port, dst_ip, dst_port, proto) — 用于防泄漏切分
    "timestamps": np.ndarray (N,)        # bidirectional_first_seen_ms — 用于时序切分
    "raw_labels": np.ndarray of str
  }

映射策略:
- 76 个 CIC-IDS 风格字段 <- nfstream 字段 (对齐单位: 字节/μs/μs^2, 与CIC约定一致)
- 无法直接对应的字段 (bulk/active/idle/init_win/...): 填 0 或用近似计算
- PSTATS: splt_ps/splt_direction/splt_piat_ms (nfstream已提供前 N 包)

标签来源 (优先级):
1. 手动标签: 通过 labeler 回调传入 (flow -> layer_a, layer_b)
2. 文件名模式: 从 pcap 文件名推断 (如 "tor_session_01.pcap" -> tor)
3. 默认: normal (层A最后一类), B0_none (层B=0)
"""

from __future__ import annotations

import os
import re
import glob
import logging
from typing import Callable, Iterable, Optional

import numpy as np
import yaml
from features.behavior import BehaviorFeatureExtractor
from data.label_utils import enforce_layer_b_hierarchy

logger = logging.getLogger(__name__)

# 默认: 前 30 包 SPLT + 76 维流统计
DEFAULT_SEQ_LEN = 30
DEFAULT_N_FLOWSTATS = 76


def _safe_div(a: float, b: float) -> float:
    return float(a) / float(b) if b else 0.0


def _nfflow_to_flowstats76(f) -> list[float]:
    """
    将 nfstream NFlow 对象映射为 76 维 FLOWSTATS 向量
    (顺序严格对齐 features.flowstats.FLOWSTATSExtractor.STANDARD_FEATURES)

    单位约定:
    - CIC-IDS2017 时间字段: 微秒 (μs)
    - nfstream: 毫秒 (ms) -> 乘 1000
    - 字节直接使用
    """
    dur_ms = float(f.bidirectional_duration_ms or 0.0)
    dur_us = dur_ms * 1000.0
    dur_s = dur_ms / 1000.0 if dur_ms > 0 else 0.0

    fwd_dur_ms = float(f.src2dst_duration_ms or 0.0)
    bwd_dur_ms = float(f.dst2src_duration_ms or 0.0)

    stddev_ps = float(f.bidirectional_stddev_ps or 0.0)

    return [
        dur_us,                                                     # flow_duration (μs)
        float(f.src2dst_packets or 0),                              # total_fwd_packets
        float(f.dst2src_packets or 0),                              # total_bwd_packets
        float(f.src2dst_bytes or 0),                                # total_length_fwd_packets
        float(f.dst2src_bytes or 0),                                # total_length_bwd_packets
        float(f.src2dst_max_ps or 0),                               # fwd_packet_length_max
        float(f.src2dst_min_ps or 0),                               # fwd_packet_length_min
        float(f.src2dst_mean_ps or 0),                              # fwd_packet_length_mean
        float(f.src2dst_stddev_ps or 0),                            # fwd_packet_length_std
        float(f.dst2src_max_ps or 0),                               # bwd_packet_length_max
        float(f.dst2src_min_ps or 0),                               # bwd_packet_length_min
        float(f.dst2src_mean_ps or 0),                              # bwd_packet_length_mean
        float(f.dst2src_stddev_ps or 0),                            # bwd_packet_length_std
        _safe_div(f.bidirectional_bytes or 0, dur_s),               # flow_bytes_per_sec
        _safe_div(f.bidirectional_packets or 0, dur_s),             # flow_packets_per_sec
        float(f.bidirectional_mean_piat_ms or 0) * 1000.0,          # flow_iat_mean (μs)
        float(f.bidirectional_stddev_piat_ms or 0) * 1000.0,        # flow_iat_std
        float(f.bidirectional_max_piat_ms or 0) * 1000.0,           # flow_iat_max
        float(f.bidirectional_min_piat_ms or 0) * 1000.0,           # flow_iat_min
        fwd_dur_ms * 1000.0,                                        # fwd_iat_total
        float(f.src2dst_mean_piat_ms or 0) * 1000.0,                # fwd_iat_mean
        float(f.src2dst_stddev_piat_ms or 0) * 1000.0,              # fwd_iat_std
        float(f.src2dst_max_piat_ms or 0) * 1000.0,                 # fwd_iat_max
        float(f.src2dst_min_piat_ms or 0) * 1000.0,                 # fwd_iat_min
        bwd_dur_ms * 1000.0,                                        # bwd_iat_total
        float(f.dst2src_mean_piat_ms or 0) * 1000.0,                # bwd_iat_mean
        float(f.dst2src_stddev_piat_ms or 0) * 1000.0,              # bwd_iat_std
        float(f.dst2src_max_piat_ms or 0) * 1000.0,                 # bwd_iat_max
        float(f.dst2src_min_piat_ms or 0) * 1000.0,                 # bwd_iat_min
        float(f.src2dst_psh_packets or 0),                          # fwd_psh_flags
        float(f.dst2src_psh_packets or 0),                          # bwd_psh_flags
        float(f.src2dst_urg_packets or 0),                          # fwd_urg_flags
        float(f.dst2src_urg_packets or 0),                          # bwd_urg_flags
        float((f.src2dst_packets or 0) * 20),                       # fwd_header_length (TCP约20B估计)
        float((f.dst2src_packets or 0) * 20),                       # bwd_header_length
        _safe_div(f.src2dst_packets or 0, dur_s),                   # fwd_packets_per_sec
        _safe_div(f.dst2src_packets or 0, dur_s),                   # bwd_packets_per_sec
        float(f.bidirectional_min_ps or 0),                         # min_packet_length
        float(f.bidirectional_max_ps or 0),                         # max_packet_length
        float(f.bidirectional_mean_ps or 0),                        # packet_length_mean
        stddev_ps,                                                   # packet_length_std
        stddev_ps ** 2,                                             # packet_length_variance
        float(f.bidirectional_fin_packets or 0),                    # fin_flag_count
        float(f.bidirectional_syn_packets or 0),                    # syn_flag_count
        float(f.bidirectional_rst_packets or 0),                    # rst_flag_count
        float(f.bidirectional_psh_packets or 0),                    # psh_flag_count
        float(f.bidirectional_ack_packets or 0),                    # ack_flag_count
        float(f.bidirectional_urg_packets or 0),                    # urg_flag_count
        float(f.bidirectional_cwr_packets or 0),                    # cwe_flag_count
        float(f.bidirectional_ece_packets or 0),                    # ece_flag_count
        _safe_div(f.dst2src_packets or 0, f.src2dst_packets or 0),  # down_up_ratio
        float(f.bidirectional_mean_ps or 0),                        # average_packet_size
        float(f.src2dst_mean_ps or 0),                              # avg_fwd_segment_size
        float(f.dst2src_mean_ps or 0),                              # avg_bwd_segment_size
        0.0, 0.0, 0.0,                                              # fwd_avg_bytes/packets/bulk_rate (unsupported)
        0.0, 0.0, 0.0,                                              # bwd_avg_bytes/packets/bulk_rate
        float(f.src2dst_packets or 0),                              # subflow_fwd_packets
        float(f.src2dst_bytes or 0),                                # subflow_fwd_bytes
        float(f.dst2src_packets or 0),                              # subflow_bwd_packets
        float(f.dst2src_bytes or 0),                                # subflow_bwd_bytes
        0.0,                                                         # init_win_bytes_fwd (需 udps)
        0.0,                                                         # init_win_bytes_bwd
        float(f.src2dst_packets or 0),                              # act_data_pkt_fwd (近似)
        0.0,                                                         # min_seg_size_forward
        0.0, 0.0, 0.0, 0.0,                                         # active_mean/std/max/min
        0.0, 0.0, 0.0, 0.0,                                         # idle_mean/std/max/min
    ]


def _nfflow_to_pstats(f, seq_len: int = DEFAULT_SEQ_LEN) -> np.ndarray:
    """
    splt_ps / splt_direction / splt_piat_ms -> (seq_len, 3) (size, ±1, ipt_sec)
    nfstream 中 direction: 0=src2dst, 1=dst2src；padding 为 -1
    """
    out = np.zeros((seq_len, 3), dtype=np.float32)
    ps = getattr(f, "splt_ps", None) or []
    ds = getattr(f, "splt_direction", None) or []
    pi = getattr(f, "splt_piat_ms", None) or []

    for i in range(min(seq_len, len(ps))):
        size = ps[i]
        if size is None or size < 0:
            break
        direction = ds[i] if i < len(ds) else 0
        ipt_ms = pi[i] if i < len(pi) else 0
        out[i, 0] = float(size)
        out[i, 1] = 1.0 if direction == 0 else -1.0
        out[i, 2] = max(0.0, float(ipt_ms) / 1000.0)
    return out


def _pstats_to_behavior(pstats: np.ndarray,
                        extractor: BehaviorFeatureExtractor) -> np.ndarray:
    """
    用 SPLT 前 N 包重建行为特征。

    NFStreamer 当前链路只保留 splt_ps/splt_direction/splt_piat_ms，因此这里的
    behavior 是 early-flow 行为特征，适合当前“验证是否可提取/是否有方差”的实验。
    """
    valid = pstats[:, 0] > 0
    if not np.any(valid):
        return np.zeros(extractor.get_feature_dim(), dtype=np.float32)

    pkt_sizes = pstats[valid, 0].astype(np.float32)
    directions = pstats[valid, 1].astype(np.float32)
    ipts = pstats[valid, 2].astype(np.float32)
    timestamps = np.cumsum(ipts, dtype=np.float64)
    behavior = extractor.extract(pkt_sizes, directions, timestamps)
    return np.nan_to_num(behavior, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


# ---------- 应用数据字节 ----------

def _make_payload_plugin():
    """nfstream 插件: 累加双向应用数据字节到 flow.udps.payload_bytes。

    口径与 C++ 引擎 (FlowState::update) 一致: L4 载荷 = IP 总长 - IP 头 - L4 头;
    TCP 中载荷 <= 1 字节的段 (keepalive / 零窗口探测, RFC 1122 规定为无意义填充)
    不计入。payload_bytes == 0 的流不携带任何应用数据, 不参与工具/行为分类。
    """
    from nfstream import NFPlugin

    class PayloadBytes(NFPlugin):
        @staticmethod
        def _data(packet) -> int:
            n = int(packet.payload_size or 0)
            return 0 if (packet.protocol == 6 and n <= 1) else n

        def on_init(self, packet, flow):
            flow.udps.payload_bytes = self._data(packet)

        def on_update(self, packet, flow):
            flow.udps.payload_bytes += self._data(packet)

    return PayloadBytes()


# ---------- 文件名 -> 标签 推断 ----------

def _infer_label_from_filename(filename: str, schema: dict) -> tuple[int, int]:
    """
    基于文件名子串匹配 layer_a 类名 (小写), 返回 (layer_a, layer_b)
    未命中 -> (normal_idx, 0)
    """
    norm_path = filename.replace(os.sep, "/").lower()
    tokens = [t for t in re.split(r"[/_.\-\s]+", norm_path) if t]
    classes = schema["layer_a"]["classes"]
    normal_idx = next((int(i) for i, c in classes.items() if c == "normal"),
                      int(schema["layer_a"]["num_classes"]) - 1)

    # 优先长名称匹配 (cobalt_strike 在 clash 之前)
    ordered = sorted(classes.items(), key=lambda kv: -len(kv[1]))
    for idx, cname in ordered:
        if cname == "normal":
            continue
        cname_lc = cname.lower()
        cname_compact = cname.replace("_", "").lower()
        if (cname_lc in norm_path
                or cname_compact in norm_path.replace("_", "").replace("-", "")
                or cname_lc in tokens):
            idx = int(idx)
            attack_indices = set(schema.get("layer_a_groups", {}).get("attack_indices", []))
            vpn_indices = set(schema.get("layer_a_groups", {}).get("vpn_indices", []))
            if idx in attack_indices:
                layer_b = 2    # 攻击默认 C2_control
            elif idx in vpn_indices:
                layer_b = 1    # VPN/代理默认 C1_tunnel
            else:
                layer_b = 0    # normal 默认 B0_none
            return idx, layer_b

    return normal_idx, 0


# 目录名 -> 规范类名 的别名 (目录名与 schema 类名不一致者)
DIR_ALIASES = {"cs_beacon": "cobalt_strike", "ligolo": "ligolo_ng"}
# 子目录行为名 -> layer_b id
BEHAVIOR_DIR_TO_B = {"tunnel": 1, "c2": 2, "scan": 3, "exfil": 4}


def label_pcap_file(pcap_path: str, root: str, schema: dict) -> tuple[int, int]:
    """按目录约定给 pcap 文件定标签: <root>/<layer_a 类名>/[<行为>/]*.pcap。

    顶层目录 -> layer_a (支持 DIR_ALIASES); 第二级目录为 tunnel|c2|scan|exfil 时 -> layer_b,
    否则按分组取默认 (攻击类 C2_control, VPN/代理 C1_tunnel, normal B0_none)。
    顶层目录不在 schema 中时退回文件名子串匹配。layer_b 的层次约束由调用方统一施加。
    """
    rel = os.path.relpath(pcap_path, root)
    parts = rel.split(os.sep) if rel and rel != "." else []
    name2id = {c.lower(): int(i) for i, c in schema["layer_a"]["classes"].items()}
    if parts:
        top = parts[0].lower()
        canon = DIR_ALIASES.get(top, top)
        if canon in name2id:
            a = name2id[canon]
            if len(parts) >= 3 and parts[1].lower() in BEHAVIOR_DIR_TO_B:
                return a, BEHAVIOR_DIR_TO_B[parts[1].lower()]
            groups = schema.get("layer_a_groups", {}) or {}
            if a in set(groups.get("attack_indices", [])):
                return a, 2
            if a in set(groups.get("vpn_indices", [])):
                return a, 1
            return a, 0
    return _infer_label_from_filename(pcap_path, schema)


# ---------- 核心 API ----------

def extract_pcap(
    pcap_path: str,
    seq_len: int = DEFAULT_SEQ_LEN,
    idle_timeout: int = 120,
    active_timeout: int = 1800,
    bpf_filter: Optional[str] = None,
    min_packets: int = 2,
) -> list[dict]:
    """
    解析单个 pcap 文件, 返回每条流一条记录 (未含标签)
    """
    from nfstream import NFStreamer
    behavior_extractor = BehaviorFeatureExtractor()

    streamer = NFStreamer(
        source=pcap_path,
        statistical_analysis=True,
        splt_analysis=seq_len,
        idle_timeout=idle_timeout,
        active_timeout=active_timeout,
        bpf_filter=bpf_filter,
        decode_tunnels=True,
        accounting_mode=0,  # L3 字节数, 与 CIC 对齐
        udps=_make_payload_plugin(),
        n_meters=1,  # 按文件并行由 process_pcap_dir 负责, 单文件内不再多进程
    )

    rows: list[dict] = []
    for f in streamer:
        if (f.bidirectional_packets or 0) < min_packets:
            continue
        # 在线引擎只解析 TCP/UDP (engine/src/packet_parser.cpp), ICMP 等流线上永不判定
        if int(f.protocol or 0) not in (6, 17):
            continue
        pstats = _nfflow_to_pstats(f, seq_len)
        rows.append({
            "flowstats": _nfflow_to_flowstats76(f),
            "pstats": pstats,
            "behavior": _pstats_to_behavior(pstats, behavior_extractor),
            "flow_key": (f.src_ip, int(f.src_port or 0),
                         f.dst_ip, int(f.dst_port or 0),
                         int(f.protocol or 0)),
            "timestamp_ms": int(f.bidirectional_first_seen_ms or 0),
            "app_name": getattr(f, "application_name", "") or "",
            "sni": getattr(f, "requested_server_name", "") or "",
            "pcap_file": pcap_path,
            "payload_bytes": int(f.udps.payload_bytes),
        })
    # nfstream 输出顺序随调度变化; 固定为 (首包时间, 五元组), 保证数据集与划分可复现
    rows.sort(key=lambda r: (r["timestamp_ms"], tuple(str(x) for x in r["flow_key"])))
    return rows


def _extract_pcap_safe(pcap_path: str, seq_len: int, min_packets: int, bpf_filter: Optional[str] = None):
    """进程池入口: 返回 (rows, error), 单个文件失败不影响整批。"""
    try:
        return extract_pcap(pcap_path, seq_len=seq_len, min_packets=min_packets, bpf_filter=bpf_filter), None
    except Exception as e:  # noqa: BLE001 - 记录并跳过损坏文件
        return None, str(e)


def process_pcap_dir(
    pcap_dir: str,
    schema_path: str = "configs/label_schema.yaml",
    seq_len: int = DEFAULT_SEQ_LEN,
    labeler: Optional[Callable[[dict], tuple[int, int]]] = None,
    manifest: Optional[dict[str, tuple[int, int]]] = None,
    recursive: bool = True,
    min_packets: int = 2,
    workers: int = 1,
    bpf_filter: Optional[str] = None,
) -> dict:
    """
    批量处理 pcap 目录 -> 标准 dict

    标签来源优先级:
    1. labeler(flow_record) -> (a, b)
    2. manifest[pcap_basename] -> (a, b)
    3. 文件名子串匹配 schema.layer_a.classes

    workers > 1 时按文件并行提取; 结果仍按排序后的文件顺序合并, 输出与串行一致。
    bpf_filter 与引擎 capture.bpf_filter 相同时, 训练数据与线上/离线回放的流量范围一致。
    """
    with open(schema_path, "r", encoding="utf-8") as fh:
        schema = yaml.safe_load(fh)

    patterns = ["*.pcap", "*.pcapng"]
    files: list[str] = []
    for p in patterns:
        if recursive:
            files.extend(glob.glob(os.path.join(pcap_dir, "**", p), recursive=True))
        else:
            files.extend(glob.glob(os.path.join(pcap_dir, p)))
    files = sorted(set(files))

    if not files:
        raise FileNotFoundError(f"No pcap files under {pcap_dir}")

    logger.info(f"Found {len(files)} pcap files under {pcap_dir}")

    all_rows: list[dict] = []
    all_labels_a: list[int] = []
    all_labels_b: list[int] = []
    all_raw: list[str] = []

    if workers > 1:
        from concurrent.futures import ProcessPoolExecutor
        pool = ProcessPoolExecutor(max_workers=workers)
        extracted = pool.map(_extract_pcap_safe, files, [seq_len] * len(files),
                             [min_packets] * len(files), [bpf_filter] * len(files))
    else:
        pool = None
        extracted = (_extract_pcap_safe(f, seq_len, min_packets, bpf_filter) for f in files)

    for pcap_path, (rows, err) in zip(files, extracted):
        base = os.path.basename(pcap_path)
        logger.info(f"Processing {base} ...")
        if err is not None:
            logger.warning(f"Skip {base}: {err}")
            continue

        if not rows:
            logger.info(f"  no flows in {base}")
            continue

        # 标签: 按文件粒度推断 (labeler 可按流再细化)
        if manifest and base in manifest:
            file_a, file_b = manifest[base]
        else:
            file_a, file_b = _infer_label_from_filename(pcap_path, schema)

        for r in rows:
            if labeler is not None:
                a, b = labeler(r)
            else:
                a, b = file_a, file_b
            all_rows.append(r)
            all_labels_a.append(int(a))
            all_labels_b.append(int(b))
            all_raw.append(schema["layer_a"]["classes"].get(int(a), str(a)))

        logger.info(f"  +{len(rows)} flows (label_a={file_a})")

    if pool is not None:
        pool.shutdown()

    if not all_rows:
        raise RuntimeError("No flows extracted from any pcap")

    flowstats = np.array([r["flowstats"] for r in all_rows], dtype=np.float32)
    flowstats = np.where(np.isinf(flowstats) | np.isnan(flowstats), 0.0, flowstats)
    pstats = np.stack([r["pstats"] for r in all_rows]).astype(np.float32)
    behavior = np.stack([r["behavior"] for r in all_rows]).astype(np.float32)
    behavior = np.where(np.isinf(behavior) | np.isnan(behavior), 0.0, behavior)
    flow_keys = [r["flow_key"] for r in all_rows]
    timestamps = np.array([r["timestamp_ms"] for r in all_rows], dtype=np.int64)

    labels_a = np.array(all_labels_a, dtype=np.int64)
    labels_b = np.array(all_labels_b, dtype=np.int64)
    labels_b = _enforce_hierarchy(labels_a, labels_b, schema)

    from features.flowstats import FLOWSTATSExtractor
    feature_names = list(FLOWSTATSExtractor.STANDARD_FEATURES)

    logger.info(f"Total flows: {len(flowstats)}; unique A classes: {len(np.unique(labels_a))}")

    return {
        "flowstats": flowstats,
        "pstats": pstats,
        "behavior": behavior,
        "labels": {"layer_a": labels_a, "layer_b": labels_b},
        "feature_names": feature_names,
        "flow_keys": flow_keys,
        "pcap_files": np.array([r["pcap_file"] for r in all_rows]),
        "timestamps": timestamps,
        "raw_labels": np.array(all_raw),
        "payload_bytes": np.array([r["payload_bytes"] for r in all_rows], dtype=np.int64),
    }


def _enforce_hierarchy(labels_a: np.ndarray, labels_b: np.ndarray,
                        schema: dict) -> np.ndarray:
    """折叠旧 Layer B 标签并应用 schema 层次约束。"""
    return enforce_layer_b_hierarchy(labels_a, labels_b, schema)


def save_dataset(data: dict, out_path: str):
    """保存为 .npz (flow_keys/raw_labels 以 object array 存储)"""
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    np.savez_compressed(
        out_path,
        flowstats=data["flowstats"],
        pstats=data["pstats"],
        behavior=data["behavior"],
        layer_a=data["labels"]["layer_a"],
        layer_b=data["labels"]["layer_b"],
        feature_names=np.array(data["feature_names"]),
        flow_keys=np.array(data["flow_keys"], dtype=object),
        pcap_files=np.array(data["pcap_files"]),
        timestamps=data["timestamps"],
        raw_labels=data["raw_labels"],
        payload_bytes=data["payload_bytes"],
    )
    logger.info(f"Saved dataset -> {out_path}")


def load_dataset(npz_path: str) -> dict:
    z = np.load(npz_path, allow_pickle=True)
    return {
        "flowstats": z["flowstats"],
        "pstats": z["pstats"],
        "behavior": z["behavior"] if "behavior" in z.files else None,
        "labels": {"layer_a": z["layer_a"], "layer_b": z["layer_b"]},
        "feature_names": z["feature_names"].tolist(),
        "flow_keys": z["flow_keys"].tolist(),
        "pcap_files": z["pcap_files"] if "pcap_files" in z.files else None,
        "timestamps": z["timestamps"],
        "raw_labels": z["raw_labels"],
        "payload_bytes": z["payload_bytes"] if "payload_bytes" in z.files else None,
    }
