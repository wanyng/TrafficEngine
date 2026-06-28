// engine/include/engine_config.h
//
// 引擎配置: 从 configs/engine_config.yaml 加载, 集中管理所有运行参数。
#pragma once

#include <string>
#include <cstdint>

// 运行模式 (对齐方案 §1.0)。
enum class RunMode {
    Diagnostic,    // 只抓包/提特征/写特征日志, 不输出强分类结论
    RulesOnly,     // 只跑规则, 不调模型
    ModelShadow,   // 调模型但仅作影子结果记录 (默认)
    RuleThenModel  // 规则优先, 模型兜底
};

const char* run_mode_name(RunMode m);
RunMode parse_run_mode(const std::string& s);

struct EngineConfig {
    // capture
    std::string capture_backend = "file";
    std::string interface = "enp4s0";
    std::string pcap_file;
    std::string bpf_filter = "ip and (tcp or udp)";
    int snaplen = 1600;
    bool promisc = true;
    int timeout_ms = 1000;

    // flow (对齐 nfstream: idle=120s, active=1800s, min_packets=2)
    // 旧的 tcp/udp/dns 分协议超时已废弃, 统一用 idle_timeout。
    int idle_timeout_sec = 120;    // 空闲多久判定流结束
    int active_timeout_sec = 1800; // 流总时长上限(无论是否活跃)
    int min_packets = 2;           // 双向包数 < 此值的流丢弃(对齐 nfstream)
    uint64_t max_active_flows = 2000000;
    int age_scan_interval_sec = 5;

    // feature
    std::string feature_contract = "configs/feature_contract.yaml";
    std::string feature_pipeline = "outputs/models/feature_pipeline.json";

    // rule_engine
    bool rule_enabled = true;
    std::string rules_path = "rules/rules.yaml";
    double high_conf_threshold = 0.85;
    double low_conf_threshold = 0.60;

    // model
    bool model_enabled = true;
    RunMode mode = RunMode::ModelShadow;
    std::string model_backend = "lightgbm";
    std::string layer_a_path = "outputs/models/lgbm/lgbm_layer_a.txt";
    std::string layer_b_path = "outputs/models/lgbm/lgbm_layer_b.txt";
    std::string onnx_path = "outputs/models/model.onnx";
    std::string ood_threshold_path = "outputs/models/ood_threshold.json";
    bool model_is_placeholder = true;

    // labels
    std::string label_schema_path = "configs/label_schema.yaml";

    // logging
    std::string log_dir = "logs";
    bool write_features = true;
    bool write_results = true;
    bool write_explain = true;
    std::string hash_salt_file = "configs/hash_salt";
    int flush_interval_sec = 3;
    int console_stats_interval_sec = 10;

    // 从 yaml 文件加载; 解析失败抛 std::runtime_error。
    static EngineConfig load(const std::string& path);
    // 打印有效配置 (启动时回显, 便于排查)。
    void print_summary() const;
};
