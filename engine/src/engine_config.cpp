// engine/src/engine_config.cpp
#include "engine_config.h"
#include "yaml_lite.h"
#include <iostream>
#include <thread>
#include <algorithm>

const char* run_mode_name(RunMode m) {
    switch (m) {
        case RunMode::Diagnostic:    return "diagnostic";
        case RunMode::RulesOnly:     return "rules_only";
        case RunMode::ModelShadow:   return "model_shadow";
        case RunMode::RuleThenModel: return "rule_then_model";
    }
    return "unknown";
}

RunMode parse_run_mode(const std::string& s) {
    if (s == "diagnostic")      return RunMode::Diagnostic;
    if (s == "rules_only")      return RunMode::RulesOnly;
    if (s == "model_shadow")    return RunMode::ModelShadow;
    if (s == "rule_then_model") return RunMode::RuleThenModel;
    throw std::runtime_error("未知运行模式: '" + s +
        "' (允许: diagnostic|rules_only|model_shadow|rule_then_model)");
}

EngineConfig EngineConfig::load(const std::string& path) {
    yaml_lite::Node root = yaml_lite::parse_file(path);
    EngineConfig c;

    const auto& cap = root["capture"];
    if (cap.is_map()) {
        c.capture_backend = cap["backend"].as_string(c.capture_backend);
        c.interface       = cap["interface"].as_string(c.interface);
        c.pcap_file       = cap["pcap_file"].as_string(c.pcap_file);
        c.bpf_filter      = cap["bpf_filter"].as_string(c.bpf_filter);
        c.offline_bpf     = cap["offline_bpf"].as_bool(c.offline_bpf);
        c.snaplen         = cap["snaplen"].as_int(c.snaplen);
        c.promisc         = cap["promisc"].as_bool(c.promisc);
        c.timeout_ms      = cap["timeout_ms"].as_int(c.timeout_ms);
    }

    const auto& fl = root["flow"];
    if (fl.is_map()) {
        // 优先读新键; 兼容仍写旧键 tcp_timeout_sec 的旧配置(映射到 idle)。
        c.idle_timeout_sec    = fl["idle_timeout_sec"].as_int(
                                    fl["tcp_timeout_sec"].as_int(c.idle_timeout_sec));
        c.active_timeout_sec  = fl["active_timeout_sec"].as_int(c.active_timeout_sec);
        c.min_packets         = fl["min_packets"].as_int(c.min_packets);
        c.no_payload_unclassified = fl["no_payload_unclassified"].as_bool(c.no_payload_unclassified);
        c.max_active_flows    = static_cast<uint64_t>(fl["max_active_flows"].as_double(c.max_active_flows));
        c.age_scan_interval_sec = fl["age_scan_interval_sec"].as_int(c.age_scan_interval_sec);
    }

    const auto& fe = root["feature"];
    if (fe.is_map()) {
        c.feature_contract = fe["contract"].as_string(c.feature_contract);
        c.feature_pipeline = fe["pipeline"].as_string(c.feature_pipeline);
    }

    const auto& re = root["rule_engine"];
    if (re.is_map()) {
        c.rule_enabled         = re["enabled"].as_bool(c.rule_enabled);
        c.rules_path           = re["rules_path"].as_string(c.rules_path);
        c.expert_rules_path    = re["expert_rules_path"].as_string(c.expert_rules_path);
        c.high_conf_threshold  = re["high_conf_threshold"].as_double(c.high_conf_threshold);
        c.low_conf_threshold   = re["low_conf_threshold"].as_double(c.low_conf_threshold);
    }

    const auto& mo = root["model"];
    if (mo.is_map()) {
        c.model_enabled       = mo["enabled"].as_bool(c.model_enabled);
        c.mode                = parse_run_mode(mo["mode"].as_string("model_shadow"));
        c.model_backend       = mo["backend"].as_string(c.model_backend);
        c.layer_a_path        = mo["layer_a_path"].as_string(c.layer_a_path);
        c.layer_b_path        = mo["layer_b_path"].as_string(c.layer_b_path);
        c.onnx_path           = mo["onnx_path"].as_string(c.onnx_path);
        c.unknown_enabled     = mo["unknown_enabled"].as_bool(c.unknown_enabled);
        c.ood_path            = mo["ood_path"].as_string(c.ood_path);
        c.model_is_placeholder= mo["is_placeholder"].as_bool(c.model_is_placeholder);
    }

    const auto& lb = root["labels"];
    if (lb.is_map())
        c.label_schema_path = lb["schema_path"].as_string(c.label_schema_path);

    const auto& lg = root["logging"];
    if (lg.is_map()) {
        c.log_dir          = lg["dir"].as_string(c.log_dir);
        c.write_features   = lg["write_features"].as_bool(c.write_features);
        c.write_results    = lg["write_results"].as_bool(c.write_results);
        c.write_explain    = lg["write_explain"].as_bool(c.write_explain);
        c.write_evidence   = lg["write_evidence"].as_bool(c.write_evidence);
        c.explain_sample_rate = lg["explain_sample_rate"].as_int(c.explain_sample_rate);
        c.hash_salt_file   = lg["hash_salt_file"].as_string(c.hash_salt_file);
        c.flush_interval_sec = lg["flush_interval_sec"].as_int(c.flush_interval_sec);
        c.console_stats_interval_sec = lg["console_stats_interval_sec"].as_int(c.console_stats_interval_sec);
    }

    const auto& th = root["threads"];
    if (th.is_map()) {
        c.num_workers         = th["num_workers"].as_int(c.num_workers);
        c.num_model_workers   = th["num_model_workers"].as_int(c.num_model_workers);
        c.capture_queue_size  = th["capture_queue_size"].as_int(c.capture_queue_size);
        c.model_queue_size    = th["model_queue_size"].as_int(c.model_queue_size);
        c.writer_queue_size   = th["writer_queue_size"].as_int(c.writer_queue_size);
    }
    if (c.num_workers <= 0) {
        int hw = static_cast<int>(std::thread::hardware_concurrency());
        c.num_workers = std::max(1, hw - 2);
    }
    if (c.num_model_workers <= 0) c.num_model_workers = 4;

    const auto& fn = root["fast_normal"];
    if (fn.is_map()) {
        const auto& sp = fn["safe_ports"];
        if (sp.is_seq()) {
            c.safe_ports.clear();
            for (const auto& item : sp.seq_items)
                c.safe_ports.push_back(static_cast<uint16_t>(std::stoi(item.scalar)));
        }
    }

    return c;
}

