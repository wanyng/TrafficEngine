"""tools/slim_pcaps.py

生成精简数据包: 每条连接开头的报文保留完整, 其余报文只保留到 TCP/UDP 头之后 --tail 字节,
pcap 记录头中的原始长度 (orig_len) 不变。用于分发与复现, 检测结果与原始数据一致。

依据 (引擎与训练数据提取只读取以下内容, 见 engine/src/packet_parser.cpp、proto_probe.cpp):
  - 包长、字节数、方向、时间: 来自 IP 头长度字段、pcap 原始长度与时间戳, 不读载荷;
  - 协议结构要素: 只读每个方向前 8 个载荷包的前 4 字节、发起方首包、
    前 6 个段 (至多 4096 字节) 的握手; Tor cell 只看载荷长度。
因此每个方向前 --keep 个载荷包 (默认 16, 留有余量) 保留完整即可。工具按切流规则 (空闲 120 s、
活跃 1800 s, 从流的首包计时) 模拟每条流的起点并在起点处重新计数; 接近超时边界 (--margin 秒内)、
活跃超时切分后的 --grace 秒内 (引擎老化扫描可能稍晚切分) 以及出现 FIN/RST 后, 同样重新计数或不计数,
拿不准的报文一律保留完整。
只截断 IPv4 的 TCP/UDP 报文 (nfstream 会丢弃截断的 IPv6 报文)。
精简后需重新运行 ./run_all.sh 与原始数据的结果逐项比对 (见生成的 SLIM.md)。

用法:
  python tools/slim_pcaps.py --src datasets/datasets --dst /path/slim/datasets
"""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import sys
from concurrent.futures import ProcessPoolExecutor

