// engine/src/capture_factory.cpp
//
// CaptureSource 工厂: 按 config.capture_backend 选择实现。
#include "capture.h"

std::unique_ptr<CaptureSource> make_file_pcap_capture();
std::unique_ptr<CaptureSource> make_libpcap_capture();
std::unique_ptr<CaptureSource> make_afpacket_capture();      // 旧版 recvmmsg 实现
std::unique_ptr<CaptureSource> make_afpacket_v3_capture();   // 新版 PACKET_RX_RING 零拷贝
std::unique_ptr<CaptureSource> make_dpdk_stub_capture();

std::unique_ptr<CaptureSource> make_capture_source(const EngineConfig& config, std::string& err) {
    const std::string& b = config.capture_backend;
    if (b == "file") {
        return make_file_pcap_capture();
    } else if (b == "libpcap") {
        auto src = make_libpcap_capture();
        if (!src) {
            err = "本二进制未编译 libpcap 支持。请安装 libpcap-dev 后用 "
                  "-DUSE_LIBPCAP=ON 重新构建, 或改用 backend=file。";
        }
        return src;
    } else if (b == "afpacket") {
        // 默认使用 v3 (PACKET_RX_RING 零拷贝), 失败回退到旧版
        auto src = make_afpacket_v3_capture();
        if (!src) {
            fprintf(stderr, "[capture] AF_PACKET v3 不可用, 回退到 recvmmsg 模式\n");
            src = make_afpacket_capture();
        }
        if (!src) {
            err = "本二进制未编译 AF_PACKET 支持。请在 Linux 上用 "
                  "--afpacket 重新构建 (需 root 或 CAP_NET_RAW)。";
        }
        return src;
    } else if (b == "dpdk") {
        return make_dpdk_stub_capture();
    }
    err = "未知 capture backend: '" + b + "' (允许: file|libpcap|afpacket|dpdk)";
    return nullptr;
}
