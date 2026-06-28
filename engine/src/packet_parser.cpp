// engine/src/packet_parser.cpp
#include "packet_parser.h"
#include <cstring>
#include <arpa/inet.h>

namespace {
// 以太网类型
constexpr uint16_t ETH_P_IP   = 0x0800;
constexpr uint16_t ETH_P_8021Q= 0x8100;  // VLAN
constexpr uint16_t ETH_P_8021AD=0x88A8;  // QinQ
constexpr int ETH_HDR_LEN = 14;

inline uint16_t rd_u16(const uint8_t* p) {
    return (static_cast<uint16_t>(p[0]) << 8) | p[1];
}
}  // namespace

ParsedPacket PacketParser::parse(const RawPacket& raw) {
    ParsedPacket pkt;
    const uint8_t* p = raw.data;
    uint32_t len = raw.caplen;

    if (!p || len < ETH_HDR_LEN) { skipped_truncated++; return pkt; }

    // ---- L2: 以太网, 跳过可能的 VLAN/QinQ 标签 ----
    uint32_t off = 0;
    uint16_t ethertype = 0;
    if (raw.linktype == 1 /* DLT_EN10MB */) {
        off = ETH_HDR_LEN;
        ethertype = rd_u16(p + 12);
        // 剥离最多两层 VLAN 标签
        int guard = 0;
        while ((ethertype == ETH_P_8021Q || ethertype == ETH_P_8021AD) && guard++ < 2) {
            if (off + 4 > len) { skipped_truncated++; return pkt; }
            ethertype = rd_u16(p + off + 2);
            off += 4;
        }
    } else if (raw.linktype == 101 /* DLT_RAW */) {
        // 原始 IP, 无 L2
        ethertype = ETH_P_IP;
        off = 0;
    } else if (raw.linktype == 113 /* DLT_LINUX_SLL */) {
        if (len < 16) { skipped_truncated++; return pkt; }
        ethertype = rd_u16(p + 14);
        off = 16;
    } else {
        // 其它链路类型暂不支持
        skipped_non_ipv4++;
        return pkt;
    }

    if (ethertype != ETH_P_IP) { skipped_non_ipv4++; return pkt; }

    // ---- L3: IPv4 ----
    if (off + 20 > len) { skipped_truncated++; return pkt; }
    const uint8_t* ip = p + off;
    uint8_t version = ip[0] >> 4;
    if (version != 4) { skipped_non_ipv4++; return pkt; }
    uint8_t ihl = (ip[0] & 0x0F) * 4;
    if (ihl < 20 || off + ihl > len) { skipped_truncated++; return pkt; }

    uint16_t ip_total_len = rd_u16(ip + 2);
    uint8_t proto = ip[9];
    std::memcpy(&pkt.src_ip, ip + 12, 4);   // 保持网络字节序
    std::memcpy(&pkt.dst_ip, ip + 16, 4);
    pkt.protocol = proto;
    pkt.ip_len = ip_total_len;
    // L2 帧长直接取 pcap 记录的原始线长 (wirelen = hdr->len)。
    // nfstream 读同一字段做字节统计: 有以太网填充则 60, 合成抓包则 54,
    // 含 VLAN/超大包亦由该字段如实反映 -> 与 nfstream 天然一致。
    // wirelen 缺失(=0)时回退到计算值 off + IP总长。
    pkt.l2_len = static_cast<uint16_t>(
        raw.wirelen > 0 ? raw.wirelen
                        : static_cast<uint32_t>(off) + ip_total_len);
    pkt.ts_ns = raw.ts_ns;

    // 分片处理: 仅首片 (offset==0) 含 L4 头; 非首片无端口信息。
    uint16_t frag = rd_u16(ip + 6);
    bool is_first_frag = (frag & 0x1FFF) == 0;

    const uint8_t* l4 = ip + ihl;
    uint32_t l4_off = off + ihl;

    if (proto == 6 /* TCP */) {
        if (!is_first_frag || l4_off + 20 > len) { skipped_truncated++; return pkt; }
        pkt.src_port = rd_u16(l4 + 0);
        pkt.dst_port = rd_u16(l4 + 2);
        pkt.tcp_flags = l4[13];
        pkt.tcp_window = rd_u16(l4 + 14);
        pkt.valid = true;
        parsed_ok++;
    } else if (proto == 17 /* UDP */) {
        if (!is_first_frag || l4_off + 8 > len) { skipped_truncated++; return pkt; }
        pkt.src_port = rd_u16(l4 + 0);
        pkt.dst_port = rd_u16(l4 + 2);
        pkt.valid = true;
        parsed_ok++;
    } else {
        skipped_non_tcpudp++;
    }
    return pkt;
}
