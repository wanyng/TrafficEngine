#!/bin/bash
echo "=== 1. 检查系统参数是否生效 ==="
sysctl net.core.rmem_max
sysctl net.core.rmem_default

echo -e "\n=== 2. 检查网卡RX ring buffer ==="
ethtool -g enp0s6 2>/dev/null || echo "ethtool未安装或网卡不支持"

echo -e "\n=== 3. 检查网卡统计 (RX dropped/errors) ==="
ethtool -S enp0s6 2>/dev/null | grep -i "rx.*drop\|rx.*error" | head -10 || echo "ethtool未安装"

echo -e "\n=== 4. 检查系统网络统计 ==="
cat /proc/net/softnet_stat | head -5

echo -e "\n=== 5. 检查CPU数量和负载 ==="
nproc
uptime

echo -e "\n=== 6. 检查traffic-engine进程CPU使用 ==="
ps aux | grep traffic-engine | grep -v grep

echo -e "\n=== 7. 验证AF_PACKET socket缓冲区实际值 ==="
echo "检查 dmesg 看是否有SO_RCVBUF警告:"
sudo dmesg | grep -i "SO_RCVBUF\|rcvbuf" | tail -5
