#!/usr/bin/env python3
"""
tools/clean_datasets.py

从公开数据集 / 自采数据包中挑出标签可信的连接, 按原样复制这些连接的报文到新 pcap
(不改写、不重分段), 供 tools/build_lab_dataset.py 使用。每个子命令同时写出清单
manifest.csv 与说明 CLEANING.md, 便于复核与写入技术报告。

子命令:
  tor           CIC-Darknet2020 tor 抓包: 只保留连向 Tor 中继的 TCP 连接。
                原始抓包里大部分是采集机的 RDP、DNS、NTP、Windows 后台等背景流量,
                按文件打标签会把它们标成 tor。中继判定依据 (满足其一):
                  A. 该端点出现过 Tor 链路握手: ClientHello 的 SNI 为 Tor 随机主机名
                     (www.<base32 随机串>.com/.net)、不带 ALPN, 且该 IP 未被同一抓包的 DNS 解析过;
                  B. 该端点在所有抓包中都未被 DNS 解析过, 至少 2 条连接, 且过半连接的载荷长度
                     集中出现 Tor cell 的 TLS 记录长度 (536 = TLS1.3, 543 = TLS1.2)。
  normal-https  浏览器直连采集的 HTTPS 会话包: 只取 accepted_sessions 中、
                flows.csv 列出且直连路径已核验的浏览器连接 (不含 DNS 等其他报文)。
                默认保留未完成握手/未收到应用数据的浏览器连接 (预连接、中止连接是真实浏览行为);
                --valid-only 只保留交付包判定 valid=True 的连接。
  exclude-ports 去掉任一端为指定端口的 TCP/UDP 连接 (如采集机的 RDP/SSDP/mDNS 等背景流量),
                其余报文原样保留, 目录结构不变。用于未知类别测试集 datasets/unknown_eval。

用法:
  python tools/clean_datasets.py tor --src datasets/tor --out datasets/datasets/tor
  python tools/clean_datasets.py normal-https --src <解压目录> --out datasets/datasets/normal
  python tools/clean_datasets.py exclude-ports --src <原始目录> --out datasets/unknown_eval --ports 3389,1900,5353,3702
"""
from __future__ import annotations

import argparse
import collections
import csv
import glob
import ipaddress
import os
import re
import socket
import struct
import sys
from concurrent.futures import ProcessPoolExecutor

import dpkt

SNAPLEN = 262144
TOR_SNI = re.compile(r"^www\.[a-z2-7]{4,32}\.(com|net)$")
TOR_CELL_RECORDS = (536, 543)


# ---------------------------------------------------------------------------
# 读写与解析
# ---------------------------------------------------------------------------
def iter_packets(path):
    """逐包返回 (ts, buf, linktype); 按文件头魔数区分 pcap / pcapng。"""
    with open(path, "rb") as fh:
        magic = fh.read(4)
        fh.seek(0)
        rd = dpkt.pcapng.Reader(fh) if magic == b"\x0a\x0d\x0d\x0a" else dpkt.pcap.Reader(fh)
        lt = rd.datalink()
        for ts, buf in rd:
            yield ts, buf, lt


def ip_layer(buf, linktype):
    try:
        if linktype == dpkt.pcap.DLT_EN10MB:
            ip = dpkt.ethernet.Ethernet(buf).data
        elif linktype == dpkt.pcap.DLT_LINUX_SLL:
            ip = dpkt.sll.SLL(buf).data
        elif linktype in (dpkt.pcap.DLT_RAW, 101, 228, 229):
            ip = dpkt.ip.IP(buf) if buf and buf[0] >> 4 == 4 else dpkt.ip6.IP6(buf)
        else:
            return None
    except Exception:
        return None
    return ip if isinstance(ip, (dpkt.ip.IP, dpkt.ip6.IP6)) else None


def ip_str(raw: bytes) -> str:
    return socket.inet_ntop(socket.AF_INET if len(raw) == 4 else socket.AF_INET6, raw)


