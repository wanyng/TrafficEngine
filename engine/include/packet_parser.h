// engine/include/packet_parser.h
//
// 解析以太网 / IPv4/IPv6 / TCP / UDP, 输出 ParsedPacket。
// 不解析、不保存任何 payload 内容 (对齐方案 §4.3.2)。
#pragma once

#include <cstdint>
#include <cstring>
#include "capture.h"

// TCP 标志位掩码。
namespace tcpflag {
    constexpr uint8_t FIN = 0x01;
    constexpr uint8_t SYN = 0x02;
    constexpr uint8_t RST = 0x04;
    constexpr uint8_t PSH = 0x08;
    constexpr uint8_t ACK = 0x10;
    constexpr uint8_t URG = 0x20;
    constexpr uint8_t ECE = 0x40;
    constexpr uint8_t CWR = 0x80;
}

// 解析后的包 (方案 §4.3.2 的 Packet 结构)。
struct ParsedPacket {
    uint64_t ts_ns = 0;
    uint8_t  src_ip[16] = {};   // 统一 128-bit; IPv4 映射为 ::ffff:x.x.x.x
    uint8_t  dst_ip[16] = {};
    uint16_t src_port = 0;      // 主机字节序
    uint16_t dst_port = 0;
    uint8_t  protocol = 0;      // IPPROTO_TCP=6 / IPPROTO_UDP=17
    uint16_t ip_len = 0;        // IP payload+header 总长 (L3 字节数)
    uint16_t l2_len = 0;        // L2 帧长
    uint8_t  tcp_flags = 0;     // 仅 TCP 有效
    uint16_t tcp_window = 0;    // 仅 TCP 有效 (预留)
    bool     valid = false;     // 是否成功解析为受支持的 IPv4/IPv6 TCP/UDP
    bool     is_ipv6 = false;   // 用于日志区分
};

class PacketParser {
public:
    // 解析一个原始帧。失败时返回的 ParsedPacket.valid=false。
    ParsedPacket parse(const RawPacket& raw);

    // 统计 (诊断用)
    uint64_t parsed_ok = 0;
    uint64_t skipped_non_ip = 0;
    uint64_t skipped_non_tcpudp = 0;
    uint64_t skipped_truncated = 0;
};
