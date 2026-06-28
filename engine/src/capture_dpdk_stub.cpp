// engine/src/capture_dpdk_stub.cpp
//
// DPDK 采集预留桩 (对齐方案 §6)。当前阶段不实现完整 DPDK, 仅占位接口,
// 使后续从 libpcap 切换到 DPDK 时无需改动上层链路。
//
// 后续实现要点 (方案 §6): hugepages、vfio-pci、绑定 X710、RSS 分发、
// per-core flow table、批处理 256~512 包。当前直接返回不可用。
#include "capture.h"

namespace {
class DpdkStubCapture : public CaptureSource {
public:
    bool open(const EngineConfig&) override {
        error_ = "DPDK 采集尚未实现 (当前为预留桩)。请使用 backend=libpcap 或 backend=file。";
        return false;
    }
    bool next_packet(RawPacket&) override { return false; }
    void close() override {}
    bool is_offline() const override { return false; }
};
}  // namespace

std::unique_ptr<CaptureSource> make_dpdk_stub_capture() {
    return std::unique_ptr<CaptureSource>(new DpdkStubCapture());
}