def flow_key(ip):
    """(proto, (ip, port), (ip, port)) 双向无序键; 非 TCP/UDP 返回 None。"""
    l4 = ip.data
    if isinstance(l4, dpkt.tcp.TCP):
        proto = 6
    elif isinstance(l4, dpkt.udp.UDP):
        proto = 17
    else:
        return None, None
    a, b = (ip_str(ip.src), l4.sport), (ip_str(ip.dst), l4.dport)
    return (proto,) + tuple(sorted([a, b])), l4


def client_hello_sni_alpn(pl: bytes):
    """解析 TLS ClientHello, 返回 (sni, alpn 列表); 不是 ClientHello 返回 None。"""
    if len(pl) < 43 or pl[0] != 0x16 or pl[5] != 0x01:
        return None
    try:
        p = 44 + pl[43]  # 记录头 5 + 握手头 4 + 版本 2 + random 32, 之后是 session id
        cl =struct.unpack(">H", pl[p:p + 2])[0]; p += 2 + cl
        p += 1 + pl[p]
        end = p + 2 + struct.unpack(">H", pl[p:p + 2])[0]; p += 2
        sni, alpn = None, []
        while p + 4 <= min(end, len(pl)):
            t, ln = struct.unpack(">HH", pl[p:p + 4]); d = pl[p + 4:p + 4 + ln]; p += 4 + ln
            if t == 0 and len(d) > 5:
                sni = d[5:5 + struct.unpack(">H", d[3:5])[0]].decode("ascii", "replace")
            elif t == 16 and len(d) > 2:
                q = 2
                while q < len(d):
                    alpn.append(d[q + 1:q + 1 + d[q]].decode("ascii", "replace")); q += 1 + d[q]
        return sni, alpn
    except Exception:
        return None


def write_selected(src, dst, keep_keys=None, drop_ports=None):
    """把 keep_keys 中连接 (或端口不在 drop_ports 中的连接) 的报文按原样写入 dst
    (classic pcap, 保持链路类型与时间戳)。"""
    n = 0
    writer = fh = None
    try:
        for ts, buf, lt in iter_packets(src):
            ip = ip_layer(buf, lt)
            if ip is None:
                continue
            key, _ = flow_key(ip)
            if key is None:
                continue
            if keep_keys is not None and key not in keep_keys:
                continue
            if drop_ports is not None and (key[1][1] in drop_ports or key[2][1] in drop_ports):
                continue
            if writer is None:
                fh = open(dst, "wb")
                writer = dpkt.pcap.Writer(fh, snaplen=SNAPLEN, linktype=lt, nano=True)
            writer.writepkt(buf, ts)
            n += 1
    finally:
        if fh:
            fh.close()
    return n


