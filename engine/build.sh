#!/usr/bin/env bash
# engine/build.sh
#
# 零依赖构建脚本 (纯 g++, 不需要 cmake)。
# 适用于开发机 / 目标服务器只要有 g++ 即可。
#
# 用法:
#   ./build.sh                构建 file 模式可用的二进制 (默认, 无外部依赖)
#   ./build.sh --libpcap      额外编译实时抓包 (需 libpcap-dev: pcap.h)
#   ./build.sh --clean        清理产物
#   PCAP_INCLUDE_DIR=/usr/include PCAP_LIBRARY=/path/libpcap.so.0.8 \
#     PCAP_EXPECTED_SONAME=libpcap.so.0.8 ./build.sh --libpcap
#
# 产物: engine/build/traffic-engine
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/src"
INC="$HERE/include"
BUILD="$HERE/build"
OUT="$BUILD/traffic-engine"

USE_LIBPCAP=0
USE_LIGHTGBM=1
USE_AFPACKET=0
for arg in "$@"; do
  case "$arg" in
    --libpcap) USE_LIBPCAP=1 ;;
    --afpacket) USE_AFPACKET=1 ;;
    --no-lightgbm) USE_LIGHTGBM=0 ;;
    --clean) rm -rf "$BUILD"; echo "已清理 $BUILD"; exit 0 ;;
    *) echo "未知参数: $arg"; exit 2 ;;
  esac
done

mkdir -p "$BUILD"

CXX="${CXX:-g++}"
CXXFLAGS="-std=c++17 -O2 -Wall -Wextra -Wno-unused-parameter -I$INC"
LDFLAGS=""
DEFS=""

# libpcap 的头文件和链接库可以分别指定。默认不隐式继承 CONDA_PREFIX：
# Conda 中的 libpcap.so.1 不应在不知情的情况下改变发布包的 SONAME。
# 若确实要使用某个前缀，请显式传入 PCAP_PREFIX=/path。
PCAP_PREFIX="${PCAP_PREFIX:-}"
PCAP_INCLUDE_DIR="${PCAP_INCLUDE_DIR:-}"
PCAP_LIBRARY="${PCAP_LIBRARY:-}"
PCAP_EXPECTED_SONAME="${PCAP_EXPECTED_SONAME:-}"
PCAP_SEARCH_FLAGS=()
if [[ -z "$PCAP_INCLUDE_DIR" && -n "$PCAP_PREFIX" && -f "$PCAP_PREFIX/include/pcap/pcap.h" ]]; then
  PCAP_INCLUDE_DIR="$PCAP_PREFIX/include"
fi
if [[ -n "$PCAP_INCLUDE_DIR" ]]; then
  PCAP_SEARCH_FLAGS+=("-I$PCAP_INCLUDE_DIR")
  CXXFLAGS="${CXXFLAGS} -I$PCAP_INCLUDE_DIR"
fi

# LightGBM 后端 (M2): 默认探测 venv 内 lib_lightgbm.so; --no-lightgbm 可强制关闭。
# 关闭时编译 stub 后端 (model_backend_stub.cpp), 引擎在 rules_only 仍可独立运行。
LGBM_SO="${LGBM_SO:-/data/YBJ/WY/env/TrafficC/lib/python3.12/site-packages/lightgbm/lib/lib_lightgbm.so}"

# 核心源 (不含 legacy)
SOURCES=(
  "$SRC/engine_config.cpp"
  "$SRC/packet_parser.cpp"
  "$SRC/flow_manager.cpp"
  "$SRC/feature_contract.cpp"
  "$SRC/label_schema.cpp"
  "$SRC/rule_engine.cpp"
  "$SRC/ood_detector.cpp"
  "$SRC/proto_probe.cpp"
  "$SRC/behavior_tracker.cpp"
  "$SRC/result_writer.cpp"
  "$SRC/capture_file_pcap.cpp"
  "$SRC/capture_libpcap.cpp"
  "$SRC/capture_afpacket.cpp"
  "$SRC/capture_afpacket_v3.cpp"
  "$SRC/capture_dpdk_stub.cpp"
  "$SRC/capture_factory.cpp"
  "$SRC/main.cpp"
)

