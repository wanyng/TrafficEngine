#!/usr/bin/env bash
# deploy/package.sh
#
# 在开发机构建一个自包含的部署包, 可整体拷到目标服务器。
# 关键: 用 $ORIGIN/../lib 作 rpath, 把 lib_lightgbm.so 同捆进 lib/,
#       目标机无需安装 Python/LightGBM, 二进制自动找到同捆 .so。
# 当前发布目标为 Ubuntu 22.04，libpcap 使用系统 SONAME libpcap.so.0.8。
# 不隐式使用当前 Conda 的 libpcap.so.1；若目标平台改变，应分别构建验收。
#
# 用法: deploy/package.sh [输出目录, 默认 dist/traffic-engine]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # 项目根
OUT="${1:-$HERE/dist/traffic-engine}"

# lib_lightgbm.so 定位优先级:
#   1) 环境变量 LGBM_SO 显式指定 (最高优先)
#   2) 开发机默认 venv 路径
#   3) 自动探测: 脚本同级 / 项目根 / 解压目录常见位置
# 目标机上把 .so 随源码一起解压后, 无需再手动 LGBM_SO= 即可命中第 3 类。
_default_lgbm="/data/YBJ/WY/env/TrafficC/lib/python3.12/site-packages/lightgbm/lib/lib_lightgbm.so"
if [[ -n "${LGBM_SO:-}" && -f "$LGBM_SO" ]]; then
  :                                       # 用户已显式指定且存在
elif [[ -f "$_default_lgbm" ]]; then
  LGBM_SO="$_default_lgbm"                 # 开发机默认路径
else
  # 自动探测常见位置 (深度受限, 取第一个命中)
  LGBM_SO=""
  for d in "$HERE" "$HERE/.." "$HERE/lib" "$HERE/deploy" "/tmp"; do
    found="$(find "$d" -maxdepth 3 -name lib_lightgbm.so -type f 2>/dev/null | head -1)"
    [[ -n "$found" ]] && { LGBM_SO="$found"; break; }
  done
fi

echo "[pkg] 项目根: $HERE"
echo "[pkg] 输出包: $OUT"
if [[ -z "$LGBM_SO" || ! -f "$LGBM_SO" ]]; then
  echo "[pkg] 错误: 找不到 lib_lightgbm.so"
  echo "[pkg]   已尝试: 环境变量 LGBM_SO / 默认 venv 路径 / 自动探测 ($HERE 等)"
  echo "[pkg]   解决: 把 lib_lightgbm.so 放到项目目录下, 或运行时指定 LGBM_SO=/路径 bash deploy/package.sh"
  exit 1
fi
echo "[pkg] 使用 lib_lightgbm.so: $LGBM_SO"

# 1. 构建引擎: libpcap(实时抓包) + lightgbm + $ORIGIN rpath
echo "[pkg] 构建引擎 (lightgbm, rpath=\$ORIGIN/../lib)..."
# libpcap 后端和 AF_PACKET 的配置 BPF 编译需要 libpcap 开发文件。
# AF_PACKET 收包本身只需 Linux 内核头；部署机动态库不能补上未编译的功能。
PCAP_FLAG=""
AFPACKET_FLAG=""
PKG_MODE="file 离线回放"
# 默认使用开发机系统的 libpcap.so.0.8。PCAP_MODE=prefix 可显式选择
# 自定义前缀，但发布前仍会由 build.sh 校验实际 ELF SONAME。
PCAP_MODE="${PCAP_MODE:-system}"
PCAP_EXPECTED_SONAME="${PCAP_EXPECTED_SONAME:-libpcap.so.0.8}"
PCAP_PREFIX="${PCAP_PREFIX:-}"
PCAP_INCLUDE_DIR="${PCAP_INCLUDE_DIR:-}"
PCAP_LIBRARY="${PCAP_LIBRARY:-}"
if [[ "$PCAP_MODE" == "system" ]]; then
  if [[ -z "$PCAP_LIBRARY" ]]; then
    # 不要在 awk 中使用 exit：在启用 pipefail 时，可能令 ldconfig 因
    # SIGPIPE 退出，进而使 set -e 把整个打包流程误判为失败。
    if command -v ldconfig >/dev/null 2>&1; then
      PCAP_LIBRARY="$(ldconfig -p 2>/dev/null | awk '$1 == "libpcap.so.0.8" && !found {print $NF; found=1}' || true)"
    fi
    if [[ -z "$PCAP_LIBRARY" ]]; then
      for candidate in /usr/lib/x86_64-linux-gnu/libpcap.so.0.8 /lib/x86_64-linux-gnu/libpcap.so.0.8; do
        [[ -e "$candidate" ]] && { PCAP_LIBRARY="$candidate"; break; }
      done
    fi
  fi
  if [[ -z "$PCAP_LIBRARY" || ! -e "$PCAP_LIBRARY" ]]; then
    echo "[pkg] 错误: 未找到系统 libpcap.so.0.8。" >&2
    echo "[pkg]       可用 PCAP_LIBRARY=/path/to/libpcap.so.0.8 显式指定。" >&2
    exit 1
  fi
  # 允许在无 root 权限、只有运行库的开发机上使用已有 Conda 头文件；
  # 头文件只参与编译，最终链接库仍由 PCAP_LIBRARY 明确指定为系统库。
  if [[ -z "$PCAP_INCLUDE_DIR" ]]; then
    for d in /usr/include /usr/include/x86_64-linux-gnu \
             "${CONDA_PREFIX:-}/include"; do
      [[ -f "$d/pcap/pcap.h" ]] && { PCAP_INCLUDE_DIR="$d"; break; }
    done
  fi
  # 当 LGBM_SO 来自一个独立 Conda 环境、但当前 shell 的 CONDA_PREFIX
  # 指向 base 环境时，沿 LGBM_SO 的父目录向上探测同一环境的头文件。
  if [[ -z "$PCAP_INCLUDE_DIR" ]]; then
    _pcap_probe_dir="$(dirname "$LGBM_SO")"
    for _ in 1 2 3 4 5 6 7 8; do
      [[ -f "$_pcap_probe_dir/include/pcap/pcap.h" ]] && {
        PCAP_INCLUDE_DIR="$_pcap_probe_dir/include"
        break
      }
      _next="$(dirname "$_pcap_probe_dir")"
      [[ "$_next" == "$_pcap_probe_dir" ]] && break
      _pcap_probe_dir="$_next"
    done
  fi
