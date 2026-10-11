// engine/src/model_backend_lightgbm.cpp
//
// LightGBM 模型后端 (M2)。
// 链接 conda/venv 内 lib_lightgbm.so, 通过 C API 加载 layer_a / layer_b 两个
// Booster, 对每条流的 76 维 flowstats 做多分类推理。
//
// 关键一致性:
//   - 模型用原始 flowstats 训练 (树对缩放不敏感), C++ 引擎 flowstats 经 M4 已
//     与 nfstream 76/76 对齐, 故无需标准化, 直接喂原始向量。
//   - 特征顺序 == 契约 idx 0..75 == 训练时列顺序。
//
// 头文件: Python wheel 只带 .so 不带 c_api.h, 故此处自声明所需的少量 C API 原型
//         (签名取自 LightGBM 官方 c_api.h, 跨版本稳定)。
#include "model_backend.h"
#include "engine_config.h"
#include <cstring>
#include <fstream>

// ---- LightGBM C API 最小原型 (来自官方 c_api.h) ----
extern "C" {
typedef void* BoosterHandle;
int LGBM_BoosterCreateFromModelfile(const char* filename, int* out_num_iterations,
                                    BoosterHandle* out);
int LGBM_BoosterFree(BoosterHandle handle);
int LGBM_BoosterGetNumClasses(BoosterHandle handle, int* out_len);
int LGBM_BoosterPredictForMatSingleRow(
    BoosterHandle handle, const void* data, int data_type, int ncol,
    int is_row_major, int predict_type, int start_iteration, int num_iteration,
    const char* parameter, int64_t* out_len, double* out_result);
int LGBM_BoosterPredictForMat(
    BoosterHandle handle, const void* data, int data_type,
    int32_t nrow, int32_t ncol, int is_row_major,
    int predict_type, int start_iteration, int num_iteration,
    const char* parameter, int64_t* out_len, double* out_result);
const char* LGBM_GetLastError();
}

// c_api 常量
namespace {
constexpr int C_API_DTYPE_FLOAT64 = 1;
constexpr int C_API_PREDICT_NORMAL = 0;
constexpr int C_API_PREDICT_CONTRIB = 3;
constexpr char PREDICT_PARAMS[] = "num_threads=1";

// 单个 Booster 封装: 加载 + 单行多分类预测, 返回 argmax 与最大概率。
class Booster {
public:
    ~Booster() { if (h_) LGBM_BoosterFree(h_); }

    bool load(const std::string& path, std::string& err) {
        std::ifstream f(path);
        if (!f.good()) { err = "模型文件不存在: " + path; return false; }
        int n_iter = 0;
        if (LGBM_BoosterCreateFromModelfile(path.c_str(), &n_iter, &h_) != 0) {
            err = std::string("LGBM 加载失败: ") + LGBM_GetLastError();
            return false;
        }
        if (LGBM_BoosterGetNumClasses(h_, &num_class_) != 0) {
            err = std::string("LGBM 取类数失败: ") + LGBM_GetLastError();
            return false;
        }
        return true;
    }

    int num_class() const { return num_class_; }

    // 返回 argmax 类别, 并通过 out_conf 给出该类概率。失败返回 -1。
    int predict(const std::vector<float>& feat, float& out_conf) const {
        if (!h_ || num_class_ <= 0) return -1;
        // C API 要 double 行主序
        std::vector<double> row(feat.begin(), feat.end());
        std::vector<double> out(num_class_, 0.0);
        int64_t out_len = 0;
        int rc = LGBM_BoosterPredictForMatSingleRow(
            h_, row.data(), C_API_DTYPE_FLOAT64,
            static_cast<int>(row.size()), /*is_row_major=*/1,
            C_API_PREDICT_NORMAL, /*start_iteration=*/0, /*num_iteration=*/-1,
            PREDICT_PARAMS, &out_len, out.data());
        if (rc != 0 || out_len <= 0) return -1;
        int best = 0;
        for (int i = 1; i < num_class_; ++i)
            if (out[i] > out[best]) best = i;
        out_conf = static_cast<float>(out[best]);
        return best;
    }