# ---------------------------------------------------------------------------
# tor
# ---------------------------------------------------------------------------
def _is_local(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def scan_tor_file(path):
    """一次扫描: 每条 TCP 连接的远端端点、握手证据、载荷长度分布; 以及 DNS 解析出的 IP。"""
    flows = {}
    dns_ips = set()
    for ts, buf, lt in iter_packets(path):
        ip = ip_layer(buf, lt)
        if ip is None:
            continue
        key, l4 = flow_key(ip)
        if key is None:
            continue
        if key[0] == 17 and l4.sport == 53:
            try:
                for an in dpkt.dns.DNS(bytes(l4.data)).an:
                    if an.type in (1, 28):
                        dns_ips.add(ip_str(an.rdata))
            except Exception:
                pass
            continue
        if key[0] != 6:
            continue
        st = flows.get(key)
        if st is None:
            (ia, pa), (ib, pb) = key[1], key[2]
            # 远端 = 非私网一侧; 两侧同类时取 SYN 的目的方, 否则首包目的方
            if _is_local(ia) != _is_local(ib):
                remote = (ib, pb) if _is_local(ia) else (ia, pa)
            elif (l4.flags & dpkt.tcp.TH_SYN) and (l4.flags & dpkt.tcp.TH_ACK):
                remote = (ip_str(ip.src), l4.sport)
            else:
                remote = (ip_str(ip.dst), l4.dport)
            st = flows[key] = {"remote": remote, "bytes": 0, "sizes": collections.Counter(), "hello": None}
        pl = bytes(l4.data)
        if len(pl) > 1:
            st["bytes"] += len(pl)
            st["sizes"][len(pl)] += 1
            if st["hello"] is None and (ip_str(ip.dst), l4.dport) == st["remote"]:
                st["hello"] = client_hello_sni_alpn(pl) or False
    out = []
    for key, st in flows.items():
        if st["bytes"] == 0:
            continue
        hello = st["hello"] or None
        out.append({
            "key": key, "remote": st["remote"],
            "tor_hello": bool(hello and hello[0] and TOR_SNI.match(hello[0]) and not hello[1]),
            "other_hello": bool(hello and not (hello[0] and TOR_SNI.match(hello[0]) and not hello[1])),
            "cell": any(sz in TOR_CELL_RECORDS for sz, _ in st["sizes"].most_common(8)),
        })
    return path, out, dns_ips


def cmd_tor(args):
    files = sorted(glob.glob(os.path.join(args.src, "*.pcap")) + glob.glob(os.path.join(args.src, "*.pcapng")))
    with ProcessPoolExecutor(args.workers) as ex:
        scans = list(ex.map(scan_tor_file, files))
    all_dns = set().union(*(d for _, _, d in scans))
    ev = collections.defaultdict(lambda: {"flows": 0, "tor_hello": 0, "other_hello": 0, "cell": 0, "files": set()})
    for path, flows, dns in scans:
        for f in flows:
            e = ev[f["remote"]]
            e["flows"] += 1
            e["files"].add(os.path.basename(path))
            e["tor_hello"] += f["tor_hello"] and f["remote"][0] not in dns
            e["other_hello"] += f["other_hello"]
            e["cell"] += f["cell"]
    relays = {}
    for ep, e in ev.items():
        a = e["tor_hello"] > 0 and e["other_hello"] == 0
        b = (ep[0] not in all_dns and e["other_hello"] == 0 and e["flows"] >= 2 and e["cell"] * 2 > e["flows"])
        if a or b:
            relays[ep] = ("A" if a else "") + ("B" if b else "")
    print(f"[tor] 判定的 Tor 中继端点 {len(relays)} 个:")
    for ep, why in sorted(relays.items(), key=lambda x: -ev[x[0]]["flows"]):
        e = ev[ep]
        print(f"  {ep[0]}:{ep[1]:<6} 依据 {why:<2} 连接 {e['flows']:>3} 条, 出现在 {len(e['files'])} 个文件")

    os.makedirs(args.out, exist_ok=True)
    rows = []
    for path, flows, _ in scans:
        keep = {f["key"] for f in flows if f["remote"] in relays}
        total = len(flows)
        dst = os.path.join(args.out, os.path.splitext(os.path.basename(path))[0] + ".pcap")
        npk = write_selected(path, dst, keep) if keep else 0
        rows.append({"src": path, "out": dst if npk else "", "tcp_udp_flows_with_payload": total,
                     "kept_flows": len(keep), "kept_packets": npk})
    kept = sum(r["kept_flows"] for r in rows)
    print(f"[tor] {len(files)} 个抓包, 有载荷连接 {sum(r['tcp_udp_flows_with_payload'] for r in rows)} 条, "
          f"保留连向中继的 {kept} 条, 写出 {sum(1 for r in rows if r['out'])} 个文件 -> {args.out}")
    _write_manifest(args.out, rows)
    with open(os.path.join(args.out, "CLEANING.md"), "w", encoding="utf-8") as fh:
        fh.write("# tor 数据清洗\n\n由 `tools/clean_datasets.py tor` 生成, 源目录 `%s`。\n\n" % args.src)
        fh.write(__doc__.split("子命令:")[1].split("normal-https")[0].strip() + "\n\n")
        fh.write("| 中继端点 | 依据 | 连接数 | 文件数 |\n|---|---|---|---|\n")
        for ep, why in sorted(relays.items(), key=lambda x: -ev[x[0]]["flows"]):
            fh.write(f"| {ep[0]}:{ep[1]} | {why} | {ev[ep]['flows']} | {len(ev[ep]['files'])} |\n")
        fh.write(f"\n共保留 {kept} 条连接, 逐文件统计见 manifest.csv。\n")


# ---------------------------------------------------------------------------
# normal-https
# ---------------------------------------------------------------------------
EXCLUDE_REASONS = {"session_contamination_or_path_unknown", "direct_path_unverified", "page_failed"}


def cmd_normal_https(args):
    with open(os.path.join(args.src, "flows.csv"), encoding="utf-8-sig") as fh:
        flows = list(csv.DictReader(fh))
    by_pcap = collections.defaultdict(set)
    reasons = collections.Counter()
    for r in flows:
        if "/accepted_sessions/" not in r["pcap_relative_path"] or r["transport"] != "tcp":
            continue
        rs = {x for x in r["invalid_reasons"].split(";") if x}
        ok = r["valid"] == "True" if args.valid_only else (
            r["direct_path_status"] == "passed" and not (rs & EXCLUDE_REASONS))
        reasons["保留" if ok else "剔除"] += 1
        if ok:
            a = (r["client_ip"], int(r["client_port"]))
            b = (r["server_ip"], int(r["server_port"]))
            by_pcap[r["pcap_relative_path"]].add((6,) + tuple(sorted([a, b])))
    os.makedirs(args.out, exist_ok=True)
    rows = []
    for rel, keep in sorted(by_pcap.items()):
        parts = rel.split("/")
        run = parts[1].split("_")[-1]
        dst = os.path.join(args.out, f"normal_https_{run}_{os.path.splitext(parts[-1])[0]}.pcap")
        npk = write_selected(os.path.join(args.src, rel), dst, keep)
        rows.append({"src": rel, "out": dst, "kept_flows": len(keep), "kept_packets": npk})
    print(f"[normal-https] 浏览器连接 {dict(reasons)}; 写出 {len(rows)} 个文件 -> {args.out}")
    _write_manifest(args.out, rows, name="manifest_normal_https.csv")


def cmd_exclude_ports(args):
    ports = {int(p) for p in args.ports.split(",") if p}
    files = sorted(glob.glob(os.path.join(args.src, "**", "*.pcap"), recursive=True)
                   + glob.glob(os.path.join(args.src, "**", "*.pcapng"), recursive=True))
    rows = []
    for f in files:
        rel = os.path.relpath(f, args.src)
        dst = os.path.join(args.out, os.path.splitext(rel)[0] + ".pcap")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        rows.append({"src": f, "out": dst, "kept_packets": write_selected(f, dst, drop_ports=ports)})
    print(f"[exclude-ports] 去掉端口 {sorted(ports)} 的连接, 写出 {len(rows)} 个文件 -> {args.out}")
    _write_manifest(args.out, rows)
    with open(os.path.join(args.out, "CLEANING.md"), "w", encoding="utf-8") as fh:
        fh.write(f"# 背景流量清洗\n\n由 `tools/clean_datasets.py exclude-ports` 生成, 源目录 `{args.src}`。\n\n"
                 f"去掉任一端端口为 {', '.join(map(str, sorted(ports)))} 的 TCP/UDP 连接 "
                 "(采集机的远程桌面、SSDP、mDNS、WS-Discovery 等背景流量), 其余报文原样保留。\n")


def _write_manifest(out_dir, rows, name="manifest.csv"):
    with open(os.path.join(out_dir, name), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tor")
    t.add_argument("--src", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--workers", type=int, default=16)
    n = sub.add_parser("normal-https")
    n.add_argument("--src", required=True, help="交付包解压目录 (含 flows.csv)")
    n.add_argument("--out", required=True)
    n.add_argument("--valid-only", action="store_true")
    x = sub.add_parser("exclude-ports")
    x.add_argument("--src", required=True)
    x.add_argument("--out", required=True)
    x.add_argument("--ports", default="3389,1900,5353,3702")
    args = ap.parse_args()
    if os.path.abspath(args.out) == os.path.abspath(args.src):
        sys.exit("输出目录不能与源目录相同")
    {"tor": cmd_tor, "normal-https": cmd_normal_https, "exclude-ports": cmd_exclude_ports}[args.cmd](args)


if __name__ == "__main__":
    main()