else
  [[ -n "$PCAP_PREFIX" ]] || PCAP_PREFIX="${CONDA_PREFIX:-}"
  [[ -n "$PCAP_INCLUDE_DIR" ]] || PCAP_INCLUDE_DIR="$PCAP_PREFIX/include"
fi
PCAP_CPPFLAGS=()
if [[ -n "$PCAP_INCLUDE_DIR" && -f "$PCAP_INCLUDE_DIR/pcap/pcap.h" ]]; then
  PCAP_CPPFLAGS+=("-I$PCAP_INCLUDE_DIR")
fi
if echo '#include <pcap/pcap.h>' | "${CXX:-g++}" "${PCAP_CPPFLAGS[@]}" -E -x c++ - >/dev/null 2>&1; then
  PCAP_FLAG="--libpcap"
  PKG_MODE="libpcap 实时抓包 + file 模式"
else
  echo "[pkg] 警告: 打包机未找到 pcap/pcap.h (libpcap-dev)，本包不编入 libpcap 后端。"
  echo "[pkg]       如需实时抓包/BPF，请提供 PCAP_INCLUDE_DIR 或安装开发头文件后重新打包。"
fi
# Linux 下默认启用 AF_PACKET 多线程收包 (无外部依赖, 仅需 Linux 内核头)
if echo '#include <linux/if_packet.h>' | "${CXX:-g++}" -E - >/dev/null 2>&1; then
  AFPACKET_FLAG="--afpacket"
  PKG_MODE="$PKG_MODE + AF_PACKET FANOUT 实时抓包"
  if [[ -z "$PCAP_FLAG" ]]; then
    echo "[pkg] 警告: AF_PACKET V3 可实时收包，但本包不会应用 capture.bpf_filter 配置。"
    echo "[pkg]       若需保持配置的过滤行为，请安装 libpcap-dev 后重新打包。"
  fi
fi
LGBM_DIR="$(dirname "$LGBM_SO")"
# 二进制 rpath 设为 $ORIGIN/../lib (供部署), 但开发机此路径无 .so;
# 给 build.sh 的 --help 自检喂 LD_LIBRARY_PATH 兜底, 使自检能加载 .so。
_PKG_LD_LIBRARY_PATH="$LGBM_DIR"
[[ "$PCAP_MODE" != "system" && -n "$PCAP_PREFIX" && -d "$PCAP_PREFIX/lib" ]] && _PKG_LD_LIBRARY_PATH="$PCAP_PREFIX/lib:$_PKG_LD_LIBRARY_PATH"
PCAP_EXPECTED_FOR_BUILD=""
[[ "$PCAP_FLAG" == "--libpcap" ]] && PCAP_EXPECTED_FOR_BUILD="$PCAP_EXPECTED_SONAME"
_build_stderr="$(mktemp)"
if ! LD_LIBRARY_PATH="$_PKG_LD_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  PCAP_PREFIX="$PCAP_PREFIX" PCAP_INCLUDE_DIR="$PCAP_INCLUDE_DIR" PCAP_LIBRARY="$PCAP_LIBRARY" \
  PCAP_EXPECTED_SONAME="$PCAP_EXPECTED_FOR_BUILD" \
  LGBM_SO="$LGBM_SO" LGBM_RPATH='$ORIGIN/../lib' bash "$HERE/engine/build.sh" $PCAP_FLAG $AFPACKET_FLAG \
  >/dev/null 2>"$_build_stderr"; then
  echo "[pkg] 错误: 引擎构建失败，完整错误输出如下:" >&2
  cat "$_build_stderr" >&2
  rm -f "$_build_stderr"
  exit 1
