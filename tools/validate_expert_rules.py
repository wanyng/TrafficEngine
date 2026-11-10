#!/usr/bin/env python3
"""
tools/validate_expert_rules.py

专家规则逐条验证: 用 C++ 引擎回放已标注数据 (以及可选的未知类别数据), 统计 rules/expert_rules.yaml
中每条规则在各真实类别上的命中数, 给出精确率、对目标类的召回率、在 normal 与未知流量上的命中数。
专家规则由人工依据协议机制编写, 不从数据学习, 因此在全部数据上验证 (不区分训练/测试)。

同时输出逐流的协议结构要素 (flows.csv.gz), 供分析与复核。

用法:
  python tools/validate_expert_rules.py --pcap-dir datasets/datasets --unknown-dir datasets/unknown_eval \\
      --out-dir outputs/reports/expert_rules
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import numpy as np  # noqa: E402
import yaml  # noqa: E402

from data.label_utils import enforce_layer_b_hierarchy  # noqa: E402
from data.pcap_loader import label_pcap_file  # noqa: E402
from evaluate_engine import list_pcaps, run_one  # noqa: E402

EV_FIELDS = None   # 由引擎输出的 ev 对象确定


def collect(pcap_dir, unknown, args, schema, tmp_root):
    a_id2name = {int(i): n for i, n in schema["layer_a"]["classes"].items()}
    b_id2name = {int(i): n for i, n in schema["layer_b"]["classes"].items()}
    files = list_pcaps(pcap_dir)
    out = []
    with ThreadPoolExecutor(args.workers) as ex:
        for done, (pcap, rows, _) in enumerate(ex.map(lambda f: run_one(f, args, tmp_root), files), 1):
            if unknown:
                ta, tb = "unknown", "unknown"
                src = "unknown:" + os.path.relpath(pcap, pcap_dir).split(os.sep)[0]
            else:
                a, b = label_pcap_file(pcap, pcap_dir, schema)
                b = int(enforce_layer_b_hierarchy(np.array([a]), np.array([b]), schema)[0])
                ta, tb = a_id2name[a], b_id2name[b]
                src = ta
            for r in rows:
                if r.get("decision_source_a") == "no_payload":
                    continue
                out.append({"pcap": os.path.relpath(pcap, ROOT), "source": src, "true_a": ta, "true_b": tb,
                            "label_a": r.get("label_a"), "label_b": r.get("label_b"),
                            "decision_source_a": r.get("decision_source_a"),
                            "expert_hits": r.get("expert_hits", []), "tags": r.get("tags", []),
                            "ev": r.get("ev", {})})
            if done % 200 == 0 or done == len(files):
                print(f"[expert] {pcap_dir}: {done}/{len(files)} 文件", flush=True)
    return out


def summarize(flows, rules):
    by_class = collections.Counter(f["true_a"] for f in flows)
    rep = []
    for r in rules:
        rid = r["id"]
        hits = [f for f in flows if rid in f["expert_hits"]]
        cnt = collections.Counter(f["true_a"] for f in hits)
        item = {"id": rid, "layer": r.get("layer", "a"), "label": r.get("label"), "tags": r.get("tags", []),
                "hits": len(hits), "hits_by_class": dict(cnt.most_common()),
                "normal_hits": cnt.get("normal", 0), "unknown_hits": cnt.get("unknown", 0)}
        lab = r.get("label")
        if lab and r.get("layer", "a") == "a":
            known = [f for f in hits if f["true_a"] != "unknown"]
            tp = sum(f["true_a"] == lab for f in known)
            item["precision"] = round(tp / len(known), 4) if known else None
            item["recall"] = round(tp / by_class[lab], 4) if by_class.get(lab) else None
        elif lab:
            known = [f for f in hits if f["true_b"] != "unknown"]
            tp = sum(f["true_b"] == lab for f in known)
            item["precision"] = round(tp / len(known), 4) if known else None
            nb = sum(f["true_b"] == lab for f in flows)
            item["recall"] = round(tp / nb, 4) if nb else None
        rep.append(item)
    return rep, by_class


def write_markdown(rep, by_class, path, rules):
    L = ["# 专家规则逐条验证", "",
         "专家规则依据协议机制人工编写, 不从数据学习; 在全部已标注流量与未知类别流量上统计命中情况。", "",
         "| 规则 | 层 | 结论 | 标记 | 命中流数 | 精确率 | 目标类召回率 | normal 命中 | 未知流量命中 | 命中的真实类别 (前 4) |",
         "|---|---|---|---|---:|---:|---:|---:|---:|---|"]
    for it in rep:
        top = ", ".join(f"{k} {v}" for k, v in list(it["hits_by_class"].items())[:4])
        L.append(f"| `{it['id']}` | {it['layer']} | {it['label'] or '-'} | {', '.join(it['tags']) or '-'} | {it['hits']} | "
                 f"{it.get('precision', '-')} | {it.get('recall', '-')} | {it['normal_hits']} | {it['unknown_hits']} | {top} |")
    L += ["", "## 规则说明与依据", ""]
    for r in rules:
        L.append(f"- `{r['id']}`: {r.get('explanation_zh', '')}")
        if r.get("ref"):
            L.append(f"  依据: {r['ref']}")
    L += ["", "## 各类别流数", "", "| 类别 | 流数 |", "|---|---:|"]
    L += [f"| {k} | {v} |" for k, v in sorted(by_class.items())]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser(description="专家规则逐条验证 (引擎回放)")
    ap.add_argument("--pcap-dir", default="datasets/datasets")
    ap.add_argument("--unknown-dir", default="datasets/unknown_eval")
    ap.add_argument("--schema", default="configs/label_schema.yaml")
    ap.add_argument("--expert-rules", default="rules/expert_rules.yaml")
    ap.add_argument("--engine", default="engine/build/traffic-engine")
    ap.add_argument("--config", default="configs/engine_config.yaml")
    ap.add_argument("--out-dir", default="outputs/reports/expert_rules")
    ap.add_argument("--workers", type=int, default=max(1, min(12, (os.cpu_count() or 4) // 4)))
    ap.add_argument("--engine-threads", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=3600)
    args = ap.parse_args()
    # run_one 需要的其余参数: 用引擎配置中的模型/规则, 关闭拒识 (只看规则命中)
    args.layer_a = args.layer_b = args.rules = args.ood = None
    args.no_unknown = True

    os.chdir(ROOT)
    schema = yaml.safe_load(open(args.schema, encoding="utf-8"))
    rules = (yaml.safe_load(open(args.expert_rules, encoding="utf-8")) or {}).get("rules") or []
    os.makedirs(args.out_dir, exist_ok=True)
    tmp_root = tempfile.mkdtemp(prefix=".tmp_expert_", dir=args.out_dir)
    try:
        flows = collect(args.pcap_dir, False, args, schema, tmp_root)
        if args.unknown_dir and os.path.isdir(args.unknown_dir):
            flows += collect(args.unknown_dir, True, args, schema, tmp_root)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    rep, by_class = summarize(flows, rules)
    with open(os.path.join(args.out_dir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump({"rules": rep, "flows_by_class": dict(by_class)}, fh, ensure_ascii=False, indent=2)
    write_markdown(rep, by_class, os.path.join(args.out_dir, "report.md"), rules)

    ev_names = sorted({k for f in flows for k in f["ev"]})
    with gzip.open(os.path.join(args.out_dir, "flows.csv.gz"), "wt", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["pcap", "source", "true_a", "true_b", "label_a", "label_b", "decision_source_a",
                    "expert_hits", "tags"] + ev_names)
        for f in flows:
            w.writerow([f["pcap"], f["source"], f["true_a"], f["true_b"], f["label_a"], f["label_b"],
                        f["decision_source_a"], ";".join(f["expert_hits"]), ";".join(f["tags"])]
                       + [f["ev"].get(k, "") for k in ev_names])
    for it in rep:
        print(f"[expert] {it['id']:<28} 命中 {it['hits']:>6}  精确率 {it.get('precision', '-')}  "
              f"召回 {it.get('recall', '-')}  normal {it['normal_hits']}  未知 {it['unknown_hits']}")
    print(f"[expert] 报告 -> {args.out_dir}/report.md; 逐流结构要素 -> {args.out_dir}/flows.csv.gz")


if __name__ == "__main__":
    main()
