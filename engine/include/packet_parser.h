// engine/include/packet_parser.h
//
// 解析以太网 / IPv4/IPv6 / TCP / UDP, 输出 ParsedPacket。
// 不保存 payload: 只向流状态提供本包载荷的指针与长度, 供 proto_probe 在流的前几个载荷包上
// 解析握手/帧头结构 (解析后只保留结构字段, 载荷不缓存、不写日志)。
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
    uint16_t l4_payload = 0;    // L4 载荷字节 (IP 长度 - IP 头 - TCP/UDP 头), 不读取载荷内容
    uint8_t  tcp_flags = 0;     // 仅 TCP 有效
    uint16_t tcp_window = 0;    // 仅 TCP 有效 (预留)
    uint32_t tcp_seq = 0;       // 仅 TCP 有效
    // 本包 L4 载荷 (指向抓包缓冲, 只在 FlowManager::process 调用期间有效)
    const uint8_t* l4_data = nullptr;
    uint32_t l4_caplen = 0;     // 实际抓到的载荷字节 (<= l4_payload)
    // 跨流行为统计 (behavior_tracker.h): 新建 TCP 连接的 SYN 包上由收包侧填写
    bool has_bh = false;
    float bh[4] = {-1, -1, -1, -1};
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
