#!/usr/bin/env bash
# run_all.sh — 一键流程: 编译引擎 → pcap 提特征建数据集 → 训练 → 导出规则 → 评估 → 验证 (专家规则/提取一致率)
#
# 用法:
#   ./run_all.sh                                  # 用 datasets/datasets 全流程跑通
#   ./run_all.sh --data /path/to/labeled_pcaps    # 换成自己的已标注 pcap 目录 (目录约定见 README)
#   ./run_all.sh --test-data /path/to/test_pcaps  # 额外在一份独立的已标注 pcap 上做系统级测试
#   ./run_all.sh --unknown-data DIR               # 未知类别测试数据 (默认 datasets/unknown_eval, 存在时自动测试)
#   ./run_all.sh --from train                     # 从某一步续跑 (build|dataset|train|rules|eval|verify)
#   ./run_all.sh --only eval                      # 只跑某一步
#
# 环境变量:
#   PYTHON   Python 解释器 (默认 python3; 需已安装 requirements.txt)
#   WORKERS  并行进程数 (默认 min(32, CPU 核数))
#   SPLIT_METHOD  group (默认: 按 pcap 文件划分, 文件不足的类按时间切分) | stratified (旧的流级随机划分)
#
# 产物 (固定路径, 部署打包 deploy/package.sh 直接使用):
#   outputs/datasets/lab_integrated.npz             特征数据集
#   outputs/models/lgbm_integrated/                 模型、模型级测试报告、测试集划分、训练日志
#   outputs/models/lgbm/                            引擎默认配置读取的模型 (训练后复制)
#   rules/rules.yaml                                由模型导出的规则
#   outputs/reports/engine_eval/                    系统级评估 (引擎回放测试集流)
#   outputs/reports/engine_eval_testdata/           系统级评估 (--test-data, 可选)
#   outputs/reports/engine_eval_unknown/            未知类别测试 (--unknown-data)
#   outputs/reports/rules/report.md                 模型导出规则的训练/验证/测试表现
#   outputs/reports/expert_rules/                   专家规则逐条验证
#   outputs/reports/extraction/                     结构要素与行为特征提取一致率 (引擎 vs nfstream/scapy)
#   outputs/run_logs/                               各步骤完整日志
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

PYTHON="${PYTHON:-python3}"
NPROC="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)"
WORKERS="${WORKERS:-$(( NPROC < 32 ? NPROC : 32 ))}"
SPLIT_METHOD="${SPLIT_METHOD:-group}"
DATA="datasets/datasets"
TEST_DATA=""
UNKNOWN_DATA="datasets/unknown_eval"
FROM="build"
ONLY=""
STEPS=(build dataset train rules eval verify)

usage() { sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --data)      DATA="$2"; shift 2 ;;
    --test-data) TEST_DATA="$2"; shift 2 ;;
    --unknown-data) UNKNOWN_DATA="$2"; shift 2 ;;
    --from)      FROM="$2"; shift 2 ;;
    --only)      ONLY="$2"; shift 2 ;;
    -h|--help)   usage 0 ;;
    *) echo "未知参数: $1" >&2; usage 2 ;;
  esac
done
for s in "$FROM" ${ONLY:+"$ONLY"}; do
  [[ " ${STEPS[*]} " == *" $s "* ]] || { echo "未知步骤: $s (可选: ${STEPS[*]})" >&2; exit 2; }
done

NPZ="outputs/datasets/lab_integrated.npz"
MODEL_DIR="outputs/models/lgbm_integrated"
LOG_DIR="outputs/run_logs"
mkdir -p "$LOG_DIR"

should_run() {
  local step="$1"
  if [[ -n "$ONLY" ]]; then [[ "$step" == "$ONLY" ]]; return; fi
  local started=0
  for s in "${STEPS[@]}"; do
    [[ "$s" == "$FROM" ]] && started=1
    [[ "$s" == "$step" ]] && { [[ $started == 1 ]]; return; }
  done
  return 1
}

# 运行一步: 输出同时写日志; 失败时提示日志位置
run_step() {
  local step="$1"; shift
  echo ""
  echo "==================== [$step] $(date '+%F %T') ===================="
  local t0=$SECONDS
  if ! "$@" 2>&1 | tee "$LOG_DIR/$step.log"; then
    echo "[run_all] 步骤 $step 失败, 完整日志: $LOG_DIR/$step.log" >&2
    exit 1
  fi
  echo "[run_all] 步骤 $step 完成, 用时 $(( SECONDS - t0 ))s"
}

# ---- 前置检查 ----
command -v "$PYTHON" >/dev/null || { echo "找不到 Python: $PYTHON (可用 PYTHON=/path/to/python 指定)" >&2; exit 1; }
"$PYTHON" - <<'EOF' || { echo "Python 依赖不完整, 请先: $PYTHON -m pip install -r requirements.txt" >&2; exit 1; }
import importlib.util, sys
missing = [m for m in ("numpy", "scipy", "sklearn", "lightgbm", "nfstream", "yaml", "dpkt", "scapy")
           if importlib.util.find_spec(m) is None]
