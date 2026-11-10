#!/usr/bin/env python3
"""
tools/evaluate_engine.py

系统级评估: 用 C++ 在线引擎 (规则 + 模型 + 无载荷判定, 与部署一致) 离线回放已标注 pcap,
把每条流的引擎结论与目录约定的真值对比, 输出准确率、各类 P/R/F1、误报/漏报率与判定来源分布。

标签约定与 tools/build_lab_dataset.py 相同: <pcap-dir>/<layer_a 类名>/[<tunnel|c2|scan|exfil>/]*.pcap[ng]。

两种用法:
  # 1) 复现: 只统计训练时划出的测试集流 (与模型级报告同口径, 由 train_lab_lgbm.py 生成 split_test.npz)
  python tools/evaluate_engine.py --pcap-dir datasets/datasets \\
      --split outputs/models/lgbm_integrated/split_test.npz --out-dir outputs/reports/engine_eval

  # 2) 在新的已标注数据上测试 (该目录的流全部参与评估)
  python tools/evaluate_engine.py --pcap-dir /path/to/labeled_pcaps --out-dir outputs/reports/engine_eval_new

  # 3) 未知类别测试: 目录内全是训练中没有的流量 (如 datasets/unknown_eval), 统计被判 unknown 的比例
  python tools/evaluate_engine.py --pcap-dir datasets/unknown_eval --unknown --out-dir outputs/reports/engine_eval_unknown

未知类别拒识 (model.unknown_enabled) 改判的流 label_a=unknown、decision_source_a=ood:
已知类别数据上它们计为错误 (准确率含拒识), 报告另给出拒识率与"已接受部分"的准确率;
误报率只统计 normal 被判为具体攻击/代理类 (告警), normal 被判 unknown 单独列出。

无载荷流 (只有握手/断连/keepalive) 引擎不做分类, 单独计数, 不计入准确率。
引擎配置 capture.offline_bpf=true 时, 回放按 capture.bpf_filter 过滤报文 (如 DNS/NTP),
被过滤的流量与线上一样不进入检测, 也不出现在评估中。
"""
from __future__ import annotations

import argparse
import collections
import csv
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import yaml  # noqa: E402
from sklearn.metrics import accuracy_score, confusion_matrix, precision_recall_fscore_support  # noqa: E402

from data.label_utils import enforce_layer_b_hierarchy  # noqa: E402
from data.pcap_loader import label_pcap_file  # noqa: E402

PCAPNG_MAGIC = b"\x0a\x0d\x0d\x0a"


def list_pcaps(root: str) -> list[str]:
    files = set()
    for pat in ("*.pcap", "*.pcapng"):
        files.update(glob.glob(os.path.join(root, "**", pat), recursive=True))
    return sorted(files)


def flow_key(proto, port_a, port_b, ts_sec) -> tuple:
    """同一 pcap 内唯一标识一条流: 协议 + 无向端口对 + 首包秒 (引擎 IP 已脱敏, 不能用 IP)。"""
    return (int(proto),) + tuple(sorted((int(port_a), int(port_b)))) + (int(ts_sec),)


