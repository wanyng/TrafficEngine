// engine/src/capture_file_pcap.cpp
//
// 零依赖的离线 pcap / pcapng 文件读取。
// 不依赖 libpcap, 仅凭标准库即可在任意机器编译运行, 用于:
//   - 本机/开发机用靶场 pcap 跑通全链路。
//   - 特征一致性校验 (与 Python 跑同一 pcap)。
//   - 已知标签 pcap 回放测试。
//
// 支持:
//   - classic pcap: 大小端, 微秒/纳秒时间戳。
//   - pcapng: 多 Section (各自字节序), 多接口 (各自 linktype / if_tsresol / if_tsoffset),
//     Enhanced / Simple / 旧式 Packet Block; 其余块 (统计、名称解析等) 跳过。
//
// capture.offline_bpf=true (默认) 时按 capture.bpf_filter 逐包过滤, 与实时抓包口径一致
// (如线上不分析的 DNS/NTP 在回放中同样不进入检测)。需编译期 HAVE_LIBPCAP。
#include "capture.h"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <map>
#include <vector>
#ifdef HAVE_LIBPCAP
#include <pcap/pcap.h>
#endif

namespace {

constexpr uint32_t PCAP_MAGIC_US      = 0xa1b2c3d4;  // 微秒
constexpr uint32_t PCAP_MAGIC_NS      = 0xa1b23c4d;  // 纳秒
constexpr uint32_t PCAP_MAGIC_US_SWAP = 0xd4c3b2a1;
constexpr uint32_t PCAP_MAGIC_NS_SWAP = 0x4d3cb2a1;

// pcapng 块类型
constexpr uint32_t PCAPNG_SHB = 0x0a0d0d0a;  // Section Header Block (回文, 与字节序无关)
constexpr uint32_t PCAPNG_IDB = 0x00000001;  // Interface Description Block
constexpr uint32_t PCAPNG_PB  = 0x00000002;  // Packet Block (已废弃, 仍可能出现)
constexpr uint32_t PCAPNG_SPB = 0x00000003;  // Simple Packet Block
constexpr uint32_t PCAPNG_EPB = 0x00000006;  // Enhanced Packet Block
constexpr uint32_t PCAPNG_BYTE_ORDER_MAGIC = 0x1a2b3c4d;
constexpr uint32_t MAX_BLOCK_LEN = 64 * 1024 * 1024;

class FilePcapCapture : public CaptureSource {
public:
    bool open(const EngineConfig& config) override {
        std::string path = config.pcap_file;
        if (path.empty()) { error_ = "file 模式需要指定 pcap 文件 (engine_config.capture.pcap_file 或 --pcap)"; return false; }
        fp_ = std::fopen(path.c_str(), "rb");
        if (!fp_) { error_ = "无法打开 pcap 文件: " + path; return false; }
        path_ = path;
        buf_.resize(262144); // 提前分配 256KB 内存

        if (config.offline_bpf && !config.bpf_filter.empty()) {
#ifdef HAVE_LIBPCAP
            bpf_expr_ = config.bpf_filter;
#else
            error_ = "本二进制未编译 libpcap, 离线回放无法应用 capture.bpf_filter, 结果将与线上口径不一致。\n"
                     "  请用 engine/build.sh --libpcap 编译, 或设置 capture.offline_bpf: false 显式关闭";
            return false;
#endif
        }

        uint32_t magic;
        if (std::fread(&magic, 1, 4, fp_) != 4) {
            error_ = "pcap 文件头不足 4 字节, 可能损坏: " + path; return false;
        }
        if (magic == PCAPNG_SHB) {
            pcapng_ = true;
            // 首块必须是 SHB: 回到文件头按块读取, 由 next_packet 统一处理
            std::fseek(fp_, 0, SEEK_SET);
            return read_pcapng_block_header_check();
        }
        return open_classic(magic);
    }

