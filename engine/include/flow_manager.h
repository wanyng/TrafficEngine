// engine/include/flow_manager.h
//
// 双向流管理 (对齐方案 §4.3.3)。
//   - 以归一化双向五元组为 key, A->B 与 B->A 进入同一条流。
//   - 首包的源被定为发起方(initiator); src->dst=fwd(+1), dst->src=bwd(-1)。
//   - 维护前 30 包 PSTATS 与流级在线累积量。
//   - TCP FIN/RST 或空闲超时关流。
//   - 两阶段: stage1 前30包到齐快速预警; stage2 流结束/超时精确分类。
#pragma once

#include <cstdint>
#include <cstring>
#include <vector>
#include <unordered_map>
#include <cmath>
#include "packet_parser.h"
#include "proto_probe.h"

// 归一化双向五元组 key: 对 (ip,port) 端点排序, 使双向同 key。
struct FlowKey {
    uint8_t ip_lo[16] = {}, ip_hi[16] = {};
    uint16_t port_lo = 0, port_hi = 0;
    uint8_t  protocol = 0;
    bool operator==(const FlowKey& o) const {
        return std::memcmp(ip_lo, o.ip_lo, 16)==0 && std::memcmp(ip_hi, o.ip_hi, 16)==0
            && port_lo==o.port_lo && port_hi==o.port_hi && protocol==o.protocol;
    }
};
struct FlowKeyHash {
    std::size_t operator()(const FlowKey& k) const {
        std::size_t h = 1469598103934665603ULL;
        auto mix = [&](uint64_t v){ h ^= v; h *= 1099511628211ULL; };
        uint64_t t;
        std::memcpy(&t, k.ip_lo, 8); mix(t);
        std::memcpy(&t, k.ip_lo+8, 8); mix(t);
        std::memcpy(&t, k.ip_hi, 8); mix(t);
        std::memcpy(&t, k.ip_hi+8, 8); mix(t);
        mix((static_cast<uint64_t>(k.port_lo)<<16) | k.port_hi);
        mix(k.protocol);
        return h;
    }
};

// 单方向在线累积量。
struct DirStats {
    uint64_t packets = 0;
    uint64_t bytes = 0;            // L3 字节和
    double   sum_len = 0, sum_len_sq = 0;
    uint32_t min_len = 0xFFFFFFFF, max_len = 0;
    // IAT (同方向相邻包间隔, 单位秒; 输出时转 us)
    double   last_ts = -1;         // 该方向上一包时间 (秒)
    double   first_ts = -1, dir_last_ts = -1;
    uint64_t iat_count = 0;
    double   sum_iat = 0, sum_iat_sq = 0;
    double   min_iat = 1e18, max_iat = 0;
    // TCP 标志位计数 (该方向)
    uint64_t psh = 0, urg = 0;

    void add_len(uint32_t l) {
        sum_len += l; sum_len_sq += static_cast<double>(l)*l;
        if (l < min_len) min_len = l;
        if (l > max_len) max_len = l;
    }
    void add_iat(double ts_sec) {
        if (dir_last_ts >= 0) {
            double dt = ts_sec - dir_last_ts;
            if (dt < 0) dt = 0;
            sum_iat += dt; sum_iat_sq += dt*dt;
            if (dt < min_iat) min_iat = dt;
            if (dt > max_iat) max_iat = dt;
            iat_count++;
        } else {
            first_ts = ts_sec;
        }
        dir_last_ts = ts_sec;
    }
};

// 下游使用的特征向量 + 元信息。
struct FlowFeatures {
    uint64_t flow_id = 0;
    int stage = 1;
    std::vector<float> pstats;     // 30*3 = 90
    std::vector<float> flowstats;  // 76

    // 元信息 (脱敏/日志用; 方向为发起方视角)
    uint8_t  init_ip[16] = {}, resp_ip[16] = {};
    uint16_t init_port = 0, resp_port = 0;
    uint8_t  protocol = 0;
    uint64_t first_ts_ns = 0, last_ts_ns = 0;
    uint64_t total_packets = 0;
    uint64_t total_bytes = 0;
    uint64_t payload_bytes = 0;    // 双向应用数据字节 (不计 TCP <=1 字节段); 0 = 无载荷流

