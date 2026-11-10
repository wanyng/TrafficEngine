// engine/include/result_writer.h
//
// 结果写出 (对齐方案 §4.7)。输出两类 JSONL:
//   - detection_result.jsonl : 检测结论 (载体/工具/行为 + 置信度 + 决策来源)
//   - explain.jsonl          : 可解释性 (规则证据 + SHAP, 统一单文件)
// 全程脱敏: IP/flow_id 用带盐 hash; 不写 payload/明文 SNI/域名。
#pragma once

#include <string>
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
    // 未知类别拒识: ood_distance < 0 表示未检查; 被拒识时 pre_ood_label_a 为原判定
    float ood_distance = -1;
    std::string pre_ood_label_a;
    // 专家规则: 命中的全部专家规则 id 与证据标记 (不论是否决定了结论)
    std::vector<std::string> expert_hits;
    std::vector<std::string> tags;
};

// 追加写的 JSONL 文件: 自带缓冲, 只在行边界调用 write(2)。
// 文件在任何时刻都以完整行结束, 读者 (tail/监控脚本) 看不到半行; 进程被强杀时
// 只丢失缓冲中的整行。打开已有文件时若末尾缺换行 (上次写到一半), 先补换行,
// 避免新行接在残行后面。调用方负责加锁。
class LineLog {
public:
    ~LineLog() { close(); }
    bool open(const std::string& path);
    void close();
    bool is_open() const { return fd_ >= 0; }
    void append(const std::string& line);   // line 不含换行符
    void flush();
    uint64_t write_errors = 0;              // write(2) 失败次数 (磁盘满、IO 错误)

private:
    int fd_ = -1;
    bool need_newline_ = false;
    std::string buf_;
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
    uint64_t write_errors();

private:
    std::string iso_ts(uint64_t ts_ns) const;
    std::string flow_id_hash(const FlowFeatures& fv) const;

    const EngineConfig* cfg_ = nullptr;
    const FeatureContract* contract_ = nullptr;
    std::string salt_;
    LineLog feat_, res_, exp_;
    // Each stream synchronizes writes with flush without serializing other files.
    std::mutex feat_mu_, res_mu_, exp_mu_;
};
