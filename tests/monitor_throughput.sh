#!/usr/bin/env bash
# monitor_throughput.sh — traffic-engine 分层验收采样
# 用法: sudo bash monitor_throughput.sh [网卡名] [采样秒数]
# 不计算“端到端丢包率”：各统计项来自不同层次，只报告各层累计值和增量。
set -u

IFACE="${1:-enp0s6}"
T="${2:-30}"
if ! [[ "$T" =~ ^[1-9][0-9]*$ ]] || [[ ! -d "/sys/class/net/$IFACE" ]]; then
  echo "Invalid interface or sampling duration" >&2; exit 2
fi
for cmd in ethtool journalctl awk wc; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "缺少命令: $cmd" >&2; exit 2; }
done

read_sysfs() {
  local name="$1" path="/sys/class/net/$IFACE/statistics/$1"
  [[ -r "$path" ]] && cat "$path" || echo "N/A"
}
numeric() { [[ "$1" =~ ^[0-9]+$ ]]; }
delta() {
  local b="$1" a="$2"
  if numeric "$b" && numeric "$a" && (( a >= b )); then echo $((a-b)); else echo "N/A"; fi
}
last_stats() {
  journalctl -u traffic-engine --no-pager -n 200 2>/dev/null | grep '\[stats\]' | tail -1
}
stats_field() {
  local line="$1" field="$2"
  printf '%s\n' "$line" | grep -oP "\\b${field}=\\K[0-9]+" | head -1 || true
}
ethtool_field() {
  local field="$1"
  ethtool -S "$IFACE" 2>/dev/null | awk -F: -v key="$field" \
    '$1 ~ "^[[:space:]]*" key "[[:space:]]*$" {v=$2; gsub(/^[[:space:]]+/,"",v); print v; exit}'
}
queue_packets_sum() {
  ethtool -S "$IFACE" 2>/dev/null | awk -F: \
    '$1 ~ /^[[:space:]]*rx-[0-9]+\.packets[[:space:]]*$/ {v=$2; gsub(/^[[:space:]]+/,"",v); if(v~/^[0-9]+$/) s+=v} END{print s+0}'
}
file_lines() { [[ -f "$1" ]] && wc -l < "$1" || echo 0; }

RESULT_FILE="/opt/traffic-engine/logs/detection_result.jsonl"
EXPLAIN_FILE="/opt/traffic-engine/logs/explain.jsonl"

echo "========================================"
echo " traffic-engine 分层验收采样"
echo " 网卡: $IFACE | 采样: ${T}秒"
echo " 开始时间: $(date -Is)"
echo "========================================"

echo; echo "【1】环境"
echo "主机名: $(hostname)"
echo "内核: $(uname -r)"
echo "CPU: $(lscpu 2>/dev/null | awk -F: '/Model name/{gsub(/^[ \t]+/,"",$2); print $2; exit}')"
echo "核数: $(nproc)"
echo "网卡驱动: $(ethtool -i "$IFACE" 2>/dev/null | awk '/^driver:/{print $2}')"
echo "网卡速率: $(ethtool "$IFACE" 2>/dev/null | awk '/^[[:space:]]*Speed:/{print $2}')"
echo "二进制: $(sha256sum /opt/traffic-engine/bin/traffic-engine 2>/dev/null | awk '{print substr($1,1,16) "..."}')"

# 各层采样前快照
B_BYTES=$(read_sysfs rx_bytes); B_PKTS=$(read_sysfs rx_packets)
B_DROPPED=$(read_sysfs rx_dropped); B_MISSED=$(read_sysfs rx_missed_errors)
B_E_MISSED=$(ethtool_field rx_missed_errors); B_E_DROPPED=$(ethtool_field rx_dropped)
B_PORT_DISCARDS=$(ethtool_field port.rx_discards); B_QUEUE_PKTS=$(queue_packets_sum)
B_STATS=$(last_stats); B_LINES=$(file_lines "$RESULT_FILE"); B_EXPLAIN_LINES=$(file_lines "$EXPLAIN_FILE")

echo; echo "【2】采样窗口"
echo "采样开始: $(date -Is)"
START_NS=$(date +%s%N)
sleep "$T"
END_NS=$(date +%s%N)
echo "采样结束: $(date -Is)"
ELAPSED_SEC=$(awk -v s="$START_NS" -v e="$END_NS" 'BEGIN{printf "%.6f",(e-s)/1000000000}')
echo "实际采样时长: ${ELAPSED_SEC} 秒"

