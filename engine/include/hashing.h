// engine/include/hashing.h
//
// 零依赖的脱敏哈希工具。
//
// 用途 (对齐方案 §4.7.4 脱敏要求):
//   - IP 使用带盐 hash。
//   - flow_id 使用归一化五元组 + 起始时间 hash。
//   - 不写 payload / 明文 SNI / 明文域名。
//
// 实现: FNV-1a 64 位 + 盐。FNV-1a 不是密码学安全哈希, 但用于"日志脱敏 + 关联"
//   场景足够: 目标是让同一 IP/流在日志中可关联, 同时不可直接读出原始值。
//   盐从 configs/hash_salt 读取 (部署时随机生成), 进一步抵御彩虹表反查。
//
// 注: 若后续需要更强抗反查能力, 可在此替换为 SipHash/HMAC, 接口不变。
#pragma once

#include <string>
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <arpa/inet.h>

namespace hashing {

inline uint64_t fnv1a64(const void* data, size_t len, uint64_t seed = 1469598103934665603ULL) {
    const uint8_t* p = static_cast<const uint8_t*>(data);
    uint64_t h = seed;
    for (size_t i = 0; i < len; ++i) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

inline uint64_t fnv1a64_str(const std::string& s, uint64_t seed = 1469598103934665603ULL) {
    return fnv1a64(s.data(), s.size(), seed);
}

// 把 64 位 hash 转成定长 16 位 hex 字符串。
inline std::string to_hex(uint64_t h) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(h));
    return std::string(buf);
}

// 带盐对字符串做 hash, 返回截断的 hex (默认 12 字符, 足够低碰撞且日志紧凑)。
inline std::string salted_hash(const std::string& value, const std::string& salt, int hex_len = 12) {
    uint64_t seed = fnv1a64_str(salt);
    uint64_t h = fnv1a64_str(value, seed);
    std::string full = to_hex(h);
    return hex_len >= 16 ? full : full.substr(0, hex_len);
}

// IPv4 (网络字节序 uint32) -> 带盐 hash。
inline std::string hash_ipv4(uint32_t ip_be, const std::string& salt) {
    struct in_addr a; a.s_addr = ip_be;
    char dotted[INET_ADDRSTRLEN] = {0};
    inet_ntop(AF_INET, &a, dotted, sizeof(dotted));
    return "ip_" + salted_hash(dotted, salt, 12);
}

// 统一128-bit地址 (IPv4-mapped 或 native IPv6) -> 带盐 hash。
inline std::string hash_ip128(const uint8_t ip[16], const std::string& salt) {
    // 检测是否为 IPv4-mapped (::ffff:x.x.x.x)
    static const uint8_t v4_prefix[12] = {0,0,0,0,0,0,0,0,0,0,0xff,0xff};
    char buf[INET6_ADDRSTRLEN] = {0};
    if (std::memcmp(ip, v4_prefix, 12) == 0) {
        struct in_addr a;
        std::memcpy(&a.s_addr, ip + 12, 4);
        inet_ntop(AF_INET, &a, buf, sizeof(buf));
    } else {
        inet_ntop(AF_INET6, ip, buf, sizeof(buf));
    }
    return "ip_" + salted_hash(buf, salt, 12);
}

}  // namespace hashing
