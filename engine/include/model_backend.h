// engine/include/model_backend.h
//
// 模型后端抽象 (对齐方案 §4.6)。
// 实现: model_backend_lightgbm.cpp (链 lib_lightgbm.so, 默认) 或 model_backend_stub.cpp
// (无 LightGBM 时的不可用占位)。由 build.sh 的 --no-lightgbm 二选一编译。
// 无论后端是否可用, 引擎在 rules_only/diagnostic 模式下都能独立运行。
#pragma once

#include <string>
#include <vector>
#include <memory>
#include "flow_manager.h"

struct ModelResult {
    bool available = false;       // 后端是否产出了有效结果
    int label_a = -1;
    float conf_a = 0;
    int label_b = -1;
    float conf_b = 0;
    // 占位标记: 模型未充分训练时置位, 结果不可作为准确率/告警依据。
    bool is_placeholder = true;

    // SHAP 解释性 (TreeSHAP via C_API_PREDICT_CONTRIB)
    bool has_shap = false;
    bool b_only = false;             // true: 仅 layerB 走了模型 (layerA 由规则确定)
    std::vector<double> shap_a;      // layer A top-1 类别的 SHAP 值 (num_features 维)
    std::vector<double> shap_b;      // layer B top-1 类别的 SHAP 值 (可选)
};

class ModelBackend {
public:
    virtual ~ModelBackend() = default;
    virtual bool load(const struct EngineConfig& cfg, std::string& err) = 0;
    virtual ModelResult infer(const FlowFeatures& fv) = 0;
    virtual void infer_batch(const std::vector<FlowFeatures*>& batch,
                             std::vector<ModelResult>& out) {
        out.resize(batch.size());
        for (size_t i = 0; i < batch.size(); ++i)
            out[i] = infer(*batch[i]);
    }
    virtual void infer_batch_b_only(const std::vector<FlowFeatures*>& batch,
                                    std::vector<ModelResult>& out) {
        infer_batch(batch, out);
    }
    // SHAP 解释: 对单条流计算 TreeSHAP 贡献值, 结果写入 ModelResult.shap_a/shap_b
    virtual ModelResult infer_with_shap(const FlowFeatures& fv) {
        return infer(fv);  // 默认不支持, 回退到普通推理
    }
    // 仅计算 layerB 的 SHAP (layerA 已由规则确定时使用)
    virtual ModelResult infer_b_with_shap(const FlowFeatures& fv, int label_b_hint) {
        (void)label_b_hint;
        return infer(fv);
    }
    virtual bool available() const = 0;
    virtual const char* name() const = 0;
    // 模型输出类数, 供启动时与 label_schema 对齐校验; -1 表示未知/未加载。
    virtual int num_classes_a() const { return -1; }
    virtual int num_classes_b() const { return -1; }
};

// 工厂: 按 cfg.model_backend 选择。不可用时返回 Stub (available()==false)。
std::unique_ptr<ModelBackend> make_model_backend(const struct EngineConfig& cfg, std::string& err);