    // 扩展特征 (专家规则用, 名字见 proto_probe.h 的 ext::NAMES): 协议结构要素 + 跨流行为
    std::vector<float> ext;
    std::string ja3;               // TLS ClientHello 的 JA3 (md5), 无则为空
};

struct FlowState {
    FlowKey key;
    uint64_t id = 0;

    // 发起方端点 (首包决定)
    uint8_t init_ip[16] = {}, resp_ip[16] = {};
    uint16_t init_port = 0, resp_port = 0;
    bool init_set = false;

    uint8_t protocol = 0;
    double first_ts = -1;          // 流首包 (秒)
    double last_ts = -1;           // 流末包 (秒), 也用于老化
    double bidir_last_ts = -1;     // 双向相邻包间隔计算用

    DirStats fwd, bwd;

    // 双向 IAT
    uint64_t bi_iat_count = 0;
    double bi_sum_iat = 0, bi_sum_iat_sq = 0, bi_min_iat = 1e18, bi_max_iat = 0;
    // 双向包长 min/max (mean/std 可由 fwd/bwd 合并)
    uint32_t bi_min_len = 0xFFFFFFFF, bi_max_len = 0;
    double bi_sum_len = 0, bi_sum_len_sq = 0;

    // TCP 标志位双向计数
    uint64_t fin=0, syn=0, rst=0, psh=0, ack=0, urg=0, cwr=0, ece=0;

    uint64_t payload_bytes = 0;    // 双向应用数据字节 (不计 TCP <=1 字节段)

    // PSTATS: 前30包 (size, direction, ipt)
    struct Pkt { float size; float dir; float ipt; };
    std::vector<Pkt> pstats;

    // 协议结构要素 (extract 时定稿, 故 mutable) 与首个 SYN 上的跨流行为统计
    mutable ProtoProbe probe;
    bool bh_set = false;
    float bh[4] = {-1, -1, -1, -1};

    uint64_t pkt_count = 0;
    bool stage1_done = false;
    bool stage2_done = false;
    bool closed = false;
    bool saw_fin_rst = false;      // 仅记录 TCP 收尾, 不触发立即断流

    // 双向包数 >= min_pk 才算有效流(对齐 nfstream min_packets)。
    int min_pk_ = 2;
    void update(const ParsedPacket& p);
    bool ready_stage1() const { return pstats.size() >= 30 && !stage1_done; }
    bool ready_stage2() const {
        return closed && !stage2_done && pkt_count >= static_cast<uint64_t>(min_pk_);
    }

    FlowFeatures extract(int stage) const;
};

class FlowManager {
public:
    explicit FlowManager(const struct EngineConfig* cfg = nullptr) : cfg_(cfg) {}

    // 处理一个解析后的包; 到齐 stage1 时入 stage1 队列。
    void process(const ParsedPacket& p);

    // 取出就绪批次 (move 语义)。
    std::vector<FlowFeatures> harvest_stage1();
    std::vector<FlowFeatures> harvest_stage2();

    // 按当前时间老化空闲流 (now_sec); 超时流转 stage2 后删除。
    void age_out(double now_sec);
    // 流结束时冲刷所有未完成流 (文件 EOF 调用)。
    void flush_all();

    size_t active_flows() const { return table_.size(); }
    uint64_t total_flows() const { return flow_counter_; }
    uint64_t rejected_flows() const { return reject_counter_; }

private:
    FlowKey make_key(const ParsedPacket& p) const;
    int timeout_for(const FlowState& f) const;
    // 在 now_sec 时刻该流是否已空闲超时或超过活跃时长 (包到达与周期扫描共用)
    bool expired_at(const FlowState& f, double now_sec) const;
    // 结束一条流: 满足最小包数时转 stage2 (调用方负责从表中删除)
    void finish(FlowState& f);

    std::unordered_map<FlowKey, FlowState, FlowKeyHash> table_;
    std::vector<FlowFeatures> stage1_q_, stage2_q_;
    uint64_t flow_counter_ = 0;
    uint64_t reject_counter_ = 0;
    const EngineConfig* cfg_ = nullptr;
};