MAGICS = {b"\xd4\xc3\xb2\xa1": "<", b"\x4d\x3c\xb2\xa1": "<", b"\xa1\xb2\xc3\xd4": ">", b"\xa1\xb2\x3c\x4d": ">"}
NANO = {b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d"}
LINKTYPE_ETHERNET = 1


def l4_layout(pkt: bytes):
    """返回 (key, fwd 方向标记, 载荷起点, 载荷长度, tcp_flags); 非 TCP/UDP 或无法解析返回 None。"""
    off = 14
    if len(pkt) < off:
        return None
    eth = struct.unpack_from(">H", pkt, 12)[0]
    while eth in (0x8100, 0x88A8) and len(pkt) >= off + 4:
        eth = struct.unpack_from(">H", pkt, off + 2)[0]
        off += 4
    if eth == 0x0800:
        if len(pkt) < off + 20:
            return None
        ihl = (pkt[off] & 0x0F) * 4
        total = struct.unpack_from(">H", pkt, off + 2)[0]
        frag = struct.unpack_from(">H", pkt, off + 6)[0]
        proto = pkt[off + 9]
        if frag & 0x3FFF:                    # 分片: 保留完整
            return None
        src, dst = pkt[off + 12:off + 16], pkt[off + 16:off + 20]
        l4, l3_end = off + ihl, off + total
    else:
        # IPv6 等其他报文保留完整: nfstream 会丢弃截断的 IPv6 报文, 截断后切流结果会变
        return None
    if proto == 6:
        if len(pkt) < l4 + 20:
            return None
        sp, dp = struct.unpack_from(">HH", pkt, l4)
        start = l4 + (pkt[l4 + 12] >> 4) * 4
        flags = pkt[l4 + 13]
    elif proto == 17:
        if len(pkt) < l4 + 8:
            return None
        sp, dp = struct.unpack_from(">HH", pkt, l4)
        start, flags = l4 + 8, 0
    else:
        return None
    a, b = (src, sp), (dst, dp)
    key = (proto,) + ((a, b) if a <= b else (b, a))
    return key, a <= b, start, max(0, l3_end - start), flags


def slim_file(src: str, dst: str, keep: int, tail: int, idle: float, active: float,
              margin: float, grace: float) -> tuple:
    with open(src, "rb") as fh:
        gh = fh.read(24)
        magic = gh[:4]
        if magic not in MAGICS:
            raise ValueError(f"{src}: 不是 classic pcap")
        e = MAGICS[magic]
        linktype = struct.unpack_from(e + "I", gh, 20)[0]
        div = 1e9 if magic in NANO else 1e6
        state = {}
        n_in = n_cut = b_in = b_out = 0
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as out:
            out.write(gh)
            while True:
                rh = fh.read(16)
                if len(rh) < 16:
                    break
                sec, frac, caplen, orig = struct.unpack(e + "IIII", rh)
                pkt = fh.read(caplen)
                if len(pkt) < caplen:
                    break
                n_in += 1
                b_in += 16 + caplen
                ts = sec + frac / div
                cut = None
                lay = l4_layout(pkt) if linktype == LINKTYPE_ETHERNET else None
                if lay is not None:
                    key, fwd, start, plen, flags = lay
                    # st = [流起点, 上一包时间, 正向计数, 反向计数, 下一包重新计数, 此时刻前不计数]
                    st = state.get(key)
                    if st is None or ts - st[1] > idle:
                        st = [ts, ts, 0, 0, False, 0.0]          # 新流 (与切流规则相同)
                        state[key] = st
                    elif ts - st[0] > active:
                        st[:] = [ts, ts, 0, 0, False, ts + grace]  # 活跃超时切分出新流
                    elif ts - st[1] > idle - margin or ts - st[0] > active - margin or st[4]:
                        st[2] = st[3] = 0                        # 接近边界或 FIN/RST 之后: 重新计数
                        st[4] = False
                    st[1] = ts
                    if flags & 0x05:                             # FIN/RST: 下一个包起重新计数
                        st[4] = True
                    if plen > 0 and ts >= st[5]:
                        d = 2 if fwd else 3
                        st[d] += 1
                        if st[d] > keep and caplen > start + tail:
                            cut = start + tail
                if cut is not None:
                    n_cut += 1
                    pkt = pkt[:cut]
                    rh = struct.pack(e + "IIII", sec, frac, cut, orig)
                out.write(rh)
                out.write(pkt)
                b_out += 16 + len(pkt)
    return src, n_in, n_cut, b_in, b_out


def main():
    ap = argparse.ArgumentParser(description="生成精简 pcap 数据包 (保留连接开头报文, 其余只保留头部)")
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--keep", type=int, default=16, help="每个方向保留完整的载荷包数")
    ap.add_argument("--tail", type=int, default=16, help="截断报文在 TCP/UDP 头之后保留的字节数")
    ap.add_argument("--idle", type=float, default=120.0, help="切流空闲超时 (秒, 与 flow.idle_timeout_sec 一致)")
    ap.add_argument("--active", type=float, default=1800.0, help="切流活跃超时 (秒, 与 flow.active_timeout_sec 一致)")
    ap.add_argument("--margin", type=float, default=5.0, help="距超时边界多近时也重新计数 (秒)")
    ap.add_argument("--grace", type=float, default=30.0, help="活跃超时切分后多久内不计数 (秒)")
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    args = ap.parse_args()

    jobs, copies = [], []
    for root, _, files in os.walk(args.src):
        for f in sorted(files):
            s = os.path.join(root, f)
            d = os.path.join(args.dst, os.path.relpath(s, args.src))
            (jobs if f.endswith((".pcap", ".pcapng")) else copies).append((s, d))
    for s, d in copies:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(s, d)
    tot = [0, 0, 0, 0]
    with ProcessPoolExecutor(args.workers) as ex:
        futs = [ex.submit(slim_file, s, d, args.keep, args.tail, args.idle, args.active,
                           args.margin, args.grace) for s, d in jobs]
        for f in futs:
            _, a, b, c, d = f.result()
            for i, v in enumerate((a, b, c, d)):
                tot[i] += v
    print(f"[slim] {len(jobs)} 个 pcap; 报文 {tot[0]}, 截断 {tot[1]} ({tot[1] / max(1, tot[0]):.1%}); "
          f"{tot[2] / 2**30:.2f} GiB -> {tot[3] / 2**30:.2f} GiB")
    with open(os.path.join(args.dst, "SLIM.md"), "w", encoding="utf-8") as fh:
        fh.write(
            "# 精简数据包\n\n"
            f"由 `tools/slim_pcaps.py` 从 `{args.src}` 生成: 每条连接每个方向前 {args.keep} 个载荷包保留完整, "
            f"其余报文只保留到 TCP/UDP 头之后 {args.tail} 字节; 每个报文的时间戳与原始长度 (pcap orig_len) 不变。\n"
            f"按切流规则 (空闲 {args.idle:g} s / 活跃 {args.active:g} s) 模拟每条流的起点并重新计数; "
            f"接近边界 {args.margin:g} s 内、活跃超时切分后 {args.grace:g} s 内与出现 FIN/RST 后也重新计数或不计数。"
            "只截断 IPv4 的 TCP/UDP 报文, IPv6、分片与无法解析的报文保留完整。\n\n"
            f"- pcap 文件 {len(jobs)} 个, 报文 {tot[0]} 个, 其中截断 {tot[1]} 个\n"
            f"- 大小 {tot[2] / 2**30:.2f} GiB -> {tot[3] / 2**30:.2f} GiB\n\n"
            "引擎与训练数据提取的包长、字节数取自 IP 头与原始长度, 协议结构要素只读取连接开头的报文, "
            "因此在本数据上运行 `./run_all.sh` 得到的数据集、模型、规则与各项指标与原始数据一致。\n")


if __name__ == "__main__":
    sys.exit(main())
