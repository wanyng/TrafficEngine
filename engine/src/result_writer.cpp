// engine/src/result_writer.cpp
#include "result_writer.h"
#include "proto_probe.h"
#include "json_writer.h"
#include "hashing.h"
#include <sys/stat.h>
#include <sys/types.h>
#include <fcntl.h>
#include <unistd.h>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <ctime>
#include <fstream>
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

// 数值数组 -> JSON 数组。NaN/Inf 写作 0 (与 JsonBuilder::add(double) 一致), 保证整行合法。
template <class T>
std::string num_array(const std::vector<T>& v, bool fixed6) {
    std::ostringstream os;
    if (fixed6) { os.setf(std::ios::fixed); os.precision(6); }
    os << "[";
    for (size_t i = 0; i < v.size(); ++i) {
        if (i) os << ",";
        if (std::isfinite(v[i])) os << v[i]; else os << 0;
    }
    os << "]";
    return os.str();
}

constexpr size_t kLineBufBytes = 64 * 1024;
}  // namespace

bool LineLog::open(const std::string& path) {
    close();
    fd_ = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0640);
    if (fd_ < 0) return false;
    // 写端是 O_WRONLY, 另开只读句柄检查末字节; 读不到时按正常结尾处理。
    need_newline_ = false;
    int rfd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (rfd >= 0) {
        struct stat st;
        char last = '\n';
        need_newline_ = ::fstat(rfd, &st) == 0 && st.st_size > 0 &&
                        ::pread(rfd, &last, 1, st.st_size - 1) == 1 && last != '\n';
        ::close(rfd);
    }
    return true;
}

void LineLog::close() {
    if (fd_ < 0) return;
    flush();
    ::close(fd_);
    fd_ = -1;
}

void LineLog::append(const std::string& line) {
    buf_ += line;
    buf_ += '\n';
    if (buf_.size() >= kLineBufBytes) flush();
}

void LineLog::flush() {
    if (fd_ < 0 || buf_.empty()) return;
    if (need_newline_) buf_.insert(buf_.begin(), '\n');
    need_newline_ = false;
    const char* p = buf_.data();
    size_t left = buf_.size();
    while (left > 0) {
        ssize_t n = ::write(fd_, p, left);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            // 写失败: 丢弃剩余缓冲, 防止内存无限增长; 若已写出半行, 下次先补换行。
            write_errors++;
            need_newline_ = (left != buf_.size());
            break;
        }
        p += n;
        left -= static_cast<size_t>(n);
    }
    buf_.clear();
}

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

    if (cfg.write_features && !feat_.open(cfg.log_dir + "/flow_features.jsonl")) {
        err = "无法打开 flow_features.jsonl: " + std::string(std::strerror(errno)); return false;
    }
    if (cfg.write_results && !res_.open(cfg.log_dir + "/detection_result.jsonl")) {
        err = "无法打开 detection_result.jsonl: " + std::string(std::strerror(errno)); return false;
    }
    if (cfg.write_explain && !exp_.open(cfg.log_dir + "/explain.jsonl")) {
        err = "无法打开 explain.jsonl: " + std::string(std::strerror(errno)); return false;
    }
    return true;
}

bool ResultWriter::reopen(std::string& err) {
    if (!cfg_) {
        err = "日志尚未打开";
        return false;
    }

    // Writer 和 explain 线程可能同时写不同文件。统一锁住三个流，确保
    // 轮转期间不会有线程继续使用刚关闭的 stream。
    // close 会先把缓冲写进轮转前的旧文件, 再打开新文件。
    std::scoped_lock lk(feat_mu_, res_mu_, exp_mu_);
    if (cfg_->write_features && !feat_.open(cfg_->log_dir + "/flow_features.jsonl")) {
        err = "无法重新打开 flow_features.jsonl: " + std::string(std::strerror(errno)); return false;
    }
    if (cfg_->write_results && !res_.open(cfg_->log_dir + "/detection_result.jsonl")) {
        err = "无法重新打开 detection_result.jsonl: " + std::string(std::strerror(errno)); return false;
    }
    if (cfg_->write_explain && !exp_.open(cfg_->log_dir + "/explain.jsonl")) {
        err = "无法重新打开 explain.jsonl: " + std::string(std::strerror(errno)); return false;
    }
    return true;
}

