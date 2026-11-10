// engine/include/behavior_tracker.h
//
// 跨流行为统计 (专家规则用): 在每个新建 TCP 连接 (SYN 且无 ACK) 时, 统计同一客户端此前
// 对同一服务端的建连情况 —— 60s 内的建连次数 (扫描/爆破)、建连间隔的均值与变异系数
// (C2 心跳的周期性)、60s 内连接的不同端口数 (端口扫描)。只用包时间戳, 离线回放与实时一致。
//
// 单线程收包时由收包线程按包序调用 (结果确定); 多通道收包时各通道并发调用 (内部加锁)。
#pragma once

#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <unordered_map>

struct BehaviorStats {
    float pair_conn_60s = -1;
    float pair_iat_mean = -1;
    float pair_iat_cv = -1;
    float dst_ports_60s = -1;
};

class BehaviorTracker {
public:
    BehaviorStats on_syn(const uint8_t src_ip[16], const uint8_t dst_ip[16], uint16_t src_port,
                         uint16_t dst_port, double ts_sec);

private:
    struct Conn { double ts; uint16_t port; };
    std::mutex mu_;
    std::unordered_map<std::string, std::deque<Conn>> pair_;   // 客户端|服务端|端口 -> 建连 (port=源端口)
    std::unordered_map<std::string, std::deque<Conn>> host_;   // 客户端|服务端 -> 建连 (port=目的端口)
    double last_prune_ = -1;
    void prune(double now);
};
