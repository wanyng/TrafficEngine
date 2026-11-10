// engine/src/proto_probe.cpp
#include "proto_probe.h"

#include <cstdint>
#include <cstring>

namespace ext {
const char* const NAMES[N] = {
    "ev_syn_start", "ev_first_proto", "ev_tls_ch", "ev_sni_type", "ev_alpn_n", "ev_ch_tls13",
    "ev_ch_ciphers", "ev_ch_exts", "ev_tls_sh", "ev_sh_version", "ev_tls_resumed",
    "ev_fully_encrypted", "ev_first_popcount", "ev_ovpn_tcp", "ev_ovpn_udp", "ev_cell_ratio",
    "ev_payload_pkts", "bh_pair_conn_60s", "bh_pair_iat_mean", "bh_pair_iat_cv",
    "bh_dst_ports_60s", "meta_protocol", "meta_resp_port",
};
int idx_of(const std::string& name) {
    for (int i = 0; i < N; ++i)
        if (name == NAMES[i]) return i;
    return -1;
}
}  // namespace ext

namespace {

constexpr size_t kMaxBuf = 4096;   // 每方向至多缓冲的字节数 (ClientHello 含后量子密钥交换时约 2KB)
constexpr int kMaxSegs = 6;        // 每方向至多缓冲的载荷包数

inline uint16_t rd16(const uint8_t* p) { return static_cast<uint16_t>((p[0] << 8) | p[1]); }
inline uint32_t rd24(const uint8_t* p) { return (static_cast<uint32_t>(p[0]) << 16) | (p[1] << 8) | p[2]; }
inline bool is_grease(uint16_t v) { return (v & 0x0f0f) == 0x0a0a && (v >> 8) == (v & 0xff); }
inline bool printable(uint8_t c) { return c >= 0x20 && c <= 0x7e; }

// ---- MD5 (RFC 1321), 仅用于 JA3 ----
std::string md5_hex(const std::string& msg) {
    static const uint32_t K[64] = {
        0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613, 0xfd469501,
        0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193, 0xa679438e, 0x49b40821,
        0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d, 0x02441453, 0xd8a1e681, 0xe7d3fbc8,
        0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed, 0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a,
        0xfffa3942, 0x8771f681, 0x6d9d6122, 0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70,
        0x289b7ec6, 0xeaa127fa, 0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665,
        0xf4292244, 0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
        0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb, 0xeb86d391};
    static const int R[64] = {7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
                              5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
                              4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
                              6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21};
    std::string m = msg;
    uint64_t bits = static_cast<uint64_t>(msg.size()) * 8;
    m.push_back(static_cast<char>(0x80));
    while (m.size() % 64 != 56) m.push_back('\0');
    for (int i = 0; i < 8; ++i) m.push_back(static_cast<char>((bits >> (8 * i)) & 0xff));
    uint32_t h[4] = {0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476};
    for (size_t off = 0; off < m.size(); off += 64) {
        uint32_t w[16];
        for (int i = 0; i < 16; ++i) {
            const uint8_t* p = reinterpret_cast<const uint8_t*>(m.data()) + off + 4 * i;
            w[i] = p[0] | (p[1] << 8) | (p[2] << 16) | (static_cast<uint32_t>(p[3]) << 24);
        }
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3];
        for (int i = 0; i < 64; ++i) {
            uint32_t f; int g;
            if (i < 16)      { f = (b & c) | (~b & d); g = i; }
            else if (i < 32) { f = (d & b) | (~d & c); g = (5 * i + 1) % 16; }
            else if (i < 48) { f = b ^ c ^ d;          g = (3 * i + 5) % 16; }
            else             { f = c ^ (b | ~d);       g = (7 * i) % 16; }
            uint32_t t = d; d = c; c = b;
            uint32_t x = a + f + K[i] + w[g];
            b = b + ((x << R[i]) | (x >> (32 - R[i])));
            a = t;
        }
        h[0] += a; h[1] += b; h[2] += c; h[3] += d;
    }
    static const char* hex = "0123456789abcdef";
    std::string out;
    for (uint32_t v : h)
        for (int i = 0; i < 4; ++i) {
            uint8_t byte = (v >> (8 * i)) & 0xff;
            out.push_back(hex[byte >> 4]); out.push_back(hex[byte & 15]);
        }
    return out;
}

