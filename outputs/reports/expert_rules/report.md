# 专家规则逐条验证

专家规则依据协议机制人工编写, 不从数据学习; 在全部已标注流量与未知类别流量上统计命中情况。

| 规则 | 层 | 结论 | 标记 | 命中流数 | 精确率 | 目标类召回率 | normal 命中 | 未知流量命中 | 命中的真实类别 (前 4) |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| `expert_openvpn_tcp_framing` | a | openvpn_tls | - | 97 | 1.0 | 0.9898 | 0 | 0 | openvpn_tls 97 |
| `expert_openvpn_udp_header` | a | openvpn_udp | - | 53 | 1.0 | 1.0 | 0 | 0 | openvpn_udp 53 |
| `expert_tor_link_handshake` | a | tor | - | 116 | 1.0 | 0.5366 | 0 | 6 | tor 110, unknown 6 |
| `expert_tor_cell_records` | a | tor | - | 135 | 1.0 | 0.4585 | 0 | 41 | tor 94, unknown 41 |
| `expert_tag_sni_ip_literal` | a | - | sni_ip_literal | 52758 | - | - | 0 | 0 | nikto 51753, antsword 1005 |
| `expert_tag_fully_encrypted` | a | - | fully_encrypted | 1973 | - | - | 4 | 483 | shadowsocks 1486, unknown 483, normal 4 |
| `expert_tag_port_scan` | a | - | port_scan | 0 | - | - | 0 | 0 |  |
| `expert_rapid_requests` | b | C3_scan | rapid_connections | 51102 | 1.0 | 0.9874 | 0 | 0 | nikto 51101, netch 1 |

## 规则说明与依据

- `expert_openvpn_tcp_framing`: OpenVPN over TCP: 载荷包以 2 字节长度字段开头 (等于包长-2), 其后为合法 OpenVPN 操作码
  依据: OpenVPN 协议 TCP 封装 (packet length + opcode/key_id), openvpn ssl.h P_* 操作码定义
- `expert_openvpn_udp_header`: OpenVPN over UDP: 数据报首字节为合法操作码, P_DATA_V2 报文的 peer-id 保持不变, 其余字节为密文
  依据: OpenVPN 协议 UDP 封装 (opcode/key_id + peer-id), P_DATA_V2 = 9
- `expert_tor_link_handshake`: Tor 链路握手: ClientHello 的 SNI 为 Tor 生成的随机主机名 (www.<base32 随机串>.com/.net), 且不带 ALPN
  依据: tor-spec 链路协议 TLS 握手; tor 源码 crypto_random_hostname()
- `expert_tor_cell_records`: Tor 链路数据: TLS 记录长度集中在 514 字节 cell 加密后的 536 (TLS1.3) / 543 (TLS1.2) 字节
  依据: tor-spec: 链路协议 v4+ 固定长度 cell 为 514 字节
- `expert_tag_sni_ip_literal`: TLS SNI 填的是 IP 地址: RFC 6066 不允许, 浏览器不会这样做, 常见于扫描器/攻击工具直接访问 https://IP
  依据: RFC 6066 §3 (HostName 不允许为 IP 字面量)
- `expert_tag_fully_encrypted`: 首包疑似全加密协议 (无任何明文协议特征、字节分布接近随机), 常见于 Shadowsocks/VMess/obfs4 等代理
  依据: Wu et al., How the Great Firewall of China Detects and Blocks Fully Encrypted Traffic, USENIX Security 2023
- `expert_tag_port_scan`: 端口扫描: 60 秒内同一客户端向同一服务端的至少 20 个不同端口发起连接
  依据: 端口扫描的通用判据 (多端口快速建连)
- `expert_rapid_requests`: 高频探测: 同一客户端 60 秒内向同一服务端端口建连至少 30 次, 平均间隔不超过 0.1 秒且节奏稳定
  依据: Web 扫描器/爆破工具的高频短连接行为

## 各类别流数

| 类别 | 流数 |
|---|---:|
| antsword | 1005 |
| behinder | 730 |
| clash | 4797 |
| cobalt_strike | 3749 |
| godzilla | 398 |
| ligolo_ng | 60 |
| netch | 2939 |
| nikto | 51753 |
| normal | 1888 |
| openvpn_tls | 98 |
| openvpn_udp | 53 |
| psiphon_tcp | 94 |
| psiphon_tls | 98 |
| shadowsocks | 2824 |
| tor | 205 |
| unknown | 8321 |
| v2ray | 4638 |
