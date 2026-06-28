#!/usr/bin/env python3
"""
CIC-IDS2017 Monday+Friday PCAP -> 训练数据集 (.npz)

用法:
    python scripts/preprocess/build_cicids2017_dataset.py \
        --pcap_dir datasets \
        --out outputs/datasets/cicids2017_fri_mon.npz

按官方 README 的时间/IP 定义对 Friday.pcap 的流打标:
  - 10:02-11:02 UTC-3  &  src∈{205.174.165.73, 205.174.165.80}   -> emotet (Bot 近似)  label_a=14, label_b=2
  - 13:55-15:29 UTC-3  &  src=205.174.165.73 dst=205.174.165.68  -> nikto (PortScan)   label_a=13, label_b=3
  - 15:56-16:16 UTC-3  &  src∈{.69, .70, .71}  dst=205.174.165.68 -> normal (DDoS 非工具) label_a=22, label_b=0
  - 其它                                                           -> normal
Monday.pcap: 全部 normal
"""

import argparse
import logging
import os
import sys
from datetime import datetime, timezone, timedelta

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from data.pcap_loader import extract_pcap, save_dataset, _enforce_hierarchy
from features.flowstats import FLOWSTATSExtractor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("build_cicids17")


# CIC 实验室本地时区 UTC-3 (加拿大新不伦瑞克 ADT)
TZ = timezone(timedelta(hours=-3))

# 2017-07-07 (Friday)
BOT_START    = datetime(2017, 7, 7, 10,  2, 0, tzinfo=TZ).timestamp() * 1000
BOT_END      = datetime(2017, 7, 7, 11,  2, 0, tzinfo=TZ).timestamp() * 1000
SCAN_START   = datetime(2017, 7, 7, 13, 55, 0, tzinfo=TZ).timestamp() * 1000
SCAN_END     = datetime(2017, 7, 7, 15, 29, 0, tzinfo=TZ).timestamp() * 1000
DDOS_START   = datetime(2017, 7, 7, 15, 56, 0, tzinfo=TZ).timestamp() * 1000
DDOS_END     = datetime(2017, 7, 7, 16, 16, 0, tzinfo=TZ).timestamp() * 1000

# CIC 外网 IP 在 PCAP 中是可见的 (未被 NAT), 按 src/dst 双向匹配
BOT_PEERS   = {"205.174.165.73", "205.174.165.80"}                      # Ares C2
SCAN_PEERS  = {"205.174.165.73"}                                         # PortScan 发起方
DDOS_PEERS  = {"205.174.165.69", "205.174.165.70", "205.174.165.71"}    # LOIT 攻击源
VICTIM      = "205.174.165.68"                                            # Web 服务器(被攻击目标)

# 2026-06-16: layerA 由23类裁剪为18类。emotet(旧14)已删除; nikto 13->9, normal 22->17。
# 当前 label_schema.yaml: 9=nikto, 17=normal。
LABEL_NIKTO = 9
LABEL_NORMAL = 17


def label_friday(row: dict) -> tuple:
    """按 src/dst 双向 + 时间窗 打标"""
    src, _, dst, _, _ = row["flow_key"]
    ts = row["timestamp_ms"]
    peers = {src, dst}

    # Botnet (13:02-14:02 UTC): 内网受害主机 ↔ 205.174.165.73/.80
    # 注意: 原映射到 emotet(旧索引14), emotet 已在18类裁剪中删除, 无合适目标工具类。
    #       此处不强行塞进其它攻击类, 退化为 normal 占位; 该子集不应作为僵尸网络正样本依据。
    if BOT_START <= ts <= BOT_END and (peers & BOT_PEERS):
        return (LABEL_NORMAL, 0)    # 原 emotet 已删 -> normal 占位
    # PortScan (16:55-18:29 UTC): 205.174.165.73 为唯一扫描发起方
    # 受害者 .68 在 LAN-内侧抓包里可能被 NAT 成 192.168.10.50, 故不强求双端匹配
    if SCAN_START <= ts <= SCAN_END and (peers & SCAN_PEERS):
        return (LABEL_NIKTO, 3)    # nikto, C3_scan
    # DDoS (18:56-19:16 UTC): LOIT 发起方
    if DDOS_START <= ts <= DDOS_END and (peers & DDOS_PEERS):
        return (LABEL_NORMAL, 0)    # normal, B0_none
    # 其它
    return (LABEL_NORMAL, 0)