int first_proto_of(const uint8_t* b, size_t n) {
    if (n == 0) return 0;
    if (n >= 3 && b[0] == 0x16 && b[1] == 0x03 && b[2] <= 0x04) return 1;
    if (n >= 2 && b[0] >= 0x14 && b[0] <= 0x17 && b[1] == 0x03) return 2;
    static const char* methods[] = {"GET ", "POST ", "HEAD ", "PUT ", "OPTIONS ", "CONNECT ",
                                    "DELETE ", "PATCH ", "TRACE "};
    for (const char* m : methods) {
        size_t l = std::strlen(m);
        if (n >= l && std::memcmp(b, m, l) == 0) return 3;
    }
    if (n >= 4 && std::memcmp(b, "SSH-", 4) == 0) return 4;
    size_t k = n < 16 ? n : 16;
    for (size_t i = 0; i < k; ++i)
        if (!printable(b[i]) && b[i] != '\r' && b[i] != '\n' && b[i] != '\t') return 6;
    return 5;
}

// Wu et al. 2023 (How the Great Firewall of China Detects and Blocks Fully Encrypted Traffic):
// 5 条豁免规则全部不满足时视为全加密首包。
bool fully_encrypted_of(const uint8_t* b, size_t n, int first_proto, float& popcount) {
    popcount = 0;
    if (n == 0) return false;
    size_t bits = 0, printable_n = 0, run = 0, max_run = 0;
    for (size_t i = 0; i < n; ++i) {
        bits += static_cast<size_t>(__builtin_popcount(b[i]));
        if (printable(b[i])) { printable_n++; run++; if (run > max_run) max_run = run; }
        else run = 0;
    }
    popcount = static_cast<float>(bits) / static_cast<float>(n);
    if (popcount <= 3.4f || popcount >= 4.6f) return false;                 // Ex1
    if (n >= 6) {                                                            // Ex2
        bool all = true;
        for (int i = 0; i < 6; ++i) if (!printable(b[i])) { all = false; break; }
        if (all) return false;
    }
    if (printable_n * 2 > n) return false;                                   // Ex3
    if (max_run > 20) return false;                                          // Ex4
    if (first_proto >= 1 && first_proto <= 3) return false;                  // Ex5 (TLS / HTTP)
    return true;
}

int sni_type_of(const std::string& s) {
    if (s.empty()) return 0;
    bool digits_dots = true; int dots = 0;
    for (char c : s) {
        if (c == ':') return 2;
        if (c == '.') dots++;
        else if (c < '0' || c > '9') digits_dots = false;
    }
    if (digits_dots && dots == 3) return 2;
    // Tor 链路握手: SNI 为 www.<4~32 个 base32 字符>.com / .net
    if (s.size() >= 4 + 4 + 4 && s.compare(0, 4, "www.") == 0 &&
        (s.compare(s.size() - 4, 4, ".com") == 0 || s.compare(s.size() - 4, 4, ".net") == 0)) {
        size_t len = s.size() - 8;
        bool b32 = len >= 4 && len <= 32, digit = false;
        for (size_t i = 4; b32 && i < s.size() - 4; ++i) {
            char c = s[i];
            b32 = (c >= 'a' && c <= 'z') || (c >= '2' && c <= '7');
            digit = digit || (c >= '2' && c <= '7');
        }
        if (b32 && digit) return 3;   // 随机 base32 串几乎必含数字, 排除 www.google.com 之类
    }
    return 1;
}

