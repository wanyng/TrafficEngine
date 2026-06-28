// engine/include/capture.h
//
// 统一抓包接口 (对齐方案 §4.3.1)。
// 通过抽象 CaptureSource, 在线/离线、libpcap/DPDK 之间可无缝切换:
//   - FilePcapCapture  : 离线读取 pcap 文件 (零依赖, 任意机器可用)
//   - LibpcapCapture   : 实时抓取网卡 (编译期 HAVE_LIBPCAP)
//   - DpdkStubCapture  : 预留桩, 当前不可用
#pragma once

#include <cstdint>
#include <string>
#include <memory>
#include "engine_config.h"

// 抓包层输出的原始包: 链路层起始的字节缓冲 + 时间戳。
// data 指向的内存由 CaptureSource 拥有, 在下次 next_packet 前有效。
struct RawPacket {
    const uint8_t* data = nullptr;   // 链路层帧首地址
    uint32_t caplen = 0;             // 实际抓取长度
    uint32_t wirelen = 0;            // 线缆原始长度
    uint64_t ts_ns = 0;              // 时间戳 (纳秒)
    int linktype = 1;                // pcap linktype, 1 = DLT_EN10MB (以太网)
};

class CaptureSource {
public:
    virtual ~CaptureSource() = default;
    // 打开数据源; 失败返回 false 并通过 last_error() 给出原因。
    virtual bool open(const EngineConfig& config) = 0;
    // 取下一个包。返回 false 表示数据结束 (文件 EOF) 或致命错误。
    // 在线模式无包时应阻塞到 timeout 后返回 true 但 pkt.data=nullptr (心跳)。
    virtual bool next_packet(RawPacket& pkt) = 0;
    virtual void close() = 0;
    virtual const std::string& last_error() const { return error_; }
    // 数据源是否为有限流 (文件), 用于主循环决定结束条件。
    virtual bool is_offline() const = 0;

protected:
    std::string error_;
};

// 工厂: 按 config.capture_backend 创建对应实现。
// backend 不可用 (如未编译 libpcap) 时返回 nullptr 并设置 err。
std::unique_ptr<CaptureSource> make_capture_source(const EngineConfig& config, std::string& err);
