#!/bin/bash
# 保存为 monitor_runtime.sh
# 在测试流量运行期间后台执行

IFACE=enp0s6
OUTPUT_DIR=$1  # 从baseline脚本获取
INTERVAL=10    # 采样间隔(秒)

if [ -z "$OUTPUT_DIR" ]; then
  echo "用法: $0 <OUTPUT_DIR>"
  exit 1
fi

MONITOR_LOG="$OUTPUT_DIR/runtime_monitor.log"
echo "=== 运行时监控开始: $(date) ===" >> $MONITOR_LOG

while true; do
  TS=$(date +%Y-%m-%d_%H:%M:%S)
  
  # 网卡瞬时统计
  echo "[$TS] iface:" >> $MONITOR_LOG
  ip -s link show $IFACE | grep -E "RX:|TX:|errors|dropped|missed" >> $MONITOR_LOG
  
  # 引擎周期统计
  echo "[$TS] engine:" >> $MONITOR_LOG
  journalctl -u traffic-engine --since "${INTERVAL} seconds ago" --no-pager \
    | grep '\[stats\]' | tail -1 >> $MONITOR_LOG
  
  # 进程资源
  echo "[$TS] process:" >> $MONITOR_LOG
  ps -o pcpu,pmem,rss,vsz,nlwp -C traffic-engine --no-headers >> $MONITOR_LOG
  
  # 队列水位
  echo "[$TS] queues:" >> $MONITOR_LOG
  journalctl -u traffic-engine --since "${INTERVAL} seconds ago" --no-pager \
    | grep 'mq=' | tail -1 >> $MONITOR_LOG
  
  sleep $INTERVAL
done