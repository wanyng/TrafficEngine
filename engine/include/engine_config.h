// engine/include/engine_config.h
//
// 引擎配置: 从 configs/engine_config.yaml 加载, 集中管理所有运行参数。
#pragma once

#include <string>
#include <cstdint>
#include <vector>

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
    std::string bpf_filter = "ip and (tcp or (udp and not port 53 and not port 123 and not port 5355)) and not port 80 and not port 25 and not port 137 and not port 138 and not port 139";
    bool offline_bpf = true;       // file 回放也按 bpf_filter 过滤, 与实时抓包口径一致
    int snaplen = 1600;
    bool promisc = true;
    int timeout_ms = 1000;

    // flow (对齐 nfstream: idle=120s, active=1800s, min_packets=2)
    // 旧的 tcp/udp/dns 分协议超时已废弃, 统一用 idle_timeout。
    int idle_timeout_sec = 120;    // 空闲多久判定流结束
    int active_timeout_sec = 1800; // 流总时长上限(无论是否活跃)
    int min_packets = 2;           // 双向包数 < 此值的流丢弃(对齐 nfstream)
    // 无载荷流 (双向 L4 载荷为 0) 不携带工具证据: 不做规则/模型分类, 输出 no_payload
    bool no_payload_unclassified = true;
    uint64_t max_active_flows = 2000000;
    int age_scan_interval_sec = 5;

    // feature
    std::string feature_contract = "configs/feature_contract.yaml";
    std::string feature_pipeline = "outputs/models/feature_pipeline.json";

    // rule_engine
    bool rule_enabled = true;
    std::string rules_path = "rules/rules.yaml";
    std::string expert_rules_path = "rules/expert_rules.yaml";   // 专家规则 (优先于模型导出规则)
    double high_conf_threshold = 0.85;
    double low_conf_threshold = 0.60;

    // model
    bool model_enabled = true;
    RunMode mode = RunMode::ModelShadow;
    std::string model_backend = "lightgbm";
    std::string layer_a_path = "outputs/models/lgbm/lgbm_layer_a.txt";
    std::string layer_b_path = "outputs/models/lgbm/lgbm_layer_b.txt";
    std::string onnx_path = "outputs/models/model.onnx";
    // 未知类别拒识 (ood_detector.h): 文件由 tools/train_lab_lgbm.py 生成
    bool unknown_enabled = true;
    std::string ood_path = "outputs/models/lgbm/ood_knn.bin";
    bool model_is_placeholder = true;

    // labels
    std::string label_schema_path = "configs/label_schema.yaml";

    // logging
    std::string log_dir = "logs";
    bool write_features = true;
    bool write_results = true;
    bool write_explain = true;
    bool write_evidence = true;        // detection_result 附带协议结构要素与跨流行为统计 (ev)
    int explain_sample_rate = 100;     // SHAP采样率: 1表示全采样, 100表示采样1/100
    std::string hash_salt_file = "configs/hash_salt";
    int flush_interval_sec = 3;
    int console_stats_interval_sec = 10;

    // threads
    int num_workers = 4;               // worker 线程数, 0=auto(CPU核-2, min 1)
    int num_model_workers = 4;         // model 推理线程数
    int capture_queue_size = 65536;    // 每个 worker 的包队列深度
    int model_queue_size = 32768;      // 模型推理队列深度
    int writer_queue_size = 131072;    // 写结果队列深度

    // fast_normal: 已知安全端口预过滤 (规则未命中且命中此端口 → 直接归 normal)
    std::vector<uint16_t> safe_ports = {
        88, 135, 136, 137, 138, 139, 389, 445, 464, 636,
        3268, 3269, 3389, 5985, 5986
    };

    // 从 yaml 文件加载; 解析失败抛 std::runtime_error。
    static EngineConfig load(const std::string& path);
    // 打印有效配置 (启动时回显, 便于排查)。
    void print_summary() const;
};