void EngineConfig::print_summary() const {
    std::cout << "==================== 引擎配置 ====================\n";
    std::cout << "  capture.backend     : " << capture_backend
              << (capture_backend == "file" ? "  (pcap: " + pcap_file + ")" :
                  capture_backend == "libpcap" ? "  (iface: " + interface + ")" :
                  capture_backend == "afpacket" ? "  (iface: " + interface + ", fanout×" + std::to_string(num_workers) + ")" : "")
              << "\n";
    std::cout << "  run mode            : " << run_mode_name(mode) << "\n";
    std::cout << "  rule engine         : " << (rule_enabled ? "on" : "off")
              << "  (" << rules_path << ", 专家规则 " << expert_rules_path << ")\n";
    std::cout << "  model               : " << (model_enabled ? "on" : "off")
              << "  backend=" << model_backend
              << (model_is_placeholder ? "  [PLACEHOLDER]" : "") << "\n";
    std::cout << "  label schema        : " << label_schema_path << "\n";
    std::cout << "  feature contract    : " << feature_contract << "\n";
    std::cout << "  log dir             : " << log_dir << "\n";
    std::cout << "  flow idle/active/minpk: " << idle_timeout_sec << "/"
              << active_timeout_sec << " s, min_pk=" << min_packets
              << ", no_payload_unclassified=" << (no_payload_unclassified ? "true" : "false") << "\n";
    std::cout << "  threads             : workers=" << num_workers
              << " model_workers=" << num_model_workers
              << " cap_q=" << capture_queue_size
              << " model_q=" << model_queue_size
              << " writer_q=" << writer_queue_size << "\n";
    std::cout << "  fast_normal ports   : " << safe_ports.size() << " 个\n";
    std::cout << "==================================================\n";
}