    // 批量预测: nrow 条样本, 每条 ncol 维, 输出每条的 argmax 和最大概率。
    void batch_predict(const std::vector<double>& mat, int nrow, int ncol,
                       std::vector<int>& labels, std::vector<float>& confs) const {
        labels.assign(nrow, -1);
        confs.assign(nrow, 0.0f);
        if (!h_ || num_class_ <= 0 || nrow == 0) return;
        std::vector<double> out(static_cast<size_t>(nrow) * num_class_, 0.0);
        int64_t out_len = 0;
        int rc = LGBM_BoosterPredictForMat(
            h_, mat.data(), C_API_DTYPE_FLOAT64,
            nrow, ncol, /*is_row_major=*/1,
            C_API_PREDICT_NORMAL, /*start_iteration=*/0, /*num_iteration=*/-1,
            PREDICT_PARAMS, &out_len, out.data());
        if (rc != 0 || out_len < static_cast<int64_t>(nrow) * num_class_) return;
        for (int r = 0; r < nrow; ++r) {
            const double* row = out.data() + r * num_class_;
            int best = 0;
            for (int c = 1; c < num_class_; ++c)
                if (row[c] > row[best]) best = c;
            labels[r] = best;
            confs[r] = static_cast<float>(row[best]);
        }
    }

    // TreeSHAP: 返回指定类别的 SHAP 贡献值 (num_features 维, 不含 bias)。
    // C_API_PREDICT_CONTRIB 输出 shape: num_class * (ncol + 1), 最后一个是 bias。
    // 注意: 使用 PredictForMat (非 SingleRow), 因为某些 LightGBM 版本的
    // SingleRow 快速路径不支持 PREDICT_CONTRIB。
    bool predict_contrib(const std::vector<float>& feat, int target_class,
                         std::vector<double>& shap_out) const {
        shap_out.clear();
        if (!h_ || num_class_ <= 0 || target_class < 0 || target_class >= num_class_)
            return false;
        int ncol = static_cast<int>(feat.size());
        std::vector<double> row(feat.begin(), feat.end());
        // 输出: num_class * (ncol + 1)
        int64_t out_size = static_cast<int64_t>(num_class_) * (ncol + 1);
        std::vector<double> out(out_size, 0.0);
        int64_t out_len = 0;
        int rc = LGBM_BoosterPredictForMat(
            h_, row.data(), C_API_DTYPE_FLOAT64,
            /*nrow=*/1, ncol, /*is_row_major=*/1,
            C_API_PREDICT_CONTRIB, /*start_iteration=*/0, /*num_iteration=*/-1,
            PREDICT_PARAMS, &out_len, out.data());
        if (rc != 0) {
            static bool logged = false;
            if (!logged) {
                fprintf(stderr, "[shap] predict_contrib 失败: rc=%d, %s\n",
                        rc, LGBM_GetLastError());
                logged = true;
            }
            return false;
        }
        if (out_len < out_size) {
            static bool logged2 = false;
            if (!logged2) {
                fprintf(stderr, "[shap] predict_contrib 输出不足: out_len=%lld, 预期>=%lld\n",
                        (long long)out_len, (long long)out_size);
                logged2 = true;
            }
            return false;
        }
        // 取 target_class 对应的那一行 (ncol 个特征贡献, 不含末尾 bias)
        const double* cls_row = out.data() + static_cast<size_t>(target_class) * (ncol + 1);
        shap_out.assign(cls_row, cls_row + ncol);
        return true;
    }

private:
    BoosterHandle h_ = nullptr;
    int num_class_ = 0;
};

class LightGBMBackend : public ModelBackend {
public:
    bool load(const EngineConfig& cfg, std::string& err) override {
        is_placeholder_ = cfg.model_is_placeholder;
        if (!booster_a_.load(cfg.layer_a_path, err)) return false;
        // layer_b 可选: 加载失败仅告警, 不阻断 (层A 是核心任务)。
        std::string berr;
        has_b_ = booster_b_.load(cfg.layer_b_path, berr);
        loaded_ = true;
        return true;
    }

