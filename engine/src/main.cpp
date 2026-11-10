// engine/src/main.cpp
//
// traffic-engine 在线检测引擎入口 — 多线程架构。
//
// 线程模型:
//   Capture(1) → [SPSC per-worker] → Worker(N) → [MPSC] → Writer(1)
//                                         ↓ (规则未命中)
//                                    [MPSC model_q] → Model(1) → Writer
//
// 用法:
//   traffic-engine --config configs/engine_config.yaml
//   traffic-engine --config ... --pcap path/to.pcap
//   traffic-engine --config ... --mode rules_only|diagnostic|model_shadow|rule_then_model
#include "engine_config.h"
#include "capture.h"
#include "packet_parser.h"
#include "flow_manager.h"
#include "feature_contract.h"
#include "label_schema.h"
#include "rule_engine.h"
#include "model_backend.h"
#include "ood_detector.h"
#include "behavior_tracker.h"
#include "result_writer.h"
#include "spsc_queue.h"
#include "mpsc_queue.h"

#include <iostream>
#include <csignal>
#include <atomic>
#include <thread>
#include <vector>
#include <cstring>
#include <algorithm>
#include <unordered_set>
#include <cstdlib>

static std::atomic<bool> g_stop{false};
static std::atomic<bool> g_reopen_logs{false};
static void on_signal(int) { g_stop = true; }
static void on_reopen_logs(int) { g_reopen_logs = true; }

// ============================================================
// 队列元素
// ============================================================

struct QueuedPacket {
    uint64_t ts_ns = 0;
    uint32_t caplen = 0;
    uint32_t wirelen = 0;
    int linktype = 1;
    bool has_bh = false;          // 新建 TCP 连接的 SYN: 收包线程按包序算好的跨流行为统计
    float bh[4] = {-1, -1, -1, -1};
    uint8_t data[1600];
};

struct WriteItem {
    FlowFeatures fv;
    Decision d;
};

struct ModelQueueItem {
    FlowFeatures fv;
    RuleResult rr;
};

// ============================================================
// decide() — 从规则/模型合成最终判定
// ============================================================

namespace {

void print_usage() {
    std::cout <<
      "traffic-engine - 加密流量在线检测引擎 (多线程)\n\n"
      "用法:\n"
      "  traffic-engine --config <engine_config.yaml> [选项]\n\n"
      "选项:\n"
      "  --config <path>   引擎配置文件 (必需)\n"
      "  --pcap <path>     覆盖为离线 pcap 文件 (等价 backend=file)\n"
      "  --mode <m>        覆盖运行模式: diagnostic|rules_only|model_shadow|rule_then_model\n"
      "  --iface <name>    覆盖实时抓包网卡\n"
      "  --backend <b>     覆盖收包后端: file|libpcap|afpacket|dpdk\n"
      "  --help            显示本帮助\n";
}

// 快速提取五元组用于 hash 分发 (不做完整解析)
struct FiveTuple {
    uint8_t ip_lo[16], ip_hi[16];
    uint16_t port_lo, port_hi;
    uint8_t proto;
    // 未归一化的方向信息 (跨流行为统计用)
    uint8_t src[16], dst[16];
    uint16_t sport, dport;
    uint8_t tcp_flags;
};

// IPv4 地址映射为 ::ffff:x.x.x.x (IPv4-mapped IPv6)
inline void map_v4_to_v6(const uint8_t* v4, uint8_t* v6) {
    std::memset(v6, 0, 10);
    v6[10] = 0xff; v6[11] = 0xff;
    std::memcpy(v6 + 12, v4, 4);
}

// 跳过 IPv6 扩展头，返回最终 next-header 和 L4 偏移; 失败返回 false
inline bool skip_ipv6_ext(const uint8_t* pkt, uint32_t caplen,
                          uint32_t off, uint8_t nh,
                          uint8_t& out_nh, uint32_t& out_l4off) {
    for (int guard = 0; guard < 8; ++guard) {
        if (nh == 6 || nh == 17) { out_nh = nh; out_l4off = off; return true; }
        if (nh == 59) return false; // No Next Header
        // Hop-by-hop(0), Routing(43), Fragment(44), Dest(60), AH(51), MobilityHeader(135)
        if (nh==0||nh==43||nh==60||nh==135||nh==51) {
            if (off + 2 > caplen) return false;
            uint32_t ext_len = 8 + static_cast<uint32_t>(pkt[off+1]) * 8;
            nh = pkt[off];
            off += ext_len;
        } else if (nh == 44) { // Fragment header: fixed 8 bytes
            if (off + 8 > caplen) return false;
            nh = pkt[off];
            off += 8;
        } else {
            return false; // unknown extension
        }
    }
    return false;
}

bool fast_extract_5tuple(const uint8_t* data, uint32_t caplen,
                         int linktype, FiveTuple& ft) {
    uint32_t off = 0;
    uint16_t ethertype = 0;

    // L2 偏移计算
    if (linktype == 1 /* DLT_EN10MB */) {
        if (caplen < 14) return false;
        off = 14;
        ethertype = (static_cast<uint16_t>(data[12]) << 8) | data[13];
        // 剥离最多两层 VLAN
        for (int i = 0; i < 2 && (ethertype==0x8100||ethertype==0x88A8); ++i) {
            if (off + 4 > caplen) return false;
            ethertype = (static_cast<uint16_t>(data[off+2]) << 8) | data[off+3];
            off += 4;
        }
    } else if (linktype == 101 /* DLT_RAW */) {
        if (caplen < 1) return false;
        uint8_t ver = data[0] >> 4;
        ethertype = (ver == 6) ? 0x86DD : 0x0800;
        off = 0;
    } else if (linktype == 113 /* DLT_LINUX_SLL */) {
        if (caplen < 16) return false;
        ethertype = (static_cast<uint16_t>(data[14]) << 8) | data[15];
        off = 16;
    } else {
        return false;
    }

    uint8_t addr_a[16], addr_b[16];
    uint8_t proto;
    uint32_t l4off;

    if (ethertype == 0x0800) {
        // IPv4
        if (off + 20 > caplen) return false;
        const uint8_t* ip = data + off;
        if ((ip[0] >> 4) != 4) return false;
        uint8_t ihl = (ip[0] & 0x0F) * 4;
        if (ihl < 20 || off + ihl + 4 > caplen) return false;
        proto = ip[9];
        if (proto != 6 && proto != 17) return false;
        map_v4_to_v6(ip + 12, addr_a);
        map_v4_to_v6(ip + 16, addr_b);
        l4off = off + ihl;
    } else if (ethertype == 0x86DD) {
        // IPv6
        if (off + 40 > caplen) return false;
        const uint8_t* ip6 = data + off;
        if ((ip6[0] >> 4) != 6) return false;
        uint8_t nh = ip6[6];
        std::memcpy(addr_a, ip6 + 8, 16);
        std::memcpy(addr_b, ip6 + 24, 16);
        uint32_t hdr_end = off + 40;
        if (!skip_ipv6_ext(data, caplen, hdr_end, nh, proto, l4off)) return false;
        if (l4off + 4 > caplen) return false;
    } else {
        return false;
    }

    const uint8_t* l4 = data + l4off;
    uint16_t sport = (static_cast<uint16_t>(l4[0]) << 8) | l4[1];
    uint16_t dport = (static_cast<uint16_t>(l4[2]) << 8) | l4[3];
    std::memcpy(ft.src, addr_a, 16); std::memcpy(ft.dst, addr_b, 16);
    ft.sport = sport; ft.dport = dport;
    ft.tcp_flags = (proto == 6 && l4off + 14 <= caplen) ? l4[13] : 0;

    // 归一化: 按地址字典序
    int cmp = std::memcmp(addr_a, addr_b, 16);
    if (cmp < 0 || (cmp == 0 && sport <= dport)) {
        std::memcpy(ft.ip_lo, addr_a, 16);
        std::memcpy(ft.ip_hi, addr_b, 16);
        ft.port_lo = sport; ft.port_hi = dport;
    } else {
        std::memcpy(ft.ip_lo, addr_b, 16);
        std::memcpy(ft.ip_hi, addr_a, 16);
        ft.port_lo = dport; ft.port_hi = sport;
    }
    ft.proto = proto;
    return true;
}

size_t hash_5tuple(const FiveTuple& ft) {
    size_t h = 1469598103934665603ULL;
    auto mix = [&](uint64_t v){ h ^= v; h *= 1099511628211ULL; };
    uint64_t lo0, lo1, hi0, hi1;
    std::memcpy(&lo0, ft.ip_lo, 8);
    std::memcpy(&lo1, ft.ip_lo + 8, 8);
    std::memcpy(&hi0, ft.ip_hi, 8);
    std::memcpy(&hi1, ft.ip_hi + 8, 8);
    mix(lo0); mix(lo1); mix(hi0); mix(hi1);
    mix((static_cast<uint64_t>(ft.port_lo) << 16) | ft.port_hi);
    mix(ft.proto);
    return h;
}

}  // namespace

