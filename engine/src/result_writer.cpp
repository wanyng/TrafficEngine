// engine/src/result_writer.cpp
#include "result_writer.h"
#include "json_writer.h"
#include "hashing.h"
#include <sys/stat.h>
#include <sys/types.h>
#include <ctime>
#include <sstream>
#include <iostream>

namespace {
void ensure_dir(const std::string& d) {
    ::mkdir(d.c_str(), 0755);  // 已存在则忽略错误
}
std::string read_salt(const std::string& path) {
    std::ifstream f(path);
    if (!f.good()) return "";
    std::stringstream ss; ss << f.rdbuf();
    std::string s = ss.str();
    while (!s.empty() && (s.back()=='\n'||s.back()=='\r'||s.back()==' ')) s.pop_back();
    return s;
}
}  // namespace

bool ResultWriter::open(const EngineConfig& cfg, const FeatureContract* contract, std::string& err) {
    cfg_ = &cfg;
    contract_ = contract;
    ensure_dir(cfg.log_dir);

    salt_ = read_salt(cfg.hash_salt_file);
    if (salt_.empty()) {
        salt_ = "traffic-engine-default-salt-CHANGE-ME";
        std::cerr << "[result_writer] 警告: 未找到盐文件 " << cfg.hash_salt_file
                  << ", 使用内置默认盐 (生产环境请生成随机盐)。\n";
    }

    if (cfg.write_features) {
        feat_.open(cfg.log_dir + "/flow_features.jsonl", std::ios::app);
        if (!feat_.good()) { err = "无法打开 flow_features.jsonl"; return false; }
    }
    if (cfg.write_results) {
        res_.open(cfg.log_dir + "/detection_result.jsonl", std::ios::app);
        if (!res_.good()) { err = "无法打开 detection_result.jsonl"; return false; }
    }
    if (cfg.write_explain) {
        exp_.open(cfg.log_dir + "/explain.jsonl", std::ios::app);
        if (!exp_.good()) { err = "无法打开 explain.jsonl"; return false; }
    }
    return true;
}

void ResultWriter::close() { flush(); feat_.close(); res_.close(); exp_.close(); }
void ResultWriter::flush() { if (feat_.is_open()) feat_.flush();
                             if (res_.is_open()) res_.flush();
                             if (exp_.is_open()) exp_.flush(); }

std::string ResultWriter::iso_ts(uint64_t ts_ns) const {
    time_t sec = static_cast<time_t>(ts_ns / 1000000000ULL);
    struct tm tmv; gmtime_r(&sec, &tmv);
    char buf[32];
    std::strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &tmv);
    return std::string(buf);
}

std::string ResultWriter::flow_id_hash(const FlowFeatures& fv) const {
    // 归一化五元组 + 起始时间 -> 稳定的脱敏 flow id
    std::ostringstream key;
    key << fv.init_ip << ":" << fv.init_port << "-" << fv.resp_ip << ":"
        << fv.resp_port << "/" << static_cast<int>(fv.protocol) << "@" << fv.first_ts_ns;
    return "flow_" + hashing::salted_hash(key.str(), salt_, 14);
}

void ResultWriter::write_features(const FlowFeatures& fv) {
    if (!feat_.is_open()) return;
    JsonBuilder b;
    b.add("ts", iso_ts(fv.first_ts_ns));
    b.add("flow_id", flow_id_hash(fv));
    b.add("stage", fv.stage);
    b.add("src_ip", hashing::hash_ipv4(fv.init_ip, salt_));
    b.add("dst_ip", hashing::hash_ipv4(fv.resp_ip, salt_));
    b.add("src_port", static_cast<int>(fv.init_port));
    b.add("dst_port", static_cast<int>(fv.resp_port));
    b.add("protocol", static_cast<int>(fv.protocol));
    b.add("packets", static_cast<uint64_t>(fv.total_packets));
    b.add("bytes", static_cast<uint64_t>(fv.total_bytes));
    // flowstats 全量 (脱敏后纯数值, 安全)
    std::ostringstream fs; fs << "[";
    for (size_t i = 0; i < fv.flowstats.size(); ++i) { if (i) fs << ","; fs << fv.flowstats[i]; }
    fs << "]";
    b.add_raw("flowstats", fs.str());
    // pstats 展平
    std::ostringstream ps; ps << "[";
    for (size_t i = 0; i < fv.pstats.size(); ++i) { if (i) ps << ","; ps << fv.pstats[i]; }
    ps << "]";
    b.add_raw("pstats", ps.str());
    feat_ << b.str() << "\n";
    n_features++;
}

void ResultWriter::write_result(const FlowFeatures& fv, const Decision& d) {
    if (!res_.is_open()) return;
    JsonBuilder b;
    b.add("ts", iso_ts(fv.first_ts_ns));
    b.add("flow_id", flow_id_hash(fv));
    b.add("stage", fv.stage);
    b.add("src_ip", hashing::hash_ipv4(fv.init_ip, salt_));
    b.add("dst_ip", hashing::hash_ipv4(fv.resp_ip, salt_));
    b.add("dst_port", static_cast<int>(fv.resp_port));
    b.add("protocol", static_cast<int>(fv.protocol));
    b.add("decision_source", d.decision_source);
    b.add("label_a", d.label_a.empty() ? "unknown" : d.label_a);
    b.add("conf_a", d.conf_a);
    b.add("label_b", d.label_b.empty() ? "B0_none" : d.label_b);
    b.add("conf_b", d.conf_b);
    b.add("is_suspicious", d.is_suspicious);
    b.add("model_status", d.model_is_placeholder ? "placeholder" : "trained");
    if (d.model.available) {
        b.add("model_label_a", d.model.label_a);
        b.add("model_conf_a", static_cast<double>(d.model.conf_a));
        b.add("model_is_ood", d.model.is_ood);
    }
    res_ << b.str() << "\n";
    n_results++;
}

void ResultWriter::write_explain(const FlowFeatures& fv, const Decision& d) {
    if (!exp_.is_open()) return;
    JsonBuilder b;
    b.add("ts", iso_ts(fv.first_ts_ns));
    b.add("flow_id", flow_id_hash(fv));
    b.add("label_a", d.label_a.empty() ? "unknown" : d.label_a);
    b.add("decision_source", d.decision_source);
    b.add_raw("matched_rules", JsonBuilder::array_of_strings(d.rule.rule_ids));
    b.add_raw("evidence", JsonBuilder::array_of_strings(d.rule.evidence_zh));
    exp_ << b.str() << "\n";
    n_explains++;
}
