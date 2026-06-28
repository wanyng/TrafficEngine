// engine/include/rule_engine.h
//
// 规则引擎 (对齐方案 §4.5)。
// 规则来自 rules/rules.yaml (M3 由 LightGBM 决策路径导出, 也可手写)。
// 每条规则: 一组对 flowstats 字段的阈值条件 (AND), 命中则给出 layerA 标签、
//           置信度与中文解释。可解释性输出依赖于此。
#pragma once

#include <string>
#include <vector>
#include "flow_manager.h"
#include "feature_contract.h"

// 比较算子
enum class RuleOp { GT, GE, LT, LE, EQ, NE, IN };

struct RuleCondition {
    std::string feature;     // flowstats 字段名
    int feature_idx = -1;    // 解析后的索引
    RuleOp op = RuleOp::GT;
    double value = 0;            // 标量算子用
    std::vector<double> values;  // IN 算子用
    std::string to_text(double actual) const;  // 用于解释输出
};

struct Rule {
    std::string id;
    std::string layer = "a";     // 当前主要用于 layerA
    std::string label;           // layerA 标签名
    int label_id = -1;
    double confidence = 0;
    std::string explanation_zh;
    std::vector<RuleCondition> conditions;   // AND
};

// 单条流的规则评估结果
struct RuleResult {
    bool matched = false;
    std::string label;
    int label_id = -1;
    double confidence = 0;
    std::vector<std::string> rule_ids;        // 命中的规则
    std::vector<std::string> evidence_zh;     // 中文证据 (解释性)
};

class RuleEngine {
public:
    // 加载规则; 用 contract 把字段名解析为索引, 用 schema 把标签名解析为 id。
    // rules 文件不存在时不报错, 仅置 loaded_=false (规则模式下视为无规则命中)。
    bool load(const std::string& path, const FeatureContract& contract,
              const struct LabelSchema& schema, std::string& err);

    // 评估一条流。取置信度最高的命中规则作为结论。
    RuleResult evaluate(const FlowFeatures& fv) const;

    bool loaded() const { return loaded_; }
    size_t rule_count() const { return rules_.size(); }

private:
    std::vector<Rule> rules_;
    bool loaded_ = false;
};
