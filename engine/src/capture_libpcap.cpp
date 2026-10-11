// engine/src/capture_libpcap.cpp
//
// 实时抓包实现, 基于 libpcap。编译期可选: 仅当定义 HAVE_LIBPCAP 时编译进真实逻辑,
// 否则提供一个"不可用"占位, 使核心引擎在无 libpcap 开发头的机器 (如本开发机)
// 仍能编译出 file 模式可用的二进制。
//
// 目标服务器启用实时抓包:
//   1. 安装 libpcap 开发头:  apt-get install libpcap-dev
//   2. 构建时打开开关:        cmake -DUSE_LIBPCAP=ON  或  build.sh --libpcap
#include "capture.h"

#ifdef HAVE_LIBPCAP
#include <pcap.h>
#include <cstring>

namespace {
class LibpcapCapture : public CaptureSource {
public:
    bool open(const EngineConfig& config) override {
        char errbuf[PCAP_ERRBUF_SIZE] = {0};
        handle_ = pcap_open_live(config.interface.c_str(), config.snaplen,
                                 config.promisc ? 1 : 0, config.timeout_ms, errbuf);
        if (!handle_) { error_ = std::string("pcap_open_live 失败: ") + errbuf; return false; }

        if (!config.bpf_filter.empty()) {
            struct bpf_program fp;
            bpf_u_int32 net = 0, mask = 0;
            pcap_lookupnet(config.interface.c_str(), &net, &mask, errbuf);
            if (pcap_compile(handle_, &fp, config.bpf_filter.c_str(), 1, mask) < 0) {
                error_ = std::string("BPF 编译失败: ") + pcap_geterr(handle_); return false;
            }
            if (pcap_setfilter(handle_, &fp) < 0) {
                error_ = std::string("BPF 设置失败: ") + pcap_geterr(handle_);
                pcap_freecode(&fp); return false;
            }
            pcap_freecode(&fp);
        }
        linktype_ = pcap_datalink(handle_);
        return true;
    }

    bool next_packet(RawPacket& pkt) override {
        if (!handle_) return false;
        struct pcap_pkthdr* hdr = nullptr;
        const u_char* data = nullptr;
        int rc = pcap_next_ex(handle_, &hdr, &data);
        if (rc == 1) {
            pkt.data = data;
            pkt.caplen = hdr->caplen;
            pkt.wirelen = hdr->len;
            pkt.ts_ns = static_cast<uint64_t>(hdr->ts.tv_sec) * 1000000000ULL
                      + static_cast<uint64_t>(hdr->ts.tv_usec) * 1000ULL;
            pkt.linktype = linktype_;
            return true;
        }
        if (rc == 0) { pkt.data = nullptr; pkt.caplen = 0; return true; }  // 超时心跳
        if (rc == PCAP_ERROR_BREAK) return false;
        // 偶发错误: 记录但不终止, 视为心跳继续
        err_count_++;
        if (err_count_ <= 3)
            error_ = std::string("pcap_next_ex 错误(已忽略): ") + pcap_geterr(handle_);
        pkt.data = nullptr; pkt.caplen = 0;
        return true;
    }

    void close() override { if (handle_) { pcap_close(handle_); handle_ = nullptr; } }
    bool is_offline() const override { return false; }

private:
    pcap_t* handle_ = nullptr;
    int linktype_ = 1;
    uint64_t err_count_ = 0;
};
}  // namespace

std::unique_ptr<CaptureSource> make_libpcap_capture() {
    return std::unique_ptr<CaptureSource>(new LibpcapCapture());
}

#else  // 未编译 libpcap 支持

std::unique_ptr<CaptureSource> make_libpcap_capture() {
    return nullptr;  // 工厂据此报"未编译 libpcap 支持"
}

#endif
