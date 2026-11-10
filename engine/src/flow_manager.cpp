// engine/src/flow_manager.cpp
#include "flow_manager.h"
#include "engine_config.h"
#include <algorithm>
#include <cstring>

namespace {
inline float clip(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
// 样本标准差 (除以 N-1), 对齐 nfstream (其 statistical_analysis 用样本统计)。
// 单样本 (n<=1) 时标准差定义为 0。
inline double pop_std(double sum, double sum_sq, double n) {
    if (n <= 1) return 0.0;
    double mean = sum / n;
    double pop_var = sum_sq / n - mean * mean;     // 总体方差
    double samp_var = pop_var * n / (n - 1.0);     // -> 样本方差 (÷ N-1)
    return samp_var > 0 ? std::sqrt(samp_var) : 0.0;
}
constexpr double NS = 1e9;
constexpr double US = 1e6;
}  // namespace

void FlowState::update(const ParsedPacket& p) {
    // nfstream 内部时间戳为整毫秒, 其 IAT/duration 均由毫秒钟导出。
    // C++ 原生微秒会导致亚毫秒间隔不被截断 -> IAT 系列系统性偏差。
    // 这里把时间戳下取整到毫秒, 复现 nfstream 的毫秒量化。
    uint64_t ts_ms = p.ts_ns / 1000000ULL;          // ns -> ms (floor)
    double ts = static_cast<double>(ts_ms) / 1000.0; // ms -> s
    double prev_bidir_ts = bidir_last_ts;   // 捕获上一包时间 (任意方向), 供 PSTATS ipt 用

    if (pkt_count == 0) {
        // 首包定方向: 源为发起方
        std::memcpy(init_ip, p.src_ip, 16);
        init_port = p.src_port;
        std::memcpy(resp_ip, p.dst_ip, 16);
        resp_port = p.dst_port;
        init_set = true;
        protocol = p.protocol;
        first_ts = ts;
    }
    last_ts = ts;

    bool is_fwd = (std::memcmp(p.src_ip, init_ip, 16)==0 && p.src_port == init_port);
    DirStats& d = is_fwd ? fwd : bwd;

    probe.on_packet(is_fwd, p.protocol, p.tcp_flags, p.tcp_seq, p.l4_data, p.l4_caplen, p.l4_payload,
                    pkt_count == 0);
    if (p.has_bh && !bh_set) {
        bh_set = true;
        for (int i = 0; i < 4; ++i) bh[i] = p.bh[i];
    }

    // 字节/包长统计用 L2 帧长, 对齐 nfstream(实测含以太网头)。
    uint32_t L = p.l2_len ? p.l2_len : p.ip_len;
    d.packets++; d.bytes += L; d.add_len(L); d.add_iat(ts);
    // 应用数据字节: TCP 中 <=1 字节的段 (keepalive/零窗口探测) 不计, 与 data/pcap_loader.py 一致
    if (!(p.protocol == 6 && p.l4_payload <= 1)) payload_bytes += p.l4_payload;

    // 双向包长
    bi_sum_len += L; bi_sum_len_sq += static_cast<double>(L)*L;
    if (L < bi_min_len) bi_min_len = L;
    if (L > bi_max_len) bi_max_len = L;

    // 双向 IAT
    if (bidir_last_ts >= 0) {
        double dt = ts - bidir_last_ts; if (dt < 0) dt = 0;
        bi_sum_iat += dt; bi_sum_iat_sq += dt*dt;
        if (dt < bi_min_iat) bi_min_iat = dt;
        if (dt > bi_max_iat) bi_max_iat = dt;
        bi_iat_count++;
    }
    bidir_last_ts = ts;

    // TCP 标志位
    if (protocol == 6) {
        uint8_t f = p.tcp_flags;
        if (f & tcpflag::FIN) fin++;
        if (f & tcpflag::SYN) syn++;
        if (f & tcpflag::RST) rst++;
        if (f & tcpflag::PSH) { psh++; (is_fwd ? fwd.psh : bwd.psh)++; }
        if (f & tcpflag::ACK) ack++;
        if (f & tcpflag::URG) { urg++; (is_fwd ? fwd.urg : bwd.urg)++; }
        if (f & tcpflag::CWR) cwr++;
        if (f & tcpflag::ECE) ece++;
    }

    // PSTATS: 前30包
    if (pstats.size() < 30) {
        Pkt rec;
        rec.size = clip(static_cast<float>(L), 0.0f, 1460.0f);
        rec.dir  = is_fwd ? 1.0f : -1.0f;
        double ipt = (pkt_count == 0) ? 0.0 : (ts - prev_bidir_ts);
        rec.ipt  = clip(static_cast<float>(std::abs(ipt)), 0.0f, 15.0f);
        pstats.push_back(rec);
    }

    pkt_count++;
}

FlowFeatures FlowState::extract(int stage) const {
    FlowFeatures fv;
    fv.flow_id = id;
    fv.stage = stage;
    std::memcpy(fv.init_ip, init_ip, 16);
    std::memcpy(fv.resp_ip, resp_ip, 16);
    fv.init_port = init_port; fv.resp_port = resp_port;
    fv.protocol = protocol;
    fv.first_ts_ns = static_cast<uint64_t>(first_ts * NS);
    fv.last_ts_ns = static_cast<uint64_t>(last_ts * NS);
    fv.total_packets = pkt_count;
    fv.total_bytes = fwd.bytes + bwd.bytes;
    fv.payload_bytes = payload_bytes;

    // ---- PSTATS 展平 30*3, 不足补 0 ----
    fv.pstats.assign(90, 0.0f);
    for (size_t i = 0; i < pstats.size() && i < 30; ++i) {
        fv.pstats[i*3 + 0] = pstats[i].size;
        fv.pstats[i*3 + 1] = pstats[i].dir;
        fv.pstats[i*3 + 2] = pstats[i].ipt;
    }

    // ---- FLOWSTATS 76 维 (严格对齐 feature_contract.yaml 顺序与单位) ----
    std::vector<float>& f = fv.flowstats;
    f.assign(76, 0.0f);

    double dur_s = (last_ts > first_ts) ? (last_ts - first_ts) : 0.0;
    double tot_pkts = static_cast<double>(fwd.packets + bwd.packets);

    auto safe_div = [](double a, double b){ return b > 0 ? a / b : 0.0; };
    auto minv = [](uint32_t m){ return m == 0xFFFFFFFFu ? 0.0 : static_cast<double>(m); };

    f[0]  = dur_s * US;                                   // flow_duration us
    f[1]  = fwd.packets;
    f[2]  = bwd.packets;
    f[3]  = fwd.bytes;
    f[4]  = bwd.bytes;
    f[5]  = fwd.packets ? static_cast<double>(fwd.max_len) : 0.0;
    f[6]  = fwd.packets ? minv(fwd.min_len) : 0.0;
    f[7]  = safe_div(fwd.sum_len, fwd.packets);
    f[8]  = pop_std(fwd.sum_len, fwd.sum_len_sq, fwd.packets);
    f[9]  = bwd.packets ? bwd.max_len : 0.0;
    f[10] = bwd.packets ? minv(bwd.min_len) : 0.0;
    f[11] = safe_div(bwd.sum_len, bwd.packets);
    f[12] = pop_std(bwd.sum_len, bwd.sum_len_sq, bwd.packets);
    f[13] = safe_div(fwd.bytes + bwd.bytes, dur_s);       // flow_bytes/s
    f[14] = safe_div(tot_pkts, dur_s);                    // flow_pkts/s
    f[15] = safe_div(bi_sum_iat, bi_iat_count) * US;      // flow_iat_mean us
    f[16] = pop_std(bi_sum_iat, bi_sum_iat_sq, bi_iat_count) * US;
    f[17] = (bi_iat_count ? bi_max_iat : 0.0) * US;
    f[18] = (bi_iat_count ? bi_min_iat : 0.0) * US;
    // fwd_iat
    double fwd_iat_total = (fwd.dir_last_ts >= 0 && fwd.first_ts >= 0)
                           ? (fwd.dir_last_ts - fwd.first_ts) : 0.0;
    f[19] = fwd_iat_total * US;
    f[20] = safe_div(fwd.sum_iat, fwd.iat_count) * US;
    f[21] = pop_std(fwd.sum_iat, fwd.sum_iat_sq, fwd.iat_count) * US;
    f[22] = (fwd.iat_count ? fwd.max_iat : 0.0) * US;
    f[23] = (fwd.iat_count ? fwd.min_iat : 0.0) * US;
    // bwd_iat
    double bwd_iat_total = (bwd.dir_last_ts >= 0 && bwd.first_ts >= 0)
                           ? (bwd.dir_last_ts - bwd.first_ts) : 0.0;
    f[24] = bwd_iat_total * US;
    f[25] = safe_div(bwd.sum_iat, bwd.iat_count) * US;
    f[26] = pop_std(bwd.sum_iat, bwd.sum_iat_sq, bwd.iat_count) * US;
    f[27] = (bwd.iat_count ? bwd.max_iat : 0.0) * US;
    f[28] = (bwd.iat_count ? bwd.min_iat : 0.0) * US;
    f[29] = fwd.psh; f[30] = bwd.psh; f[31] = fwd.urg; f[32] = bwd.urg;
    f[33] = fwd.packets * 20.0;                           // header_length 近似
    f[34] = bwd.packets * 20.0;
    f[35] = safe_div(fwd.packets, dur_s);
    f[36] = safe_div(bwd.packets, dur_s);
    f[37] = tot_pkts ? minv(bi_min_len) : 0.0;
    f[38] = bi_max_len;
    f[39] = safe_div(bi_sum_len, tot_pkts);
    f[40] = pop_std(bi_sum_len, bi_sum_len_sq, tot_pkts);
    f[41] = f[40] * f[40];                                // variance
    f[42] = fin; f[43] = syn; f[44] = rst; f[45] = psh;
    f[46] = ack; f[47] = urg; f[48] = cwr; f[49] = ece;
    f[50] = safe_div(bwd.packets, fwd.packets);           // down_up_ratio
    f[51] = safe_div(bi_sum_len, tot_pkts);               // average_packet_size
    f[52] = safe_div(fwd.sum_len, fwd.packets);           // avg_fwd_segment_size
    f[53] = safe_div(bwd.sum_len, bwd.packets);
    // 54-59 bulk = 0
    f[60] = fwd.packets; f[61] = fwd.bytes;
    f[62] = bwd.packets; f[63] = bwd.bytes;
    // 64-65 init_win = 0
    f[66] = fwd.packets;                                  // act_data_pkt_fwd 近似
    // 67-75 = 0

    // ---- 扩展特征: 协议结构要素 + 跨流行为 + 元信息 ----
    fv.ext.assign(ext::N, 0.0f);
    probe.finalize(fv.ext, fv.ja3);
    for (int i = 0; i < 4; ++i) fv.ext[ext::BH_PAIR_CONN_60S + i] = bh[i];
    fv.ext[ext::META_PROTOCOL] = protocol;
    fv.ext[ext::META_RESP_PORT] = resp_port;
    return fv;
}

// ----------------- FlowManager -----------------

FlowKey FlowManager::make_key(const ParsedPacket& p) const {
    FlowKey k; k.protocol = p.protocol;
    int cmp = std::memcmp(p.src_ip, p.dst_ip, 16);
    bool a_lt = (cmp < 0) || (cmp == 0 && p.src_port <= p.dst_port);
    if (a_lt) {
        std::memcpy(k.ip_lo, p.src_ip, 16); k.port_lo = p.src_port;
        std::memcpy(k.ip_hi, p.dst_ip, 16); k.port_hi = p.dst_port;
    } else {
        std::memcpy(k.ip_lo, p.dst_ip, 16); k.port_lo = p.dst_port;
        std::memcpy(k.ip_hi, p.src_ip, 16); k.port_hi = p.src_port;
    }
    return k;
}

int FlowManager::timeout_for(const FlowState& f) const {
    // 对齐 nfstream: 统一空闲超时, 不再按协议区分。
    (void)f;
    if (!cfg_) return 120;
    return cfg_->idle_timeout_sec;
}

bool FlowManager::expired_at(const FlowState& f, double now_sec) const {
    int active_to = cfg_ ? cfg_->active_timeout_sec : 1800;
    bool idle_expired   = (now_sec - f.last_ts) > timeout_for(f);
    bool active_expired = (f.first_ts >= 0) && ((now_sec - f.first_ts) > active_to);
    return idle_expired || active_expired;
}

void FlowManager::finish(FlowState& f) {
    f.closed = true;
    if (f.ready_stage2()) {
        stage2_q_.push_back(f.extract(2));
        f.stage2_done = true;
    }
}

void FlowManager::process(const ParsedPacket& p) {
    if (!p.valid) return;
    FlowKey key = make_key(p);
    auto it = table_.find(key);
    if (it != table_.end()) {
        // 对齐 nfstream: 包到达时旧流已超时 → 先结束旧流, 本包开启新流。
        // 不能只依赖周期扫描: 扫描在处理包之后执行, 同一五元组间隔超时后的
        // 新连接会先并入旧流 (如 nikto 复用源端口), 造成与训练侧切流不一致。
        // 时间口径与 FlowState::update 一致 (毫秒下取整)。
        double ts = static_cast<double>(p.ts_ns / 1000000ULL) / 1000.0;
        if (expired_at(it->second, ts)) {
            finish(it->second);
            table_.erase(it);
            it = table_.end();
        }
    }
    if (it == table_.end()) {
        if (cfg_ && cfg_->max_active_flows > 0) {
            uint64_t per_worker_limit = cfg_->max_active_flows / static_cast<uint64_t>(std::max(cfg_->num_workers, 1));
            if (table_.size() >= per_worker_limit) {
                ++reject_counter_;
                return;
            }
        }
        FlowState st; st.key = key; st.id = ++flow_counter_;
        if (cfg_) st.min_pk_ = cfg_->min_packets;
        it = table_.emplace(key, std::move(st)).first;
    }
    FlowState& fs = it->second;
    fs.update(p);

    if (fs.ready_stage1()) {
        stage1_q_.push_back(fs.extract(1));
        fs.stage1_done = true;
    }

    // 对齐 nfstream: FIN/RST 不主动断流。真实 TCP 连接在 FIN 后仍有
    // ACK/重传/迟到包, 立即删表会把一条流切成「主体+若干 1 包碎流」。
    // 这里只记录连接已收尾, 实际出 stage2 交给 age_out(空闲超时)与 flush_all。
    if (p.protocol == 6 && (p.tcp_flags & (tcpflag::FIN | tcpflag::RST))) {
        fs.saw_fin_rst = true;
    }
}

std::vector<FlowFeatures> FlowManager::harvest_stage1() {
    std::vector<FlowFeatures> b = std::move(stage1_q_);
    stage1_q_.clear();
    return b;
}
std::vector<FlowFeatures> FlowManager::harvest_stage2() {
    std::vector<FlowFeatures> b = std::move(stage2_q_);
    stage2_q_.clear();
    return b;
}

void FlowManager::age_out(double now_sec) {
    for (auto it = table_.begin(); it != table_.end(); ) {
        FlowState& f = it->second;
        if (expired_at(f, now_sec)) {
            finish(f);
            it = table_.erase(it);
        } else {
            ++it;
        }
    }
}

void FlowManager::flush_all() {
    for (auto& kv : table_) {
        FlowState& fs = kv.second;
        fs.closed = true;
        if (fs.ready_stage2()) {
            stage2_q_.push_back(fs.extract(2));
            fs.stage2_done = true;
        }
    }
    table_.clear();
}