std::string join_u16(const std::vector<uint16_t>& v) {
    std::string s;
    for (size_t i = 0; i < v.size(); ++i) { if (i) s += '-'; s += std::to_string(v[i]); }
    return s;
}

}  // namespace

void ProtoProbe::on_packet(bool fwd, uint8_t protocol, uint8_t tcp_flags, uint32_t tcp_seq,
                           const uint8_t* data, uint32_t caplen, uint32_t payload_len, bool first_pkt) {
    if (first_pkt && protocol == 6 && (tcp_flags & 0x02) && !(tcp_flags & 0x10)) syn_start_ = true;
    feed(fwd ? cli_ : srv_, fwd, protocol, tcp_seq, data, caplen, payload_len);
}

void ProtoProbe::feed(Dir& d, bool client, uint8_t protocol, uint32_t tcp_seq, const uint8_t* data,
                      uint32_t caplen, uint32_t payload_len) {
    if (payload_len == 0 || (protocol == 6 && payload_len <= 1)) return;   // 与 payload_bytes 口径一致
    if (caplen > payload_len) caplen = payload_len;
    if (d.nhead < 8) {
        std::memcpy(d.head[d.nhead], data, caplen < 4 ? caplen : 4);
        d.hlen[d.nhead++] = payload_len;
    }
    if (checked_ < 32) { checked_++; if (payload_len == 536 || payload_len == 543) cells_++; }
    if (client && first_proto_ == 0 && caplen > 0) {
        // 首包判定只看发起方第一个载荷包本身
        first_proto_ = first_proto_of(data, caplen);
        fully_encrypted_ = fully_encrypted_of(data, caplen, first_proto_, popcount_);
    }
    if (d.done || caplen == 0) return;

    if (protocol == 6) {
        if (!d.seq_set) { d.seq_set = true; d.next_seq = tcp_seq; }
        if (tcp_seq != d.next_seq) {
            if (static_cast<int32_t>(tcp_seq - d.next_seq) < 0) return;      // 重传
            client ? parse_client(d, protocol, true) : parse_server(d, true);   // 出现缺口: 用已有数据收尾
            d.done = true; d.buf.clear(); d.buf.shrink_to_fit();
            return;
        }
        d.next_seq = tcp_seq + payload_len;
    }
    size_t room = kMaxBuf - d.buf.size();
    d.buf.append(reinterpret_cast<const char*>(data), caplen < room ? caplen : room);
    d.segs++;
    bool final_try = protocol != 6 || d.buf.size() >= kMaxBuf || d.segs >= kMaxSegs || caplen < payload_len;
    if (client) parse_client(d, protocol, final_try); else parse_server(d, final_try);
    if (final_try) d.done = true;
    if (d.done) { d.buf.clear(); d.buf.shrink_to_fit(); }
}

