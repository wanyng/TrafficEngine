#!/usr/bin/env python3
"""
PCAP -> 特征数据集 (.npz) 批量转换

用法:
  python scripts/preprocess/pcap_to_dataset.py \
      --pcap_dir datasets/raw_pcaps \
      --out outputs/datasets/train.npz

  # 使用 manifest.yaml 显式指定标签
  python scripts/preprocess/pcap_to_dataset.py \
      --pcap_dir datasets/raw_pcaps \
      --manifest datasets/raw_pcaps/manifest.yaml \
      --out outputs/datasets/train.npz

manifest.yaml 格式:
  pcap_basename.pcap:
    layer_a: 6      # 或类名 "cobalt_strike"
    layer_b: 1      # 或类名 "C2_control"
"""

import argparse
import logging
import os
import sys
import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from data.pcap_loader import process_pcap_dir, save_dataset


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("pcap2dataset")


def load_manifest(manifest_path: str, schema_path: str) -> dict:
    """解析 manifest.yaml; 类名自动转换为索引"""
    with open(manifest_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    with open(schema_path, "r", encoding="utf-8") as f:
        schema = yaml.safe_load(f)

    a_by_name = {v: int(k) for k, v in schema["layer_a"]["classes"].items()}
    b_by_name = {v: int(k) for k, v in schema["layer_b"]["classes"].items()}

    out = {}
    for base, spec in raw.items():
        a = spec.get("layer_a")
        b = spec.get("layer_b", 0)
        a_idx = int(a_by_name[a] if isinstance(a, str) else a)
        b_idx = int(b_by_name[b] if isinstance(b, str) else b)
        out[base] = (a_idx, b_idx)
    return out


def main():
    parser = argparse.ArgumentParser(description="PCAP -> 特征数据集")
    parser.add_argument("--pcap_dir", required=True)
    parser.add_argument("--out", required=True, help="输出 .npz 路径")
    parser.add_argument("--schema", default="configs/label_schema.yaml")
    parser.add_argument("--manifest", default=None, help="可选: 显式标签清单 (yaml)")
    parser.add_argument("--seq_len", type=int, default=30)
    parser.add_argument("--min_packets", type=int, default=2)
    parser.add_argument("--no_recursive", action="store_true")
    args = parser.parse_args()

    manifest = None
    if args.manifest:
        manifest = load_manifest(args.manifest, args.schema)
        logger.info(f"Loaded manifest: {len(manifest)} entries")

    data = process_pcap_dir(
        pcap_dir=args.pcap_dir,
        schema_path=args.schema,
        seq_len=args.seq_len,
        manifest=manifest,
        recursive=not args.no_recursive,
        min_packets=args.min_packets,
    )

    save_dataset(data, args.out)
    logger.info(f"Done: {len(data['flowstats'])} flows -> {args.out}")


if __name__ == "__main__":
    main()
