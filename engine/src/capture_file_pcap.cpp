// engine/src/capture_file_pcap.cpp
//
// 零依赖的离线 pcap 文件读取。
// 不依赖 libpcap, 仅凭标准库即可在任意机器编译运行, 用于:
//   - 本机/开发机用靶场 pcap 跑通全链路。
//   - 特征一致性校验 (与 Python 跑同一 pcap)。
//   - 已知标签 pcap 回放测试。
//
// 支持: classic pcap, 大小端, 微秒/纳秒时间戳。
// 不支持: pcapng (遇到时给出明确报错, 提示用 editcap 转换)。
#include "capture.h"
#include <cstdio>
#include <cstring>
#include <vector>

namespace {

constexpr uint32_t PCAP_MAGIC_US      = 0xa1b2c3d4;  // 微秒
constexpr uint32_t PCAP_MAGIC_NS      = 0xa1b23c4d;  // 纳秒
constexpr uint32_t PCAP_MAGIC_US_SWAP = 0xd4c3b2a1;
constexpr uint32_t PCAP_MAGIC_NS_SWAP = 0x4d3cb2a1;
constexpr uint32_t PCAPNG_MAGIC       = 0x0a0d0d0a;  // pcapng Section Header Block

class FilePcapCapture : public CaptureSource {
public:
    bool open(const EngineConfig& config) override {
        std::string path = config.pcap_file;
        if (path.empty()) { error_ = "file 模式需要指定 pcap 文件 (engine_config.capture.pcap_file 或 --pcap)"; return false; }
        fp_ = std::fopen(path.c_str(), "rb");
        if (!fp_) { error_ = "无法打开 pcap 文件: " + path; return false; }

        uint8_t gh[24];
        if (std::fread(gh, 1, 24, fp_) != 24) {
            error_ = "pcap 文件头不足 24 字节, 可能损坏: " + path; return false;
        }
        uint32_t magic;
        std::memcpy(&magic, gh, 4);

        if (magic == PCAPNG_MAGIC) {
            error_ = "检测到 pcapng 格式, 当前仅支持 classic pcap。请先转换:\n"
                     "  editcap -F pcap input.pcapng output.pcap";
            return false;
        }
        if (magic == PCAP_MAGIC_US)      { swap_ = false; ns_ = false; }
        else if (magic == PCAP_MAGIC_NS) { swap_ = false; ns_ = true; }
        else if (magic == PCAP_MAGIC_US_SWAP) { swap_ = true; ns_ = false; }
        else if (magic == PCAP_MAGIC_NS_SWAP) { swap_ = true; ns_ = true; }
        else { error_ = "无法识别的 pcap magic, 非 classic pcap 文件"; return false; }

        // 读 linktype (全局头偏移 20, 4字节)
        uint32_t lt; std::memcpy(&lt, gh + 20, 4);
        linktype_ = static_cast<int>(swap_ ? bswap32(lt) : lt);

        path_ = path;
        buf_.resize(262144); // 提前分配 256KB 内存
        return true;
    }

    bool next_packet(RawPacket& pkt) override {
        if (!fp_) return false;
        uint8_t rh[16];
        size_t got = std::fread(rh, 1, 16, fp_);
        if (got == 0) return false;             // 正常 EOF
        if (got != 16) { error_ = "pcap 记录头截断"; return false; }

        uint32_t ts_sec  = rdu32(rh + 0);
        uint32_t ts_frac = rdu32(rh + 4);
        uint32_t caplen  = rdu32(rh + 8);
        uint32_t wirelen = rdu32(rh + 12);

        if (caplen > 10 * 1024 * 1024) { error_ = "pcap caplen 异常过大, 文件可能损坏"; return false; }
        if (buf_.size() < caplen) buf_.resize(caplen);
        if (std::fread(buf_.data(), 1, caplen, fp_) != caplen) {
            return false;  // 末尾不完整记录, 当作结束
        }

        uint64_t frac_ns = ns_ ? static_cast<uint64_t>(ts_frac)
                               : static_cast<uint64_t>(ts_frac) * 1000ULL;  // us->ns
        pkt.ts_ns   = static_cast<uint64_t>(ts_sec) * 1000000000ULL + frac_ns;
        pkt.data    = buf_.data();
        pkt.caplen  = caplen;
        pkt.wirelen = wirelen;
        pkt.linktype= linktype_;
        return true;
    }

    void close() override { if (fp_) { std::fclose(fp_); fp_ = nullptr; } }
    bool is_offline() const override { return true; }

private:
    static uint32_t bswap32(uint32_t v) {
        return ((v & 0xFF) << 24) | ((v & 0xFF00) << 8) | ((v >> 8) & 0xFF00) | ((v >> 24) & 0xFF);
    }
    uint32_t rdu32(const uint8_t* p) const {
        uint32_t v; std::memcpy(&v, p, 4);
        return swap_ ? bswap32(v) : v;
    }

    std::FILE* fp_ = nullptr;
    std::string path_;
    std::vector<uint8_t> buf_;
    bool swap_ = false;
    bool ns_ = false;
    int linktype_ = 1;
};

}  // namespace

std::unique_ptr<CaptureSource> make_file_pcap_capture() {
    return std::unique_ptr<CaptureSource>(new FilePcapCapture());
}
