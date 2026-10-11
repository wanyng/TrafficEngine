#!/bin/bash
# 保存为 collect_baseline.sh

IFACE=enp0s6  # 修改为实际网卡名
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
OUTPUT_DIR="/tmp/perf_test_${TIMESTAMP}"
mkdir -p $OUTPUT_DIR

echo "=== 基线采集开始: $(date) ===" | tee $OUTPUT_DIR/baseline.log

# 网卡计数器
ip -s -s link show $IFACE > $OUTPUT_DIR/baseline_iface.txt
ethtool -S $IFACE > $OUTPUT_DIR/baseline_ethtool.txt

# 引擎周期统计(如果已运行)
journalctl -u traffic-engine --since '1 min ago' --no-pager | grep '\[stats\]' | tail -1 \
  > $OUTPUT_DIR/baseline_engine_stats.txt

# 系统资源
ps -o pid,pcpu,pmem,rss,vsz,etime,nlwp,cmd -C traffic-engine \
  > $OUTPUT_DIR/baseline_process.txt

# CPU使用率快照
mpstat -P ALL 1 3 > $OUTPUT_DIR/baseline_cpu.txt

echo "基线已保存到 $OUTPUT_DIR"
echo "请记录此路径: $OUTPUT_DIR"