void ProtoProbe::parse_client(Dir& d, uint8_t protocol, bool force) {
    const uint8_t* b = reinterpret_cast<const uint8_t*>(d.buf.data());
    size_t n = d.buf.size();
    if (protocol != 6 || n < 5 || b[0] != 0x16 || b[1] != 0x03) { d.done = true; return; }
    // ClientHello 可能跨多个 TLS 记录 (如带后量子密钥交换时超过单个记录), 先拼出完整握手消息
    std::string hs;
    for (size_t p = 0; p + 5 <= n && b[p] == 0x16 && b[p + 1] == 0x03;) {
        size_t rl = rd16(b + p + 3);
        size_t avail = n - (p + 5) < rl ? n - (p + 5) : rl;
        hs.append(reinterpret_cast<const char*>(b + p + 5), avail);
        if (avail < rl) break;
        p += 5 + rl;
        if (hs.size() >= 4 && hs.size() >= 4 + rd24(reinterpret_cast<const uint8_t*>(hs.data()) + 1)) break;
    }
    const uint8_t* body = reinterpret_cast<const uint8_t*>(hs.data());
    size_t need = hs.size() >= 4 ? 4 + rd24(body + 1) : SIZE_MAX;
    if (hs.size() < need && !force) return;                                  // 握手消息未收全, 等后续段
    size_t blen = hs.size() < need ? hs.size() : need;
    d.done = true;
    if (blen < 4 + 2 + 32 + 1 || body[0] != 0x01) return;
    size_t q = 4;
    uint16_t ver = rd16(body + q); q += 2 + 32;
    q += 1 + body[q];
    if (q + 2 > blen) return;
    std::vector<uint16_t> ciphers, exts, groups, pf;
    size_t cl = rd16(body + q); q += 2;
    for (size_t i = 0; i + 1 < cl && q + i + 1 < blen; i += 2) {
        uint16_t c = rd16(body + q + i);
        if (!is_grease(c)) ciphers.push_back(c);
    }
    q += cl;
    ch_ = true;
    n_ciphers_ = static_cast<int>(ciphers.size());
    std::string sni;
    if (q < blen) {
        q += 1 + body[q];                                                    // 压缩方法
        if (q + 2 <= blen) {
            size_t end = q + 2 + rd16(body + q); q += 2;
            if (end > blen) end = blen;
            while (q + 4 <= end) {
                uint16_t t = rd16(body + q), el = rd16(body + q + 2);
                const uint8_t* e = body + q + 4;
                size_t avail = end - (q + 4) < el ? end - (q + 4) : el;
                if (!is_grease(t)) exts.push_back(t);
                if (t == 0 && avail >= 5) {
                    size_t nl = rd16(e + 3);
                    if (5 + nl <= avail) sni.assign(reinterpret_cast<const char*>(e + 5), nl);
                } else if (t == 16 && avail >= 2) {
                    for (size_t k = 2; k < avail; k += 1 + e[k]) alpn_n_++;
                } else if (t == 10 && avail >= 2) {
                    for (size_t k = 2; k + 1 < avail; k += 2) {
                        uint16_t g = rd16(e + k);
                        if (!is_grease(g)) groups.push_back(g);
                    }
                } else if (t == 11 && avail >= 1) {
                    for (size_t k = 1; k < avail && k <= e[0]; ++k) pf.push_back(e[k]);
                } else if (t == 43 && avail >= 1) {
                    for (size_t k = 1; k + 1 < avail && k < 1u + e[0]; k += 2)
                        if (rd16(e + k) == 0x0304) ch_tls13_ = true;
                }
                q += 4 + el;
            }
        }
    }
    n_exts_ = static_cast<int>(exts.size());
    sni_type_ = sni_type_of(sni);
    ja3_str_ = std::to_string(ver) + "," + join_u16(ciphers) + "," + join_u16(exts) + "," +
               join_u16(groups) + "," + join_u16(pf);
}

void ProtoProbe::parse_server(Dir& d, bool force) {
    const uint8_t* b = reinterpret_cast<const uint8_t*>(d.buf.data());
    size_t n = d.buf.size();
    if (n < 5 || b[1] != 0x03 || b[0] < 0x14 || b[0] > 0x17) { d.done = true; return; }
    bool cert = false, ccs = false, app = false, psk = false;
    int version = 0;
    size_t p = 0;
    while (p + 5 <= n) {
        uint8_t type = b[p];
        size_t rl = rd16(b + p + 3);
        size_t avail = n - (p + 5) < rl ? n - (p + 5) : rl;
        const uint8_t* r = b + p + 5;
        if (type == 22) {
            for (size_t q = 0; q + 4 <= avail;) {
                uint8_t ht = r[q];
                size_t hl = rd24(r + q + 1);
                const uint8_t* h = r + q + 4;
                size_t ha = avail - (q + 4) < hl ? avail - (q + 4) : hl;
                if (ht == 2 && ha >= 2 + 32 + 1) {
                    sh_ = true;
                    version = rd16(h);
                    size_t k = 2 + 32;
                    k += 1 + h[k];
                    k += 2 + 1;                                              // cipher + compression
                    if (k + 2 <= ha) {
                        size_t end = k + 2 + rd16(h + k); k += 2;
                        if (end > ha) end = ha;
                        while (k + 4 <= end) {
                            uint16_t t = rd16(h + k), el = rd16(h + k + 2);
                            if (t == 43 && el >= 2 && k + 6 <= end) version = rd16(h + k + 4);
                            if (t == 41) psk = true;
                            k += 4 + el;
                        }
                    }
                } else if (ht == 11) {
                    cert = true;
                }
                q += 4 + hl;
            }
        } else if (type == 20) {
            ccs = true;
        } else if (type == 23) {
            app = true;
        }
        if (avail < rl) break;
        p += 5 + rl;
    }
    if (!sh_) { if (force) d.done = true; return; }
    sh_version_ = version;
    if (version == 0x0304) { resumed_ = psk ? 1 : 0; d.done = true; }
    else if (cert) { resumed_ = 0; d.done = true; }
    else if (ccs || app) { resumed_ = 1; d.done = true; }
}