// ============================================================
// main
// ============================================================

int main(int argc, char** argv) {
    setenv("OMP_NUM_THREADS", "1", 0);

    std::string config_path, pcap_override, mode_override, iface_override, backend_override;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&](const char* name) -> std::string {
            if (i + 1 >= argc) { std::cerr << name << " 需要参数\n"; std::exit(2); }
            return argv[++i];
        };
        if (a == "--help" || a == "-h") { print_usage(); return 0; }
        else if (a == "--config")  config_path = next("--config");
        else if (a == "--pcap")    pcap_override = next("--pcap");
        else if (a == "--mode")    mode_override = next("--mode");
        else if (a == "--iface")   iface_override = next("--iface");
        else if (a == "--backend") backend_override = next("--backend");
        else { std::cerr << "未知参数: " << a << "\n"; print_usage(); return 2; }
    }
    if (config_path.empty()) { std::cerr << "错误: 缺少 --config\n\n"; print_usage(); return 2; }

    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);
    std::signal(SIGUSR1, on_reopen_logs);

    EngineConfig cfg;
    LabelSchema schema;
    FeatureContract contract;
    try {
        cfg = EngineConfig::load(config_path);
        if (!pcap_override.empty()) { cfg.capture_backend = "file"; cfg.pcap_file = pcap_override; }
        if (!iface_override.empty()) {
            cfg.interface = iface_override;
            // 如果没有显式 --backend, 且当前 backend 不是实时后端, 则默认 afpacket
            if (backend_override.empty() && cfg.capture_backend != "afpacket" && cfg.capture_backend != "libpcap")
                cfg.capture_backend = "afpacket";
        }
        if (!backend_override.empty()) cfg.capture_backend = backend_override;
        if (!mode_override.empty()) cfg.mode = parse_run_mode(mode_override);
        schema = LabelSchema::load(cfg.label_schema_path);
        contract = FeatureContract::load(cfg.feature_contract);
    } catch (std::exception& e) {
        std::cerr << "[fatal] 配置/契约加载失败: " << e.what() << "\n";
        return 1;
    }

    cfg.print_summary();
    schema.print_summary();

    // 规则引擎 (只读, 线程安全, 所有 worker 共享)
    RuleEngine rules;
    if (cfg.rule_enabled) {
        std::string err;
        if (!rules.load(cfg.rules_path, contract, schema, err))
            std::cerr << "[rule_engine] " << err << "\n";
        else
            std::cout << "[rule_engine] 已加载 " << rules.rule_count() << " 条规则"
                      << " (layer_a=" << rules.rule_count_a()
                      << ", layer_b=" << rules.rule_count_b() << ")\n";
    }

    // 专家规则: 协议结构要素/跨流行为, 优先于模型导出规则 (rules/expert_rules.yaml)
    RuleEngine expert;
    if (cfg.rule_enabled && !cfg.expert_rules_path.empty()) {
        std::string err;
        if (!expert.load(cfg.expert_rules_path, contract, schema, err, true))
            std::cerr << "[expert_rules] " << err << "\n";
        else
            std::cout << "[expert_rules] 已加载 " << expert.rule_count() << " 条专家规则"
                      << " (layer_a=" << expert.rule_count_a() << ", layer_b=" << expert.rule_count_b()
                      << ", 证据标记=" << expert.rule_count_tag() << ")\n";
    }
    BehaviorTracker behavior;

    // 模型输出类数必须与 schema 一致, 否则类下标会被静默映射成错误类名。
    if (cfg.model_enabled) {
        std::string err;
        auto probe = make_model_backend(cfg, err);
        if (probe && probe->available()) {
            int na = probe->num_classes_a(), nb = probe->num_classes_b();
            if ((na > 0 && na != schema.num_classes_a) || (nb > 0 && nb != schema.num_classes_b)) {
                std::cerr << "[fatal] 模型类数与 label_schema 不一致: model layer_a=" << na
                          << " layer_b=" << nb << ", schema layer_a=" << schema.num_classes_a
                          << " layer_b=" << schema.num_classes_b
                          << "。请用当前 schema 重新训练模型或换回匹配的 schema。\n";
                return 1;
            }
        }
    }

    // 未知类别拒识 (规则/模型判定之后的统一检查)
    OodDetector ood;
    if (cfg.unknown_enabled && cfg.mode != RunMode::Diagnostic) {
        std::string err;
        if (!ood.load(cfg.ood_path, contract.flowstats_dim, schema.num_classes_a, err)) {
            std::cerr << "[fatal] " << err << "。不需要未知类别拒识时设 model.unknown_enabled: false\n";
            return 1;
        }
        std::cout << "[ood] 未知类别拒识: " << cfg.ood_path << " 阈值 " << ood.threshold() << "\n";
    }

    // 结果写出 (Writer 线程独占)
    ResultWriter writer;
    { std::string err;
      if (!writer.open(cfg, &contract, err)) { std::cerr << "[fatal] 日志打开失败: " << err << "\n"; return 1; } }

    // 抓包源 (Capture 线程独占)
    std::string cerr_;
    auto cap = make_capture_source(cfg, cerr_);
    if (!cap) { std::cerr << "[fatal] " << cerr_ << "\n"; return 1; }
    if (!cap->open(cfg)) { std::cerr << "[fatal] 抓包源打开失败: " << cap->last_error() << "\n"; return 1; }

    const int N = cfg.num_workers;
    const bool offline = cap->is_offline();
    bool read_failed = false;

    // 检测是否为多通道收包后端 (AF_PACKET FANOUT)
    MultiCaptureSource* multi_cap = dynamic_cast<MultiCaptureSource*>(cap.get());
    if (multi_cap) {
        int channels = multi_cap->num_channels();
        if (channels != N) {
            std::cerr << "[engine] 警告: AF_PACKET 通道数(" << channels
                      << ") != worker数(" << N << "), 以通道数为准调整分发\n";
        }
    }

    std::cout << "[engine] 启动完成, " << N << " worker ("
              << run_mode_name(cfg.mode) << ")"
              << (multi_cap ? ", AF_PACKET多通道收包" : ", 单线程收包")
              << "...\n";

    // ---- 队列 ----
    std::vector<std::unique_ptr<SPSCQueue<QueuedPacket>>> worker_queues;
    if (!multi_cap) {
        for (int i = 0; i < N; ++i)
            worker_queues.push_back(std::make_unique<SPSCQueue<QueuedPacket>>(cfg.capture_queue_size));
    }

    MPSCQueue<ModelQueueItem> model_queue(cfg.model_queue_size);
    MPSCQueue<WriteItem> writer_queue(cfg.writer_queue_size);
    MPSCQueue<WriteItem> explain_queue(cfg.writer_queue_size);

    // ---- 统计 ----
    std::atomic<uint64_t> stat_pkt_total{0};
    std::atomic<uint64_t> stat_dropped_queue{0};
    std::atomic<uint64_t> stat_rule_hit{0};
    std::atomic<uint64_t> stat_normal_fast{0};
    std::atomic<uint64_t> stat_no_payload{0};
    std::atomic<uint64_t> stat_model_sent{0};
    std::atomic<uint64_t> stat_model_done{0};
    std::atomic<uint64_t> stat_queue_drop{0};
    std::atomic<uint64_t> stat_writer_drop{0};
    std::atomic<uint64_t> stat_explain_drop{0};
    std::atomic<uint64_t> stat_model_fail{0};
    std::atomic<uint64_t> stat_unknown{0};

    // 规则/模型给出了工具判定, 但该流与此类训练流量都不相似 (最近邻距离超过阈值) -> unknown。
    // 在入写出队列前检查, 计算分摊在 worker / 模型线程上。
    auto apply_unknown = [&](WriteItem& it) {
        Decision& d = it.d;
        if (!ood.loaded() || d.label_a_id < 0) return;
        if (d.decision_source_a != "rule" && d.decision_source_a != "model") return;
        d.ood_distance = ood.distance(it.fv.flowstats, d.label_a_id);
        if (!(d.ood_distance > ood.threshold())) return;
        d.pre_ood_label_a = d.label_a;
        d.decision_source_a = "ood";
        d.label_a = "unknown";
        d.label_a_id = -1;
        d.conf_a = 0;
        d.label_b = "unknown";
        d.decision_source_b = "ood";
        d.conf_b = 0;
        d.is_suspicious = true;
        stat_unknown.fetch_add(1, std::memory_order_relaxed);
    };

    // 下游队列入队。离线回放必须不丢: 队列满时阻塞等待下游消费 (反压),
    // 结果与机器负载/线程数无关; 实时抓包保持非阻塞, 满则由调用方计数丢弃。
    auto push_writer = [&](WriteItem&& it) -> bool {
        Decision& d = it.d;
        if (d.decision_source_a == "rule" && d.rule.matched && d.rule.expert) d.decision_source_a = "expert";
        if (d.decision_source_b == "rule" && d.rule_b.matched && d.rule_b.expert) d.decision_source_b = "expert";
        if (expert.loaded() && !it.fv.ext.empty()) expert.evaluate_all(it.fv, d.expert_hits, d.tags);
        apply_unknown(it);
        if (offline) { writer_queue.push(std::move(it)); return true; }
        return writer_queue.try_push(std::move(it));
    };
    auto push_model = [&](ModelQueueItem&& it) -> bool {
        if (offline) { model_queue.push(std::move(it)); return true; }
        return model_queue.try_push(std::move(it));
    };
    auto push_explain = [&](WriteItem&& it) -> bool {
        if (offline) { explain_queue.push(std::move(it)); return true; }
        return explain_queue.try_push(std::move(it));
    };

    // safe_ports 查找集 (从配置加载)
    std::unordered_set<uint16_t> safe_ports_set(cfg.safe_ports.begin(), cfg.safe_ports.end());

    // 无载荷流不做工具/行为分类 (训练与评估同样剔除); 返回 true 表示已写出结论。
    auto emit_no_payload = [&](FlowFeatures& fv) -> bool {
        if (!cfg.no_payload_unclassified || fv.payload_bytes != 0) return false;
        Decision d;
        d.model_is_placeholder = cfg.model_is_placeholder;
        d.decision_source_a = "no_payload";
        d.label_a = "unknown";
        d.label_b = "B0_none";
        d.decision_source_b = "none";
        stat_no_payload.fetch_add(1, std::memory_order_relaxed);
        if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
            stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
        return true;
    };

    // ============================================================
    // Writer 线程 (快路径: 只写 detection_result + features, 不做 SHAP)
    // ============================================================
    std::atomic<uint64_t> explain_sampled{0};  // 采样计数器
    std::thread writer_thread([&]() {
        WriteItem item;
        auto flush_interval = std::chrono::seconds(cfg.flush_interval_sec > 0 ? cfg.flush_interval_sec : 3);
        auto last_flush = std::chrono::steady_clock::now();
        while (true) {
            int rc = writer_queue.wait_pop_for(item, flush_interval);
            if (rc == -1) break;  // closed
            if (g_reopen_logs.exchange(false)) {
                std::string err;
                if (!writer.reopen(err))
                    std::cerr << "[result_writer] 日志轮转后重新打开失败: " << err << "\n";
            }
            // 队列持续有数据时也按间隔刷盘 (三个日志文件一起刷)
            auto now = std::chrono::steady_clock::now();
            if (rc == 0 || now - last_flush >= flush_interval) {
                writer.flush();
                last_flush = now;
            }
            if (rc == 0) continue;
            if (cfg.write_features) writer.write_features(item.fv);
            if (cfg.mode != RunMode::Diagnostic) {
                if (cfg.write_results) writer.write_result(item.fv, item.d);
                if (cfg.write_explain) {
                    bool has_rule = item.d.rule.matched;
                    bool need_shap = (item.d.decision_source_a == "model") ||
                                     (item.d.decision_source_b == "model");
                    if (has_rule || need_shap) {
                        // SHAP采样: 只对 1/explain_sample_rate 的流计算SHAP
                        bool should_explain = (cfg.explain_sample_rate <= 1) ||
                            ((item.fv.flow_id % static_cast<uint64_t>(cfg.explain_sample_rate)) == 0);
                        if (should_explain) {
                            if (!push_explain(WriteItem{std::move(item.fv), std::move(item.d)}))
                                stat_explain_drop.fetch_add(1, std::memory_order_relaxed);
                            else
                                explain_sampled.fetch_add(1, std::memory_order_relaxed);
                        }
                    }
                }
            }
        }
        writer.flush();
        explain_queue.close();
    });

    // ============================================================
    // Explain 线程 (慢路径: SHAP 计算 + explain 写入, 独立不阻塞 writer)
    // ============================================================
    std::thread explain_thread([&]() {
        std::unique_ptr<ModelBackend> shap_model;
        if (cfg.write_explain && cfg.model_enabled) {
            std::string err;
            shap_model = make_model_backend(cfg, err);
            if (!shap_model || !shap_model->available())
                shap_model.reset();
        }
        WriteItem item;
        auto flush_interval = std::chrono::seconds(cfg.flush_interval_sec > 0 ? cfg.flush_interval_sec : 3);
        while (true) {
            int rc = explain_queue.wait_pop_for(item, flush_interval);
            if (rc == -1) break;
            if (rc == 0) {
                writer.flush();
                continue;
            }
            if (!shap_model) {
                writer.write_explain(item.fv, item.d);
                continue;
            }
            bool need_full = (item.d.decision_source_a == "model");
            bool need_b = (!need_full && item.d.decision_source_b == "model");
            if (need_full) {
                ModelResult sr = shap_model->infer_with_shap(item.fv);
                if (sr.has_shap) {
                    item.d.model.has_shap = true;
                    item.d.model.shap_a = std::move(sr.shap_a);
                    item.d.model.shap_b = std::move(sr.shap_b);
                    item.d.model.b_only = false;
                }
            } else if (need_b) {
                int b_hint = schema.b_id(item.d.label_b);
                ModelResult sr = shap_model->infer_b_with_shap(item.fv, b_hint);
                if (sr.has_shap) {
                    item.d.model.has_shap = true;
                    item.d.model.shap_b = std::move(sr.shap_b);
                    item.d.model.b_only = true;
                }
            }
            writer.write_explain(item.fv, item.d);
        }
        writer.flush();
    });

    // ============================================================
    // Model 线程池 (每个线程独立加载模型实例)
    // ============================================================
    const int M = cfg.num_model_workers;
    std::vector<std::unique_ptr<ModelBackend>> model_pool;
    for (int i = 0; i < M; ++i) {
        std::string err;
        auto m = make_model_backend(cfg, err);
        if (cfg.model_enabled && !m->available() && i == 0)
            std::cerr << "[model] 后端不可用: " << err << "\n";
        model_pool.push_back(std::move(m));
    }
    std::cout << "[model] " << M << " 个推理线程就绪\n";

    std::vector<std::thread> model_threads;
    for (int i = 0; i < M; ++i) {
        model_threads.emplace_back([&, i]() {
            auto& mdl = *model_pool[i];
            constexpr size_t BATCH_MAX = 128;
            std::vector<ModelQueueItem> batch_buf;
            batch_buf.reserve(BATCH_MAX);
            ModelQueueItem first;
            while (model_queue.wait_pop(first)) {
                batch_buf.clear();
                batch_buf.push_back(std::move(first));
                model_queue.drain(batch_buf, BATCH_MAX - 1);

                // 按是否需要 layerA 推理分组
                std::vector<size_t> idx_full, idx_b_only;
                for (size_t j = 0; j < batch_buf.size(); ++j) {
                    if (batch_buf[j].rr.matched && batch_buf[j].rr.confidence >= cfg.high_conf_threshold)
                        idx_b_only.push_back(j);
                    else
                        idx_full.push_back(j);
                }

                std::vector<ModelResult> results(batch_buf.size());

                // 全量推理 (layerA + layerB)
                if (!idx_full.empty()) {
                    std::vector<FlowFeatures*> ptrs;
                    ptrs.reserve(idx_full.size());
                    for (size_t j : idx_full) ptrs.push_back(&batch_buf[j].fv);
                    std::vector<ModelResult> full_res;
                    mdl.infer_batch(ptrs, full_res);
                    for (size_t k = 0; k < idx_full.size(); ++k)
                        results[idx_full[k]] = std::move(full_res[k]);
                }

                // 仅 layerB 推理
                if (!idx_b_only.empty()) {
                    std::vector<FlowFeatures*> ptrs;
                    ptrs.reserve(idx_b_only.size());
                    for (size_t j : idx_b_only) ptrs.push_back(&batch_buf[j].fv);
                    std::vector<ModelResult> b_res;
                    mdl.infer_batch_b_only(ptrs, b_res);
                    for (size_t k = 0; k < idx_b_only.size(); ++k)
                        results[idx_b_only[k]] = std::move(b_res[k]);
                }

                // assemble decisions
                for (size_t j = 0; j < batch_buf.size(); ++j) {
                    auto& item = batch_buf[j];
                    Decision d;
                    d.model_is_placeholder = cfg.model_is_placeholder;
                    d.rule = item.rr;
                    d.model = results[j];
                    const auto& rr = item.rr;
                    const auto& mr = results[j];
                    if (rr.matched && rr.confidence >= cfg.high_conf_threshold) {
                        d.decision_source_a = "rule";
                        d.label_a = rr.label; d.label_a_id = rr.label_id; d.conf_a = rr.confidence;
                    } else if (mr.available && !mr.is_placeholder) {
                        d.decision_source_a = "model";
                        d.label_a = schema.a_name(mr.label_a);
                        d.label_a_id = mr.label_a; d.conf_a = mr.conf_a;
                    } else if (rr.matched) {
                        d.decision_source_a = "rule";
                        d.label_a = rr.label; d.label_a_id = rr.label_id; d.conf_a = rr.confidence;
                        d.is_suspicious = rr.confidence < cfg.low_conf_threshold;
                    } else {
                        d.decision_source_a = "none";
                        d.label_a = "unknown";
                        d.is_suspicious = true;
                    }
                    if (d.label_a_id >= 0) {
                        auto it = schema.hierarchy.find(d.label_a_id);
                        if (it != schema.hierarchy.end() && !it->second.empty()) {
                            if (it->second.size() == 1) {
                                d.label_b = schema.b_name(it->second[0]);
                                d.conf_b = d.conf_a;
                                d.decision_source_b = "hierarchy";
                            } else if (mr.available && !mr.is_placeholder && mr.label_b >= 0) {
                                bool allowed = false;
                                for (int bid : it->second)
                                    if (bid == mr.label_b) { allowed = true; break; }
                                if (allowed) {
                                    d.label_b = schema.b_name(mr.label_b);
                                    d.conf_b = mr.conf_b;
                                    d.decision_source_b = "model";
                                }
                            }
                        }
                    }
                    stat_model_done.fetch_add(1, std::memory_order_relaxed);
                    if (d.decision_source_a == "none")
                        stat_model_fail.fetch_add(1, std::memory_order_relaxed);
                    if (!push_writer(WriteItem{std::move(item.fv), std::move(d)}))
                        stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                }
            }
        });
    }

    // ============================================================
    // Worker 线程 (仅单线程 libpcap/file 模式使用)
    // 多通道 AF_PACKET 模式下, capture+worker 融合为一个线程。
    // ============================================================
    std::vector<std::thread> workers;
    struct WorkerStats {
        uint64_t parsed_ok = 0;
        uint64_t total_flows = 0;
        std::atomic<uint64_t> active_flows{0};
        std::atomic<uint64_t> flow_rejects{0};
    };
    std::vector<WorkerStats> worker_stats(N);

    // 必须与 worker 线程同寿命 (main 作用域) 并按值捕获: 曾在 if 块内声明并按引用捕获,
    // 块结束后线程读到被复用的栈内存, 离线回放偶发按墙钟老化, 把一条流切成两段。
    const bool offline_replay = (cfg.capture_backend == "file");
    if (!multi_cap) {
    for (int wid = 0; wid < N; ++wid) {
        workers.emplace_back([&, wid, offline_replay]() {
            PacketParser parser;
            FlowManager fm(&cfg);
            auto& q = *worker_queues[wid];
            QueuedPacket qp;
            double last_age = -1;

            auto process_features = [&](std::vector<FlowFeatures>& batch) {
                for (auto& fv : batch) {
                    if (fv.stage == 1) continue;

                    if (cfg.mode == RunMode::Diagnostic) {
                        Decision d;
                        d.decision_source_a = "diagnostic";
                        d.model_is_placeholder = cfg.model_is_placeholder;
                        if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                            stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                        continue;
                    }

                    // 步骤 1: layerA 规则匹配
                    if (emit_no_payload(fv)) continue;

                    RuleResult rr_a = expert.evaluate_a(fv);
                    if (!rr_a.matched) rr_a = rules.evaluate_a(fv);
                    bool a_confident = rr_a.matched && rr_a.confidence >= cfg.high_conf_threshold;

                    if (a_confident) {
                        int a_id = rr_a.label_id;
                        auto hit = schema.hierarchy.find(a_id);
                        bool single_b = hit != schema.hierarchy.end() && hit->second.size() == 1;

                        if (single_b || cfg.mode == RunMode::RulesOnly) {
                            // VPN/normal 类: hierarchy 确定性派生 layer_b → 快路径完成
                            Decision d;
                            d.model_is_placeholder = cfg.model_is_placeholder;
                            d.decision_source_a = "rule";
                            d.label_a = rr_a.label; d.label_a_id = a_id; d.conf_a = rr_a.confidence;
                            d.rule = rr_a;
                            if (single_b) {
                                d.label_b = schema.b_name(hit->second[0]);
                                d.conf_b = d.conf_a;
                                d.decision_source_b = "hierarchy";
                            }
                            stat_rule_hit.fetch_add(1, std::memory_order_relaxed);
                            if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                        } else {
                            // 步骤 2: 攻击类 → layerB 规则匹配
                            RuleResult rr_b = expert.evaluate_b(fv);
                            if (!rr_b.matched) rr_b = rules.evaluate_b(fv);
                            bool b_confident = rr_b.matched && rr_b.confidence >= cfg.high_conf_threshold;

                            if (b_confident) {
                                // layerB 规则命中 → 快路径完成
                                Decision d;
                                d.model_is_placeholder = cfg.model_is_placeholder;
                                d.decision_source_a = "rule";
                                d.label_a = rr_a.label; d.label_a_id = a_id; d.conf_a = rr_a.confidence;
                                d.label_b = rr_b.label; d.conf_b = rr_b.confidence;
                                d.decision_source_b = "rule";
                                d.rule = rr_a;
                                d.rule_b = rr_b;
                                stat_rule_hit.fetch_add(1, std::memory_order_relaxed);
                                if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                    stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                            } else {
                                // 步骤 3: layerB 规则未命中 → 模型兜底
                                if (push_model(ModelQueueItem{std::move(fv), rr_a})) {
                                    stat_model_sent.fetch_add(1, std::memory_order_relaxed);
                                } else {
                                    stat_queue_drop.fetch_add(1, std::memory_order_relaxed);
                                }
                            }
                        }
                    } else if (cfg.mode == RunMode::RulesOnly) {
                        // rules_only 模式且未命中
                        Decision d;
                        d.model_is_placeholder = cfg.model_is_placeholder;
                        d.decision_source_a = "none";
                        d.label_a = "unknown";
                        d.is_suspicious = true;
                        if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                            stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                    } else {
                        // 步骤 3: layerA 规则未命中
                        // 端口预过滤: 已知安全企业端口 → 快速归 normal
                        if (safe_ports_set.count(fv.resp_port)) {
                            Decision d;
                            d.model_is_placeholder = cfg.model_is_placeholder;
                            d.decision_source_a = "fast_normal";
                            d.label_a = "normal";
                            d.label_b = "B0_none";
                            d.decision_source_b = "hierarchy";
                            stat_normal_fast.fetch_add(1, std::memory_order_relaxed);
                            if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                        } else if (push_model(ModelQueueItem{std::move(fv), RuleResult{}})) {
                            stat_model_sent.fetch_add(1, std::memory_order_relaxed);
                        } else {
                            stat_queue_drop.fetch_add(1, std::memory_order_relaxed);
                        }
                    }
                }
            };

            while (true) {
                if (q.try_pop(qp)) {
                    if (qp.caplen == 0) break;  // poison pill

                    RawPacket raw;
                    raw.data = qp.data;
                    raw.caplen = qp.caplen;
                    raw.wirelen = qp.wirelen;
                    raw.ts_ns = qp.ts_ns;
                    raw.linktype = qp.linktype;

                    ParsedPacket pp = parser.parse(raw);
                    if (pp.valid) {
                        if (qp.has_bh) { pp.has_bh = true; std::memcpy(pp.bh, qp.bh, sizeof(pp.bh)); }
                        double ts_sec = static_cast<double>(pp.ts_ns) / 1e9;
                        fm.process(pp);

                        if (last_age < 0) last_age = ts_sec;
                        if (ts_sec - last_age >= cfg.age_scan_interval_sec) {
                            fm.age_out(ts_sec);
                            last_age = ts_sec;
                            worker_stats[wid].active_flows.store(fm.active_flows(), std::memory_order_relaxed);
                            worker_stats[wid].flow_rejects.store(fm.rejected_flows(), std::memory_order_relaxed);
                        }
                    }

                    auto s1 = fm.harvest_stage1(); if (!s1.empty()) process_features(s1);
                    auto s2 = fm.harvest_stage2(); if (!s2.empty()) process_features(s2);
                } else {
                    // 队列空 (仅实时抓包): 用墙钟时间驱动 age_out, 防止流量停止后流表永不释放。
                    // 离线回放时包时间戳与墙钟无关, 混用会让老化永久失效或一次性切断全部流;
                    // 回放结束由 flush_all 统一收尾。
                    if (!offline_replay) {
                        struct timespec wall;
                        clock_gettime(CLOCK_REALTIME, &wall);
                        double now = static_cast<double>(wall.tv_sec) + wall.tv_nsec / 1e9;
                        if (last_age < 0) last_age = now;
                        if (now - last_age >= cfg.age_scan_interval_sec) {
                            fm.age_out(now);
                            last_age = now;
                            worker_stats[wid].active_flows.store(fm.active_flows(), std::memory_order_relaxed);
                            worker_stats[wid].flow_rejects.store(fm.rejected_flows(), std::memory_order_relaxed);
                        }
                    }
                    auto s2 = fm.harvest_stage2(); if (!s2.empty()) process_features(s2);
                    std::this_thread::yield();
                }
            }

            // 停机: flush 所有未完成流
            fm.flush_all();
            auto s1 = fm.harvest_stage1(); if (!s1.empty()) process_features(s1);
            auto s2 = fm.harvest_stage2(); if (!s2.empty()) process_features(s2);
            worker_stats[wid].parsed_ok = parser.parsed_ok;
            worker_stats[wid].total_flows = fm.total_flows();
        });
    }
    } // if (!multi_cap)

    // ============================================================
    // Stats 线程 (周期性打印运行统计)
    // ============================================================
    std::thread stats_thread([&]() {
        // 等待系统预热 (idle_timeout 后流开始老化, 才算稳定)
        // 记录启动基线drop, 后续输出的是增量
        uint64_t cap_drop_baseline = 0;
        bool baseline_set = false;

        while (!g_stop) {
            for (int i = 0; i < cfg.console_stats_interval_sec * 10 && !g_stop; ++i)
                std::this_thread::sleep_for(std::chrono::milliseconds(100));
            if (g_stop) break;

            uint64_t sum_active = 0;
            uint64_t sum_reject = 0;
            for (int i = 0; i < N; ++i) {
                sum_active += worker_stats[i].active_flows.load(std::memory_order_relaxed);
                sum_reject += worker_stats[i].flow_rejects.load(std::memory_order_relaxed);
            }

            uint64_t cap_drop_raw = stat_dropped_queue.load(std::memory_order_relaxed);
            if (multi_cap)
                cap_drop_raw = multi_cap->get_drops();

            // 首次有包处理时设置基线 (启动抖动期的drop不计入)
            if (!baseline_set && stat_pkt_total.load(std::memory_order_relaxed) > 0) {
                cap_drop_baseline = cap_drop_raw;
                baseline_set = true;
            }
            uint64_t cap_drop = baseline_set ? (cap_drop_raw - cap_drop_baseline) : 0;

            fprintf(stderr, "[stats] pkts=%lu rule=%lu normal_fast=%lu "
                "model_sent=%lu model_done=%lu model_fail=%lu mq=%zu/%d "
                "cap_drop=%lu overflow=%lu w_drop=%lu e_drop=%lu e_ok=%lu "
                "flows=%lu flow_reject=%lu wq=%zu/%d eq=%zu/%d no_payload=%lu unknown=%lu log_err=%lu\n",
                (unsigned long)stat_pkt_total.load(std::memory_order_relaxed),
                (unsigned long)stat_rule_hit.load(std::memory_order_relaxed),
                (unsigned long)stat_normal_fast.load(std::memory_order_relaxed),
                (unsigned long)stat_model_sent.load(std::memory_order_relaxed),
                (unsigned long)stat_model_done.load(std::memory_order_relaxed),
                (unsigned long)stat_model_fail.load(std::memory_order_relaxed),
                model_queue.size(), cfg.model_queue_size,
                (unsigned long)cap_drop,
                (unsigned long)stat_queue_drop.load(std::memory_order_relaxed),
                (unsigned long)stat_writer_drop.load(std::memory_order_relaxed),
                (unsigned long)stat_explain_drop.load(std::memory_order_relaxed),
                (unsigned long)explain_sampled.load(std::memory_order_relaxed),
                (unsigned long)sum_active,
                (unsigned long)sum_reject,
                writer_queue.size(), cfg.writer_queue_size,
                explain_queue.size(), cfg.writer_queue_size,
                (unsigned long)stat_no_payload.load(std::memory_order_relaxed),
                (unsigned long)stat_unknown.load(std::memory_order_relaxed),
                (unsigned long)writer.write_errors());
        }
    });

    // ============================================================
    // Capture — 多通道 (AF_PACKET) 或 单线程 (libpcap/file)
    // ============================================================
    std::vector<std::thread> capture_threads;

    if (multi_cap) {
        // 多通道模式: capture+worker 融合线程 (省去 SPSC 队列和 memcpy)
        for (int ch = 0; ch < N; ++ch) {
            capture_threads.emplace_back([&, ch]() {
                PacketParser parser;
                FlowManager fm(&cfg);
                double last_age = -1;
                constexpr int CAP_BATCH = 32;
                RawPacket batch[CAP_BATCH];

                auto process_features = [&](std::vector<FlowFeatures>& fvs) {
                    for (auto& fv : fvs) {
                        if (fv.stage == 1) continue;

                        if (cfg.mode == RunMode::Diagnostic) {
                            Decision d;
                            d.decision_source_a = "diagnostic";
                            d.model_is_placeholder = cfg.model_is_placeholder;
                            if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                            continue;
                        }

                        if (emit_no_payload(fv)) continue;

                        RuleResult rr_a = expert.evaluate_a(fv);
                        if (!rr_a.matched) rr_a = rules.evaluate_a(fv);
                        bool a_confident = rr_a.matched && rr_a.confidence >= cfg.high_conf_threshold;

                        if (a_confident) {
                            int a_id = rr_a.label_id;
                            auto hit = schema.hierarchy.find(a_id);
                            bool single_b = hit != schema.hierarchy.end() && hit->second.size() == 1;

                            if (single_b || cfg.mode == RunMode::RulesOnly) {
                                Decision d;
                                d.model_is_placeholder = cfg.model_is_placeholder;
                                d.decision_source_a = "rule";
                                d.label_a = rr_a.label; d.label_a_id = a_id; d.conf_a = rr_a.confidence;
                                d.rule = rr_a;
                                if (single_b) {
                                    d.label_b = schema.b_name(hit->second[0]);
                                    d.conf_b = d.conf_a;
                                    d.decision_source_b = "hierarchy";
                                }
                                stat_rule_hit.fetch_add(1, std::memory_order_relaxed);
                                if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                    stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                            } else {
                                RuleResult rr_b = expert.evaluate_b(fv);
                                if (!rr_b.matched) rr_b = rules.evaluate_b(fv);
                                bool b_confident = rr_b.matched && rr_b.confidence >= cfg.high_conf_threshold;

                                if (b_confident) {
                                    Decision d;
                                    d.model_is_placeholder = cfg.model_is_placeholder;
                                    d.decision_source_a = "rule";
                                    d.label_a = rr_a.label; d.label_a_id = a_id; d.conf_a = rr_a.confidence;
                                    d.label_b = rr_b.label; d.conf_b = rr_b.confidence;
                                    d.decision_source_b = "rule";
                                    d.rule = rr_a;
                                    d.rule_b = rr_b;
                                    stat_rule_hit.fetch_add(1, std::memory_order_relaxed);
                                    if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                        stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                                } else {
                                    if (push_model(ModelQueueItem{std::move(fv), rr_a})) {
                                        stat_model_sent.fetch_add(1, std::memory_order_relaxed);
                                    } else {
                                        stat_queue_drop.fetch_add(1, std::memory_order_relaxed);
                                    }
                                }
                            }
                        } else if (cfg.mode == RunMode::RulesOnly) {
                            Decision d;
                            d.model_is_placeholder = cfg.model_is_placeholder;
                            d.decision_source_a = "none";
                            d.label_a = "unknown";
                            d.is_suspicious = true;
                            if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                        } else {
                            if (safe_ports_set.count(fv.resp_port)) {
                                Decision d;
                                d.model_is_placeholder = cfg.model_is_placeholder;
                                d.decision_source_a = "fast_normal";
                                d.label_a = "normal";
                                d.label_b = "B0_none";
                                d.decision_source_b = "hierarchy";
                                stat_normal_fast.fetch_add(1, std::memory_order_relaxed);
                                if (!push_writer(WriteItem{std::move(fv), std::move(d)}))
                                    stat_writer_drop.fetch_add(1, std::memory_order_relaxed);
                            } else if (push_model(ModelQueueItem{std::move(fv), RuleResult{}})) {
                                stat_model_sent.fetch_add(1, std::memory_order_relaxed);
                            } else {
                                stat_queue_drop.fetch_add(1, std::memory_order_relaxed);
                            }
                        }
                    }
                };

                while (!g_stop) {
                    int got = multi_cap->next_batch(ch, batch, CAP_BATCH);
                    if (got < 0) break;
                    if (got == 0) {
                        // poll 超时无包: 用墙钟时间驱动 age_out, 防止流量停止后流表永不释放
                        struct timespec wall;
                        clock_gettime(CLOCK_REALTIME, &wall);
                        double now = static_cast<double>(wall.tv_sec) + wall.tv_nsec / 1e9;
                        if (last_age < 0) last_age = now;
                        if (now - last_age >= cfg.age_scan_interval_sec) {
                            fm.age_out(now);
                            last_age = now;
                            worker_stats[ch].active_flows.store(fm.active_flows(), std::memory_order_relaxed);
                            worker_stats[ch].flow_rejects.store(fm.rejected_flows(), std::memory_order_relaxed);
                        }
                        auto s2 = fm.harvest_stage2(); if (!s2.empty()) process_features(s2);
                        continue;
                    }
                    stat_pkt_total.fetch_add(got, std::memory_order_relaxed);

                    for (int i = 0; i < got; ++i) {
                        RawPacket& raw = batch[i];
                        ParsedPacket pp = parser.parse(raw);
                        if (pp.valid) {
                            if (pp.protocol == 6 && (pp.tcp_flags & 0x12) == 0x02) {
                                BehaviorStats b = behavior.on_syn(pp.src_ip, pp.dst_ip, pp.src_port, pp.dst_port,
                                                                  static_cast<double>(pp.ts_ns) / 1e9);
                                pp.has_bh = true;
                                pp.bh[0] = b.pair_conn_60s; pp.bh[1] = b.pair_iat_mean;
                                pp.bh[2] = b.pair_iat_cv;   pp.bh[3] = b.dst_ports_60s;
                            }
                            double ts_sec = static_cast<double>(pp.ts_ns) / 1e9;
                            fm.process(pp);

                            if (last_age < 0) last_age = ts_sec;
                            if (ts_sec - last_age >= cfg.age_scan_interval_sec) {
                                fm.age_out(ts_sec);
                                last_age = ts_sec;
                                worker_stats[ch].active_flows.store(fm.active_flows(), std::memory_order_relaxed);
                                worker_stats[ch].flow_rejects.store(fm.rejected_flows(), std::memory_order_relaxed);
                            }
                        }
                    }

                    auto s1 = fm.harvest_stage1(); if (!s1.empty()) process_features(s1);
                    auto s2 = fm.harvest_stage2(); if (!s2.empty()) process_features(s2);
                }

                // 停机: flush 所有未完成流
                fm.flush_all();
                auto s1 = fm.harvest_stage1(); if (!s1.empty()) process_features(s1);
                auto s2 = fm.harvest_stage2(); if (!s2.empty()) process_features(s2);
                worker_stats[ch].parsed_ok = parser.parsed_ok;
                worker_stats[ch].total_flows = fm.total_flows();
            });
        }
        // 等融合线程结束
        for (auto& t : capture_threads) t.join();
    } else {
        // 单线程模式 (libpcap / file): 在 main 线程运行, 按五元组 hash 分发
        RawPacket raw;
        while (!g_stop) {
            if (!cap->next_packet(raw)) break;
            if (!raw.data) {
                if (!offline) {}
                continue;
            }
            stat_pkt_total.fetch_add(1, std::memory_order_relaxed);

            FiveTuple ft;
            if (!fast_extract_5tuple(raw.data, raw.caplen, raw.linktype, ft)) continue;

            int wid = static_cast<int>(hash_5tuple(ft) % static_cast<size_t>(N));
            QueuedPacket qp;
            if (ft.proto == 6 && (ft.tcp_flags & 0x12) == 0x02) {
                BehaviorStats b = behavior.on_syn(ft.src, ft.dst, ft.sport, ft.dport,
                                                  static_cast<double>(raw.ts_ns) / 1e9);
                qp.has_bh = true;
                qp.bh[0] = b.pair_conn_60s; qp.bh[1] = b.pair_iat_mean;
                qp.bh[2] = b.pair_iat_cv;   qp.bh[3] = b.dst_ports_60s;
            }
            qp.ts_ns = raw.ts_ns;
            qp.caplen = std::min(raw.caplen, static_cast<uint32_t>(sizeof(qp.data)));
            qp.wirelen = raw.wirelen;
            qp.linktype = raw.linktype;
            std::memcpy(qp.data, raw.data, qp.caplen);

            if (offline) {
                // 离线回放: 队列满时等待 worker 消费, 不丢包 (否则结果随负载变化)
                while (!worker_queues[wid]->try_push(qp) && !g_stop) std::this_thread::yield();
            } else if (!worker_queues[wid]->try_push(std::move(qp))) {
                stat_dropped_queue.fetch_add(1, std::memory_order_relaxed);
            }
        }
        // 读包结束: 区分正常 EOF 与读取/过滤出错 (出错时已处理的结果照常写出, 退出码非 0)
        if (!cap->last_error().empty()) {
            std::cerr << "[error] 数据源读取中止: " << cap->last_error() << "\n";
            read_failed = true;
        }
        cap->close();
    }

    // ---- 停机序列 ----
    g_stop = true;

    // 1. 发 poison pill 给每个 worker (仅单线程模式)
    if (!multi_cap) {
        for (int i = 0; i < N; ++i) {
            QueuedPacket poison{};
            poison.caplen = 0;
            while (!worker_queues[i]->try_push(std::move(poison))) {
                std::this_thread::yield();
            }
        }
    }

    // 2. 等 worker 退出 (仅单线程模式; 多通道模式 capture_threads 已 join)
    for (auto& t : workers) t.join();

    // 3. 关闭 model queue, 等所有 model 线程退出
    model_queue.close();
    for (auto& t : model_threads) t.join();

    // 4. 关闭 writer queue, 等 writer 线程退出, 再等 explain 线程退出
    writer_queue.close();
    writer_thread.join();
    explain_thread.join();

    // 5. 等 stats 线程退出
    stats_thread.join();

    writer.close();

    // ---- 最终统计 ----
    uint64_t total_parsed = 0, total_flows = 0;
    for (int i = 0; i < N; ++i) {
        total_parsed += worker_stats[i].parsed_ok;
        total_flows += worker_stats[i].total_flows;
    }

    std::cout << "\n==================== 运行统计 ====================\n";
    std::cout << "  读取包数        : " << stat_pkt_total.load() << "\n";
    std::cout << "  队列丢弃包      : " << stat_dropped_queue.load() << "\n";
    std::cout << "  解析成功        : " << total_parsed << "\n";
    std::cout << "  总流数          : " << total_flows << "\n";
    std::cout << "  规则命中 (快路径): " << stat_rule_hit.load() << "\n";
    std::cout << "  Normal快路径    : " << stat_normal_fast.load() << "\n";
    std::cout << "  无载荷不判定    : " << stat_no_payload.load() << "\n";
    std::cout << "  未知类别拒识    : " << stat_unknown.load() << "\n";
    std::cout << "  模型推理        : " << stat_model_done.load() << "\n";
    std::cout << "  队列溢出归normal : " << stat_queue_drop.load() << "\n";
    std::cout << "  检测结论条数    : " << writer.n_results << "\n";
    std::cout << "  日志写失败      : " << writer.write_errors() << "\n";
    std::cout << "  Worker/Model线程 : " << N << "/" << M << "\n";
    std::cout << "==================================================\n";
    return read_failed ? 2 : 0;
}