    bool next_packet(RawPacket& pkt) override {
        if (!fp_) return false;
        while (true) {
            if (!(pcapng_ ? next_pcapng(pkt) : next_classic(pkt))) return false;
            if (bpf_expr_.empty() || bpf_pass(pkt)) return true;
            ++bpf_dropped_;
            if (!error_.empty()) return false;   // BPF 编译失败
        }
    }

    void close() override {
        if (fp_) { std::fclose(fp_); fp_ = nullptr; }
        if (!bpf_expr_.empty())
            std::fprintf(stderr, "[file] capture.bpf_filter 过滤掉 %llu 个包\n",
                         static_cast<unsigned long long>(bpf_dropped_));
#ifdef HAVE_LIBPCAP
        for (auto& kv : bpf_progs_) pcap_freecode(&kv.second);
        bpf_progs_.clear();
#endif
    }
    bool is_offline() const override { return true; }

private:
    // 按包的链路类型懒编译 BPF (pcapng 不同接口可有不同 linktype), 用 libpcap 离线过滤
    bool bpf_pass(const RawPacket& pkt) {
#ifdef HAVE_LIBPCAP
        auto it = bpf_progs_.find(pkt.linktype);
        if (it == bpf_progs_.end()) {
            pcap_t* dead = pcap_open_dead(pkt.linktype, 262144);
            struct bpf_program prog;
            if (!dead || pcap_compile(dead, &prog, bpf_expr_.c_str(), 1, PCAP_NETMASK_UNKNOWN) < 0) {
                error_ = "capture.bpf_filter 编译失败 (linktype=" + std::to_string(pkt.linktype) + "): " +
                         (dead ? pcap_geterr(dead) : "pcap_open_dead 失败");
                if (dead) pcap_close(dead);
                return false;
            }
            pcap_close(dead);
            it = bpf_progs_.emplace(pkt.linktype, prog).first;
        }
        struct pcap_pkthdr hdr;
        std::memset(&hdr, 0, sizeof(hdr));
        hdr.caplen = pkt.caplen;
        hdr.len = pkt.wirelen;
        return pcap_offline_filter(&it->second, &hdr, pkt.data) != 0;
#else
        (void)pkt;
        return true;
#endif
    }

    struct Iface {
        int linktype = 1;
        // 时间戳单位换算: ts_ns = ts * mul / div (+ offset_ns)
        uint64_t mul = 1000, div = 1;  // 默认 if_tsresol = 6 (微秒)
        uint64_t offset_ns = 0;
    };

    // ---------------- classic pcap ----------------
    bool open_classic(uint32_t magic) {
        uint8_t gh[24];
        std::memcpy(gh, &magic, 4);
        if (std::fread(gh + 4, 1, 20, fp_) != 20) {
            error_ = "pcap 文件头不足 24 字节, 可能损坏: " + path_; return false;
        }
        if (magic == PCAP_MAGIC_US)      { swap_ = false; ns_ = false; }
        else if (magic == PCAP_MAGIC_NS) { swap_ = false; ns_ = true; }
        else if (magic == PCAP_MAGIC_US_SWAP) { swap_ = true; ns_ = false; }
        else if (magic == PCAP_MAGIC_NS_SWAP) { swap_ = true; ns_ = true; }
        else { error_ = "无法识别的文件格式 (既非 classic pcap 也非 pcapng): " + path_; return false; }

        // 读 linktype (全局头偏移 20, 4字节)
        linktype_ = static_cast<int>(rdu32(gh + 20));
        return true;
    }

