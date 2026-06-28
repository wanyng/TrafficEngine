#!/usr/bin/env python3
"""M4 特征对拍工具: 同一 pcap 两侧 (C++ 引擎 vs nfstream) 逐流逐特征 diff。

用法:
  python tools/compare_features.py --pcap <file> \
      --engine ./engine/build/traffic-engine \
      --config configs/engine_config.yaml \
      --contract configs/feature_contract.yaml

输出: 按特征名汇总平均/最大相对误差, 标出偏差最大的若干维。
流配对依据明文 (src_port, dst_port, protocol) 的方向归一化键。
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# 允许从仓库根 import data.*
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def load_contract_names(path):
    """从 feature_contract.yaml 解析 idx->name (仅 76 维 flowstats 行)。"""
    names = {}
    pat = re.compile(r"idx:\s*(\d+).*?name:\s*\"([^\"]+)\"")
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = pat.search(line)
        if m:
            names[int(m.group(1))] = m.group(2)
    return [names[i] for i in range(len(names))]


def flow_key(sp, dp, proto):
    """方向归一化: 小端口在前, 保证 A->B 与 B->A 同键。"""
    a, b = (sp, dp) if sp <= dp else (dp, sp)
    return (a, b, proto)


def run_engine(engine, config, pcap, log_dir):
    """跑 C++ 引擎, 返回 {flow_key: flowstats[76]} (取 stage2)。"""
    feat_path = Path(log_dir) / "flow_features.jsonl"
    for f in ("flow_features.jsonl", "detection_result.jsonl", "explain.jsonl"):
        p = Path(log_dir) / f
        if p.exists():
            p.unlink()
    subprocess.run([engine, "--config", config, "--pcap", pcap,
                    "--mode", "diagnostic"],
                   check=True, capture_output=True, text=True)
    out = {}
    for line in feat_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("stage") != 2:
            continue
        k = flow_key(int(r["src_port"]), int(r["dst_port"]), int(r["protocol"]))
        out[k] = r["flowstats"]
    return out


def run_nfstream(pcap):
    """跑 nfstream, 返回 {flow_key: flowstats[76]}。"""
    from data.pcap_loader import extract_pcap
    out = {}
    for row in extract_pcap(pcap):
        fk = row["flow_key"]  # (src_ip, src_port, dst_ip, dst_port, protocol)
        sp, dp, proto = int(fk[1]), int(fk[3]), int(fk[4])
        out[flow_key(sp, dp, proto)] = row["flowstats"]
    return out


def rel_err(a, b):
    """相对误差; 两者都~0 视为 0。"""
    denom = max(abs(a), abs(b))
    if denom < 1e-9:
        return 0.0
    return abs(a - b) / denom


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pcap", required=True)
    ap.add_argument("--engine", default="./engine/build/traffic-engine")
    ap.add_argument("--config", default="configs/engine_config.yaml")
    ap.add_argument("--contract", default="configs/feature_contract.yaml")
    ap.add_argument("--log-dir", default="logs")
    ap.add_argument("--top", type=int, default=15, help="列出误差最大的前 N 维")
    args = ap.parse_args()

    names = load_contract_names(args.contract)
    cpp = run_engine(args.engine, args.config, args.pcap, args.log_dir)
    nfs = run_nfstream(args.pcap)

    common = sorted(set(cpp) & set(nfs))
    print(f"C++ 流数={len(cpp)}  nfstream 流数={len(nfs)}  "
          f"可配对={len(common)}  仅C++={len(set(cpp)-set(nfs))}  "
          f"仅nfs={len(set(nfs)-set(cpp))}")
    if not common:
        print("无可配对流, 退出")
        return

    ndim = len(names)
    agg = [{"sum": 0.0, "max": 0.0, "n": 0} for _ in range(ndim)]
    for k in common:
        cv, nv = cpp[k], nfs[k]
        for i in range(min(ndim, len(cv), len(nv))):
            e = rel_err(float(cv[i]), float(nv[i]))
            agg[i]["sum"] += e
            agg[i]["max"] = max(agg[i]["max"], e)
            agg[i]["n"] += 1

    rows = []
    for i in range(ndim):
        n = agg[i]["n"] or 1
        rows.append((names[i] if i < len(names) else f"idx{i}",
                     agg[i]["sum"] / n, agg[i]["max"], i))
    rows.sort(key=lambda r: r[1], reverse=True)

    print(f"\n=== 平均相对误差最大的前 {args.top} 维 ===")
    print(f"{'特征名':<32}{'平均相对误差':>14}{'最大相对误差':>14}  idx")
    for name, avg, mx, i in rows[:args.top]:
        flag = "  <== 偏差大" if avg > 0.02 else ""
        print(f"{name:<32}{avg:>14.4f}{mx:>14.4f}  {i:>3}{flag}")

    aligned = sum(1 for r in rows if r[1] <= 0.02)
    print(f"\n对齐维度 (平均误差<=2%): {aligned}/{ndim}")


if __name__ == "__main__":
    main()