def make_engine_config(base_path: str, log_dir: str, threads: int,
                       layer_a: str | None, layer_b: str | None, rules: str | None,
                       ood: str | None = None, unknown: bool = True) -> str:
    text = open(base_path, encoding="utf-8").read()

    def setkey(key: str, value: str):
        nonlocal text
        pat = re.compile(rf"^(\s*{re.escape(key)}:\s*)([^#\n]*)(.*)$", re.M)
        assert len(pat.findall(text)) == 1, f"engine config 中 {key} 不唯一或不存在"
        text = pat.sub(lambda m: f"{m.group(1)}{value}{'  ' + m.group(3) if m.group(3) else ''}", text)

    setkey("dir", json.dumps(log_dir))
    setkey("write_results", "true")
    setkey("write_features", "false")
    setkey("write_explain", "false")       # 评估只需结论, SHAP 解释不影响判定
    setkey("num_workers", str(threads))
    setkey("num_model_workers", str(threads))
    if layer_a:
        setkey("layer_a_path", json.dumps(layer_a))
    if layer_b:
        setkey("layer_b_path", json.dumps(layer_b))
    if rules:
        setkey("rules_path", json.dumps(rules))
    if ood:
        setkey("ood_path", json.dumps(ood))
    setkey("unknown_enabled", "true" if unknown else "false")
    path = os.path.join(log_dir, "engine_config.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def run_one(pcap: str, args, tmp_root: str) -> tuple[str, list[dict], float]:
    log_dir = tempfile.mkdtemp(dir=tmp_root)
    try:
        cfg = make_engine_config(args.config, log_dir, args.engine_threads,
                                 args.layer_a, args.layer_b, args.rules, args.ood, not args.no_unknown)
        t0 = time.time()
        r = subprocess.run([args.engine, "--config", cfg, "--pcap", pcap],
                           cwd=ROOT, capture_output=True, text=True, timeout=args.timeout)
        dt = time.time() - t0
        if r.returncode != 0:
            raise RuntimeError(f"引擎处理失败 {pcap} (rc={r.returncode}):\n{r.stderr[-1500:]}")
        res_path = os.path.join(log_dir, "detection_result.jsonl")
        rows = [json.loads(x) for x in open(res_path, encoding="utf-8")] if os.path.exists(res_path) else []
        return pcap, rows, dt
    finally:
        shutil.rmtree(log_dir, ignore_errors=True)


def ts_seconds(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def per_class_table(y_true, y_pred, names):
    p, r, f, n = precision_recall_fscore_support(y_true, y_pred, labels=names, zero_division=0)
    return [{"class": c, "precision": round(float(pi), 4), "recall": round(float(ri), 4),
             "f1": round(float(fi), 4), "support": int(ni)}
            for c, pi, ri, fi, ni in zip(names, p, r, f, n) if ni > 0]


def layer_metrics(y_true, y_pred, names):
    present = [c for c in names if c in set(y_true)]
    _, _, f, _ = precision_recall_fscore_support(y_true, y_pred, labels=present, zero_division=0, average=None)
    labels_cm = present + sorted(set(y_pred) - set(present))
    return {
        "n": len(y_true),
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4) if y_true else None,
        "macro_f1": round(float(np.mean(f)), 4) if len(f) else None,
        "per_class": per_class_table(y_true, y_pred, present),
        "confusion_matrix": {"labels": labels_cm,
                             "matrix": confusion_matrix(y_true, y_pred, labels=labels_cm).tolist() if y_true else []},
    }


def unknown_metrics(y_true, y_pred) -> dict:
    """拒识率、已接受部分准确率; 按真值类别给出拒识率。"""
    yt, yp = np.array(y_true), np.array(y_pred)
    unk = yp == "unknown"
    acc = (yp[~unk] == yt[~unk]).mean() if (~unk).any() else None
    return {"unknown_rate": round(float(unk.mean()), 4) if len(yp) else None,
            "accuracy_accepted": round(float(acc), 4) if acc is not None else None,
            "unknown_rate_by_class": {c: round(float(unk[yt == c].mean()), 4) for c in sorted(set(y_true))}}


def write_markdown(rep: dict, path: str):
    a, b = rep["layer_a"], rep["layer_b"]
    if rep.get("unknown_eval"):
        u = rep["unknown_eval"]
        L = ["# 未知类别测试报告 (C++ 引擎离线回放)", "",
             f"- 数据目录: `{rep['pcap_dir']}` (全部为训练中未出现的流量, 期望判为 unknown)",
             f"- pcap 文件 {rep['files']} 个; 参与评估 {rep['evaluated_flows']} 条; 无载荷流 {rep['no_payload_flows']} 条",
             f"- 抓包过滤: `{rep['capture_filter'] or '未启用'}`", "",
             "| 来源 | 流数 | 判为 unknown | 判为 normal | 判为其他已知类 | 未拒识时最常见的判定 |",
             "|---|---:|---:|---:|---:|---|"]
        for src, s in u["by_source"].items():
            L.append(f"| {src} | {s['n']} | {s['unknown']:.1%} | {s['normal']:.1%} | {s['known']:.1%} | {s['top']} |")
        L += ["", "逐流预测见同目录 `predictions.csv`。", ""]
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(L))
        return
    L = ["# 系统级评估报告 (C++ 引擎离线回放)", "",
         f"- 数据目录: `{rep['pcap_dir']}`; 评估范围: {rep['scope']}",
         f"- pcap 文件 {rep['files']} 个; 引擎输出流 {rep['engine_flows']} 条; 参与评估 {rep['evaluated_flows']} 条",
         f"- 无载荷流 (不分类) {rep['no_payload_flows']} 条; 引擎回放累计耗时 (各进程之和) {rep['engine_seconds']:.1f}s",
         f"- 抓包过滤 (与线上一致, 不匹配的报文不进入检测): `{rep['capture_filter'] or '未启用'}`", ""]
    if rep.get("split_expected") is not None:
        L.insert(4, f"- 测试集流 {rep['split_expected']} 条, 与引擎输出配对 {rep['split_matched']} 条 "
                    f"({100 * rep['split_matched'] / max(1, rep['split_expected']):.2f}%)")
    L += ["## 总体指标", "", "| 层 | 样本 | 准确率 | Macro F1 |", "|---|---:|---:|---:|",
          f"| A 工具/协议 | {a['n']} | {a['accuracy']} | {a['macro_f1']} |",
          f"| B 行为阶段 | {b['n']} | {b['accuracy']} | {b['macro_f1']} |", ""]
    if rep.get("unknown_a"):
        u = rep["unknown_a"]
        L += [f"- 未知类别拒识: {'启用' if rep['unknown_enabled'] else '关闭'}; 拒识率 {u['unknown_rate']:.4f}"
              f" (上表准确率把拒识计为错误); 已接受部分的准确率 {u['accuracy_accepted']}", ""]
    if rep.get("false_positive_rate") is not None:
        L += [f"- 误报率 (normal 被判为具体攻击/代理类): {rep['false_positive_rate']:.4f}",
              f"- normal 被判为 unknown 的比例: {rep['normal_unknown_rate']:.4f}",
              f"- 漏报率 (非 normal 被判为 normal): {rep['false_negative_rate']:.4f}", ""]
    ub = (rep.get("unknown_a") or {}).get("unknown_rate_by_class", {})
    for title, m in (("层 A 各类别", a), ("层 B 各类别", b)):
        L += [f"## {title}", "", "| 类别 | Precision | Recall | F1 | 样本 | 拒识率 |", "|---|---:|---:|---:|---:|---:|"]
        L += [f"| {r['class']} | {r['precision']} | {r['recall']} | {r['f1']} | {r['support']} | "
              f"{ub.get(r['class'], 0) if m is a else '-'} |" for r in m["per_class"]]
        L.append("")
    L += ["## 层 A 判定来源分布", "", "| 类别 | " + " | ".join(rep["sources"]) + " |",
          "|---|" + "---:|" * len(rep["sources"])]
    for cls, cnt in rep["source_by_class"].items():
        L.append(f"| {cls} | " + " | ".join(str(cnt.get(s, 0)) for s in rep["sources"]) + " |")
    L += ["", "混淆矩阵与逐流预测见同目录 `report.json`、`predictions.csv`。", ""]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L))