if [[ "$USE_LIBPCAP" == "1" ]]; then
  echo "[build] 启用 libpcap 实时抓包"
  DEFS="$DEFS -DHAVE_LIBPCAP"
  if [[ -n "$PCAP_LIBRARY" ]]; then
    [[ -f "$PCAP_LIBRARY" ]] || { echo "[build] 错误: PCAP_LIBRARY 不存在: $PCAP_LIBRARY" >&2; exit 1; }
    LDFLAGS="$LDFLAGS $PCAP_LIBRARY"
  else
    [[ -n "$PCAP_PREFIX" && -d "$PCAP_PREFIX/lib" ]] && LDFLAGS="$LDFLAGS -L$PCAP_PREFIX/lib"
    LDFLAGS="$LDFLAGS -lpcap"
  fi
fi

if [[ "$USE_AFPACKET" == "1" ]]; then
  echo "[build] 启用 AF_PACKET FANOUT 多线程收包"
  DEFS="$DEFS -DHAVE_AFPACKET"
  # AF_PACKET BPF 编译需要 libpcap; 若未单独 --libpcap 则尝试自动链接
  if [[ "$USE_LIBPCAP" == "0" ]] && echo '#include <pcap/pcap.h>' | ${CXX} ${PCAP_SEARCH_FLAGS[*]} -E -x c++ - >/dev/null 2>&1; then
    DEFS="$DEFS -DHAVE_LIBPCAP"
    if [[ -n "$PCAP_LIBRARY" ]]; then
      [[ -f "$PCAP_LIBRARY" ]] || { echo "[build] 错误: PCAP_LIBRARY 不存在: $PCAP_LIBRARY" >&2; exit 1; }
      LDFLAGS="$LDFLAGS $PCAP_LIBRARY"
    else
      [[ -n "$PCAP_PREFIX" && -d "$PCAP_PREFIX/lib" ]] && LDFLAGS="$LDFLAGS -L$PCAP_PREFIX/lib"
      LDFLAGS="$LDFLAGS -lpcap"
    fi
  fi
fi

# 模型后端二选一: LightGBM 真后端 (链 .so) 或 stub (不可用占位)。
if [[ "$USE_LIGHTGBM" == "1" && -f "$LGBM_SO" ]]; then
  echo "[build] 启用 LightGBM 后端: $LGBM_SO"
  SOURCES+=("$SRC/model_backend_lightgbm.cpp")
  LGBM_DIR="$(dirname "$LGBM_SO")"
  # 链接期用开发机 .so 解析符号; 运行期 rpath 可被 LGBM_RPATH 覆盖。
  # 部署打包时设 LGBM_RPATH='$ORIGIN/../lib', 让二进制在目标机找同捆的 .so,
  # 不依赖开发机绝对路径 (见 deploy/package.sh)。
  RPATH="${LGBM_RPATH:-$LGBM_DIR}"
  LDFLAGS="$LDFLAGS -L$LGBM_DIR -l_lightgbm -Wl,-rpath,$RPATH"
else
  [[ "$USE_LIGHTGBM" == "1" ]] && echo "[build] 未找到 $LGBM_SO, 回退 stub 后端"
  echo "[build] 使用 stub 模型后端 (不可用占位)"
  SOURCES+=("$SRC/model_backend_stub.cpp")
fi

echo "[build] 编译器: $($CXX --version | head -1)"
echo "[build] 源文件: ${#SOURCES[@]} 个"
$CXX $CXXFLAGS $DEFS "${SOURCES[@]}" -o "$OUT" $LDFLAGS

# 对发布目标可选地固定 ABI 主版本。该检查只基于 ELF 的 NEEDED/SONAME，
# 不根据 libpcap.so 的文件名或 ldconfig 的模糊匹配作判断。
if [[ -n "$PCAP_EXPECTED_SONAME" ]]; then
  actual_pcap="$(readelf -d "$OUT" | awk -F'[][]' '/NEEDED.*libpcap/ && !found {print $2; found=1}')"
  if [[ "$actual_pcap" != "$PCAP_EXPECTED_SONAME" ]]; then
    echo "[build] 错误: libpcap SONAME 为 '${actual_pcap:-<none>}', 期望 '$PCAP_EXPECTED_SONAME'" >&2
    echo "[build]       请检查 PCAP_LIBRARY/PCAP_PREFIX，避免意外链接到 Conda 库。" >&2
    exit 1
  fi
  echo "[build] libpcap SONAME: $actual_pcap"
fi

echo "[build] 完成 -> $OUT"
"$OUT" --help >/dev/null && echo "[build] 自检 OK (--help 可执行)"
