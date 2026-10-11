// engine/src/capture_afpacket.cpp
//
// AF_PACKET + PACKET_FANOUT 多线程收包后端。
//
// 原理: 创建 N 个 AF_PACKET 原始套接字, 加入同一个 FANOUT group (FANOUT_HASH),
// 内核按流的五元组 hash 把包分发到不同 socket, 同一条流的包保证到同一个 socket。
// 每个 socket 由一个独立 capture 线程消费, 直接推入对应 worker 的 SPSC 队列。
//
// 这消除了 libpcap 单线程 recvmsg 的瓶颈, 实测可在 10GbE 环境达到零 RX missed。
//
// 编译开关: HAVE_AFPACKET (Linux 专有, 需 root 或 CAP_NET_RAW)
// 配置: capture.backend = "afpacket"

#include "capture.h"

#ifdef HAVE_AFPACKET

#include <sys/socket.h>
#include <sys/ioctl.h>
#include <linux/if_packet.h>
#include <linux/if_ether.h>
#include <linux/filter.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <unistd.h>
#include <cstring>
#include <cerrno>
#include <cstdio>
#include <vector>
#include <poll.h>
#include <arpa/inet.h>
#include <time.h>

#ifdef HAVE_LIBPCAP
#include <pcap/pcap.h>
#endif

#ifndef SIOCGSTAMPNS
#define SIOCGSTAMPNS SIOCGSTAMPNS_OLD
#endif

#ifndef PACKET_FANOUT
#define PACKET_FANOUT 18
#endif
#ifndef PACKET_FANOUT_HASH
#define PACKET_FANOUT_HASH 0
#endif
#ifndef PACKET_FANOUT_FLAG_DEFRAG
#define PACKET_FANOUT_FLAG_DEFRAG 0x8000
#endif

namespace {

class AfpacketCapture : public MultiCaptureSource {
public:
    ~AfpacketCapture() override { close(); }

    bool open(const EngineConfig& config) override {
        iface_ = config.interface;
        snaplen_ = config.snaplen;
        num_sockets_ = config.num_workers;
        if (num_sockets_ <= 0) num_sockets_ = 4;

        ifindex_ = if_nametoindex(iface_.c_str());
        if (ifindex_ == 0) {
            error_ = "AF_PACKET: 网卡 '" + iface_ + "' 不存在: " + strerror(errno);
            return false;
        }

        fanout_group_ = (getpid() & 0xFFFF);

        batch_bufs_.resize(num_sockets_);
        iovecs_.resize(num_sockets_);
        msgs_.resize(num_sockets_);
        addrs_.resize(num_sockets_);
        for (int i = 0; i < num_sockets_; ++i) {
            batch_bufs_[i].resize(BATCH_SIZE, std::vector<uint8_t>(snaplen_));
            iovecs_[i].resize(BATCH_SIZE);
            msgs_[i].resize(BATCH_SIZE);
            addrs_[i].resize(BATCH_SIZE);
            memset(msgs_[i].data(), 0, sizeof(struct mmsghdr) * BATCH_SIZE);
            int fd = create_socket();
            if (fd < 0) return false;
            fds_.push_back(fd);
        }

        // 混杂模式 (只需在一个 fd 上设置, 对整个网卡生效)
        if (config.promisc) {
            struct packet_mreq mreq{};
            mreq.mr_ifindex = static_cast<int>(ifindex_);
            mreq.mr_type = PACKET_MR_PROMISC;
            if (setsockopt(fds_[0], SOL_PACKET, PACKET_ADD_MEMBERSHIP,
                           &mreq, sizeof(mreq)) < 0) {
                error_ = "AF_PACKET: 设置混杂模式失败: " + std::string(strerror(errno));
                close();
                return false;
            }
        }

        // BPF: 优先应用配置中的过滤表达式, 回退到仅 IPv4
        attach_bpf(config.bpf_filter);

        return true;
    }

    int num_channels() const override { return num_sockets_; }

    bool next_packet(int channel, RawPacket& pkt) override {
        if (channel < 0 || channel >= static_cast<int>(fds_.size())) return false;
        int fd = fds_[channel];

        struct pollfd pfd;
        pfd.fd = fd;
        pfd.events = POLLIN;
        pfd.revents = 0;

        int ret = poll(&pfd, 1, 100);  // 100ms timeout
        if (ret <= 0) {
            pkt.data = nullptr;
            pkt.caplen = 0;
            return true;  // timeout = heartbeat
        }

        struct sockaddr_ll sll{};
        socklen_t sll_len = sizeof(sll);
        ssize_t n = recvfrom(fd, batch_bufs_[channel][0].data(), snaplen_, 0,
                             reinterpret_cast<struct sockaddr*>(&sll), &sll_len);
        if (n < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) {
                pkt.data = nullptr;
                pkt.caplen = 0;
                return true;
            }
            error_ = "AF_PACKET recvfrom: " + std::string(strerror(errno));
            return false;
        }

        // 忽略本机发出的包
        if (sll.sll_pkttype == PACKET_OUTGOING) {
            pkt.data = nullptr;
            pkt.caplen = 0;
            return true;
        }