fi
grep -vF 'libtinfo.so.6: no version information available' "$_build_stderr" >&2 || true
rm -f "$_build_stderr"
test -x "$HERE/engine/build/traffic-engine"
echo "[pkg] 抓包能力: $PKG_MODE"

BUILD_BIN="$HERE/engine/build/traffic-engine"
PCAP_NEEDED="$(readelf -d "$BUILD_BIN" | awk -F'[][]' '/NEEDED.*libpcap/ && !found {print $2; found=1}')"
if [[ "$PCAP_FLAG" == "--libpcap" && "$PCAP_NEEDED" != "$PCAP_EXPECTED_SONAME" ]]; then
  echo "[pkg] 错误: 最终二进制依赖 '$PCAP_NEEDED'，期望 '$PCAP_EXPECTED_SONAME'。" >&2
  echo "[pkg]       请检查 PCAP_LIBRARY 是否指向目标平台的系统库。" >&2
  exit 1
fi

# 2. 组装目录结构
rm -rf "$OUT"
mkdir -p "$OUT"/{bin,lib,configs,rules,models/lgbm,logs}

cp "$HERE/engine/build/traffic-engine"        "$OUT/bin/"
cp "$LGBM_SO"                                  "$OUT/lib/"

# 打包用的二进制 rpath 是 $ORIGIN/../lib, 只在部署包内可用; 立即重建开发机
# 正常二进制 (rpath 指回 venv), 否则原地 engine/build/traffic-engine 会因找不到
# .so 而无法运行 (rc=127)。编译选项与打包时相同: 缺 libpcap 时离线回放会因
# capture.offline_bpf 拒绝启动。
PCAP_PREFIX="$PCAP_PREFIX" PCAP_INCLUDE_DIR="$PCAP_INCLUDE_DIR" PCAP_LIBRARY="$PCAP_LIBRARY" \
  PCAP_EXPECTED_SONAME="$PCAP_EXPECTED_FOR_BUILD" LGBM_SO="$LGBM_SO" \
  bash "$HERE/engine/build.sh" $PCAP_FLAG $AFPACKET_FLAG >/dev/null 2>&1

cp "$HERE/configs/engine_config.yaml"          "$OUT/configs/"
cp "$HERE/configs/label_schema.yaml"           "$OUT/configs/"
cp "$HERE/configs/feature_contract.yaml"       "$OUT/configs/"
[[ -f "$HERE/configs/hash_salt" ]] && cp "$HERE/configs/hash_salt" "$OUT/configs/" || true
cp "$HERE/rules/rules.yaml"                    "$OUT/rules/"
cp "$HERE/rules/expert_rules.yaml"             "$OUT/rules/"
cp "$HERE/outputs/models/lgbm/lgbm_layer_a.txt" "$OUT/models/lgbm/"
cp "$HERE/outputs/models/lgbm/lgbm_layer_b.txt" "$OUT/models/lgbm/"
cp "$HERE/outputs/models/lgbm/ood_knn.bin" "$OUT/models/lgbm/"
cp "$HERE/deploy/traffic-engine.service"       "$OUT/"
cp "$HERE/deploy/logrotate_traffic_engine.conf" "$OUT/"
cp "$HERE/deploy/install_runtime.sh"           "$OUT/"
cp "$HERE/deploy/uninstall.sh"                 "$OUT/"
cp "$HERE/tools/check_jsonl.py"                "$OUT/"
chmod +x "$OUT/install_runtime.sh" "$OUT/uninstall.sh" "$OUT/check_jsonl.py"
mkdir -p "$OUT/docs"
for f in 部署说明 日志字段说明; do  # 优先交付的 Word 版, 否则用 Markdown 版
  if [[ -f "$HERE/docs/$f.docx" ]]; then cp "$HERE/docs/$f.docx" "$OUT/docs/"; else cp "$HERE/docs/$f.md" "$OUT/docs/"; fi
done

# 3. 写一份部署内配置 (路径改为部署约定的相对/绝对路径)
#    引擎以 WorkingDirectory=/opt/traffic-engine 运行, 故配置内用相对路径即可。
python3 - "$OUT/configs/engine_config.yaml" <<'PY' 2>/dev/null || true
import sys, re
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
# 模型/规则/schema 路径改为部署内相对路径
s = s.replace("outputs/models/lgbm/", "models/lgbm/")
open(p, "w", encoding="utf-8").write(s)
PY