void ResultWriter::close() {
    std::scoped_lock lk(feat_mu_, res_mu_, exp_mu_);
    feat_.close(); res_.close(); exp_.close();
}

uint64_t ResultWriter::write_errors() {
    std::scoped_lock lk(feat_mu_, res_mu_, exp_mu_);
    return feat_.write_errors + res_.write_errors + exp_.write_errors;
}
void ResultWriter::flush() {
    { std::lock_guard<std::mutex> lk(feat_mu_); if (feat_.is_open()) feat_.flush(); }
    { std::lock_guard<std::mutex> lk(res_mu_); if (res_.is_open()) res_.flush(); }
    { std::lock_guard<std::mutex> lk(exp_mu_); if (exp_.is_open()) exp_.flush(); }
}

std::string ResultWriter::iso_ts(uint64_t ts_ns) const {
    time_t sec = static_cast<time_t>(ts_ns / 1000000000ULL);
    struct tm tmv; gmtime_r(&sec, &tmv);
    char buf[32];
    std::strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &tmv);
    return std::string(buf);
}

std::string ResultWriter::flow_id_hash(const FlowFeatures& fv) const {
    // 归一化五元组 + 起始时间 -> 稳定的脱敏 flow id
    char src[INET6_ADDRSTRLEN], dst[INET6_ADDRSTRLEN];
    static const uint8_t v4pfx[12] = {0,0,0,0,0,0,0,0,0,0,0xff,0xff};
    if (std::memcmp(fv.init_ip, v4pfx, 12)==0)
        inet_ntop(AF_INET, fv.init_ip+12, src, sizeof(src));
    else
        inet_ntop(AF_INET6, fv.init_ip, src, sizeof(src));
    if (std::memcmp(fv.resp_ip, v4pfx, 12)==0)
        inet_ntop(AF_INET, fv.resp_ip+12, dst, sizeof(dst));
    else
        inet_ntop(AF_INET6, fv.resp_ip, dst, sizeof(dst));
    std::ostringstream key;
    key << src << ":" << fv.init_port << "-" << dst << ":"
        << fv.resp_port << "/" << static_cast<int>(fv.protocol) << "@" << fv.first_ts_ns;
    return "flow_" + hashing::salted_hash(key.str(), salt_, 14);
}

void ResultWriter::write_features(const FlowFeatures& fv) {
    JsonBuilder b;
    b.add("ts", iso_ts(fv.first_ts_ns));
    b.add("flow_id", flow_id_hash(fv));
    b.add("src_ip", hashing::hash_ip128(fv.init_ip, salt_));
    b.add("dst_ip", hashing::hash_ip128(fv.resp_ip, salt_));
    b.add("src_port", static_cast<int>(fv.init_port));
    b.add("dst_port", static_cast<int>(fv.resp_port));
    b.add("protocol", static_cast<int>(fv.protocol));
    b.add("packets", static_cast<uint64_t>(fv.total_packets));
    b.add("bytes", static_cast<uint64_t>(fv.total_bytes));
    b.add("payload_bytes", static_cast<uint64_t>(fv.payload_bytes));
    // flowstats 全量 (脱敏后纯数值, 安全)
    b.add_raw("flowstats", num_array(fv.flowstats, false));
    // pstats 展平
    b.add_raw("pstats", num_array(fv.pstats, false));
    std::string line = b.str();
    std::lock_guard<std::mutex> lk(feat_mu_);
    if (!feat_.is_open()) return;
    feat_.append(line);
    n_features++;
}

