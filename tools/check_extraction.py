#!/usr/bin/env python3
"""
tools/check_extraction.py

结构要素与行为特征提取一致率: 引擎 (C++) 提取的值与独立参考实现逐项比对。

  1. 流级 (参考: nfstream, 即训练数据 outputs/datasets/lab_integrated.npz 的提取结果)
     - 切流: 每个 pcap 的流集合 (协议 + 端口对 + 流数) 是否一致
     - 载荷字节 payload_bytes、76 维流统计特征 (相对误差 <= --tol 视为一致)
  2. TLS 握手结构要素 (参考: scapy 的 TLS 解析器, 与引擎解析代码相互独立)
     - ClientHello 是否存在、SNI 类型、ALPN 个数、是否提供 TLS1.3、密码套件数、扩展数、JA3
     - ServerHello 是否存在、协商版本

参考实现与引擎按同一抓包口径取数: 每个报文只取前 capture.snaplen 字节 (默认 1600, 与线上抓包一致),
报文被截断后不再拼接后续载荷 (GRO/TSO 合并的超长报文中, 握手尾部对引擎与参考都不可见)。

每个"提取要素" = 一条流的一个字段; 一致率 = 一致的要素数 / 参与比对的要素数。
报告按维度分别给出, 并给出全部要素的总体一致率。

用法:
  python tools/check_extraction.py --pcap-dir datasets/datasets --out-dir outputs/reports/extraction
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from concurrent.futures import ProcessPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dpkt  # noqa: E402
import numpy as np  # noqa: E402

GREASE = {0x0a0a + 0x1010 * i for i in range(16)}
TOR_SNI = re.compile(r"^www\.(?=[a-z2-7]*[2-7])[a-z2-7]{4,32}\.(com|net)$")
TLS_FIELDS = ["tls_ch", "sni_type", "alpn_n", "ch_tls13", "ch_ciphers", "ch_exts", "ja3", "tls_sh", "sh_version"]


# ---------------- 参考实现: scapy 解析 TLS ----------------
def sni_type(s: str | None) -> int:
    if not s:
        return 0
    if ":" in s or re.fullmatch(r"\d+\.\d+\.\d+\.\d+", s):
        return 2
    return 3 if TOR_SNI.match(s) else 1


def ref_client_hello(buf: bytes) -> dict:
    from scapy.layers.tls.record import TLS
    from scapy.layers.tls.handshake import TLSClientHello
    out = {"tls_ch": 0}
    if len(buf) < 6 or buf[0] != 0x16 or buf[5] != 0x01:
        return out
    # 握手消息被截断 (超过抓包长度) 时只比对"是否为 ClientHello", 其余字段不参与比对
    hs_len = int.from_bytes(buf[6:9], "big") if len(buf) >= 9 else 1 << 24
    if len(buf) < 9 + hs_len:
        return {"tls_ch": 1, "partial": True}
    try:
        rec = TLS(buf)
    except Exception:
        return {"tls_ch": 1, "partial": True}
    ch = rec.getlayer(TLSClientHello)
    if ch is None:
        return {"tls_ch": 1, "partial": True}
    ciphers = [c for c in (ch.ciphers or []) if c not in GREASE]
    exts, groups, pf, alpn, sni, tls13 = [], [], [], 0, None, False
    for e in ch.ext or []:
        t = getattr(e, "type", None)
        if t is None:
            continue
        if t not in GREASE:
            exts.append(t)
        if t == 0 and getattr(e, "servernames", None):
            sni = e.servernames[0].servername.decode("ascii", "replace")
        elif t == 16:
            alpn = len(getattr(e, "protocols", []) or [])
        elif t == 10:
            groups = [g for g in (getattr(e, "groups", []) or []) if g not in GREASE]
        elif t == 11:
            pf = list(getattr(e, "ecpl", []) or [])
        elif t == 43:
            tls13 = 0x0304 in (getattr(e, "versions", []) or [])
    j = lambda xs: "-".join(str(x) for x in xs)
    ja3 = f"{ch.version},{j(ciphers)},{j(exts)},{j(groups)},{j(pf)}"
    return {"tls_ch": 1, "sni_type": sni_type(sni), "alpn_n": alpn, "ch_tls13": int(tls13),
            "ch_ciphers": len(ciphers), "ch_exts": len(exts), "ja3": hashlib.md5(ja3.encode()).hexdigest()}


def ref_server_hello(buf: bytes) -> dict:
    from scapy.layers.tls.record import TLS
    from scapy.layers.tls.handshake import TLSServerHello
    out = {"tls_sh": 0}
    if len(buf) < 6 or buf[0] != 0x16 or buf[5] != 0x02:
        return out
    try:
        sh = TLS(buf).getlayer(TLSServerHello)
    except Exception:
        return out
    if sh is None:
        return out
    ver = sh.version
    for e in sh.ext or []:
        if getattr(e, "type", None) == 43 and getattr(e, "version", None):
            ver = e.version
    return {"tls_sh": 1, "sh_version": int(ver)}


def first_payloads(path: str, max_flows: int, snaplen: int = 1600) -> dict:
    """每条流 (协议, 端口对) -> 发起方/响应方按序号拼接的首批载荷 (各至多 4096 字节、6 段)。"""
    flows = collections.OrderedDict()
    with open(path, "rb") as fh:
        magic = fh.read(4); fh.seek(0)
        rd = dpkt.pcapng.Reader(fh) if magic == b"\x0a\x0d\x0d\x0a" else dpkt.pcap.Reader(fh)
        lt = rd.datalink()
        for ts, raw in rd:
            try:
                if lt == 1:
                    ip = dpkt.ethernet.Ethernet(raw).data
                elif lt == 113:
                    ip = dpkt.sll.SLL(raw).data
                else:
                    ip = dpkt.ip.IP(raw) if raw[0] >> 4 == 4 else dpkt.ip6.IP6(raw)
            except Exception:
                continue
            t = getattr(ip, "data", None)
            if not isinstance(t, dpkt.tcp.TCP):
                continue
            a, b = (bytes(ip.src), t.sport), (bytes(ip.dst), t.dport)
            key = (6,) + tuple(sorted((t.sport, t.dport)))
            st = flows.get(key)
            if st is None:
                if len(flows) >= max_flows:
                    continue
                st = flows[key] = {"init": a, "ts": int(ts), "dup": False,
                                   "buf": {0: b"", 1: b""}, "seq": {}, "segs": {0: 0, 1: 0}}
            elif st["init"] not in (a, b):
                st["dup"] = True          # 同端口对出现多个主机对, 无法与引擎输出一一对应
            d = 0 if a == st["init"] else 1
            pl = bytes(t.data)
            if len(pl) <= 1 or st["segs"][d] >= 6 or len(st["buf"][d]) >= 4096:
                continue
            if d in st["seq"] and t.seq != st["seq"][d]:
                if (t.seq - st["seq"][d]) % (1 << 32) > (1 << 31):
                    continue              # 重传
                st["segs"][d] = 6         # 缺口: 停止拼接
                continue
            st["seq"][d] = (t.seq + len(pl)) % (1 << 32)
            avail = max(0, min(len(pl), snaplen - (len(raw) - len(pl))))   # 与引擎相同的单包截断
            st["buf"][d] = (st["buf"][d] + pl[:avail])[:4096]
            st["segs"][d] = 6 if avail < len(pl) else st["segs"][d] + 1
    return flows


# ---------------- 引擎回放 ----------------
def run_engine(pcap: str, engine: str, config: str) -> tuple[list, list]:
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)   # 新环境 (如容器) 中仓库可能还没有 logs/
    tmp = tempfile.mkdtemp(prefix="extract_", dir=os.path.join(ROOT, "logs"))
    try:
        text = open(config, encoding="utf-8").read()
        for k, v in (("dir", json.dumps(tmp)), ("write_features", "true"), ("write_results", "true"),
                     ("write_evidence", "true"), ("write_explain", "false"), ("num_workers", "2"),
                     ("num_model_workers", "1")):
            text, n = re.subn(rf"^(\s*{k}:\s*)([^#\n]*)", lambda m: m.group(1) + v, text, count=1, flags=re.M)
            assert n == 1, k
        cfg = os.path.join(tmp, "c.yaml")
        open(cfg, "w", encoding="utf-8").write(text)
        r = subprocess.run([engine, "--config", cfg, "--pcap", pcap], cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{pcap}: rc={r.returncode} {r.stderr[-500:]}")
        load = lambda n: [json.loads(x) for x in open(os.path.join(tmp, n), encoding="utf-8")] \
            if os.path.exists(os.path.join(tmp, n)) else []
        return load("flow_features.jsonl"), load("detection_result.jsonl")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_file(job):
    pcap, py_rows, engine, config, tol, max_tls, snaplen = job
    warnings.filterwarnings("ignore")
    from scapy.all import load_layer
    load_layer("tls")
    feats, res = run_engine(pcap, engine, config)
    out = {"pcap": pcap, "flowset_ok": False, "pay": [0, 0], "feat": None, "feat_n": 0,
           "tls": {k: [0, 0] for k in TLS_FIELDS}}
    key = lambda p, a, b: (int(p),) + tuple(sorted((int(a), int(b))))
    eng = collections.defaultdict(list)
    for f in feats:
        eng[key(f["protocol"], f["src_port"], f["dst_port"])].append(f)
    py = collections.defaultdict(list)
    for r in py_rows:
        py[key(r[0], r[1], r[2])].append(r)
    out["flowset_ok"] = {k: len(v) for k, v in eng.items()} == {k: len(v) for k, v in py.items()}
    out["n_engine"], out["n_ref"] = sum(map(len, eng.values())), len(py_rows)
    ferr = None
    for k in set(eng) & set(py):
        if len(eng[k]) != 1 or len(py[k]) != 1:
            continue
        e = np.asarray(eng[k][0]["flowstats"], dtype=np.float64)
        p = py[k][0][3]
        ok = np.abs(e - p) <= tol * np.maximum(1.0, np.abs(p))
        ferr = ok.astype(int) if ferr is None else ferr + ok
        out["feat_n"] += 1
        out["pay"][1] += 1
        out["pay"][0] += int(eng[k][0]["payload_bytes"] == py[k][0][4])
    out["feat"] = ferr.tolist() if ferr is not None else None

    # TLS: 端口对唯一的 TCP 流, 引擎 ev 与 scapy 参考逐字段比对
    ref = first_payloads(pcap, max_tls, snaplen)
    det = collections.defaultdict(list)
    for r in res:
        det[key(r["protocol"], r["src_port"], r["dst_port"])].append(r)
    for k, st in ref.items():
        if st["dup"] or len(det.get(k, [])) != 1 or "ev" not in det[k][0]:
            continue
        ev = det[k][0]["ev"]
        if ev.get("ev_payload_pkts", 0) == 0:
            continue
        rc = ref_client_hello(st["buf"][0])
        rs = ref_server_hello(st["buf"][1])
        want = {**rc, **rs}
        got = {"tls_ch": int(ev["ev_tls_ch"]), "sni_type": int(ev["ev_sni_type"]), "alpn_n": int(ev["ev_alpn_n"]),
               "ch_tls13": int(ev["ev_ch_tls13"]), "ch_ciphers": int(ev["ev_ch_ciphers"]),
               "ch_exts": int(ev["ev_ch_exts"]), "ja3": ev.get("ja3", ""), "tls_sh": int(ev["ev_tls_sh"]),
               "sh_version": int(ev["ev_sh_version"])}
        for f in ("tls_ch", "tls_sh"):
            out["tls"][f][1] += 1
            out["tls"][f][0] += int(got[f] == want[f])
        if want["tls_ch"] and not want.get("partial"):
            for f in ("sni_type", "alpn_n", "ch_tls13", "ch_ciphers", "ch_exts", "ja3"):
                out["tls"][f][1] += 1
                out["tls"][f][0] += int(got[f] == want[f])
        if want["tls_sh"]:
            out["tls"]["sh_version"][1] += 1
            out["tls"]["sh_version"][0] += int(got["sh_version"] == want["sh_version"])
    return out


def main():
    ap = argparse.ArgumentParser(description="结构要素与行为特征提取一致率 (引擎 vs 独立参考实现)")
    ap.add_argument("--pcap-dir", default="datasets/datasets")
    ap.add_argument("--npz", default="outputs/datasets/lab_integrated.npz", help="nfstream 提取结果 (参考)")
    ap.add_argument("--engine", default="engine/build/traffic-engine")
    ap.add_argument("--config", default="configs/engine_config.yaml")
    ap.add_argument("--out-dir", default="outputs/reports/extraction")
    ap.add_argument("--tol", type=float, default=1e-3, help="流统计特征的相对误差容差")
    ap.add_argument("--max-tls-flows", type=int, default=300, help="每个 pcap 至多比对的 TCP 流数 (scapy 较慢)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) // 2))
    args = ap.parse_args()
    os.chdir(ROOT)

    d = np.load(args.npz, allow_pickle=True)
    names = [str(x) for x in d["feature_names"]]
    by_file = collections.defaultdict(list)
    for f, k, fs, pb in zip(d["pcap_files"], d["flow_keys"], d["flowstats"], d["payload_bytes"]):
        by_file[os.path.normpath(str(f))].append((k[4], k[1], k[3], fs.astype(np.float64), int(pb)))
    files = sorted(set(glob.glob(os.path.join(args.pcap_dir, "**", "*.pcap"), recursive=True))
                   | set(glob.glob(os.path.join(args.pcap_dir, "**", "*.pcapng"), recursive=True)))
    import yaml
    snaplen = int(((yaml.safe_load(open(args.config, encoding="utf-8")) or {}).get("capture") or {}).get("snaplen", 1600))
    jobs = [(f, by_file.get(os.path.normpath(f), []), args.engine, args.config, args.tol, args.max_tls_flows, snaplen)
            for f in files]
    print(f"[extract] {len(files)} 个 pcap, 并行 {args.workers}")
    res = []
    with ProcessPoolExecutor(args.workers) as ex:
        for i, r in enumerate(ex.map(check_file, jobs), 1):
            res.append(r)
            if i % 200 == 0 or i == len(files):
                print(f"[extract] {i}/{len(files)}", flush=True)

    feat_ok = np.sum([r["feat"] for r in res if r["feat"] is not None], axis=0)
    feat_n = sum(r["feat_n"] for r in res)
    dims = []
    dims.append(("切流 (每个 pcap 流集合一致)", sum(r["flowset_ok"] for r in res), len(res)))
    dims.append(("载荷字节 payload_bytes", sum(r["pay"][0] for r in res), sum(r["pay"][1] for r in res)))
    dims.append((f"76 维流统计特征 (相对误差 <= {args.tol:g})", int(feat_ok.sum()), feat_n * len(names)))
    tls = {f: [sum(r["tls"][f][0] for r in res), sum(r["tls"][f][1] for r in res)] for f in TLS_FIELDS}
    tls_names = {"tls_ch": "是否为 TLS ClientHello", "sni_type": "SNI 类型", "alpn_n": "ALPN 个数",
                 "ch_tls13": "是否提供 TLS1.3", "ch_ciphers": "密码套件数", "ch_exts": "扩展数", "ja3": "JA3 指纹",
                 "tls_sh": "是否为 TLS ServerHello", "sh_version": "协商 TLS 版本"}
    for f in TLS_FIELDS:
        dims.append((f"TLS {tls_names[f]}", tls[f][0], tls[f][1]))
    elem_ok = sum(x[1] for x in dims[1:])
    elem_n = sum(x[2] for x in dims[1:])

    per_feat = {names[i]: round(float(feat_ok[i]) / feat_n, 6) for i in range(len(names))}
    rep = {"files": len(res), "snaplen": snaplen, "flows_engine": sum(r["n_engine"] for r in res), "flows_ref": sum(r["n_ref"] for r in res),
           "dimensions": [{"name": n, "consistent": int(a), "total": int(b), "rate": round(a / b, 6) if b else None}
                          for n, a, b in dims],
           "overall_elements": {"consistent": int(elem_ok), "total": int(elem_n), "rate": round(elem_ok / elem_n, 6)},
           "per_feature_rate": per_feat}
    os.makedirs(args.out_dir, exist_ok=True)
    json.dump(rep, open(os.path.join(args.out_dir, "report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    L = ["# 结构要素与行为特征提取一致率", "",
         f"- 数据: `{args.pcap_dir}` 共 {len(res)} 个 pcap; 引擎切出 {rep['flows_engine']} 条流, nfstream 参考 {rep['flows_ref']} 条",
         "- 参考实现: 流级为 nfstream (训练数据提取), TLS 握手为 scapy 的 TLS 解析器, 均与引擎代码相互独立",
         f"- 抓包口径: 每个报文取前 {snaplen} 字节 (capture.snaplen), 引擎与参考一致",
         "- 每个提取要素 = 一条流的一个字段; 总体一致率 = 一致的要素数 / 参与比对的要素数 (切流按文件计, 不计入总体)", "",
         "| 维度 | 一致 | 参与比对 | 一致率 |", "|---|---:|---:|---:|"]
    L += [f"| {x['name']} | {x['consistent']} | {x['total']} | {x['rate']:.4%} |" for x in rep["dimensions"] if x["total"]]
    o = rep["overall_elements"]
    L += [f"| **全部提取要素** | {o['consistent']} | {o['total']} | **{o['rate']:.4%}** |", "",
          "## 一致率低于 100% 的流统计特征", "", "| 特征 | 一致率 |", "|---|---:|"]
    L += [f"| {k} | {v:.4%} |" for k, v in sorted(per_feat.items(), key=lambda x: x[1]) if v < 1][:10]
    open(os.path.join(args.out_dir, "report.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    for x in rep["dimensions"]:
        if x["total"]:
            print(f"[extract] {x['name']:<36} {x['consistent']}/{x['total']} = {x['rate']:.4%}")
    print(f"[extract] 全部提取要素 {o['consistent']}/{o['total']} = {o['rate']:.4%}  -> {args.out_dir}/report.md")


if __name__ == "__main__":
    main()