if missing:
    print("缺少 Python 包:", ", ".join(missing)); sys.exit(1)
EOF
if should_run dataset || should_run eval; then
  [[ -d "$DATA" ]] || { echo "数据目录不存在: $DATA" >&2; exit 1; }
fi
[[ -z "$TEST_DATA" || -d "$TEST_DATA" ]] || { echo "测试数据目录不存在: $TEST_DATA" >&2; exit 1; }
echo "[run_all] PYTHON=$PYTHON  WORKERS=$WORKERS  SPLIT_METHOD=$SPLIT_METHOD  DATA=$DATA${TEST_DATA:+  TEST_DATA=$TEST_DATA}"

# ---- 1. 编译 C++ 引擎 (离线回放 + libpcap + LightGBM; 实时抓包部署版见 deploy/package.sh) ----
# libpcap 用于离线回放时应用 capture.bpf_filter, 使离线测试与线上看到的流量范围一致。
build_engine() {
  command -v "${CXX:-g++}" >/dev/null || { echo "需要 C++17 编译器 (g++)" >&2; return 1; }
  local so inc lib d
  so="$("$PYTHON" -c 'import lightgbm, os; print(os.path.join(os.path.dirname(lightgbm.__file__), "lib", "lib_lightgbm.so"))')"
  [[ -f "$so" ]] || { echo "未找到 lib_lightgbm.so: $so" >&2; return 1; }
  inc="${PCAP_INCLUDE_DIR:-}"
  if [[ -z "$inc" ]]; then
    for d in /usr/include /usr/include/x86_64-linux-gnu "$("$PYTHON" -c 'import sys; print(sys.prefix)')/include" \
             "${CONDA_PREFIX:-/nonexistent}/include"; do
      [[ -f "$d/pcap/pcap.h" ]] && { inc="$d"; break; }
    done
  fi
  lib="${PCAP_LIBRARY:-}"
  if [[ -z "$lib" ]]; then
    lib="$(ldconfig -p 2>/dev/null | awk '$1 == "libpcap.so.0.8" && !f {print $NF; f=1}' || true)"
    for d in /usr/lib/x86_64-linux-gnu/libpcap.so.0.8 /lib/x86_64-linux-gnu/libpcap.so.0.8; do
      [[ -z "$lib" && -e "$d" ]] && lib="$d"
    done
  fi
  if [[ -z "$inc" || -z "$lib" ]]; then
    echo "需要 libpcap 开发文件 (pcap/pcap.h 与 libpcap.so.0.8), 例如: apt-get install -y libpcap-dev" >&2
    echo "也可用 PCAP_INCLUDE_DIR=/path/include PCAP_LIBRARY=/path/libpcap.so.0.8 指定" >&2
    return 1
  fi
  LGBM_SO="$so" PCAP_INCLUDE_DIR="$inc" PCAP_LIBRARY="$lib" bash engine/build.sh --libpcap
}
should_run build && run_step build build_engine

# ---- 2. pcap → 特征数据集 (应用 configs/engine_config.yaml 的 capture.bpf_filter, 与引擎一致) ----
should_run dataset && run_step dataset "$PYTHON" tools/build_lab_dataset.py \
  --pcap-dir "$DATA" --schema configs/label_schema.yaml --out "$NPZ" --workers "$WORKERS" \
  --engine-config configs/engine_config.yaml

# ---- 3. 训练双层 LightGBM (70/15/15 划分, 方式见 SPLIT_METHOD; 无载荷流剔除) ----
train_models() {
  mkdir -p "$MODEL_DIR"
  "$PYTHON" tools/train_lab_lgbm.py --npz "$NPZ" --out-dir "$MODEL_DIR" \
    --num-leaves 63 --num-boost-round 400 --learning-rate 0.05 --seed 42 --split-method "$SPLIT_METHOD"
  mkdir -p outputs/models/lgbm
  cp "$MODEL_DIR"/lgbm/lgbm_layer_a.txt "$MODEL_DIR"/lgbm/lgbm_layer_b.txt "$MODEL_DIR"/lgbm/ood_knn.bin \
     outputs/models/lgbm/
}
should_run train && run_step train train_models

# ---- 4. 从模型导出可解释规则 (训练集生成候选、验证集检验, 测试集只用于报告) ----
export_rules() {
  local common=(--npz "$NPZ" --schema configs/label_schema.yaml --contract configs/feature_contract.yaml
                --split-dir "$MODEL_DIR" --select cover --out rules/rules.yaml
                --report outputs/reports/rules/report.md --min-precision 0.95 --max-depth 4
                --skip-labels normal,B0_none)
  "$PYTHON" tools/export_lgbm_rules.py --model "$MODEL_DIR"/lgbm/lgbm_layer_a.txt --layer a "${common[@]}"
  "$PYTHON" tools/export_lgbm_rules.py --model "$MODEL_DIR"/lgbm/lgbm_layer_b.txt --layer b --append "${common[@]}"
}
should_run rules && run_step rules export_rules

