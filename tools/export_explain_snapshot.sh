#!/usr/bin/env bash
# tools/export_explain_snapshot.sh
#
# 从目标机导出一个时间窗口内的三合一解释性数据包。
# 三个文件通过 flow_id 关联，时间窗口保证数据一致。
#
# 用法:
#   ./export_explain_snapshot.sh [--minutes 60] [--out /tmp/snapshot]
#   ./export_explain_snapshot.sh --from "2026-07-09T14:00:00Z" --to "2026-07-09T15:00:00Z"
#
# 输出: <out>/detection_result.jsonl, explain.jsonl, model_explain.jsonl
set -euo pipefail

LOG_DIR="/opt/traffic-engine/logs"
MINUTES=60
OUT_DIR="/tmp/explain_snapshot"
FROM=""
TO=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --minutes) MINUTES="$2"; shift 2 ;;
    --from)    FROM="$2";    shift 2 ;;
    --to)      TO="$2";      shift 2 ;;
    --out)     OUT_DIR="$2"; shift 2 ;;
    --log-dir) LOG_DIR="$2"; shift 2 ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
done

# 如果没指定 from/to，用最近 N 分钟
if [[ -z "$FROM" ]]; then
  FROM=$(date -u -d "$MINUTES minutes ago" +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || \
         date -u -v-${MINUTES}M +"%Y-%m-%dT%H:%M:%SZ")
fi
if [[ -z "$TO" ]]; then
  TO=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
fi

echo "[export] 时间窗口: $FROM ~ $TO"
echo "[export] 日志目录: $LOG_DIR"
echo "[export] 输出目录: $OUT_DIR"

mkdir -p "$OUT_DIR"

# 用 awk 按 ts 字段过滤 (不依赖 jq，目标机可能没装)
filter_by_ts() {
  local input="$1" output="$2" from="$3" to="$4"
  if [[ ! -f "$input" ]]; then
    touch "$output"
    return
  fi
  awk -v from="$from" -v to="$to" '
  {
    # 提取 "ts":"..." 的值
    match($0, /"ts":"([^"]+)"/, m)
    if (m[1] >= from && m[1] <= to) print
  }' "$input" > "$output"
}

filter_by_ts "$LOG_DIR/detection_result.jsonl" "$OUT_DIR/detection_result.jsonl" "$FROM" "$TO"
filter_by_ts "$LOG_DIR/explain.jsonl"          "$OUT_DIR/explain.jsonl"          "$FROM" "$TO"
filter_by_ts "$LOG_DIR/model_explain.jsonl"    "$OUT_DIR/model_explain.jsonl"    "$FROM" "$TO"

# 统计
N_RES=$(wc -l < "$OUT_DIR/detection_result.jsonl")
N_EXP=$(wc -l < "$OUT_DIR/explain.jsonl")
N_MEX=$(wc -l < "$OUT_DIR/model_explain.jsonl")

echo ""
echo "[export] 完成:"
echo "  detection_result.jsonl : $N_RES 条"
echo "  explain.jsonl          : $N_EXP 条 (规则决策)"
echo "  model_explain.jsonl    : $N_MEX 条 (模型决策)"
echo ""
echo "  总计: $((N_RES)) 条流, 其中规则=$N_EXP + 模型=$N_MEX"
echo "  输出: $OUT_DIR/"

# 打包
tar czf "$OUT_DIR.tar.gz" -C "$(dirname "$OUT_DIR")" "$(basename "$OUT_DIR")"
echo "  压缩包: $OUT_DIR.tar.gz"