    ModelResult infer(const FlowFeatures& fv) override {
        ModelResult r;
        if (!loaded_ || fv.flowstats.empty()) { r.available = false; return r; }
        float ca = 0;
        int la = booster_a_.predict(fv.flowstats, ca);
        if (la < 0) { r.available = false; return r; }
        r.available = true;
        r.label_a = la;
        r.conf_a = ca;
        if (has_b_) {
            float cb = 0;
            int lb = booster_b_.predict(fv.flowstats, cb);
            if (lb >= 0) { r.label_b = lb; r.conf_b = cb; }
        }
        // 占位模型: 维度对齐但缺多数类数据, 结论仅供 shadow 比对, 不作告警依据。
        r.is_placeholder = is_placeholder_;
        // 低置信视作 OOD 提示 (能量阈值属旧 CNN, 不适用于树概率)。
        r.is_ood = (ca < 0.50f);
        r.energy_ood = 0.0f;
        return r;
    }

    void infer_batch(const std::vector<FlowFeatures*>& batch,
                     std::vector<ModelResult>& out) override {
        int n = static_cast<int>(batch.size());
        out.resize(n);
        if (!loaded_ || n == 0) {
            for (auto& r : out) r.available = false;
            return;
        }
        // 找第一个非空样本取特征维度
        int ncol = 0;
        for (int i = 0; i < n; ++i) {
            if (!batch[i]->flowstats.empty()) {
                ncol = static_cast<int>(batch[i]->flowstats.size());
                break;
            }
        }
        if (ncol == 0) {
            for (auto& r : out) r.available = false;
            return;
        }
        // 构建行主序矩阵
        std::vector<double> mat(static_cast<size_t>(n) * ncol, 0.0);
        for (int i = 0; i < n; ++i) {
            const auto& fs = batch[i]->flowstats;
            int cols = std::min(ncol, static_cast<int>(fs.size()));
            double* row = mat.data() + static_cast<size_t>(i) * ncol;
            for (int c = 0; c < cols; ++c) row[c] = fs[c];
        }
        // 批量 layer_a
        std::vector<int> labels_a;
        std::vector<float> confs_a;
        booster_a_.batch_predict(mat, n, ncol, labels_a, confs_a);
        // 批量 layer_b
        std::vector<int> labels_b;
        std::vector<float> confs_b;
        if (has_b_) booster_b_.batch_predict(mat, n, ncol, labels_b, confs_b);
        // 组装结果
        for (int i = 0; i < n; ++i) {
            ModelResult& r = out[i];
            if (batch[i]->flowstats.empty() || labels_a[i] < 0) {
                r.available = false;
                continue;
            }
            r.available = true;
            r.label_a = labels_a[i];
            r.conf_a = confs_a[i];
            if (has_b_ && labels_b[i] >= 0) {
                r.label_b = labels_b[i];
                r.conf_b = confs_b[i];
            }
            r.is_placeholder = is_placeholder_;
            r.is_ood = (confs_a[i] < 0.50f);
            r.energy_ood = 0.0f;
        }
    }

