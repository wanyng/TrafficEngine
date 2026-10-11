// engine/include/result_writer.h
//
// 结果写出 (对齐方案 §4.7)。输出两类 JSONL:
//   - detection_result.jsonl : 检测结论 (载体/工具/行为 + 置信度 + 决策来源)
//   - explain.jsonl          : 可解释性 (规则证据 + SHAP, 统一单文件)
// 全程脱敏: IP/flow_id 用带盐 hash; 不写 payload/明文 SNI/域名。
#pragma once

#include <string>
#include <fstream>
#include <memory>
#include <mutex>
#include "flow_manager.h"
#include "rule_engine.h"
#include "model_backend.h"
#include "feature_contract.h"
#include "engine_config.h"

// 单条流的综合判定结论 (规则 + 模型融合后)。
struct Decision {
    std::string decision_source_a;  // rule | model | none
    std::string label_a;            // 工具/载体
    int label_a_id = -1;
    double conf_a = 0;
    std::string label_b;            // 行为阶段
    std::string decision_source_b;  // rule | model | hierarchy
    double conf_b = 0;
    bool is_suspicious = false;
    bool model_is_placeholder = false;
    RuleResult rule;
    RuleResult rule_b;
    ModelResult model;
};

class ResultWriter {
public:
    bool open(const EngineConfig& cfg, const FeatureContract* contract,
              std::string& err);
    // 轮转后重新打开当前配置指定的日志路径。调用方应在正常线程中调用，
    // 不要从信号处理函数直接执行文件操作。
    bool reopen(std::string& err);
    void close();

    void write_features(const FlowFeatures& fv);
    void write_result(const FlowFeatures& fv, const Decision& d);
    void write_explain(const FlowFeatures& fv, const Decision& d);

    void flush();

    uint64_t n_features = 0, n_results = 0, n_explains = 0;

private:
    std::string iso_ts(uint64_t ts_ns) const;
    std::string flow_id_hash(const FlowFeatures& fv) const;

    const EngineConfig* cfg_ = nullptr;
    const FeatureContract* contract_ = nullptr;
    std::string salt_;
    std::ofstream feat_, res_, exp_;
    // Each stream synchronizes writes with flush without serializing other files.
    std::mutex feat_mu_, res_mu_, exp_mu_;
};
