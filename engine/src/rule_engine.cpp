// engine/src/rule_engine.cpp
#include "rule_engine.h"
#include "label_schema.h"
#include "yaml_lite.h"
#include "proto_probe.h"
#include <fstream>
#include <sstream>
#include <iostream>
#include <cmath>
#include <algorithm>

namespace {
RuleOp parse_op(const std::string& s) {
    if (s == ">")  return RuleOp::GT;
    if (s == ">=") return RuleOp::GE;
    if (s == "<")  return RuleOp::LT;
    if (s == "<=") return RuleOp::LE;
    if (s == "==") return RuleOp::EQ;
    if (s == "!=") return RuleOp::NE;
    if (s == "in") return RuleOp::IN;
    throw std::runtime_error("未知规则算子: " + s);
}
const char* op_text(RuleOp op) {
    switch (op) {
        case RuleOp::GT: return ">";   case RuleOp::GE: return ">=";
        case RuleOp::LT: return "<";   case RuleOp::LE: return "<=";
        case RuleOp::EQ: return "==";  case RuleOp::NE: return "!=";
        case RuleOp::IN: return "in";
    }
    return "?";
}
bool file_exists(const std::string& p) { std::ifstream f(p); return f.good(); }
}  // namespace

std::string RuleCondition::to_text(double actual) const {
    std::ostringstream os;
    os << feature << " " << op_text(op) << " " << value
       << " (实际=" << actual << ")";
    return os.str();
}

bool RuleEngine::load(const std::string& path, const FeatureContract& contract,
                      const LabelSchema& schema, std::string& err, bool expert) {
    rules_a_.clear();
    rules_b_.clear();
    rules_tag_.clear();
    loaded_ = false;
    if (!file_exists(path)) {
        err = "规则文件不存在 (规则模式将无命中): " + path;
        return false;
    }
    yaml_lite::Node root;
    try { root = yaml_lite::parse_file(path); }
    catch (std::exception& e) { err = std::string("规则文件解析失败: ") + e.what(); return false; }

    const auto& rs = root["rules"];
    if (!rs.is_seq()) { err = "规则文件缺少 rules 序列: " + path; loaded_ = true; return true; }

    int skipped = 0;
    for (const auto& rn : rs.seq_items) {
        Rule r;
        r.id          = rn["id"].as_string();
        r.layer       = rn["layer"].as_string("a");
        r.label       = rn["label"].as_string();
        r.confidence  = rn["confidence"].as_double(0);
        r.explanation_zh = rn["explanation_zh"].as_string();
        r.expert      = expert;
        for (const auto& t : rn["tags"].seq_items) r.tags.push_back(t.scalar);

        if (r.layer == "b") {
            r.label_id = schema.b_id(r.label);
        } else {
            r.label_id = schema.a_id(r.label);
        }

        bool ok = true;
        for (const auto& cn : rn["conditions"].seq_items) {
            RuleCondition c;
            c.feature = cn["feature"].as_string();
            c.feature_idx = contract.idx_of(c.feature);
            if (c.feature_idx < 0 && expert) {
                c.feature_idx = ext::idx_of(c.feature);
                c.ext = c.feature_idx >= 0;
            }
            if (c.feature_idx < 0) { ok = false; break; }
            try { c.op = parse_op(cn["op"].as_string(">")); }
            catch (...) { ok = false; break; }
            if (c.op == RuleOp::IN) {
                for (const auto& v : cn["values"].seq_items) c.values.push_back(std::stod(v.scalar));
            } else {
                c.value = cn["value"].as_double(0);
            }
            r.conditions.push_back(std::move(c));
        }
        if (!ok || r.conditions.empty()) { skipped++; continue; }
        if (r.label.empty()) {
            if (expert && !r.tags.empty()) rules_tag_.push_back(std::move(r));
            else skipped++;
            continue;
        }
        if (r.label_id < 0) { skipped++; continue; }

        if (r.layer == "b")
            rules_b_.push_back(std::move(r));
        else
            rules_a_.push_back(std::move(r));
    }
    loaded_ = true;
    if (skipped > 0)
        std::cerr << "[rule_engine] 跳过 " << skipped << " 条含未知字段/无条件的规则\n";
    return true;
}

bool RuleEngine::match(const Rule& r, const FlowFeatures& fv, std::vector<std::string>* ev) {
    for (const auto& c : r.conditions) {
        const std::vector<float>& src = c.ext ? fv.ext : fv.flowstats;
        if (c.feature_idx < 0 || c.feature_idx >= static_cast<int>(src.size())) return false;
        double a = src[c.feature_idx];
        bool pass = false;
        switch (c.op) {
            case RuleOp::GT: pass = a >  c.value; break;
            case RuleOp::GE: pass = a >= c.value; break;
            case RuleOp::LT: pass = a <  c.value; break;
            case RuleOp::LE: pass = a <= c.value; break;
            case RuleOp::EQ: pass = std::fabs(a - c.value) < 1e-9; break;
            case RuleOp::NE: pass = std::fabs(a - c.value) >= 1e-9; break;
            case RuleOp::IN:
                for (double v : c.values) if (std::fabs(a - v) < 1e-9) { pass = true; break; }
                break;
        }
        if (!pass) return false;
        if (ev) ev->push_back(c.to_text(a));
    }
    return true;
}

void RuleEngine::evaluate_all(const FlowFeatures& fv, std::vector<std::string>& ids,
                              std::vector<std::string>& tags) const {
    for (const auto* rs : {&rules_a_, &rules_b_, &rules_tag_})
        for (const auto& r : *rs)
            if (match(r, fv, nullptr)) {
                ids.push_back(r.id);
                for (const auto& t : r.tags)
                    if (std::find(tags.begin(), tags.end(), t) == tags.end()) tags.push_back(t);
            }
}

RuleResult RuleEngine::evaluate_impl(const std::vector<Rule>& rules, const FlowFeatures& fv) {
    RuleResult res;
    double best_conf = -1;
    const Rule* best = nullptr;
    std::vector<std::string> best_evidence;

    for (const auto& r : rules) {
        std::vector<std::string> ev;
        if (match(r, fv, &ev) && r.confidence > best_conf) {
            best_conf = r.confidence;
            best = &r;
            best_evidence = std::move(ev);
        }
    }

    if (best) {
        res.matched = true;
        res.label = best->label;
        res.label_id = best->label_id;
        res.confidence = best->confidence;
        res.expert = best->expert;
        res.rule_ids.push_back(best->id);
        res.evidence_zh = std::move(best_evidence);
        if (!best->explanation_zh.empty())
            res.evidence_zh.push_back(best->explanation_zh);
        for (const auto& t : best->tags) res.evidence_zh.push_back("标记: " + t);
    }
    return res;
}

RuleResult RuleEngine::evaluate_a(const FlowFeatures& fv) const {
    return evaluate_impl(rules_a_, fv);
}

RuleResult RuleEngine::evaluate_b(const FlowFeatures& fv) const {
    return evaluate_impl(rules_b_, fv);
}
