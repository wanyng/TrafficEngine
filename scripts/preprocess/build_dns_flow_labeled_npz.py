#!/usr/bin/env python3
"""基于 DNS 查询名生成流级弱标 npz。

规则:
- 只考虑 victim -> dns_server 的 UDP/53 查询流。
- 常见系统/软件背景域名排除。
- 非背景域名对应的流保留原 layer_a 家族标签。
- layer_b 默认写为 C2_control，表示 DNS/C2 发现或上线阶段的弱标签。
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import subprocess
from collections import defaultdict

import numpy as np


BACKGROUND_SUFFIXES = (
    "microsoft.com",
    "skype.com",
    "live.com",
    "bing.com",
    "msn.com",
    "azureedge.net",
    "googleapis.com",
    "gitlab.com",
)


DNS_QUERY_RE = re.compile(
    r"\.(\d+) > [0-9.]+\.53: .*?\b(?:A|AAAA|PTR|TXT|MX|CNAME)\? ([^ ]+)"
)


def _is_background_domain(qname: str, extra_suffixes: tuple[str, ...]) -> bool:
    qname = qname.rstrip(".").lower()
    return qname.endswith(BACKGROUND_SUFFIXES + extra_suffixes)


def _collect_suspicious_dns_ports(pcap_files: list[str], victim_ip: str,
                                  dns_ip: str, extra_suffixes: tuple[str, ...],
                                  allowlist: dict[str, set[str]] | None = None) -> dict:
    suspicious = defaultdict(set)
    qnames = defaultdict(dict)
    for pcap in sorted(set(pcap_files)):
        cmd = [
            "tcpdump", "-r", pcap, "-nn",
            "src", victim_ip, "and", "dst", dns_ip, "and", "udp", "and", "dst", "port", "53",
        ]
        out = subprocess.run(cmd, capture_output=True, text=True, check=False).stdout
        for line in out.splitlines():
            m = DNS_QUERY_RE.search(line)
            if not m:
                continue
            sport = int(m.group(1))
            qname = m.group(2).rstrip(".").lower()
            base = os.path.basename(pcap)
            if allowlist is not None:
                if qname not in allowlist.get(base, set()):
                    continue
            elif _is_background_domain(qname, extra_suffixes):
                continue
            suspicious[pcap].add(sport)
            qnames[pcap][sport] = qname
    return {"ports": suspicious, "qnames": qnames}


def _load_suspicious_csv(path: str) -> dict[str, set[str]]:
    allowlist: dict[str, set[str]] = defaultdict(set)
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            task_id = str(row.get("task_id", "")).strip()
            sample_name = str(row.get("样本名称", "")).strip()
            qname = str(row.get("查询域名", "")).strip().rstrip(".").lower()
            if not task_id or not sample_name or not qname:
                continue
            allowlist[f"{task_id}_{sample_name}.pcap"].add(qname)
    return allowlist


def _flow_is_suspicious_dns(flow_key, pcap_file: str, ports_by_pcap: dict,
                            victim_ip: str, dns_ip: str) -> bool:
    src, sp, dst, dp, proto = flow_key.tolist() if hasattr(flow_key, "tolist") else flow_key
    src, dst = str(src), str(dst)
    sp, dp, proto = int(sp), int(dp), int(proto)
    ports = ports_by_pcap.get(str(pcap_file), set())
    return (
        proto == 17
        and {src, dst} == {victim_ip, dns_ip}
        and 53 in {sp, dp}
        and bool({sp, dp} & ports)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="从 PCAP npz 生成 DNS 流级弱标数据集")
    parser.add_argument("--in", dest="input_path", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--victim-ip", default="192.168.100.10")
    parser.add_argument("--dns-ip", default="192.169.100.1")
    parser.add_argument("--layer-b", type=int, default=1)
    parser.add_argument("--extra-background-suffix", action="append", default=[])
    parser.add_argument("--suspicious-csv", default=None,
                        help="可选: 人工确认的可疑 DNS CSV；提供后以 CSV 精确白名单为准")
    args = parser.parse_args()

    z = np.load(args.input_path, allow_pickle=True)
    if "pcap_files" not in z.files:
        raise ValueError("Input npz must contain pcap_files")

    pcap_files = z["pcap_files"].astype(str)
    allowlist = _load_suspicious_csv(args.suspicious_csv) if args.suspicious_csv else None
    dns_info = _collect_suspicious_dns_ports(
        pcap_files.tolist(),
        args.victim_ip,
        args.dns_ip,
        tuple(s.lower().strip(".") for s in args.extra_background_suffix),
        allowlist=allowlist,
    )
    ports_by_pcap = dns_info["ports"]
    qnames_by_pcap = dns_info["qnames"]

    keep = np.array([
        _flow_is_suspicious_dns(k, p, ports_by_pcap, args.victim_ip, args.dns_ip)
        for k, p in zip(z["flow_keys"], pcap_files)
    ], dtype=bool)
    if not keep.any():
        raise RuntimeError("No suspicious DNS query flows matched")

    payload = {}
    row_qnames = []
    for k, p in zip(z["flow_keys"][keep], pcap_files[keep]):
        _src, sp, _dst, dp, _proto = k.tolist() if hasattr(k, "tolist") else k
        row_qnames.append(qnames_by_pcap[str(p)].get(int(sp), "")
                          or qnames_by_pcap[str(p)].get(int(dp), ""))

    for key in z.files:
        value = z[key]
        if key in {"flowstats", "pstats", "behavior", "layer_a", "layer_b",
                   "flow_keys", "pcap_files", "timestamps", "raw_labels"}:
            payload[key] = value[keep]
        else:
            payload[key] = value

    payload["layer_b"] = np.full(len(payload["layer_a"]), args.layer_b, dtype=np.int64)
    payload["dns_qname"] = np.array(row_qnames)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    np.savez_compressed(args.out, **payload)

    labels, counts = np.unique(payload["layer_a"], return_counts=True)
    qnames, qcounts = np.unique(payload["dns_qname"], return_counts=True)
    top_qnames = sorted(zip(qnames.tolist(), qcounts.astype(int).tolist()),
                        key=lambda item: item[1], reverse=True)[:20]
    print({
        "input": args.input_path,
        "output": args.out,
        "kept": int(keep.sum()),
        "dropped": int((~keep).sum()),
        "layer_a": dict(zip(labels.astype(int).tolist(), counts.astype(int).tolist())),
        "top_qnames": top_qnames,
    })


if __name__ == "__main__":
    main()