echo "[pkg] 验证 rpath:"
readelf -d "$OUT/bin/traffic-engine" | grep -E "RUNPATH|RPATH" || true
for elf in "$OUT/bin/traffic-engine" "$OUT/lib/lib_lightgbm.so"; do
  [[ -f "$elf" ]] || continue
  # 清空继承的环境变量，避免开发机 Conda 的 LD_LIBRARY_PATH 掩盖缺失依赖。
  _ldd_output="$(env -i PATH=/usr/bin:/bin LD_LIBRARY_PATH="$OUT/lib" ldd "$elf" 2>&1)"
  if grep -q 'not found' <<<"$_ldd_output"; then
    echo "[pkg] 错误: $elf 存在未满足的动态库依赖。" >&2
    echo "$_ldd_output" >&2
    exit 1
  fi
done

# 4. 打包可解释性面板 (view)
VIEW_SRC="$HERE/view"
if [[ -d "$VIEW_SRC" && -f "$VIEW_SRC/app.py" ]]; then
  echo "[pkg] 打包可解释性面板 (view)..."
  VIEW_OUT="$OUT/view"
  mkdir -p "$VIEW_OUT"
  cp "$VIEW_SRC/app.py"                           "$VIEW_OUT/"
  cp "$VIEW_SRC/pyproject.toml"                   "$VIEW_OUT/"
  cp "$VIEW_SRC/start.sh"                         "$VIEW_OUT/"
  cp "$VIEW_SRC/flowstats_semantic_mappings.yaml"  "$VIEW_OUT/"
  cp -r "$VIEW_SRC/app_core"                      "$VIEW_OUT/"
  find "$VIEW_OUT" -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
  chmod +x "$VIEW_OUT/start.sh"
  # 生成部署专用 config.yaml (路径指向引擎目录)
  cat > "$VIEW_OUT/config.yaml" <<'YAML'
llm:
  base_url: https://api.deepseek.com
  model: deepseek-v4-flash
  api_key: ""
  timeout: 60

data:
  explain_jsonl: /opt/traffic-engine/logs/explain.jsonl

paths:
  feature_contract_path: /opt/traffic-engine/configs/feature_contract.yaml
  semantic_mapping_path: flowstats_semantic_mappings.yaml
  layer_a_model_path: /opt/traffic-engine/models/lgbm/lgbm_layer_a.txt
  layer_b_model_path: /opt/traffic-engine/models/lgbm/lgbm_layer_b.txt
YAML
  echo "[pkg] view 面板已打包到 $VIEW_OUT"
else
  echo "[pkg] 跳过 view (目录 $VIEW_SRC 不存在)"
fi

# 5. 拷贝 service 文件
cp "$HERE/deploy/traffic-view.service" "$OUT/" 2>/dev/null || true

# 6. 拷贝性能测试脚本
if [[ -f "$HERE/tests/monitor_throughput.sh" ]]; then
  cp "$HERE/tests/monitor_throughput.sh" "$OUT/perf_test.sh"
  chmod +x "$OUT/perf_test.sh"
fi
if [[ -f "$HERE/tests/collect_nic_rx_diagnostics.sh" ]]; then
  cp "$HERE/tests/collect_nic_rx_diagnostics.sh" "$OUT/nic_rx_diagnostics.sh"
  chmod +x "$OUT/nic_rx_diagnostics.sh"
fi

# 7. 版本信息: 安装脚本会打印新包与已装版本, 便于确认目标机装的是哪个包
short_sha() { sha256sum "$1" | cut -c1-16; }
{
  echo "version: ${PKG_VERSION:-$(date +%Y.%m)}  built: $(date '+%Y-%m-%d %H:%M')"
  echo "layer_a: $(awk '/^layer_a:/{a=1} /^layer_b:/{a=0} a && /num_classes:/{print $2; exit}' "$OUT/configs/label_schema.yaml") 类" \
       " rules: $(grep -c '^ *- *id:' "$OUT/rules/rules.yaml" || true) 条" \
       " expert_rules: $(grep -c '^ *- *id:' "$OUT/rules/expert_rules.yaml" || true) 条"
  echo "sha256: engine=$(short_sha "$OUT/bin/traffic-engine") model_a=$(short_sha "$OUT/models/lgbm/lgbm_layer_a.txt")" \
       "ood=$(short_sha "$OUT/models/lgbm/ood_knn.bin")"
} > "$OUT/VERSION"
cat "$OUT/VERSION"

echo "[pkg] 完成。包大小: $(du -sh "$OUT" | cut -f1)"