# ---- 5. 系统级评估: 引擎 (规则+模型) 离线回放 ----
evaluate() {
  local eval_workers=$(( WORKERS / 4 > 0 ? WORKERS / 4 : 1 ))
  local common=(--layer-a "$MODEL_DIR"/lgbm/lgbm_layer_a.txt --layer-b "$MODEL_DIR"/lgbm/lgbm_layer_b.txt
                --ood "$MODEL_DIR"/lgbm/ood_knn.bin --rules rules/rules.yaml --workers "$eval_workers")
  "$PYTHON" tools/evaluate_engine.py --pcap-dir "$DATA" --split "$MODEL_DIR"/split_test.npz \
    --out-dir outputs/reports/engine_eval "${common[@]}"
  if [[ -n "$TEST_DATA" ]]; then
    "$PYTHON" tools/evaluate_engine.py --pcap-dir "$TEST_DATA" \
      --out-dir outputs/reports/engine_eval_testdata "${common[@]}"
  fi
  if [[ -n "$UNKNOWN_DATA" && -d "$UNKNOWN_DATA" ]]; then
    "$PYTHON" tools/evaluate_engine.py --pcap-dir "$UNKNOWN_DATA" --unknown \
      --out-dir outputs/reports/engine_eval_unknown "${common[@]}"
  fi
}
should_run eval && run_step eval evaluate

# ---- 6. 验证: 专家规则逐条验证 + 结构要素/行为特征提取一致率 ----
verify() {
  "$PYTHON" tools/validate_expert_rules.py --pcap-dir "$DATA" --unknown-dir "$UNKNOWN_DATA" \
    --out-dir outputs/reports/expert_rules --workers "$(( WORKERS / 4 > 0 ? WORKERS / 4 : 1 ))"
  "$PYTHON" tools/check_extraction.py --pcap-dir "$DATA" --npz "$NPZ" \
    --out-dir outputs/reports/extraction --workers "$WORKERS"
}
should_run verify && run_step verify verify

# ---- 汇总 ----
echo ""
echo "==================== 汇总 ===================="
"$PYTHON" - "$MODEL_DIR" "$TEST_DATA" <<'EOF'
import json, os, sys
model_dir, test_data = sys.argv[1], sys.argv[2]
def show(title, path, keys):
    if not os.path.exists(path):
        return
    r = json.load(open(path, encoding="utf-8"))
    print(title)
    for layer in ("layer_a", "layer_b"):
        m = r.get(layer) or {}
        if "accuracy" not in m:     # 如数据中该层只有一个类别, 训练脚本跳过该层评估
            print(f"  {layer}: 未评估 ({m.get('reason', '无结果')})")
            continue
        print(f"  {layer}: accuracy={m['accuracy']:.4f}  macro_f1={m['macro_f1']:.4f}")
    for k, label in keys:
        if r.get(k) is not None:
            print(f"  {label}: {r[k]}")
    if r.get("unknown_a") and r.get("unknown_enabled"):
        print(f"  未知类别拒识率: {r['unknown_a']['unknown_rate']}  已接受部分准确率: {r['unknown_a']['accuracy_accepted']}")
show("模型级 (测试集):", os.path.join(model_dir, "reports", "lgbm_test_report.json"), [])
show("系统级 (引擎回放测试集):", "outputs/reports/engine_eval/report.json",
     [("false_positive_rate", "误报率"), ("false_negative_rate", "漏报率")])
if test_data:
    show(f"系统级 ({test_data}):", "outputs/reports/engine_eval_testdata/report.json",
         [("false_positive_rate", "误报率"), ("false_negative_rate", "漏报率"), ("no_payload_flows", "无载荷流(不分类)")])
u = "outputs/reports/engine_eval_unknown/report.json"
if os.path.exists(u):
    print("未知类别测试 (期望判 unknown):")
    for s, v in json.load(open(u, encoding="utf-8"))["unknown_eval"]["by_source"].items():
        print(f"  {s}: {v['n']} 条, 判 unknown {v['unknown']:.1%}, 判 normal {v['normal']:.1%}, 判其他已知类 {v['known']:.1%}")
x = "outputs/reports/extraction/report.json"
if os.path.exists(x):
    o = json.load(open(x, encoding="utf-8"))["overall_elements"]
    print(f"结构要素与行为特征提取一致率: {o['rate']:.4%} ({o['consistent']}/{o['total']})")
e = "outputs/reports/expert_rules/report.json"
if os.path.exists(e):
    print("专家规则 (命中 / 精确率 / normal 命中):")
    for it in json.load(open(e, encoding="utf-8"))["rules"]:
        print(f"  {it['id']}: {it['hits']} / {it.get('precision', '-')} / {it['normal_hits']}")
print("详细报告: outputs/reports/engine_eval/report.md" + ("、outputs/reports/engine_eval_testdata/report.md" if test_data else ""))
EOF
