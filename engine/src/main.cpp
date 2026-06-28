// engine/src/main.cpp
//
// traffic-engine 在线检测引擎入口。
//
// 用法:
//   traffic-engine --config configs/engine_config.yaml
//   traffic-engine --config ... --pcap path/to.pcap            # 覆盖为离线文件
//   traffic-engine --config ... --mode rules_only|diagnostic|model_shadow|rule_then_model
//
// 链路: capture -> parser -> flow_manager -> (rule_engine | model_backend) -> result_writer
#include "engine_config.h"
#include "capture.h"
#include "packet_parser.h"
#include "flow_manager.h"
#include "feature_contract.h"
#include "label_schema.h"
#include "rule_engine.h"
#include "model_backend.h"
#include "result_writer.h"

#include <iostream>
#include <csignal>
#include <atomic>
#include <cstring>

static std::atomic<bool> g_stop{false};
static void on_signal(int) { g_stop = true; }

namespace {

void print_usage() {
    std::cout <<
      "traffic-engine - 加密流量在线检测引擎\n\n"
      "用法:\n"
      "  traffic-engine --config <engine_config.yaml> [选项]\n\n"
      "选项:\n"
      "  --config <path>   引擎配置文件 (必需)\n"
      "  --pcap <path>     覆盖为离线 pcap 文件 (等价 backend=file)\n"
      "  --mode <m>        覆盖运行模式: diagnostic|rules_only|model_shadow|rule_then_model\n"
      "  --iface <name>    覆盖实时抓包网卡 (等价 backend=libpcap)\n"
      "  --help            显示本帮助\n";
}

// 依据模式与规则/模型结果, 合成最终判定。
Decision decide(RunMode mode, const FlowFeatures& fv,
                const RuleEngine& rules, ModelBackend& model,
                const LabelSchema& schema, const EngineConfig& cfg) {
    Decision d;
    d.model_is_placeholder = cfg.model_is_placeholder;

    if (mode == RunMode::Diagnostic) {
        d.decision_source = "diagnostic";
        return d;
    }

    // 规则评估 (rules_only / model_shadow / rule_then_model 都先跑规则)
    RuleResult rr = rules.evaluate(fv);
    d.rule = rr;

    // 模型评估:
    //   model_shadow   - 始终跑模型 (旁路比对, 不驱动结论, 需完整记录)。
    //   rule_then_model- 仅当规则缺失或置信不足 (< high_conf) 时才跑模型兜底;
    //                    规则已高置信命中则跳过推理, 省算力 (用户明确要求)。
    if (mode == RunMode::ModelShadow) {
        if (model.available()) d.model = model.infer(fv);
    } else if (mode == RunMode::RuleThenModel) {
        bool rule_confident = rr.matched && rr.confidence >= cfg.high_conf_threshold;
        if (!rule_confident && model.available()) d.model = model.infer(fv);
    }

    if (mode == RunMode::RulesOnly || mode == RunMode::ModelShadow) {
        if (rr.matched) {
            d.decision_source = "rule";
            d.label_a = rr.label; d.label_a_id = rr.label_id; d.conf_a = rr.confidence;
            d.is_suspicious = rr.confidence < cfg.low_conf_threshold;
        } else {
            d.decision_source = "none";
            d.label_a = "unknown";
            d.is_suspicious = true;
        }
        // model_shadow: 模型结果已记录在 d.model, 但不驱动结论
        return d;
    }

    // rule_then_model: 规则优先, 模型兜底
    if (rr.matched && rr.confidence >= cfg.high_conf_threshold) {
        d.decision_source = "rule";
        d.label_a = rr.label; d.label_a_id = rr.label_id; d.conf_a = rr.confidence;
    } else if (d.model.available && !d.model.is_placeholder) {
        d.decision_source = "model";
        d.label_a = schema.a_name(d.model.label_a);
        d.label_a_id = d.model.label_a; d.conf_a = d.model.conf_a;
        if (d.model.label_b >= 0) { d.label_b = schema.b_name(d.model.label_b); d.conf_b = d.model.conf_b; }
    } else if (rr.matched) {
        d.decision_source = "rule";  // 模型不可用/占位, 退回规则
        d.label_a = rr.label; d.label_a_id = rr.label_id; d.conf_a = rr.confidence;
        d.is_suspicious = rr.confidence < cfg.low_conf_threshold;
    } else {
        d.decision_source = "none";
        d.label_a = "unknown";
        d.is_suspicious = true;
    }
    return d;
}

}  // namespace

