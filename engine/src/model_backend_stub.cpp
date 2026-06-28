// engine/src/model_backend_stub.cpp
//
// 模型后端默认实现 = Stub (不可用占位)。
// M1 阶段, 引擎以 rules_only/diagnostic 为主, 模型后端不产出结论。
// M2 将新增 LightGBMBackend, 并由工厂在编译/配置允许时优先返回它。
#include "model_backend.h"
#include "engine_config.h"

namespace {
class StubBackend : public ModelBackend {
public:
    bool load(const EngineConfig&, std::string& err) override {
        err = "模型后端未启用 (M1 桩实现)。如需模型推理请启用 LightGBM 后端 (M2)。";
        return false;
    }
    ModelResult infer(const FlowFeatures&) override {
        ModelResult r; r.available = false; return r;
    }
    bool available() const override { return false; }
    const char* name() const override { return "stub"; }
};
}  // namespace

// M1: 始终返回 Stub。M2 将改造此工厂, 按 cfg.model_backend 分派到 LightGBM/ONNX。
std::unique_ptr<ModelBackend> make_model_backend(const EngineConfig& cfg, std::string& err) {
    (void)cfg;
    err.clear();
    return std::unique_ptr<ModelBackend>(new StubBackend());
}
