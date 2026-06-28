#!/usr/bin/env bash
# deploy/package.sh
#
# 在开发机构建一个自包含的部署包, 可整体拷到目标服务器。
# 关键: 用 $ORIGIN/../lib 作 rpath, 把 lib_lightgbm.so 同捆进 lib/,
#       目标机无需安装 Python/LightGBM, 二进制自动找到同捆 .so。
# libpcap 用目标机系统库 (目标机已确认有 libpcap.so.1)。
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
# 实时抓包需要 pcap.h (libpcap-dev)。有则编译 libpcap 实时抓包版, 无则退化为
# 仅 file 模式包 (可离线回放, 但目标机无法实时抓包) 并告警。
PCAP_FLAG=""
PKG_MODE="file 模式 (仅离线回放)"
if echo '#include <pcap.h>' | "${CXX:-g++}" -E - >/dev/null 2>&1; then
  PCAP_FLAG="--libpcap"
  PKG_MODE="libpcap 实时抓包 + file 模式"
else
  echo "[pkg] 警告: 未找到 pcap.h (libpcap-dev), 本包仅支持 file 模式回放,"
  echo "[pkg]       目标机无法实时抓包。如需实时抓包, 在装了 libpcap-dev 的机器上打包。"
fi
LGBM_DIR="$(dirname "$LGBM_SO")"
# 二进制 rpath 设为 $ORIGIN/../lib (供部署), 但开发机此路径无 .so;
# 给 build.sh 的 --help 自检喂 LD_LIBRARY_PATH 兜底, 使自检能加载 .so。
LD_LIBRARY_PATH="$LGBM_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  LGBM_RPATH='$ORIGIN/../lib' bash "$HERE/engine/build.sh" $PCAP_FLAG >/dev/null
test -x "$HERE/engine/build/traffic-engine"
echo "[pkg] 抓包能力: $PKG_MODE"

# 2. 组装目录结构
rm -rf "$OUT"
mkdir -p "$OUT"/{bin,lib,configs,rules,models/lgbm,logs,docs}

cp "$HERE/engine/build/traffic-engine"        "$OUT/bin/"
cp "$LGBM_SO"                                  "$OUT/lib/"

# 打包用的二进制 rpath 是 $ORIGIN/../lib, 只在部署包内可用; 立即重建开发机
# 正常二进制 (rpath 指回 venv), 否则原地 engine/build/traffic-engine 会因找不到
# .so 而无法运行 (rc=127)。
bash "$HERE/engine/build.sh" >/dev/null

cp "$HERE/configs/engine_config.yaml"          "$OUT/configs/"
cp "$HERE/configs/label_schema.yaml"           "$OUT/configs/"
cp "$HERE/configs/feature_contract.yaml"       "$OUT/configs/"
[[ -f "$HERE/configs/hash_salt" ]] && cp "$HERE/configs/hash_salt" "$OUT/configs/" || true
cp "$HERE/rules/rules.yaml"                    "$OUT/rules/"
cp "$HERE/outputs/models/lgbm/lgbm_layer_a.txt" "$OUT/models/lgbm/"
cp "$HERE/outputs/models/lgbm/lgbm_layer_b.txt" "$OUT/models/lgbm/"
cp "$HERE/deploy/traffic-engine.service"       "$OUT/"
cp "$HERE/deploy/logrotate_traffic_engine.conf" "$OUT/"
cp "$HERE/deploy/install_runtime.sh"           "$OUT/"
chmod +x "$OUT/install_runtime.sh"
for d in 部署说明 日志字段说明 测试记录模板; do
  [[ -f "$HERE/docs/$d.md" ]] && cp "$HERE/docs/$d.md" "$OUT/docs/" || true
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
echo "[pkg] 完成。包大小: $(du -sh "$OUT" | cut -f1)"
