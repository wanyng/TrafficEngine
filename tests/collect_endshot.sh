#!/bin/bash
# 保存为 collect_endshot.sh

IFACE=enp0s6
OUTPUT_DIR=$1

if [ -z "$OUTPUT_DIR" ]; then
  echo "用法: $0 <OUTPUT_DIR>"
  exit 1
fi

echo "=== 结束快照采集: $(date) ===" | tee -a $OUTPUT_DIR/endshot.log

# 网卡最终计数
ip -s -s link show $IFACE > $OUTPUT_DIR/endshot_iface.txt
ethtool -S $IFACE > $OUTPUT_DIR/endshot_ethtool.txt

# 引擎最终统计
journalctl -u traffic-engine --since '2 min ago' --no-pager | grep '\[stats\]' | tail -5 \
  > $OUTPUT_DIR/endshot_engine_stats.txt

# 进程最终资源
ps -o pid,pcpu,pmem,rss,vsz,etime,nlwp,cmd -C traffic-engine \
  > $OUTPUT_DIR/endshot_process.txt

# CPU累计使用
pidstat -p $(pgrep traffic-engine) 1 3 > $OUTPUT_DIR/endshot_pidstat.txt

# 日志完整性
wc -l /opt/traffic-engine/logs/*.jsonl > $OUTPUT_DIR/endshot_log_lines.txt
tail -100 /opt/traffic-engine/logs/detection_result.jsonl \
  | jq -c . > $OUTPUT_DIR/endshot_result_sample.jsonl 2>&1

# 引擎journal错误
journalctl -u traffic-engine --since '30 min ago' --no-pager \
  | grep -iE "error|fail|warn|fatal" > $OUTPUT_DIR/endshot_errors.txt

echo "结束快照已保存到 $OUTPUT_DIR"