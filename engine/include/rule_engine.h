// engine/include/rule_engine.h
//
// 规则引擎 (对齐方案 §4.5)。
// 规则来自 rules/rules.yaml (M3 由 LightGBM 决策路径导出, 也可手写)。
// 每条规则: 一组对 flowstats 字段的阈值条件 (AND), 命中则给出 layerA 标签、
//           置信度与中文解释。可解释性输出依赖于此。
// 专家规则 (rules/expert_rules.yaml) 同一格式, 条件还可引用扩展特征 (proto_probe.h 的
// ext::NAMES: 协议结构要素与跨流行为); 可只带 tags 不给标签 (只作证据标记)。
#pragma once

#include <string>
#include <vector>
#include "flow_manager.h"
#include "feature_contract.h"

// 比较算子
enum class RuleOp { GT, GE, LT, LE, EQ, NE, IN };

struct RuleCondition {
    std::string feature;     // flowstats 字段名或扩展特征名
    int feature_idx = -1;    // 解析后的索引
    bool ext = false;        // true: feature_idx 指向 FlowFeatures::ext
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
    std::vector<std::string> tags;           // 证据标记 (专家规则)
    bool expert = false;
};

// 单条流的规则评估结果
struct RuleResult {
    bool matched = false;
    std::string label;
    int label_id = -1;
    double confidence = 0;
    std::vector<std::string> rule_ids;        // 命中的规则
    std::vector<std::string> evidence_zh;     // 中文证据 (解释性)
    bool expert = false;                      // 来自专家规则
};

class RuleEngine {
public:
    // expert=true: 专家规则文件 (允许扩展特征与只带 tags 的规则)
    bool load(const std::string& path, const FeatureContract& contract,
              const struct LabelSchema& schema, std::string& err, bool expert = false);
    // 所有命中的规则 (含只带 tags 的) 的 id 与 tags, 用于结论中的证据标记
    void evaluate_all(const FlowFeatures& fv, std::vector<std::string>& ids,
                      std::vector<std::string>& tags) const;

    // 分层评估
    RuleResult evaluate_a(const FlowFeatures& fv) const;
    RuleResult evaluate_b(const FlowFeatures& fv) const;

    // 兼容接口 (等于 evaluate_a)
    RuleResult evaluate(const FlowFeatures& fv) const { return evaluate_a(fv); }

    bool loaded() const { return loaded_; }
    size_t rule_count() const { return rules_a_.size() + rules_b_.size() + rules_tag_.size(); }
    size_t rule_count_tag() const { return rules_tag_.size(); }
    size_t rule_count_a() const { return rules_a_.size(); }
    size_t rule_count_b() const { return rules_b_.size(); }

private:
    static RuleResult evaluate_impl(const std::vector<Rule>& rules, const FlowFeatures& fv);

    static bool match(const Rule& r, const FlowFeatures& fv, std::vector<std::string>* ev);

    std::vector<Rule> rules_a_;
    std::vector<Rule> rules_b_;
    std::vector<Rule> rules_tag_;   // 只带 tags、不给标签的专家规则
    bool loaded_ = false;
};
