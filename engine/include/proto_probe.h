// engine/include/proto_probe.h
//
// 协议结构要素提取 (专家规则 rules/expert_rules.yaml 使用)。
// 只在流的前几个载荷包上解析握手与帧头: TLS ClientHello/ServerHello、OpenVPN 帧头、
// 全加密首包检测、Tor cell 记录长度。解析完立即丢弃载荷缓冲, 只保留下列结构字段;
// 载荷本身不写日志 (SNI 只保留类型, 不保留明文)。
//
// 结构字段与跨流行为统计 (behavior_tracker.h) 一起组成"扩展特征" ext, 规则按名字引用。
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace ext {
enum Idx {
    SYN_START = 0,      // 1: 首包是 TCP SYN (连接从建立起被完整观察到)
    FIRST_PROTO,        // 发起方首个载荷: 0 无 1 TLS 握手 2 TLS 其他记录 3 HTTP 4 SSH 5 其他明文 6 二进制
    TLS_CH,             // 1: 解析到 TLS ClientHello
    SNI_TYPE,           // 0 无 SNI, 1 域名, 2 IP 字面量, 3 Tor 随机主机名 (www.<含数字的 base32 串>.com/.net)
    ALPN_N,             // ClientHello 提供的 ALPN 协议数
    CH_TLS13,           // 1: ClientHello 的 supported_versions 含 TLS 1.3
    CH_CIPHERS,         // 密码套件数 (不含 GREASE)
    CH_EXTS,            // 扩展数 (不含 GREASE)
    TLS_SH,             // 1: 解析到 ServerHello
    SH_VERSION,         // 协商版本 (0x0303=771 TLS1.2, 0x0304=772 TLS1.3)
    TLS_RESUMED,        // 1: 会话恢复 (TLS1.2 无证书直接 CCS / TLS1.3 带 pre_shared_key); 0 完整握手; -1 未知
    FULLY_ENCRYPTED,    // 1: 发起方首包像全加密协议 (Wu et al., USENIX Security 2023 的豁免规则全部不满足)
    FIRST_POPCOUNT,     // 发起方首包每字节平均置 1 位数
    OVPN_TCP,           // 前 8 个载荷包中符合 OpenVPN TCP 帧 (2 字节长度 + 合法操作码) 的比例
    OVPN_UDP,           // 前 8 个载荷包中符合 OpenVPN UDP 头 (合法操作码, P_DATA_V2 peer-id 一致) 的比例
    CELL_RATIO,         // 前 32 个载荷包中长度为 Tor cell TLS 记录 (536/543) 的比例
    PAYLOAD_PKTS,       // 已检查的载荷包数 (上述比例的分母, 至多 32)
    BH_PAIR_CONN_60S,   // 跨流: 此前 60s 内同一 (客户端, 服务端, 端口) 的新建连接数; -1 无 SYN
    BH_PAIR_IAT_MEAN,   // 跨流: 同一主机对最近至多 16 次建连间隔均值 (秒); 间隔不足 4 个为 -1
    BH_PAIR_IAT_CV,     // 跨流: 同上间隔的变异系数 (标准差/均值), 越小越周期
    BH_DST_PORTS_60S,   // 跨流: 此前 60s 内同一客户端向同一服务端连接的不同端口数
    META_PROTOCOL,      // 6 TCP / 17 UDP
    META_RESP_PORT,     // 响应方端口
    N
};
extern const char* const NAMES[N];
int idx_of(const std::string& name);   // 未知返回 -1
}  // namespace ext

class ProtoProbe {
public:
    // 每个包调用一次; data/caplen 为本包实际抓到的 L4 载荷, payload_len 为 IP 头声明的载荷长度。
    void on_packet(bool fwd, uint8_t protocol, uint8_t tcp_flags, uint32_t tcp_seq,
                   const uint8_t* data, uint32_t caplen, uint32_t payload_len, bool first_pkt);
    // 写入 ext[SYN_START .. PAYLOAD_PKTS] 与 JA3 (md5 十六进制, 无 ClientHello 时为空)。
    // 调用后不再缓冲载荷 (stage1 提前导出时同样适用)。
    void finalize(std::vector<float>& ext, std::string& ja3);

private:
    struct Dir {
        std::string buf;          // 首批载荷拼接 (TCP 按序号连续), 解析后清空
        bool done = false;        // 已完成解析, 不再缓冲
        bool seq_set = false;
        uint32_t next_seq = 0;
        uint8_t segs = 0;
        uint8_t nhead = 0;
        uint8_t head[8][4] = {};
        uint32_t hlen[8] = {};
    };
    void feed(Dir& d, bool client, uint8_t protocol, uint32_t tcp_seq, const uint8_t* data,
              uint32_t caplen, uint32_t payload_len);
    // force: 数据不会再增加 (缓冲满/段数到上限/出现缺口/流结束), 按已有字节解析
    void parse_client(Dir& d, uint8_t protocol, bool force);
    void parse_server(Dir& d, bool force);

    Dir cli_, srv_;
    bool syn_start_ = false;
    int first_proto_ = 0;
    bool fully_encrypted_ = false;
    float popcount_ = 0;
    // ClientHello
    bool ch_ = false, ch_tls13_ = false;
    int sni_type_ = 0, alpn_n_ = 0, n_ciphers_ = 0, n_exts_ = 0;
    std::string ja3_str_;
    // ServerHello
    bool sh_ = false;
    int sh_version_ = 0, resumed_ = -1;
    // Tor cell
    int checked_ = 0, cells_ = 0;
};