        pkt.data = batch_bufs_[channel][0].data();
        pkt.caplen = static_cast<uint32_t>(n);
        pkt.wirelen = static_cast<uint32_t>(n);

        // 时间戳: 优先用内核 SO_TIMESTAMPNS, 回退 clock_gettime
        struct timespec ts;
        if (ioctl(fd, SIOCGSTAMPNS, &ts) < 0) {
            clock_gettime(CLOCK_REALTIME, &ts);
        }
        pkt.ts_ns = static_cast<uint64_t>(ts.tv_sec) * 1000000000ULL
                  + static_cast<uint64_t>(ts.tv_nsec);
        pkt.linktype = 1;  // DLT_EN10MB
        return true;
    }

    int next_batch(int channel, RawPacket* out, int max_pkts) override {
        if (channel < 0 || channel >= static_cast<int>(fds_.size())) return -1;
        int fd = fds_[channel];
        int count = std::min(max_pkts, BATCH_SIZE);

        struct pollfd pfd;
        pfd.fd = fd;
        pfd.events = POLLIN;
        pfd.revents = 0;

        int ret = poll(&pfd, 1, 100);
        if (ret <= 0) return 0;  // timeout

        // 准备 recvmmsg 结构
        auto& iovecs = iovecs_[channel];
        auto& msgs = msgs_[channel];
        auto& addrs = addrs_[channel];

        for (int i = 0; i < count; ++i) {
            iovecs[i].iov_base = batch_bufs_[channel][i].data();
            iovecs[i].iov_len = snaplen_;
            msgs[i].msg_hdr.msg_name = &addrs[i];
            msgs[i].msg_hdr.msg_namelen = sizeof(addrs[i]);
            msgs[i].msg_hdr.msg_iov = &iovecs[i];
            msgs[i].msg_hdr.msg_iovlen = 1;
            msgs[i].msg_hdr.msg_control = nullptr;
            msgs[i].msg_hdr.msg_controllen = 0;
            msgs[i].msg_hdr.msg_flags = 0;
            msgs[i].msg_len = 0;
        }

        struct timespec timeout = {0, 0};  // non-blocking after poll confirmed data
        int received = recvmmsg(fd, msgs.data(), count, MSG_DONTWAIT, &timeout);
        if (received <= 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
                return 0;
            error_ = "AF_PACKET recvmmsg: " + std::string(strerror(errno));
            return -1;
        }

        int valid = 0;
        struct timespec ts;
        bool got_ts = (ioctl(fd, SIOCGSTAMPNS, &ts) >= 0);
        if (!got_ts) clock_gettime(CLOCK_REALTIME, &ts);
        uint64_t base_ts = static_cast<uint64_t>(ts.tv_sec) * 1000000000ULL
                         + static_cast<uint64_t>(ts.tv_nsec);

        for (int i = 0; i < received; ++i) {
            if (addrs[i].sll_pkttype == PACKET_OUTGOING) continue;
            out[valid].data = batch_bufs_[channel][i].data();
            out[valid].caplen = msgs[i].msg_len;
            out[valid].wirelen = msgs[i].msg_len;
            out[valid].ts_ns = base_ts;
            out[valid].linktype = 1;
            ++valid;
        }
        return valid;
    }

    void close() override {
        for (int fd : fds_) {
            if (fd >= 0) ::close(fd);
        }
        fds_.clear();
    }

    bool is_offline() const override { return false; }

    uint64_t get_drops() override {
        uint64_t total = 0;
        for (int fd : fds_) {
            struct tpacket_stats stats{};
            socklen_t len = sizeof(stats);
            if (getsockopt(fd, SOL_PACKET, PACKET_STATISTICS, &stats, &len) == 0) {
                total += stats.tp_drops;
            }
        }
        cumulative_drops_ += total;
        return cumulative_drops_;
    }

private:
    static constexpr int BATCH_SIZE = 32;

