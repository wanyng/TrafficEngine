#!/usr/bin/env bash
# 交付包入口 (交付包中名为 run.sh): 自动导入镜像, 以卷挂载方式运行容器。
# 每个子命令等价于 README 第 9 节的 docker run 命令; 结果写到 results/ (可用 RESULTS=目录 指定)。
#
#   bash run.sh reproduce [数据目录]       复现全部结果: 数据目录内含 datasets/ 与 unknown_eval/ (默认 ./data)
#   bash run.sh evaluate <已标注 pcap 目录>  用交付模型评估 (目录约定见 README 第 2 节)
#   bash run.sh train <已标注 pcap 目录>     用该目录数据重新训练、导出规则并评估
#   bash run.sh detect <pcap 文件>          检测单个 pcap, 输出逐流结论 JSONL
#   bash run.sh shell                      进入容器命令行
#
# 环境变量: WORKERS (并行度, 默认 min(32, CPU 核数)), DOCKER_OPTS (追加的 docker run 参数, 如 "--cpus 16")
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="traffic-classification:2026.11"
IMAGE_TAR="$HERE/traffic-classification_2026.11.tar.gz"
RESULTS="${RESULTS:-$HERE/results}"
APP=/opt/TrafficClassification

die() { echo "[run.sh] $*" >&2; exit 1; }
usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
absdir() { [[ -d "$1" ]] || die "目录不存在: $1"; (cd "$1" && pwd); }

command -v docker >/dev/null || die "需要先安装 Docker"
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  [[ -f "$IMAGE_TAR" ]] || die "未找到镜像 $IMAGE, 也没有镜像文件 $IMAGE_TAR"
  echo "[run.sh] 导入镜像 $IMAGE_TAR ..."
  gunzip -c "$IMAGE_TAR" | docker load
fi

mkdir -p "$RESULTS"
RESULTS="$(absdir "$RESULTS")"
# 以调用者身份运行, 结果文件归调用者所有; 容器不需要网络与特权
run() {
  # shellcheck disable=SC2086
  docker run --rm --network none -u "$(id -u):$(id -g)" ${WORKERS:+-e WORKERS="$WORKERS"} ${DOCKER_OPTS:-} "$@"
}

cmd="${1:-}"; shift || true
case "$cmd" in
  reproduce)
    data="$(absdir "${1:-$HERE/data}")"
    [[ -d "$data/datasets" ]] || die "$data 下没有 datasets/ (已标注数据)"
    mkdir -p "$RESULTS/reports" "$RESULTS/run_logs"
    run -v "$data:$APP/datasets:ro" -v "$RESULTS/reports:$APP/outputs/reports" \
        -v "$RESULTS/run_logs:$APP/outputs/run_logs" "$IMAGE" ./run_all.sh
    echo "[run.sh] 报告: $RESULTS/reports (系统级评估 engine_eval/report.md), 日志: $RESULTS/run_logs" ;;
  evaluate)
    [[ $# -ge 1 ]] || usage 2
    test_dir="$(absdir "$1")"
    mkdir -p "$RESULTS/reports"
    run -v "$test_dir:/data/test:ro" -v "$RESULTS/reports:$APP/outputs/reports" "$IMAGE" \
        python3 tools/evaluate_engine.py --pcap-dir /data/test --out-dir outputs/reports/engine_eval_new
    echo "[run.sh] 报告: $RESULTS/reports/engine_eval_new/report.md" ;;
  train)
    [[ $# -ge 1 ]] || usage 2
    train_dir="$(absdir "$1")"
    mkdir -p "$RESULTS/reports" "$RESULTS/run_logs" "$RESULTS/models"
    run -v "$train_dir:/data/train:ro" -v "$RESULTS/reports:$APP/outputs/reports" \
        -v "$RESULTS/run_logs:$APP/outputs/run_logs" -v "$RESULTS/models:$APP/outputs/models" \
        "$IMAGE" ./run_all.sh --data /data/train
    echo "[run.sh] 报告: $RESULTS/reports, 模型: $RESULTS/models" ;;
  detect)
    [[ $# -ge 1 && -f "$1" ]] || die "用法: bash run.sh detect <pcap 文件>"
    in_dir="$(absdir "$(dirname "$1")")"; name="$(basename "$1")"
    out="$RESULTS/detect/${name%.*}"; mkdir -p "$out"
    run -v "$in_dir:/data/in:ro" -v "$out:$APP/logs" "$IMAGE" \
        ./engine/build/traffic-engine --config configs/engine_config.yaml --pcap "/data/in/$name"
    echo "[run.sh] 逐流结论: $out/detection_result.jsonl (字段见 docs/日志字段说明.docx), 解释: $out/explain.jsonl" ;;
  shell)
    docker run --rm -it --network none ${DOCKER_OPTS:-} "$IMAGE" bash ;;
  -h|--help|"") usage 0 ;;
  *) usage 2 ;;
esac