def label_monday(row: dict) -> tuple:
    return (LABEL_NORMAL, 0)   # normal / B0_none


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pcap_dir", default="datasets")
    ap.add_argument("--out", default="outputs/datasets/cicids2017_fri_mon.npz")
    ap.add_argument("--seq_len", type=int, default=30)
    ap.add_argument("--min_packets", type=int, default=4,
                    help="流最少包数, <此值丢弃 (减少短流噪声)")
    args = ap.parse_args()

    target_files = [
        ("Monday-WorkingHours.pcap", label_monday),
        ("Friday-WorkingHours.pcap", label_friday),
    ]

    all_rows = []
    all_a, all_b = [], []

    for fname, labeler in target_files:
        pcap = os.path.join(args.pcap_dir, fname)
        if not os.path.exists(pcap):
            logger.warning(f"Skip missing: {pcap}")
            continue
        logger.info(f"Parsing {pcap} ...")
        rows = extract_pcap(pcap, seq_len=args.seq_len, min_packets=args.min_packets)
        logger.info(f"  got {len(rows)} flows")
        for r in rows:
            a, b = labeler(r)
            all_rows.append(r)
            all_a.append(a)
            all_b.append(b)

    if not all_rows:
        raise RuntimeError("No flows extracted. Check pcap_dir and filenames.")

    flowstats = np.array([r["flowstats"] for r in all_rows], dtype=np.float32)
    flowstats = np.where(np.isinf(flowstats) | np.isnan(flowstats), 0.0, flowstats)
    pstats = np.stack([r["pstats"] for r in all_rows]).astype(np.float32)
    behavior = np.stack([r["behavior"] for r in all_rows]).astype(np.float32)
    behavior = np.where(np.isinf(behavior) | np.isnan(behavior), 0.0, behavior)
    flow_keys = [r["flow_key"] for r in all_rows]
    pcap_files = np.array([r["pcap_file"] for r in all_rows])
    timestamps = np.array([r["timestamp_ms"] for r in all_rows], dtype=np.int64)
    labels_a = np.array(all_a, dtype=np.int64)
    labels_b = np.array(all_b, dtype=np.int64)

    # 层次约束校正
    import yaml
    with open("configs/label_schema.yaml", "r", encoding="utf-8") as f:
        schema = yaml.safe_load(f)
    labels_b = _enforce_hierarchy(labels_a, labels_b, schema)

    data = {
        "flowstats": flowstats,
        "pstats": pstats,
        "behavior": behavior,
        "labels": {"layer_a": labels_a, "layer_b": labels_b},
        "feature_names": list(FLOWSTATSExtractor.STANDARD_FEATURES),
        "flow_keys": flow_keys,
        "pcap_files": pcap_files,
        "timestamps": timestamps,
        "raw_labels": np.array([schema["layer_a"]["classes"].get(int(a), "?") for a in labels_a]),
    }

    save_dataset(data, args.out)

    # 打印分布
    logger.info("=" * 50)
    logger.info("Label distribution:")
    for layer, lbls in [("layer_a", labels_a), ("layer_b", labels_b)]:
        u, c = np.unique(lbls, return_counts=True)
        for i, n in zip(u, c):
            name = (schema["layer_a"] if layer == "layer_a"
                    else schema["layer_b"])["classes"].get(int(i), "?")
            logger.info(f"  {layer} class {i} ({name}): {n}")


if __name__ == "__main__":
    main()