    int create_socket() {
        int fd = socket(AF_PACKET, SOCK_RAW, htons(ETH_P_ALL));
        if (fd < 0) {
            error_ = "AF_PACKET socket() 失败: " + std::string(strerror(errno));
            return -1;
        }

        // 绑定到指定网卡
        struct sockaddr_ll sll{};
        sll.sll_family = AF_PACKET;
        sll.sll_protocol = htons(ETH_P_ALL);
        sll.sll_ifindex = static_cast<int>(ifindex_);
        if (bind(fd, reinterpret_cast<struct sockaddr*>(&sll), sizeof(sll)) < 0) {
            error_ = "AF_PACKET bind 失败: " + std::string(strerror(errno));
            ::close(fd);
            return -1;
        }

        // FANOUT group: hash by flow + defrag
        // 低 16 位 = group ID, 高 16 位 = type | flags
        int fanout_arg = fanout_group_
                       | ((PACKET_FANOUT_HASH | PACKET_FANOUT_FLAG_DEFRAG) << 16);
        if (setsockopt(fd, SOL_PACKET, PACKET_FANOUT,
                       &fanout_arg, sizeof(fanout_arg)) < 0) {
            // 内核可能不支持 DEFRAG flag, 回退到无 DEFRAG
            fanout_arg = fanout_group_ | (PACKET_FANOUT_HASH << 16);
            if (setsockopt(fd, SOL_PACKET, PACKET_FANOUT,
                           &fanout_arg, sizeof(fanout_arg)) < 0) {
                error_ = "AF_PACKET FANOUT 设置失败: " + std::string(strerror(errno));
                ::close(fd);
                return -1;
            }
        }

        // 增大 socket 接收缓冲 (256MB) - 10GbE 镜像流量需要更大缓冲
        int rcvbuf = 256 * 1024 * 1024;
        if (setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &rcvbuf, sizeof(rcvbuf)) < 0) {
            fprintf(stderr, "[afpacket] WARNING: SO_RCVBUF setsockopt 失败: %s\n", strerror(errno));
        }
        int actual_rcvbuf = 0;
        socklen_t optlen = sizeof(actual_rcvbuf);
        if (getsockopt(fd, SOL_SOCKET, SO_RCVBUF, &actual_rcvbuf, &optlen) == 0) {
            if (actual_rcvbuf < rcvbuf) {
                fprintf(stderr, "[afpacket] WARNING: SO_RCVBUF 请求 %d 实际 %d, "
                    "建议调大 net.core.rmem_max\n", rcvbuf, actual_rcvbuf);
            }
        }

        // 启用内核时间戳
        int ts_opt = 1;
        setsockopt(fd, SOL_SOCKET, SO_TIMESTAMPNS, &ts_opt, sizeof(ts_opt));

        return fd;
    }

    void attach_bpf(const std::string& expr) {
#ifdef HAVE_LIBPCAP
        if (!expr.empty()) {
            pcap_t* ph = pcap_open_dead(DLT_EN10MB, snaplen_);
            if (ph) {
                struct bpf_program fp{};
                if (pcap_compile(ph, &fp, expr.c_str(), 1, PCAP_NETMASK_UNKNOWN) == 0) {
                    struct sock_fprog prog{};
                    prog.len = static_cast<unsigned short>(fp.bf_len);
                    prog.filter = reinterpret_cast<struct sock_filter*>(fp.bf_insns);
                    for (int fd : fds_) {
                        setsockopt(fd, SOL_SOCKET, SO_ATTACH_FILTER, &prog, sizeof(prog));
                    }
                    pcap_freecode(&fp);
                    pcap_close(ph);
                    return;
                }
                fprintf(stderr, "[afpacket] WARNING: BPF 编译失败: %s, 回退到仅 IPv4 过滤\n",
                        pcap_geterr(ph));
                pcap_close(ph);
            }
        }
#else
        if (!expr.empty()) {
            fprintf(stderr, "[afpacket] WARNING: 本二进制未编译 libpcap 支持，"
                    "capture.bpf_filter 不会生效; AF_PACKET 仅应用内置 IPv4/IPv6 过滤\n");
        }
#endif
        // 回退: 硬编码 "ether proto 0x0800 or 0x86dd" (接收 IPv4 + IPv6)
        struct sock_filter bpf_ip[] = {
            { 0x28, 0, 0, 0x0000000c },           // ldh [12]  (ethertype)
            { 0x15, 1, 0, 0x00000800 },           // jeq 0x0800 -> accept
            { 0x15, 0, 1, 0x000086DD },           // jeq 0x86DD -> accept; else drop
            { 0x06, 0, 0, static_cast<__u32>(snaplen_) },  // accept
            { 0x06, 0, 0, 0x00000000 },           // drop
        };
        struct sock_fprog prog{};
        prog.len = sizeof(bpf_ip) / sizeof(bpf_ip[0]);
        prog.filter = bpf_ip;
        for (int fd : fds_) {
            setsockopt(fd, SOL_SOCKET, SO_ATTACH_FILTER, &prog, sizeof(prog));
        }
    }

    std::string iface_;
    int snaplen_ = 1600;
    int num_sockets_ = 4;
    unsigned int ifindex_ = 0;
    int fanout_group_ = 0;
    std::vector<int> fds_;
    uint64_t cumulative_drops_ = 0;
    // 每个 channel 有 BATCH_SIZE 个包缓冲 (用于 recvmmsg 批量收取)
    std::vector<std::vector<std::vector<uint8_t>>> batch_bufs_;
    // recvmmsg 辅助结构 (每个 channel 一组)
    std::vector<std::vector<struct iovec>> iovecs_;
    std::vector<std::vector<struct mmsghdr>> msgs_;
    std::vector<std::vector<struct sockaddr_ll>> addrs_;
};

}  // namespace

std::unique_ptr<CaptureSource> make_afpacket_capture() {
    return std::unique_ptr<CaptureSource>(new AfpacketCapture());
}

#else  // !HAVE_AFPACKET

std::unique_ptr<CaptureSource> make_afpacket_capture() {
    return nullptr;
}

#endif
