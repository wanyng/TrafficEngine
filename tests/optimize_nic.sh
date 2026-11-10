#!/bin/bash
# 网卡优化脚本 - 降低中断延迟,提升收包速率

IFACE="enp0s6"

echo "=== 当前网卡中断合并参数 ==="
ethtool -c $IFACE

echo -e "\n=== 降低中断延迟 (rx-usecs: 延迟时间, rx-frames: 触发阈值) ==="
# 默认可能是 rx-usecs 3 (3微秒) 或更大
# 设为0或1会更激进地触发中断,降低延迟但增加CPU开销
# 在你32核且只用75%的情况下,可以牺牲CPU换低延迟
sudo ethtool -C $IFACE rx-usecs 1 rx-frames 1 2>/dev/null
if [ $? -eq 0 ]; then
    echo "✓ 中断合并已优化: rx-usecs=1 rx-frames=1"
else
    echo "✗ 网卡不支持调整中断合并参数"
fi

echo -e "\n=== 检查RSS队列数 (多队列并行接收) ==="
ethtool -l $IFACE
echo "如果 Combined 当前值 < 最大值,可以增加:"
echo "  sudo ethtool -L $IFACE combined <更大的值>"

echo -e "\n=== 优化后的中断参数 ==="
ethtool -c $IFACE
