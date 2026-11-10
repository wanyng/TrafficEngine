# 未知类别测试报告 (C++ 引擎离线回放)

- 数据目录: `datasets/unknown_eval` (全部为训练中未出现的流量, 期望判为 unknown)
- pcap 文件 48 个; 参与评估 8321 条; 无载荷流 2465 条
- 抓包过滤: `(ip or ip6) and (tcp or (udp and not port 53 and not port 123 and not port 5355)) and not port 80 and not port 25 and not port 137 and not port 138 and not port 139`

| 来源 | 流数 | 判为 unknown | 判为 normal | 判为其他已知类 | 未拒识时最常见的判定 |
|---|---:|---:|---:|---:|---|
| freenet | 1128 | 99.7% | 0.0% | 0.3% | shadowsocks 3 |
| i2p | 1489 | 99.2% | 0.0% | 0.8% | netch 10, tor 2 |
| zeronet | 5704 | 92.9% | 0.1% | 7.0% | shadowsocks 161, v2ray 130, netch 48 |

逐流预测见同目录 `predictions.csv`。
