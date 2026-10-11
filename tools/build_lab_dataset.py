#!/usr/bin/env python3
"""
tools/build_lab_dataset.py

把 20260611 靶场 pcap 目录 (按工具分文件夹) 提取为 18 类 schema 的 .npz 数据集。
标签来源: tools/build_20260611_manifest.py 生成的 manifest (basename -> layer_a/layer_b),
未命中再退回文件名子串匹配 (data.pcap_loader 内置逻辑)。

用法:
  python tools/build_lab_dataset.py \
      --pcap-dir datasets/20260611/dataset/dataset/raw_pcap \
      --schema   configs/label_schema.yaml \
      --out      outputs/datasets/lab_20260611.npz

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

from data.pcap_loader import process_pcap_dir, save_dataset


def build_manifest(root: str) -> dict[str, tuple[int, int]]:
    """复用 build_20260611_manifest 的标签映射, 返回 basename -> (layer_a, layer_b) 的 id 映射。

    注意: 该脚本的 manifest 给的是名称, 这里转成 schema id 由 process_pcap_dir 内部完成,
    因此我们直接让 process_pcap_dir 走文件名子串匹配 + 别名即可。返回空 manifest 表示
    全部走内置推断 (内置推断已覆盖 cs_beacon 之外的全部; cs_beacon 见下方补丁)。
    """
    return {}


def main():
    ap = argparse.ArgumentParser(description="构建 20260611 靶场 18 类特征数据集")
    ap.add_argument("--pcap-dir", required=True, help="pcap 根目录 (递归)")
    ap.add_argument("--schema", default="configs/label_schema.yaml")
    ap.add_argument("--out", required=True, help="输出 .npz 路径")
    ap.add_argument("--seq-len", type=int, default=30)
    ap.add_argument("--min-packets", type=int, default=2)
    args = ap.parse_args()

    with open(args.schema, "r", encoding="utf-8") as fh:
        schema = yaml.safe_load(fh)
    name2id = {c.lower(): int(i) for i, c in schema["layer_a"]["classes"].items()}

    # 目录名 -> 规范类名 的补丁 (目录名与 schema 类名不一致者)
    dir_alias = {"cs_beacon": "cobalt_strike", "ligolo": "ligolo_ng"}

    # 子目录行为名 -> layer_b id 映射
    behavior_to_b = {"tunnel": 1, "c2": 2, "scan": 3, "exfil": 4}

    def labeler_by_dir(rec: dict):
        """按 pcap 所在目录结构映射: 顶层目录→layer_a, 子目录→layer_b。"""
        pf = rec.get("pcap_file", "")
        rel = os.path.relpath(pf, args.pcap_dir) if pf else ""
        parts = rel.split(os.sep) if rel and rel != "." else []
        if not parts:
            return None
        top = parts[0].lower()
        canon = dir_alias.get(top, top)
        if canon not in name2id:
            return None
        a = name2id[canon]
        # layer_b: 先尝试从子目录名推断
        attack = set(schema.get("layer_a_groups", {}).get("attack_indices", []))
        vpn = set(schema.get("layer_a_groups", {}).get("vpn_indices", []))
        if len(parts) >= 3:
            behavior = parts[1].lower()
            if behavior in behavior_to_b:
                return a, behavior_to_b[behavior]
        # 回退默认
        b = 2 if a in attack else (1 if a in vpn else 0)
        return a, b

    # process_pcap_dir 的 labeler 必须返回 (a,b); 我们包一层: 命不中则用文件名推断
    from data.pcap_loader import _infer_label_from_filename

    def labeler(rec: dict):
        r = labeler_by_dir(rec)
        if r is not None:
            return r
        return _infer_label_from_filename(rec.get("pcap_file", ""), schema)

    t0 = time.time()
    data = process_pcap_dir(
        args.pcap_dir,
        schema_path=args.schema,
        seq_len=args.seq_len,
        labeler=labeler,
        min_packets=args.min_packets,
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
