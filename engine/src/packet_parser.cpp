// engine/src/packet_parser.cpp
#include "packet_parser.h"
#include <cstring>
#include <arpa/inet.h>

namespace {
constexpr uint16_t ETH_P_IP    = 0x0800;
constexpr uint16_t ETH_P_IPV6  = 0x86DD;
constexpr uint16_t ETH_P_8021Q = 0x8100;
constexpr uint16_t ETH_P_8021AD= 0x88A8;
constexpr int ETH_HDR_LEN = 14;

inline uint16_t rd_u16(const uint8_t* p) {
    return (static_cast<uint16_t>(p[0]) << 8) | p[1];
}

inline void map_v4(const uint8_t* v4, uint8_t* v6) {
    std::memset(v6, 0, 10);
    v6[10] = 0xff; v6[11] = 0xff;
    std::memcpy(v6 + 12, v4, 4);
}

// 跳过 IPv6 扩展头链, 找到 TCP/UDP
// L4 载荷 = IP 总长 - IP 头 (含 v6 扩展头) - L4 头; 长度字段异常时按 0 处理。
// 记录 L4 载荷位置 (start = L4 头之后), 抓包被截断时只给出实际抓到的部分
inline void set_l4_data(ParsedPacket& pkt, const uint8_t* p, uint32_t len, uint32_t start) {
    if (start >= len || pkt.l4_payload == 0) return;
    pkt.l4_data = p + start;
    uint32_t avail = len - start;
    pkt.l4_caplen = avail < pkt.l4_payload ? avail : pkt.l4_payload;
}

inline uint16_t l4_payload_len(uint32_t ip_len, uint32_t l3_hdr, uint32_t l4_hdr) {
    uint32_t hdr = l3_hdr + l4_hdr;
    return ip_len > hdr ? static_cast<uint16_t>(ip_len - hdr) : 0;
}

inline bool skip_v6_ext(const uint8_t* pkt, uint32_t caplen,
                        uint32_t off, uint8_t nh,
                        uint8_t& out_proto, uint32_t& out_l4off) {
    for (int i = 0; i < 8; ++i) {
        if (nh == 6 || nh == 17) { out_proto = nh; out_l4off = off; return true; }
        if (nh == 59) return false;
        if (nh==0||nh==43||nh==60||nh==135||nh==51) {
            if (off + 2 > caplen) return false;
            uint32_t ext_len = 8 + static_cast<uint32_t>(pkt[off+1]) * 8;
            nh = pkt[off];
            off += ext_len;
        } else if (nh == 44) {
            if (off + 8 > caplen) return false;
            nh = pkt[off];
            off += 8;
        } else {
            return false;
        }
    }
    return false;
}
}  // namespace