# 各层采样后快照
A_BYTES=$(read_sysfs rx_bytes); A_PKTS=$(read_sysfs rx_packets)
A_DROPPED=$(read_sysfs rx_dropped); A_MISSED=$(read_sysfs rx_missed_errors)
A_E_MISSED=$(ethtool_field rx_missed_errors); A_E_DROPPED=$(ethtool_field rx_dropped)
A_PORT_DISCARDS=$(ethtool_field port.rx_discards); A_QUEUE_PKTS=$(queue_packets_sum)
A_STATS=$(last_stats); A_LINES=$(file_lines "$RESULT_FILE"); A_EXPLAIN_LINES=$(file_lines "$EXPLAIN_FILE")

BYTE_INC=$(delta "$B_BYTES" "$A_BYTES"); NIC_PKTS_INC=$(delta "$B_PKTS" "$A_PKTS")
NIC_DROP_INC=$(delta "$B_DROPPED" "$A_DROPPED"); SYS_MISSED_INC=$(delta "$B_MISSED" "$A_MISSED")
ETH_MISSED_INC=$(delta "$B_E_MISSED" "$A_E_MISSED"); ETH_DROP_INC=$(delta "$B_E_DROPPED" "$A_E_DROPPED")
PORT_DISCARD_INC=$(delta "$B_PORT_DISCARDS" "$A_PORT_DISCARDS"); QUEUE_PKTS_INC=$(delta "$B_QUEUE_PKTS" "$A_QUEUE_PKTS")

CAP_BEFORE=$(stats_field "$B_STATS" cap_drop); CAP_AFTER=$(stats_field "$A_STATS" cap_drop)
CAP_INC=$(delta "${CAP_BEFORE:-N/A}" "${CAP_AFTER:-N/A}")
ENGINE_PKTS_BEFORE=$(stats_field "$B_STATS" pkts); ENGINE_PKTS_AFTER=$(stats_field "$A_STATS" pkts)
OVERFLOW_BEFORE=$(stats_field "$B_STATS" overflow); OVERFLOW_AFTER=$(stats_field "$A_STATS" overflow)
OVERFLOW_INC=$(delta "${OVERFLOW_BEFORE:-N/A}" "${OVERFLOW_AFTER:-N/A}")

percent_rate() {
  local numerator="$1" denominator="$2"
  if numeric "$numerator" && numeric "$denominator" && (( denominator > 0 )); then
    awk -v n="$numerator" -v d="$denominator" 'BEGIN{printf "%.6f%%", n*100/d}'
  else
    echo "N/A"
  fi
}

echo; echo "【3】NIC hardware 层（不计算综合丢包率）"
echo "sysfs rx_packets 增量:         +$NIC_PKTS_INC"
echo "sysfs rx_bytes 增量:           +$BYTE_INC"
echo "sysfs rx_dropped 增量:         +$NIC_DROP_INC"
echo "sysfs rx_missed_errors 增量:   +$SYS_MISSED_INC"
echo "ethtool rx_missed_errors 增量: +$ETH_MISSED_INC"
echo "ethtool rx_dropped 增量:       +$ETH_DROP_INC"
echo "ethtool port.rx_discards 增量: +$PORT_DISCARD_INC"
echo "各 rx-N.packets 合计增量:      +$QUEUE_PKTS_INC"
if numeric "$NIC_PKTS_INC" && numeric "$SYS_MISSED_INC"; then
  echo "NIC rx_missed 估算比例:        $(percent_rate "$SYS_MISSED_INC" "$((NIC_PKTS_INC + SYS_MISSED_INC))")"
else
  echo "NIC rx_missed 估算比例:        N/A"
fi
if numeric "$NIC_PKTS_INC" && numeric "$NIC_DROP_INC"; then
  echo "NIC rx_dropped 估算比例:       $(percent_rate "$NIC_DROP_INC" "$((NIC_PKTS_INC + NIC_DROP_INC))")"
else
  echo "NIC rx_dropped 估算比例:       N/A"
fi
echo "说明: sysfs 与 ethtool 仅在各自口径内比较，不能互相相减或合并。"

