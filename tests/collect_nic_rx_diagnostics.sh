#!/usr/bin/env bash
# collect_nic_rx_diagnostics.sh
#
# 采集 NIC RX missed 排查所需信息，并将全部结果写入 TXT 文件。
# 用法:
#   sudo bash collect_nic_rx_diagnostics.sh [网卡] [采样秒数] [输出文件]
# 示例:
#   sudo bash collect_nic_rx_diagnostics.sh enp0s6 60
#
# 该脚本只采集信息，不修改网卡、IRQ、RPS 或系统参数。
set -u

IFACE="${1:-enp0s6}"
SECONDS_TO_SAMPLE="${2:-60}"
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT="${3:-/tmp/nic_rx_diagnostics_${IFACE}_${STAMP}.txt}"

if [[ ! -d "/sys/class/net/$IFACE" ]]; then
  echo "错误: 网卡不存在: $IFACE" >&2
  exit 2
fi
if ! [[ "$SECONDS_TO_SAMPLE" =~ ^[1-9][0-9]*$ ]]; then
  echo "错误: 采样秒数必须是正整数" >&2
  exit 2
fi

mkdir -p "$(dirname "$OUT")" || exit 1
exec 3>&1
exec >"$OUT" 2>&1

run() {
  echo "+ $*"
  "$@" || echo "[命令失败，已继续] rc=$?"
}

snapshot_sysfs() {
  local tag="$1"
  echo
  echo "===== $tag: sysfs 网卡累计统计 ====="
  for name in rx_packets rx_bytes rx_dropped rx_errors rx_missed_errors; do
    if [[ -r "/sys/class/net/$IFACE/statistics/$name" ]]; then
      printf '%-22s %s\n' "$name" "$(cat "/sys/class/net/$IFACE/statistics/$name")"
    else
      printf '%-22s %s\n' "$name" "N/A"
    fi
  done
}

snapshot_ethtool() {
  local tag="$1"
  echo
  echo "===== $tag: ethtool 关键累计统计 ====="
  ethtool -S "$IFACE" 2>&1 | grep -E '(^|[[:space:]])(rx_packets|rx_bytes|rx_dropped|rx_errors|rx_missed_errors|rx_alloc_fail|rx_pg_alloc_fail|rx-[0-9]+\.packets|port\.rx_discards):' || true
  ethtool -S "$IFACE" 2>/dev/null | awk -F: '
    /^[[:space:]]*(rx_packets|rx_bytes|rx_dropped|rx_errors|rx_missed_errors|rx_alloc_fail|rx_pg_alloc_fail|rx-[0-9]+\.packets|port\.rx_discards):/ {
      key=$1; gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)
      val=$2; gsub(/^[[:space:]]+/, "", val)
      print key "\t" val
    }' | sort >"${OUT}.${tag,,}.stats"
}

echo "traffic-engine NIC RX 诊断"
echo "开始时间: $(date -Is)"
echo "主机名: $(hostname)"
echo "网卡: $IFACE"
echo "动态采样时长: ${SECONDS_TO_SAMPLE} 秒"
echo "输出文件: $OUT"
echo "执行用户: $(id -un) (EUID=$EUID)"

echo
echo "===== 基础环境 ====="
run uname -a
run ethtool -i "$IFACE"
run ethtool "$IFACE"
run ethtool -g "$IFACE"
run ethtool -l "$IFACE"
run ethtool -c "$IFACE"
run ethtool -x "$IFACE"

echo
echo "===== 引擎服务与进程 ====="
run systemctl status traffic-engine --no-pager -l
run systemctl show traffic-engine -p MainPID -p CPUAffinity -p ExecStart -p Restart
run pgrep -a traffic-engine
run ps -eLo pid,tid,psr,pcpu,stat,comm --sort=-pcpu | head -80

echo
echo "===== 初始 IRQ 绑定与计数 ====="
grep -E "CPU|$IFACE" /proc/interrupts || true
for irq in $(awk -v n="$IFACE" '$0 ~ n {gsub(":", "", $1); print $1}' /proc/interrupts); do
  [[ -r "/proc/irq/$irq/effective_affinity_list" ]] || continue
  echo "IRQ $irq effective_affinity_list: $(cat "/proc/irq/$irq/effective_affinity_list")"
done

echo
echo "===== RPS/XPS 配置 ====="
for f in /sys/class/net/$IFACE/queues/rx-*/rps_cpus \
         /sys/class/net/$IFACE/queues/rx-*/rps_flow_cnt \
         /sys/class/net/$IFACE/queues/tx-*/xps_cpus; do
  [[ -r "$f" ]] && echo "$f: $(cat "$f")"
done

echo
echo "===== 初始内核 softirq/backlog ====="
run cat /proc/softirqs
run cat /proc/net/softnet_stat
snapshot_sysfs BEFORE
snapshot_ethtool BEFORE

echo
echo "===== 开始动态采样 ${SECONDS_TO_SAMPLE} 秒 ====="
date -Is
sleep "$SECONDS_TO_SAMPLE"
date -Is

snapshot_sysfs AFTER
snapshot_ethtool AFTER

echo
echo "===== 采样后 IRQ 计数与 softirq/backlog ====="
grep -E "CPU|$IFACE" /proc/interrupts || true
run cat /proc/softirqs
run cat /proc/net/softnet_stat

echo
echo "===== 关键计数增量（AFTER - BEFORE） ====="
echo "说明: 这些是本脚本采样窗口内的增量，不是累计值。"
before_file="${OUT}.before.stats"
after_file="${OUT}.after.stats"
if [[ -s "$before_file" && -s "$after_file" ]]; then
  awk -F '\t' '
    NR==FNR { before[$1]=$2; next }
    { if ($1 in before) printf "%-28s %20s -> %20s  delta=%+20d\n", $1, before[$1], $2, ($2-before[$1]); }
  ' "$before_file" "$after_file"
else
  echo "无法生成 ethtool 计数增量（某次快照不可用）。"
fi
rm -f "$before_file" "$after_file"

echo
echo "===== 结束 ====="
echo "结束时间: $(date -Is)"
echo "输出文件: $OUT"
echo "诊断完成，结果已写入: $OUT" >&3