    void infer_batch_b_only(const std::vector<FlowFeatures*>& batch,
                            std::vector<ModelResult>& out) override {
        int n = static_cast<int>(batch.size());
        out.resize(n);
        if (!loaded_ || !has_b_ || n == 0) {
            for (auto& r : out) r.available = false;
            return;
        }
        int ncol = 0;
        for (int i = 0; i < n; ++i) {
            if (!batch[i]->flowstats.empty()) {
                ncol = static_cast<int>(batch[i]->flowstats.size());
                break;
            }
        }
        if (ncol == 0) {
            for (auto& r : out) r.available = false;
            return;
        }
        std::vector<double> mat(static_cast<size_t>(n) * ncol, 0.0);
        for (int i = 0; i < n; ++i) {
            const auto& fs = batch[i]->flowstats;
            int cols = std::min(ncol, static_cast<int>(fs.size()));
            double* row = mat.data() + static_cast<size_t>(i) * ncol;
            for (int c = 0; c < cols; ++c) row[c] = fs[c];
        }
        std::vector<int> labels_b;
        std::vector<float> confs_b;
        booster_b_.batch_predict(mat, n, ncol, labels_b, confs_b);
        for (int i = 0; i < n; ++i) {
            ModelResult& r = out[i];
            if (batch[i]->flowstats.empty()) { r.available = false; continue; }
            r.available = true;
            r.label_a = -1; r.conf_a = 0;
            if (labels_b[i] >= 0) {
                r.label_b = labels_b[i];
                r.conf_b = confs_b[i];
            }
            r.is_placeholder = is_placeholder_;
        }
    }

    bool available() const override { return loaded_; }
    const char* name() const override { return "lightgbm"; }

    ModelResult infer_with_shap(const FlowFeatures& fv) override {
        ModelResult r = infer(fv);
        if (!r.available) return r;
        if (r.label_a >= 0) {
            std::vector<double> shap;
            if (booster_a_.predict_contrib(fv.flowstats, r.label_a, shap)) {
                r.shap_a = std::move(shap);
                r.has_shap = true;
            }
        }
        if (has_b_ && r.label_b >= 0) {
            std::vector<double> shap;
            if (booster_b_.predict_contrib(fv.flowstats, r.label_b, shap))
                r.shap_b = std::move(shap);
        }
        return r;
    }

    ModelResult infer_b_with_shap(const FlowFeatures& fv, int label_b_hint) {
        ModelResult r;
        r.available = true;
        r.label_a = -1; r.conf_a = 0;
        if (!has_b_ || label_b_hint < 0) { r.available = false; return r; }
        int ncol = static_cast<int>(fv.flowstats.size());
        if (ncol == 0) { r.available = false; return r; }
        std::vector<double> row(fv.flowstats.begin(), fv.flowstats.end());
        std::vector<int> labels; std::vector<float> confs;
        booster_b_.batch_predict(row, 1, ncol, labels, confs);
        if (!labels.empty() && labels[0] >= 0) {
            r.label_b = labels[0]; r.conf_b = confs[0];
        } else {
            r.label_b = label_b_hint; r.conf_b = 0;
        }
        std::vector<double> shap;
        if (booster_b_.predict_contrib(fv.flowstats, r.label_b, shap)) {
            r.shap_b = std::move(shap);
            r.has_shap = true;
        }
        return r;
    }

private:
    Booster booster_a_, booster_b_;
    bool loaded_ = false, has_b_ = false, is_placeholder_ = true;
};
}  // namespace

// 工厂 (LightGBM 编译启用时): 优先 LightGBM, 加载失败回退到不可用占位。
std::unique_ptr<ModelBackend> make_model_backend(const EngineConfig& cfg, std::string& err) {
    err.clear();
    if (cfg.model_backend == "lightgbm" && cfg.model_enabled) {
        auto be = std::unique_ptr<LightGBMBackend>(new LightGBMBackend());
        std::string lerr;
        if (be->load(cfg, lerr)) { return be; }
        err = "LightGBM 后端加载失败, 回退无模型: " + lerr;
    }
    // 不可用占位 (lambda 经由匿名子类不便, 直接复用一个最小不可用后端)
    class Unavailable : public ModelBackend {
        bool load(const EngineConfig&, std::string&) override { return false; }
        ModelResult infer(const FlowFeatures&) override { ModelResult r; r.available=false; return r; }
        bool available() const override { return false; }
        const char* name() const override { return "unavailable"; }
    };
    return std::unique_ptr<ModelBackend>(new Unavailable());
}