echo; echo "【4】AF_PACKET 层"
echo "cap_drop 累计值: ${CAP_AFTER:-N/A}"
echo "cap_drop 采样增量: +$CAP_INC"
if numeric "$CAP_INC" && numeric "$CAP_AFTER" && numeric "$CAP_BEFORE" \
   && numeric "$ENGINE_PKTS_BEFORE" && numeric "$ENGINE_PKTS_AFTER"; then
  # pkts 是实际从 AF_PACKET 取出的包，cap_drop 是同一 AF_PACKET
  # 统计接口报告的未取出包；该比例只作为 AF_PACKET 层估算。
  AF_TOTAL=$((CAP_INC + ENGINE_PKTS_AFTER - ENGINE_PKTS_BEFORE))
  echo "AF_PACKET cap_drop 估算比例: $(percent_rate "$CAP_INC" "$AF_TOTAL")"
else
  echo "AF_PACKET cap_drop 估算比例: N/A"
fi
echo "说明: cap_drop 是 AF_PACKET/RX_RING 层统计，不覆盖 NIC missed。"

echo; echo "【5】应用队列层"
for field in overflow w_drop e_drop flow_reject log_err; do
  before=$(stats_field "$B_STATS" "$field"); after=$(stats_field "$A_STATS" "$field")
  echo "$field 累计值: ${after:-N/A} | 采样增量: +$(delta "${before:-N/A}" "${after:-N/A}")"
done
echo "说明: 这些只表示引擎内部队列/流表，不代表 NIC 层状态；log_err 是日志写盘失败次数 (磁盘满/IO 错误)。"

echo; echo "【6】引擎处理层"
for field in pkts model_sent model_done model_fail; do
  before=$(stats_field "$B_STATS" "$field"); after=$(stats_field "$A_STATS" "$field")
  echo "$field 累计值: ${after:-N/A} | 采样增量: +$(delta "${before:-N/A}" "${after:-N/A}")"
done

echo; echo "【7】最终输出层"
echo "detection_result.jsonl 行数: ${A_LINES:-N/A} | 采样增量: +$(delta "$B_LINES" "$A_LINES")"
echo "explain.jsonl 行数:         ${A_EXPLAIN_LINES:-N/A} | 采样增量: +$(delta "$B_EXPLAIN_LINES" "$A_EXPLAIN_LINES")"

echo; echo "【8】速率摘要"
if numeric "$BYTE_INC"; then echo "NIC 接收吞吐量: $(awk -v b="$BYTE_INC" -v t="$ELAPSED_SEC" 'BEGIN{printf "%.3f Gbps",b*8/t/1000000000}')"; else echo "NIC 接收吞吐量: N/A"; fi
if numeric "$NIC_PKTS_INC"; then echo "NIC 接收包速率: $(awk -v p="$NIC_PKTS_INC" -v t="$ELAPSED_SEC" 'BEGIN{printf "%.0f pps",p/t}')"; else echo "NIC 接收包速率: N/A"; fi
echo "NIC 硬件 missed 比例: 见【3】（不等价于端到端丢包率）"
echo "AF_PACKET 丢弃比例:   见【4】（不覆盖 NIC 层丢弃）"
echo "应用队列丢弃比例:     不提供综合值，见【5】各项增量"
echo "端到端综合丢包率:     N/A（各层统计对象不同，不能准确合并）"

echo; echo "【9】日志完整性（最后 1000 行，逐行严格解析 JSON，不依赖 jq）"
CHECKER=""
for c in "$(dirname "$0")/check_jsonl.py" /opt/traffic-engine/tools/check_jsonl.py; do
  [[ -f "$c" ]] && { CHECKER="$c"; break; }
done
if [[ -z "$CHECKER" ]]; then
  echo "N/A: 未找到 check_jsonl.py"
elif ! command -v python3 >/dev/null 2>&1; then
  echo "N/A: 缺少 python3"
else
  python3 "$CHECKER" --tail 1000 --show 2 "$RESULT_FILE" "$EXPLAIN_FILE" || true
fi

echo; echo "【10】引擎状态"
systemctl is-active traffic-engine 2>/dev/null || true
echo "最新 stats: ${A_STATS:-N/A}"
echo "========================================"
echo "采样完成: $(date -Is)"
echo "========================================"