    bool next_classic(RawPacket& pkt) {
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

    // ---------------- pcapng ----------------
    bool read_pcapng_block_header_check() {
        uint8_t h[12];
        if (std::fread(h, 1, 12, fp_) != 12) { error_ = "pcapng 文件头截断: " + path_; return false; }
        uint32_t bom; std::memcpy(&bom, h + 8, 4);
        if (bom != PCAPNG_BYTE_ORDER_MAGIC && bswap32(bom) != PCAPNG_BYTE_ORDER_MAGIC) {
            error_ = "pcapng Section Header 字节序标记无效, 文件可能损坏: " + path_; return false;
        }
        std::fseek(fp_, 0, SEEK_SET);
        return true;
    }

    // 读取下一个完整块到 blk_ (含块头与尾长度); EOF 返回 false 且不置错误。
    bool read_block(uint32_t& type, uint32_t& len) {
        uint8_t h[8];
        size_t got = std::fread(h, 1, 8, fp_);
        if (got == 0) return false;
        if (got != 8) { error_ = "pcapng 块头截断"; return false; }
        uint32_t raw_type; std::memcpy(&raw_type, h, 4);
        if (raw_type == PCAPNG_SHB) {
            // 新 Section: 先读字节序标记再解析长度
            uint8_t bom_b[4];
            if (std::fread(bom_b, 1, 4, fp_) != 4) { error_ = "pcapng SHB 截断"; return false; }
            uint32_t bom; std::memcpy(&bom, bom_b, 4);
            if (bom == PCAPNG_BYTE_ORDER_MAGIC) swap_ = false;
            else if (bswap32(bom) == PCAPNG_BYTE_ORDER_MAGIC) swap_ = true;
            else { error_ = "pcapng SHB 字节序标记无效"; return false; }
            len = rdu32(h + 4);
            if (len < 28 || len > MAX_BLOCK_LEN || len % 4) { error_ = "pcapng SHB 长度异常"; return false; }
            blk_.resize(len);
            std::memcpy(blk_.data(), h, 8);
            std::memcpy(blk_.data() + 8, bom_b, 4);
            if (std::fread(blk_.data() + 12, 1, len - 12, fp_) != len - 12) { error_ = "pcapng SHB 截断"; return false; }
            type = PCAPNG_SHB;
            return true;
        }
        type = rdu32(h);
        len = rdu32(h + 4);
        if (len < 12 || len > MAX_BLOCK_LEN || len % 4) { error_ = "pcapng 块长度异常, 文件可能损坏"; return false; }
        blk_.resize(len);
        std::memcpy(blk_.data(), h, 8);
        if (std::fread(blk_.data() + 8, 1, len - 8, fp_) != len - 8) {
            return false;  // 末尾不完整块, 当作结束
        }
        return true;
    }

    void parse_idb(uint32_t len) {
        Iface ifc;
        if (len < 20) { ifaces_.push_back(ifc); return; }
        uint16_t lt; std::memcpy(&lt, blk_.data() + 8, 2);
        ifc.linktype = swap_ ? static_cast<uint16_t>((lt >> 8) | (lt << 8)) : lt;
        // 选项: code(2) len(2) value(按 4 字节对齐), opt_endofopt=0 结束
        size_t off = 16, end = len - 4;
        while (off + 4 <= end) {
            uint16_t code = rdu16(blk_.data() + off), olen = rdu16(blk_.data() + off + 2);
            off += 4;
            if (code == 0 || off + olen > end) break;
            const uint8_t* v = blk_.data() + off;
            if (code == 9 && olen >= 1) {                // if_tsresol
                uint8_t r = v[0];
                uint32_t e = r & 0x7F;
                if (r & 0x80) {                          // 2^-e 秒
                    ifc.mul = 1000000000ULL; ifc.div = e < 64 ? (1ULL << e) : 1;
                } else if (e <= 9) {                     // 10^-e 秒
                    ifc.mul = 1; for (uint32_t i = e; i < 9; ++i) ifc.mul *= 10; ifc.div = 1;
                } else {
                    ifc.mul = 1; ifc.div = 1; for (uint32_t i = 9; i < e && i < 28; ++i) ifc.div *= 10;
                }
            } else if (code == 14 && olen >= 8) {        // if_tsoffset (秒)
                uint64_t s = rdu64(v);
                ifc.offset_ns = s * 1000000000ULL;
            }
            off += (olen + 3u) & ~3u;
        }
        ifaces_.push_back(ifc);
    }

    bool next_pcapng(RawPacket& pkt) {
        while (true) {
            uint32_t type = 0, len = 0;
            if (!read_block(type, len)) return false;
            const uint8_t* b = blk_.data();
            if (type == PCAPNG_SHB) { ifaces_.clear(); continue; }
            if (type == PCAPNG_IDB) { parse_idb(len); continue; }

            uint32_t if_id = 0, caplen = 0, wirelen = 0;
            uint64_t ts = 0;
            size_t data_off = 0;
            bool has_ts = true;
            if (type == PCAPNG_EPB && len >= 32) {
                if_id = rdu32(b + 8);
                ts = (static_cast<uint64_t>(rdu32(b + 12)) << 32) | rdu32(b + 16);
                caplen = rdu32(b + 20); wirelen = rdu32(b + 24); data_off = 28;
            } else if (type == PCAPNG_PB && len >= 32) {
                if_id = rdu16(b + 8);
                ts = (static_cast<uint64_t>(rdu32(b + 12)) << 32) | rdu32(b + 16);
                caplen = rdu32(b + 20); wirelen = rdu32(b + 24); data_off = 28;
            } else if (type == PCAPNG_SPB && len >= 16) {
                // SPB 无时间戳与接口号: 归属接口 0, 沿用上一包时间
                wirelen = rdu32(b + 8); data_off = 12;
                caplen = std::min<uint32_t>(wirelen, len - 16);
                has_ts = false;
            } else {
                continue;  // 统计/名称解析/自定义等块
            }
            if (data_off + caplen > len - 4) { error_ = "pcapng 包块 caplen 越界, 文件可能损坏"; return false; }
            if (if_id >= ifaces_.size()) { error_ = "pcapng 包块引用了未声明的接口"; return false; }
            const Iface& ifc = ifaces_[if_id];
            if (has_ts) {
                unsigned __int128 v = static_cast<unsigned __int128>(ts) * ifc.mul / ifc.div;
                last_ts_ns_ = static_cast<uint64_t>(v) + ifc.offset_ns;
            }
            if (buf_.size() < caplen) buf_.resize(caplen);
            std::memcpy(buf_.data(), b + data_off, caplen);
            pkt.ts_ns   = last_ts_ns_;
            pkt.data    = buf_.data();
            pkt.caplen  = caplen;
            pkt.wirelen = wirelen;
            pkt.linktype= ifc.linktype;
            return true;
        }
    }

    static uint32_t bswap32(uint32_t v) {
        return ((v & 0xFF) << 24) | ((v & 0xFF00) << 8) | ((v >> 8) & 0xFF00) | ((v >> 24) & 0xFF);
    }
    uint16_t rdu16(const uint8_t* p) const {
        uint16_t v; std::memcpy(&v, p, 2);
        return swap_ ? static_cast<uint16_t>((v >> 8) | (v << 8)) : v;
    }
    uint32_t rdu32(const uint8_t* p) const {
        uint32_t v; std::memcpy(&v, p, 4);
        return swap_ ? bswap32(v) : v;
    }
    uint64_t rdu64(const uint8_t* p) const {
        uint64_t lo = rdu32(p), hi = rdu32(p + 4);
        // pcapng 的 64 位选项按 section 字节序整体存放
        return swap_ ? ((lo << 32) | hi) : ((hi << 32) | lo);
    }

    std::FILE* fp_ = nullptr;
    std::string path_;
    std::vector<uint8_t> buf_;
    std::vector<uint8_t> blk_;
    std::vector<Iface> ifaces_;
    bool pcapng_ = false;
    bool swap_ = false;
    bool ns_ = false;
    int linktype_ = 1;
    uint64_t last_ts_ns_ = 0;
    std::string bpf_expr_;
    uint64_t bpf_dropped_ = 0;
#ifdef HAVE_LIBPCAP
    std::map<int, struct bpf_program> bpf_progs_;
#endif
};

}  // namespace

std::unique_ptr<CaptureSource> make_file_pcap_capture() {
    return std::unique_ptr<CaptureSource>(new FilePcapCapture());
}