def main():
    ap = argparse.ArgumentParser(description="C++ 引擎离线回放的系统级评估")
    ap.add_argument("--pcap-dir", required=True, help="已标注 pcap 根目录 (目录约定同 build_lab_dataset)")
    ap.add_argument("--split", default=None, help="train_lab_lgbm.py 生成的 split_test.npz; 给出时只评估测试集流")
    ap.add_argument("--schema", default="configs/label_schema.yaml")
    ap.add_argument("--engine", default="engine/build/traffic-engine")
    ap.add_argument("--config", default="configs/engine_config.yaml")
    ap.add_argument("--layer-a", default=None, help="覆盖引擎配置中的 layer A 模型路径")
    ap.add_argument("--layer-b", default=None, help="覆盖引擎配置中的 layer B 模型路径")
    ap.add_argument("--rules", default=None, help="覆盖引擎配置中的规则文件路径")
    ap.add_argument("--ood", default=None, help="覆盖引擎配置中的未知类别拒识文件路径")
    ap.add_argument("--no-unknown", action="store_true", help="关闭未知类别拒识 (闭集评估, 对比用)")
    ap.add_argument("--unknown", action="store_true",
                    help="目录内全部是训练中未出现的流量, 真值记为 unknown, 按顶层子目录统计拒识率")
    ap.add_argument("--out-dir", default="outputs/reports/engine_eval")
    ap.add_argument("--workers", type=int, default=max(1, min(12, (os.cpu_count() or 4) // 4)),
                    help="并行回放的引擎进程数")
    ap.add_argument("--engine-threads", type=int, default=2, help="每个引擎进程的 worker/模型线程数")
    ap.add_argument("--timeout", type=int, default=3600, help="单个 pcap 回放超时 (秒)")
    args = ap.parse_args()

    os.chdir(ROOT)
    schema = yaml.safe_load(open(args.schema, encoding="utf-8"))
    a_names = [schema["layer_a"]["classes"][i] for i in sorted(schema["layer_a"]["classes"])]
    b_names = [schema["layer_b"]["classes"][i] for i in sorted(schema["layer_b"]["classes"])]
    a_id2name = {int(i): n for i, n in schema["layer_a"]["classes"].items()}
    b_id2name = {int(i): n for i, n in schema["layer_b"]["classes"].items()}

    files = list_pcaps(args.pcap_dir)
    expected = None
    if args.split:
        sp = np.load(args.split, allow_pickle=True)
        expected = collections.defaultdict(collections.Counter)
        for f, k, ts, a, b in zip(sp["pcap_files"], sp["flow_keys"], sp["timestamps"], sp["layer_a"], sp["layer_b"]):
            expected[os.path.normpath(str(f))][flow_key(k[4], k[1], k[3], int(ts) // 1000)] += 1
        files = [f for f in files if os.path.normpath(f) in expected]
    if not files:
        raise SystemExit(f"[eval] {args.pcap_dir} 下没有可评估的 pcap 文件")
    print(f"[eval] 回放 {len(files)} 个 pcap, 并行 {args.workers} 个引擎进程")

    os.makedirs(args.out_dir, exist_ok=True)
    tmp_root = tempfile.mkdtemp(prefix=".tmp_eval_", dir=args.out_dir)
    y_a, p_a, y_b, p_b, preds, sources = [], [], [], [], [], []
    src_by_class = collections.defaultdict(collections.Counter)
    n_engine = n_nopayload = n_matched = 0
    engine_seconds = 0.0
    try:
        with ThreadPoolExecutor(args.workers) as ex:
            for done, (pcap, rows, dt) in enumerate(ex.map(lambda f: run_one(f, args, tmp_root), files), 1):
                engine_seconds += dt
                if args.unknown:
                    true_a = true_b = "unknown"
                    source = os.path.relpath(pcap, args.pcap_dir).split(os.sep)[0]
                else:
                    ta, tb = label_pcap_file(pcap, args.pcap_dir, schema)
                    tb = int(enforce_layer_b_hierarchy(np.array([ta]), np.array([tb]), schema)[0])
                    true_a, true_b = a_id2name[ta], b_id2name[tb]
                    source = true_a
                want = expected[os.path.normpath(pcap)].copy() if expected is not None else None
                for r in rows:
                    n_engine += 1
                    if want is not None:
                        k = flow_key(r["protocol"], r["src_port"], r["dst_port"], ts_seconds(r["ts"]))
                        if want[k] <= 0:
                            continue           # 训练/验证集的流, 不参与评估
                        want[k] -= 1
                        n_matched += 1
                    src = r.get("decision_source_a", "none")
                    src_by_class[source][src] += 1
                    if src == "no_payload":
                        n_nopayload += 1
                        continue
                    y_a.append(true_a); p_a.append(r.get("label_a", "unknown"))
                    y_b.append(true_b); p_b.append(r.get("label_b", "B0_none"))
                    preds.append([pcap, r["protocol"], r["src_port"], r["dst_port"], r["ts"],
                                  true_a, p_a[-1], true_b, p_b[-1], src, r.get("pre_ood_label_a", ""),
                                  r.get("ood_distance", "")])
                    sources.append(source)
                if done % 100 == 0 or done == len(files):
                    print(f"[eval] {done}/{len(files)} 文件完成")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    cap_cfg = (yaml.safe_load(open(args.config, encoding="utf-8")) or {}).get("capture", {}) or {}
    rep = {
        "pcap_dir": args.pcap_dir,
        "capture_filter": cap_cfg.get("bpf_filter") if cap_cfg.get("offline_bpf", True) else None,
        "scope": f"测试集流 ({args.split})" if args.split else "目录内全部流",
        "files": len(files), "engine_flows": n_engine, "evaluated_flows": len(y_a),
        "no_payload_flows": n_nopayload, "engine_seconds": engine_seconds,
        "split_expected": int(sum(sum(c.values()) for c in expected.values())) if expected is not None else None,
        "split_matched": n_matched if expected is not None else None,
        "unknown_enabled": not args.no_unknown,
        "layer_a": layer_metrics(y_a, p_a, a_names),
        "layer_b": layer_metrics(y_b, p_b, b_names),
        "unknown_a": unknown_metrics(y_a, p_a),
    }
    if args.unknown:
        by = {}
        for s in sorted(set(sources)):
            pa = [p for p, ss in zip(p_a, sources) if ss == s]
            n = len(pa)
            known = [p for p in pa if p not in ("unknown", "normal")]
            by[s] = {"n": n, "unknown": pa.count("unknown") / n, "normal": pa.count("normal") / n,
                     "known": len(known) / n,
                     "top": ", ".join(f"{k} {v}" for k, v in collections.Counter(
                         p for p in pa if p != "unknown").most_common(3))}
        rep["unknown_eval"] = {"by_source": by}
    if "normal" in set(y_a):
        ya, pa = np.array(y_a), np.array(p_a)
        neg, pos = ya == "normal", ya != "normal"
        rep["false_positive_rate"] = round(float(((pa[neg] != "normal") & (pa[neg] != "unknown")).mean()), 4)
        rep["normal_unknown_rate"] = round(float((pa[neg] == "unknown").mean()), 4)
        rep["false_negative_rate"] = round(float((pa[pos] == "normal").mean()), 4) if pos.any() else None
    rep["sources"] = sorted({s for c in src_by_class.values() for s in c})
    rep["source_by_class"] = {c: dict(src_by_class[c]) for c in list(a_names) + sorted(src_by_class)
                              if c in src_by_class}

    with open(os.path.join(args.out_dir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(args.out_dir, "predictions.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["pcap", "protocol", "src_port", "dst_port", "ts", "true_a", "pred_a", "true_b", "pred_b",
                    "source_a", "pre_ood_label_a", "ood_distance"])
        w.writerows(preds)
    write_markdown(rep, os.path.join(args.out_dir, "report.md"))

    a, b = rep["layer_a"], rep["layer_b"]
    print(f"[eval] 层A acc={a['accuracy']} macroF1={a['macro_f1']} | 层B acc={b['accuracy']} macroF1={b['macro_f1']}"
          f" | 参与评估 {len(y_a)} 条, 无载荷 {n_nopayload} 条")
    if expected is not None:
        print(f"[eval] 测试集配对 {n_matched}/{rep['split_expected']}")
    print(f"[eval] 拒识率 {rep['unknown_a']['unknown_rate']} 已接受部分准确率 {rep['unknown_a']['accuracy_accepted']}")
    if "false_positive_rate" in rep:
        print(f"[eval] 误报率 {rep['false_positive_rate']} (normal 判 unknown {rep['normal_unknown_rate']}) "
              f"漏报率 {rep['false_negative_rate']}")
    if args.unknown:
        for s, v in rep["unknown_eval"]["by_source"].items():
            print(f"[eval] 未知流量 {s}: {v['n']} 条, 判 unknown {v['unknown']:.1%}, normal {v['normal']:.1%}, "
                  f"其他已知类 {v['known']:.1%}")
    print(f"[eval] 报告 -> {args.out_dir}/report.md")


if __name__ == "__main__":
    main()
