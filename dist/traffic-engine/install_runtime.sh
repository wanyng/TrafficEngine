#!/usr/bin/env bash
# install_runtime.sh
#
# 在【目标服务器】上执行 (需 root 或 sudo)。
# 把当前部署包安装到 /opt/traffic-engine, 注册 systemd 服务与 logrotate。
# 幂等: 可重复执行以升级 (会覆盖二进制/模型/规则, 保留 logs/)。
#
# 用法:  sudo ./install_runtime.sh [--iface <网卡名>] [--mode <运行模式>]
set -euo pipefail

PREFIX=/opt/traffic-engine
SVC_USER=traffic
IFACE=""
MODE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --iface) IFACE="$2"; shift 2 ;;
    --mode)  MODE="$2";  shift 2 ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "错误: 需 root 运行 (sudo ./install_runtime.sh)"; exit 1; }
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "[install] 源包: $SRC"
echo "[install] 目标: $PREFIX"

# 1. 依赖检查: 目标机需有 libpcap 运行库
if ! ldconfig -p | grep -q "libpcap.so"; then
  echo "[install] 错误: 未检测到 libpcap 运行库。请先安装: apt-get install -y libpcap0.8" >&2
  exit 1
fi

# 2. 创建服务账户 (无登录, 无家目录)
if ! id "$SVC_USER" &>/dev/null; then
  useradd --system --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
  echo "[install] 已创建服务账户: $SVC_USER"
fi

# 3. 安装文件 (保留既有 logs/)
mkdir -p "$PREFIX"/{bin,lib,configs,rules,models/lgbm,logs,docs}
cp -f "$SRC/bin/traffic-engine"      "$PREFIX/bin/"
cp -f "$SRC/lib/"*.so                "$PREFIX/lib/"
cp -f "$SRC/rules/rules.yaml"        "$PREFIX/rules/"
cp -f "$SRC/models/lgbm/"*.txt       "$PREFIX/models/lgbm/"
cp -rf "$SRC/docs/."                 "$PREFIX/docs/" 2>/dev/null || true
# 配置: 首次安装才拷, 已存在则保留 (避免覆盖现场调整); 升级配置用 .new 旁置
for c in engine_config.yaml label_schema.yaml feature_contract.yaml hash_salt; do
  [[ -f "$SRC/configs/$c" ]] || continue
  if [[ -f "$PREFIX/configs/$c" ]]; then
    cp -f "$SRC/configs/$c" "$PREFIX/configs/$c.new"
    echo "[install] 已存在 $c, 新版旁置为 $c.new (请手动比对)"
  else
    cp -f "$SRC/configs/$c" "$PREFIX/configs/$c"
  fi
done

# 4. 可选: 命令行覆盖网卡 / 运行模式 (用 sed 改部署内配置)
if [[ -n "$IFACE" ]]; then
  sed -i -E "s|^( *interface: *).*|\1\"$IFACE\"|" "$PREFIX/configs/engine_config.yaml"
  sed -i -E "s|^( *backend: *\")file(\".*)|\1libpcap\2|" "$PREFIX/configs/engine_config.yaml"
  echo "[install] 已设置抓包网卡=$IFACE, backend=libpcap"
fi
if [[ -n "$MODE" ]]; then
  sed -i -E "s|^( *mode: *).*|\1\"$MODE\"|" "$PREFIX/configs/engine_config.yaml"
  echo "[install] 已设置运行模式=$MODE"
fi

# 5. 权限
chown -R "$SVC_USER:$SVC_USER" "$PREFIX"
chmod +x "$PREFIX/bin/traffic-engine"

# 6. systemd + logrotate
cp -f "$SRC/traffic-engine.service" /etc/systemd/system/
cp -f "$SRC/logrotate_traffic_engine.conf" /etc/logrotate.d/traffic-engine
systemctl daemon-reload
echo "[install] 已注册 systemd 服务与 logrotate。"

echo ""
echo "[install] 完成。后续操作:"
echo "  1. 确认网卡:    ip link            # 找到镜像流量网卡名"
echo "  2. 设网卡(若未设): sudo sed -i 's/interface:.*/interface: \"<网卡>\"/' $PREFIX/configs/engine_config.yaml"
echo "                    并把 backend 改为 libpcap"
echo "  3. 启动:        sudo systemctl enable --now traffic-engine"
echo "  4. 看状态:      systemctl status traffic-engine"
echo "  5. 看日志:      journalctl -u traffic-engine -f"
echo "                 tail -f $PREFIX/logs/detection_result.jsonl"
