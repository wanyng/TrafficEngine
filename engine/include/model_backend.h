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
    float energy_ood = 0;
    bool is_ood = false;
    // 占位标记: 当前模型未按 18 类充分训练, 结果不可作为准确率/告警依据。
    bool is_placeholder = true;
};

class ModelBackend {
public:
    virtual ~ModelBackend() = default;
    virtual bool load(const struct EngineConfig& cfg, std::string& err) = 0;
    virtual ModelResult infer(const FlowFeatures& fv) = 0;
    virtual bool available() const = 0;
    virtual const char* name() const = 0;
};

// 工厂: 按 cfg.model_backend 选择。不可用时返回 Stub (available()==false)。
std::unique_ptr<ModelBackend> make_model_backend(const struct EngineConfig& cfg, std::string& err);