int main(int argc, char** argv) {
    std::string config_path, pcap_override, mode_override, iface_override;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&](const char* name) -> std::string {
            if (i + 1 >= argc) { std::cerr << name << " 需要参数\n"; std::exit(2); }
            return argv[++i];
        };
        if (a == "--help" || a == "-h") { print_usage(); return 0; }
        else if (a == "--config") config_path = next("--config");
        else if (a == "--pcap")   pcap_override = next("--pcap");
        else if (a == "--mode")   mode_override = next("--mode");
        else if (a == "--iface")  iface_override = next("--iface");
        else { std::cerr << "未知参数: " << a << "\n"; print_usage(); return 2; }
    }
    if (config_path.empty()) { std::cerr << "错误: 缺少 --config\n\n"; print_usage(); return 2; }

    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);

    EngineConfig cfg;
    LabelSchema schema;
    FeatureContract contract;
    try {
        cfg = EngineConfig::load(config_path);
        if (!pcap_override.empty()) { cfg.capture_backend = "file"; cfg.pcap_file = pcap_override; }
        if (!iface_override.empty()) { cfg.capture_backend = "libpcap"; cfg.interface = iface_override; }
        if (!mode_override.empty()) cfg.mode = parse_run_mode(mode_override);
        schema = LabelSchema::load(cfg.label_schema_path);
        contract = FeatureContract::load(cfg.feature_contract);
    } catch (std::exception& e) {
        std::cerr << "[fatal] 配置/契约加载失败: " << e.what() << "\n";
        return 1;
    }

    cfg.print_summary();
    schema.print_summary();

    // 规则引擎
    RuleEngine rules;
    if (cfg.rule_enabled) {
        std::string err;
        if (!rules.load(cfg.rules_path, contract, schema, err))
            std::cerr << "[rule_engine] " << err << "\n";
        else
            std::cout << "[rule_engine] 已加载 " << rules.rule_count() << " 条规则\n";
    }

    // 模型后端 (LightGBM, 加载失败回退为不可用)
    std::string merr;
    auto model = make_model_backend(cfg, merr);
    if (cfg.model_enabled) {
        std::string lerr;
        if (!model->load(cfg, lerr))
            std::cerr << "[model] 后端不可用: " << lerr << "\n";
    }

    // 结果写出
    ResultWriter writer;
    { std::string err;
      if (!writer.open(cfg, &contract, err)) { std::cerr << "[fatal] 日志打开失败: " << err << "\n"; return 1; } }

    // 抓包源
    std::string cerr_;
    auto cap = make_capture_source(cfg, cerr_);
    if (!cap) { std::cerr << "[fatal] " << cerr_ << "\n"; return 1; }
    if (!cap->open(cfg)) { std::cerr << "[fatal] 抓包源打开失败: " << cap->last_error() << "\n"; return 1; }

    std::cout << "[engine] 启动完成, 开始处理 (" << run_mode_name(cfg.mode) << ")...\n";

    PacketParser parser;
    FlowManager fm(&cfg);

    auto handle_batch = [&](std::vector<FlowFeatures>& batch) {
        for (auto& fv : batch) {
            if (cfg.write_features) writer.write_features(fv);
            Decision d = decide(cfg.mode, fv, rules, *model, schema, cfg);
            if (cfg.mode != RunMode::Diagnostic) {
                if (cfg.write_results) writer.write_result(fv, d);
                if (cfg.write_explain && d.rule.matched) writer.write_explain(fv, d);
            }
        }
    };

    RawPacket raw;
    uint64_t pkt_total = 0;
    double last_age = -1, last_ts_sec = 0;
    const bool offline = cap->is_offline();

    while (!g_stop) {
        if (!cap->next_packet(raw)) break;             // EOF / 致命错误
        if (!raw.data) {                                // 在线超时心跳
            if (!offline) { auto s1=fm.harvest_stage1(); handle_batch(s1);
                            auto s2=fm.harvest_stage2(); handle_batch(s2); writer.flush(); }
            continue;
        }
        pkt_total++;
        ParsedPacket pp = parser.parse(raw);
        if (pp.valid) {
            last_ts_sec = static_cast<double>(pp.ts_ns) / 1e9;
            fm.process(pp);
        }

        // 周期性老化 (按包时间推进)
        if (last_age < 0) last_age = last_ts_sec;
        if (last_ts_sec - last_age >= cfg.age_scan_interval_sec) {
            fm.age_out(last_ts_sec);
            last_age = last_ts_sec;
        }

        auto s1 = fm.harvest_stage1(); if (!s1.empty()) handle_batch(s1);
        auto s2 = fm.harvest_stage2(); if (!s2.empty()) handle_batch(s2);
    }

    // 收尾: 冲刷所有未完成流
    fm.flush_all();
    { auto s2 = fm.harvest_stage2(); handle_batch(s2);
      auto s1 = fm.harvest_stage1(); handle_batch(s1); }
    writer.close();

    std::cout << "\n==================== 运行统计 ====================\n";
    std::cout << "  读取包数        : " << pkt_total << "\n";
    std::cout << "  解析成功        : " << parser.parsed_ok << "\n";
    std::cout << "  跳过(非IPv4)    : " << parser.skipped_non_ipv4 << "\n";
    std::cout << "  跳过(非TCP/UDP) : " << parser.skipped_non_tcpudp << "\n";
    std::cout << "  跳过(截断)      : " << parser.skipped_truncated << "\n";
    std::cout << "  总流数          : " << fm.total_flows() << "\n";
    std::cout << "  特征日志条数    : " << writer.n_features << "\n";
    std::cout << "  检测结论条数    : " << writer.n_results << "\n";
    std::cout << "  解释日志条数    : " << writer.n_explains << "\n";
    std::cout << "==================================================\n";
    return 0;
}
