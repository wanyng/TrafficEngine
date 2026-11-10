// engine/src/behavior_tracker.cpp
#include "behavior_tracker.h"

#include <cmath>
#include <unordered_set>

namespace {
constexpr double kWindow = 60.0;      // 计数窗口 (秒)
constexpr size_t kKeep = 512;         // 主机对保留的最近建连数 (60s 计数用)
constexpr size_t kIat = 17;           // 计算间隔统计用的最近建连数 (16 个间隔)
constexpr size_t kKeepHost = 512;     // 主机间保留的最近建连数 (统计端口数)
constexpr double kIdle = 3600.0;      // 超过此时长无新建连的主机对被清理

std::string key_of(const uint8_t a[16], const uint8_t b[16], const uint16_t* port) {
    std::string k(reinterpret_cast<const char*>(a), 16);
    k.append(reinterpret_cast<const char*>(b), 16);
    if (port) k.append(reinterpret_cast<const char*>(port), 2);
    return k;
}
}  // namespace

BehaviorStats BehaviorTracker::on_syn(const uint8_t src_ip[16], const uint8_t dst_ip[16], uint16_t src_port,
                                      uint16_t dst_port, double ts) {
    BehaviorStats st;
    std::lock_guard<std::mutex> lk(mu_);
    if (last_prune_ < 0) last_prune_ = ts;
    if (ts - last_prune_ > 600) { prune(ts); last_prune_ = ts; }

    auto& pq = pair_[key_of(src_ip, dst_ip, &dst_port)];
    // 同一源端口 3s 内的重复 SYN 是重传, 不算新连接
    for (auto it = pq.rbegin(); it != pq.rend() && ts - it->ts <= 3.0; ++it)
        if (it->port == src_port) {
            st.pair_conn_60s = 0;   // 调用方只在首个 SYN 上取值, 重传 SYN 的结果不会被使用
            return st;
        }
    int n60 = 0;
    for (auto it = pq.rbegin(); it != pq.rend() && ts - it->ts <= kWindow; ++it) n60++;
    st.pair_conn_60s = static_cast<float>(n60);
    pq.push_back({ts, src_port});
    while (pq.size() > kKeep) pq.pop_front();
    if (pq.size() >= 5) {
        double sum = 0, sq = 0; size_t k = 0;
        size_t from = pq.size() > kIat ? pq.size() - kIat : 0;
        for (size_t i = from + 1; i < pq.size(); ++i) {
            double d = pq[i].ts - pq[i - 1].ts;
            sum += d; sq += d * d; k++;
        }
        double mean = sum / k;
        double var = sq / k - mean * mean;
        st.pair_iat_mean = static_cast<float>(mean);
        st.pair_iat_cv = mean > 0 ? static_cast<float>(std::sqrt(var > 0 ? var : 0) / mean) : 0.0f;
    }

    auto& hq = host_[key_of(src_ip, dst_ip, nullptr)];
    std::unordered_set<uint16_t> ports;
    for (auto it = hq.rbegin(); it != hq.rend() && ts - it->ts <= kWindow; ++it) ports.insert(it->port);
    st.dst_ports_60s = static_cast<float>(ports.size());
    hq.push_back({ts, dst_port});
    while (hq.size() > kKeepHost) hq.pop_front();
    return st;
}

void BehaviorTracker::prune(double now) {
    for (auto* m : {&pair_, &host_})
        for (auto it = m->begin(); it != m->end();)
            it = (it->second.empty() || now - it->second.back().ts > kIdle) ? m->erase(it) : std::next(it);
}
