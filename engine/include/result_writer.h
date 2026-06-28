// engine/include/result_writer.h
//
// 结果写出 (对齐方案 §4.7)。输出三类 JSONL:
//   - flow_features.jsonl    : 特征日志 (诊断/一致性校验/离线训练)
//   - detection_result.jsonl : 检测结论 (载体/工具/行为 + 置信度 + 决策来源)
//   - explain.jsonl          : 可解释性 (命中规则、证据、关键特征)
// 全程脱敏: IP/flow_id 用带盐 hash; 不写 payload/明文 SNI/域名。
#pragma once

#include <string>
#include <fstream>
#include <memory>
#include "flow_manager.h"
#include "rule_engine.h"
#include "model_backend.h"
#include "feature_contract.h"
#include "engine_config.h"

// 单条流的综合判定结论 (规则 + 模型融合后)。
struct Decision {
    std::string decision_source;   // rule | model_shadow | rule_then_model | none | diagnostic
    std::string label_a;           // 工具/载体
    int label_a_id = -1;
    double conf_a = 0;
    std::string label_b;           // 行为阶段
    double conf_b = 0;
    bool is_suspicious = false;    // 低于阈值标记可疑
    bool model_is_placeholder = false;
    RuleResult rule;
    ModelResult model;
};

class ResultWriter {
public:
    bool open(const EngineConfig& cfg, const FeatureContract* contract, std::string& err);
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
};
