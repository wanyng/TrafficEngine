#!/usr/bin/env python3
"""
tools/build_lab_dataset.py

把靶场 pcap 目录提取为与 configs/label_schema.yaml 对齐的 .npz 数据集。
标签来源: 目录结构 <layer_a 类名>/[<行为: tunnel|c2|scan|exfil>/]*.pcap;
顶层目录名不在 schema 中时, 退回文件名子串匹配 (data.pcap_loader 内置逻辑)。

用法:
  python tools/build_lab_dataset.py \
      --pcap-dir datasets/datasets \
      --schema   configs/label_schema.yaml \
      --out      outputs/datasets/lab_integrated.npz

  # 只跑部分类目 (调试/估时):
  python tools/build_lab_dataset.py --pcap-dir <dir>/nikto --out /tmp/nikto.npz
"""
from __future__ import annotations

import argparse
import os
import sys
import time

# 确保可 import 仓库内模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import yaml

from data.pcap_loader import label_pcap_file, process_pcap_dir, save_dataset


def main():
    ap = argparse.ArgumentParser(description="构建与 label_schema 对齐的靶场特征数据集")
    ap.add_argument("--pcap-dir", required=True, help="pcap 根目录 (递归)")
    ap.add_argument("--schema", default="configs/label_schema.yaml")
    ap.add_argument("--out", required=True, help="输出 .npz 路径")
    ap.add_argument("--seq-len", type=int, default=30)
    ap.add_argument("--min-packets", type=int, default=2)
    ap.add_argument("--engine-config", default="configs/engine_config.yaml",
                    help="从引擎配置读取 capture.bpf_filter (capture.offline_bpf 为 true 时), 与线上口径一致")
    ap.add_argument("--no-bpf", action="store_true", help="不应用抓包过滤 (保留 DNS/NTP 等线上不分析的流量)")
    ap.add_argument("--workers", type=int, default=max(1, min(16, os.cpu_count() or 1)),
                    help="并行提取的进程数 (按文件并行, 结果顺序与串行一致)")
    args = ap.parse_args()

    with open(args.schema, "r", encoding="utf-8") as fh:
        schema = yaml.safe_load(fh)

    bpf = None
    if not args.no_bpf:
        with open(args.engine_config, "r", encoding="utf-8") as fh:
            cap = (yaml.safe_load(fh) or {}).get("capture", {}) or {}
        if cap.get("offline_bpf", True) and cap.get("bpf_filter"):
            bpf = cap["bpf_filter"]
    print(f"[build_lab_dataset] 抓包过滤: {bpf or '(不过滤)'}")

    def labeler(rec: dict):
        return label_pcap_file(rec.get("pcap_file", ""), args.pcap_dir, schema)

    t0 = time.time()
    data = process_pcap_dir(
        args.pcap_dir,
        schema_path=args.schema,
        seq_len=args.seq_len,
        labeler=labeler,
        min_packets=args.min_packets,
        workers=args.workers,
        bpf_filter=bpf,
    )
    dt = time.time() - t0

    la = data["labels"]["layer_a"]
    uniq, cnt = np.unique(la, return_counts=True)
    id2name = {int(i): c for i, c in schema["layer_a"]["classes"].items()}
    print(f"\n[build_lab_dataset] 提取完成: {len(la)} 条流, 用时 {dt:.1f}s")
    print("[build_lab_dataset] 类别分布:")
    for i, c in zip(uniq.tolist(), cnt.tolist()):
        print(f"    {i:>2} {id2name.get(i,'?'):<14} : {c}")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    save_dataset(data, args.out)
    print(f"[build_lab_dataset] 已保存 -> {args.out}")


if __name__ == "__main__":
    main()
