// engine/src/ood_detector.cpp
#include "ood_detector.h"

#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <limits>

namespace {

template <typename T>
bool read_pod(std::ifstream& f, T& v) {
    return static_cast<bool>(f.read(reinterpret_cast<char*>(&v), sizeof(T)));
}

bool read_floats(std::ifstream& f, std::vector<float>& v, size_t n) {
    v.resize(n);
    return n == 0 || static_cast<bool>(f.read(reinterpret_cast<char*>(v.data()), n * sizeof(float)));
}

}  // namespace

bool OodDetector::load(const std::string& path, int expect_dim, int expect_classes, std::string& err) {
    loaded_ = false;
    std::ifstream f(path, std::ios::binary);
    if (!f.good()) { err = "未知类别拒识文件不存在: " + path; return false; }
    char magic[8];
    uint32_t dim = 0, nc = 0;
    if (!f.read(magic, 8) || std::memcmp(magic, "TCOOD001", 8) != 0) {
        err = path + " 不是 TCOOD001 格式"; return false;
    }
    if (!read_pod(f, dim) || !read_pod(f, nc) || !read_pod(f, threshold_)) {
        err = path + " 文件头不完整"; return false;
    }
    if (static_cast<int>(dim) != expect_dim || static_cast<int>(nc) != expect_classes) {
        err = path + " 与当前特征契约/schema 不一致 (文件 dim=" + std::to_string(dim) + " classes=" +
              std::to_string(nc) + ", 期望 dim=" + std::to_string(expect_dim) + " classes=" +
              std::to_string(expect_classes) + "), 请重新训练";
        return false;
    }
    dim_ = static_cast<int>(dim);
    if (!read_floats(f, mu_, dim) || !read_floats(f, sd_, dim)) { err = path + " 标准化参数不完整"; return false; }
    refs_.assign(nc, {});
    for (uint32_t c = 0; c < nc; ++c) {
        uint32_t n = 0;
        if (!read_pod(f, n) || !read_floats(f, refs_[c], static_cast<size_t>(n) * dim)) {
            err = path + " 参考样本不完整 (类 " + std::to_string(c) + ")"; return false;
        }
    }
    loaded_ = true;
    return true;
}

float OodDetector::distance(const std::vector<float>& flowstats, int cls) const {
    const float inf = std::numeric_limits<float>::infinity();
    if (!loaded_ || cls < 0 || cls >= static_cast<int>(refs_.size()) ||
        static_cast<int>(flowstats.size()) < dim_)
        return inf;
    const std::vector<float>& ref = refs_[cls];
    if (ref.empty()) return inf;

    std::vector<float> z(dim_);
    for (int i = 0; i < dim_; ++i) {
        double x = flowstats[i];
        double t = (x < 0 ? -1.0 : 1.0) * std::log1p(std::fabs(x));
        z[i] = static_cast<float>((t - mu_[i]) / sd_[i]);
    }
    const size_t n = ref.size() / dim_;
    float best = inf;
    for (size_t r = 0; r < n; ++r) {
        const float* p = ref.data() + r * dim_;
        float s = 0;
        for (int i = 0; i < dim_; ++i) {
            float d = z[i] - p[i];
            s += d * d;
        }
        if (s < best) best = s;
    }
    return std::sqrt(best);
}