ParsedPacket PacketParser::parse(const RawPacket& raw) {
    ParsedPacket pkt;
    const uint8_t* p = raw.data;
    uint32_t len = raw.caplen;

    if (!p || len < 1) { skipped_truncated++; return pkt; }

    // ---- L2: 确定 ethertype 和 IP 层偏移 ----
    uint32_t off = 0;
    uint16_t ethertype = 0;
    if (raw.linktype == 1 /* DLT_EN10MB */) {
        if (len < ETH_HDR_LEN) { skipped_truncated++; return pkt; }
        off = ETH_HDR_LEN;
        ethertype = rd_u16(p + 12);
        for (int guard = 0; guard < 2 && (ethertype==ETH_P_8021Q||ethertype==ETH_P_8021AD); ++guard) {
            if (off + 4 > len) { skipped_truncated++; return pkt; }
            ethertype = rd_u16(p + off + 2);
            off += 4;
        }
    } else if (raw.linktype == 101 /* DLT_RAW */) {
        uint8_t ver = p[0] >> 4;
        ethertype = (ver == 6) ? ETH_P_IPV6 : ETH_P_IP;
        off = 0;
    } else if (raw.linktype == 113 /* DLT_LINUX_SLL */) {
        if (len < 16) { skipped_truncated++; return pkt; }
        ethertype = rd_u16(p + 14);
        off = 16;
    } else {
        skipped_non_ip++;
        return pkt;
    }

    uint8_t proto;
    uint32_t l4off;

    if (ethertype == ETH_P_IP) {
        // ---- IPv4 ----
        if (off + 20 > len) { skipped_truncated++; return pkt; }
        const uint8_t* ip = p + off;
        if ((ip[0] >> 4) != 4) { skipped_non_ip++; return pkt; }
        uint8_t ihl = (ip[0] & 0x0F) * 4;
        if (ihl < 20 || off + ihl > len) { skipped_truncated++; return pkt; }

        uint16_t ip_total_len = rd_u16(ip + 2);
        proto = ip[9];
        map_v4(ip + 12, pkt.src_ip);
        map_v4(ip + 16, pkt.dst_ip);
        pkt.protocol = proto;
        pkt.ip_len = ip_total_len;
        pkt.l2_len = static_cast<uint16_t>(
            raw.wirelen > 0 ? raw.wirelen
                            : static_cast<uint32_t>(off) + ip_total_len);
        pkt.ts_ns = raw.ts_ns;
        pkt.is_ipv6 = false;

        uint16_t frag = rd_u16(ip + 6);
        bool is_first_frag = (frag & 0x1FFF) == 0;
        l4off = off + ihl;

        if (proto == 6) {
            if (!is_first_frag || l4off + 20 > len) { skipped_truncated++; return pkt; }
            const uint8_t* l4 = p + l4off;
            pkt.src_port = rd_u16(l4); pkt.dst_port = rd_u16(l4 + 2);
            pkt.tcp_flags = l4[13]; pkt.tcp_window = rd_u16(l4 + 14);
            pkt.l4_payload = l4_payload_len(pkt.ip_len, l4off - off, (l4[12] >> 4) * 4u);
            pkt.tcp_seq = (static_cast<uint32_t>(rd_u16(l4 + 4)) << 16) | rd_u16(l4 + 6);
            set_l4_data(pkt, p, len, l4off + (l4[12] >> 4) * 4u);
            pkt.valid = true; parsed_ok++;
        } else if (proto == 17) {
            if (!is_first_frag || l4off + 8 > len) { skipped_truncated++; return pkt; }
            const uint8_t* l4 = p + l4off;
            pkt.src_port = rd_u16(l4); pkt.dst_port = rd_u16(l4 + 2);
            pkt.l4_payload = l4_payload_len(pkt.ip_len, l4off - off, 8u);
            set_l4_data(pkt, p, len, l4off + 8u);
            pkt.valid = true; parsed_ok++;
        } else {
            skipped_non_tcpudp++;
        }
    } else if (ethertype == ETH_P_IPV6) {
        // ---- IPv6 ----
        if (off + 40 > len) { skipped_truncated++; return pkt; }
        const uint8_t* ip6 = p + off;
        if ((ip6[0] >> 4) != 6) { skipped_non_ip++; return pkt; }
        uint16_t payload_len = rd_u16(ip6 + 4);
        uint8_t nh = ip6[6];
        std::memcpy(pkt.src_ip, ip6 + 8, 16);
        std::memcpy(pkt.dst_ip, ip6 + 24, 16);
        pkt.ip_len = 40 + payload_len;
        pkt.l2_len = static_cast<uint16_t>(
            raw.wirelen > 0 ? raw.wirelen
                            : static_cast<uint32_t>(off) + 40 + payload_len);
        pkt.ts_ns = raw.ts_ns;
        pkt.is_ipv6 = true;

        uint32_t hdr_end = off + 40;
        if (!skip_v6_ext(p, len, hdr_end, nh, proto, l4off)) {
            skipped_non_tcpudp++; return pkt;
        }
        pkt.protocol = proto;

        if (proto == 6) {
            if (l4off + 20 > len) { skipped_truncated++; return pkt; }
            const uint8_t* l4 = p + l4off;
            pkt.src_port = rd_u16(l4); pkt.dst_port = rd_u16(l4 + 2);
            pkt.tcp_flags = l4[13]; pkt.tcp_window = rd_u16(l4 + 14);
            pkt.l4_payload = l4_payload_len(pkt.ip_len, l4off - off, (l4[12] >> 4) * 4u);
            pkt.tcp_seq = (static_cast<uint32_t>(rd_u16(l4 + 4)) << 16) | rd_u16(l4 + 6);
            set_l4_data(pkt, p, len, l4off + (l4[12] >> 4) * 4u);
            pkt.valid = true; parsed_ok++;
        } else if (proto == 17) {
            if (l4off + 8 > len) { skipped_truncated++; return pkt; }
            const uint8_t* l4 = p + l4off;
            pkt.src_port = rd_u16(l4); pkt.dst_port = rd_u16(l4 + 2);
            pkt.l4_payload = l4_payload_len(pkt.ip_len, l4off - off, 8u);
            set_l4_data(pkt, p, len, l4off + 8u);
            pkt.valid = true; parsed_ok++;
        } else {
            skipped_non_tcpudp++;
        }
    } else {
        skipped_non_ip++;
    }
    return pkt;
}