void ProtoProbe::finalize(std::vector<float>& e, std::string& ja3) {
    if (!cli_.done && !cli_.buf.empty()) parse_client(cli_, 6, true);
    if (!srv_.done && !srv_.buf.empty()) parse_server(srv_, true);
    cli_.done = srv_.done = true;
    cli_.buf.clear(); cli_.buf.shrink_to_fit();
    srv_.buf.clear(); srv_.buf.shrink_to_fit();

    // OpenVPN: TCP 每个载荷包以 2 字节长度 (= 包长 - 2) 开头, 随后是操作码 (高 5 位 1..11);
    // UDP 首字节即操作码, P_DATA_V2 (9) 后 3 字节为固定 peer-id。
    int tcp_ok = 0, udp_ok = 0, total = 0;
    for (const Dir* d : {&cli_, &srv_}) {
        bool peer_set = false; uint32_t peer = 0;
        for (int i = 0; i < d->nhead; ++i) {
            const uint8_t* h = d->head[i];
            uint32_t len = d->hlen[i];
            total++;
            if (len >= 3 && rd16(h) + 2u == len) {
                int op = h[2] >> 3;
                if (op >= 1 && op <= 11) tcp_ok++;
            }
            int op = h[0] >> 3;
            if (op == 9) {
                if (len >= 4) {
                    uint32_t pid = rd24(h + 1);
                    if (!peer_set) { peer_set = true; peer = pid; }
                    if (pid == peer) udp_ok++;
                }
            } else if (op >= 1 && op <= 11) {
                udp_ok++;
            }
        }
    }
    e[ext::SYN_START] = syn_start_;
    e[ext::FIRST_PROTO] = static_cast<float>(first_proto_);
    e[ext::TLS_CH] = ch_;
    e[ext::SNI_TYPE] = static_cast<float>(sni_type_);
    e[ext::ALPN_N] = static_cast<float>(alpn_n_);
    e[ext::CH_TLS13] = ch_tls13_;
    e[ext::CH_CIPHERS] = static_cast<float>(n_ciphers_);
    e[ext::CH_EXTS] = static_cast<float>(n_exts_);
    e[ext::TLS_SH] = sh_;
    e[ext::SH_VERSION] = static_cast<float>(sh_version_);
    e[ext::TLS_RESUMED] = static_cast<float>(resumed_);
    e[ext::FULLY_ENCRYPTED] = fully_encrypted_;
    e[ext::FIRST_POPCOUNT] = popcount_;
    e[ext::OVPN_TCP] = total ? static_cast<float>(tcp_ok) / total : 0.0f;
    e[ext::OVPN_UDP] = total ? static_cast<float>(udp_ok) / total : 0.0f;
    e[ext::CELL_RATIO] = checked_ ? static_cast<float>(cells_) / checked_ : 0.0f;
    e[ext::PAYLOAD_PKTS] = static_cast<float>(checked_);
    ja3 = ch_ ? md5_hex(ja3_str_) : std::string();
}