void ResultWriter::write_result(const FlowFeatures& fv, const Decision& d) {
    JsonBuilder b;
    b.add("ts", iso_ts(fv.first_ts_ns));
    b.add("flow_id", flow_id_hash(fv));
    b.add("src_ip", hashing::hash_ip128(fv.init_ip, salt_));
    b.add("dst_ip", hashing::hash_ip128(fv.resp_ip, salt_));
    b.add("src_port", static_cast<int>(fv.init_port));
    b.add("dst_port", static_cast<int>(fv.resp_port));
    b.add("protocol", static_cast<int>(fv.protocol));
    b.add("decision_source_a", d.decision_source_a);
    b.add("decision_source_b", d.decision_source_b.empty() ? "none" : d.decision_source_b);
    b.add("label_a", d.label_a.empty() ? "unknown" : d.label_a);
    b.add("conf_a", d.conf_a);
    b.add("label_b", d.label_b.empty() ? "B0_none" : d.label_b);
    b.add("conf_b", d.conf_b);
    b.add("is_suspicious", d.is_suspicious);
    b.add("model_status", d.model_is_placeholder ? "placeholder" : "trained");
    if (d.model.available) {
        b.add("model_label_a", d.model.label_a);
        b.add("model_conf_a", static_cast<double>(d.model.conf_a));
    }
    if (d.ood_distance >= 0) b.add("ood_distance", static_cast<double>(d.ood_distance));
    if (!d.pre_ood_label_a.empty()) b.add("pre_ood_label_a", d.pre_ood_label_a);
    if (!d.tags.empty()) b.add_raw("tags", JsonBuilder::array_of_strings(d.tags));
    if (!d.expert_hits.empty()) b.add_raw("expert_hits", JsonBuilder::array_of_strings(d.expert_hits));
    if (cfg_ && cfg_->write_evidence && fv.ext.size() == static_cast<size_t>(ext::N)) {
        JsonBuilder ev;
        for (int i = 0; i < ext::N; ++i) ev.add(ext::NAMES[i], static_cast<double>(fv.ext[i]), 4);
        if (!fv.ja3.empty()) ev.add("ja3", fv.ja3);
        b.add_raw("ev", ev.str());
    }
    std::string line = b.str();
    std::lock_guard<std::mutex> lk(res_mu_);
    if (!res_.is_open()) return;
    res_.append(line);
    n_results++;
}

void ResultWriter::write_explain(const FlowFeatures& fv, const Decision& d) {
    JsonBuilder b;
    b.add("ts", iso_ts(fv.first_ts_ns));
    b.add("flow_id", flow_id_hash(fv));
    b.add("src_ip", hashing::hash_ip128(fv.init_ip, salt_));
    b.add("dst_ip", hashing::hash_ip128(fv.resp_ip, salt_));
    b.add("dst_port", static_cast<int>(fv.resp_port));
    b.add("protocol", static_cast<int>(fv.protocol));
    b.add("label_a", d.label_a.empty() ? "unknown" : d.label_a);
    b.add("conf_a", d.conf_a);
    b.add("label_b", d.label_b.empty() ? "B0_none" : d.label_b);
    b.add("conf_b", d.conf_b);
    b.add("decision_source_a", d.decision_source_a);
    b.add("decision_source_b", d.decision_source_b.empty() ? "none" : d.decision_source_b);
    if (d.ood_distance >= 0) b.add("ood_distance", static_cast<double>(d.ood_distance));
    if (!d.pre_ood_label_a.empty()) b.add("pre_ood_label_a", d.pre_ood_label_a);
    if (!d.tags.empty()) b.add_raw("tags", JsonBuilder::array_of_strings(d.tags));
    if (!d.expert_hits.empty()) b.add_raw("expert_hits", JsonBuilder::array_of_strings(d.expert_hits));

    // 规则证据 (layerA)
    b.add_raw("matched_rules", JsonBuilder::array_of_strings(d.rule.rule_ids));
    b.add_raw("evidence", JsonBuilder::array_of_strings(d.rule.evidence_zh));
    // 规则证据 (layerB)
    b.add_raw("matched_rules_b", JsonBuilder::array_of_strings(d.rule_b.rule_ids));
    b.add_raw("evidence_b", JsonBuilder::array_of_strings(d.rule_b.evidence_zh));

    // SHAP 解释 (仅 decision_source_a=model 或 decision_source_b=model 时有值)
    if (d.model.has_shap) {
        b.add("b_only", d.model.b_only);
        if (!fv.flowstats.empty())
            b.add_raw("flowstats", num_array(fv.flowstats, true));
        if (!d.model.b_only && !d.model.shap_a.empty())
            b.add_raw("shap_a", num_array(d.model.shap_a, true));
        if (!d.model.shap_b.empty())
            b.add_raw("shap_b", num_array(d.model.shap_b, true));
    }
    std::string line = b.str();
    std::lock_guard<std::mutex> lk(exp_mu_);
    if (!exp_.is_open()) return;
    exp_.append(line);
    n_explains++;
}
