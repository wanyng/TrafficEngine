#!/usr/bin/env bash
# deploy/uninstall.sh
#
# 在目标服务器上卸载 traffic-engine: 停止服务、删除安装目录、移除 systemd 配置。
# 用法: sudo bash uninstall.sh [--keep-logs]
set -euo pipefail

PREFIX=/opt/traffic-engine
SVC_USER=traffic
SVC_NAME=traffic-engine
KEEP_LOGS=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-logs) KEEP_LOGS=1; shift ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "错误: 需 root 运行 (sudo bash uninstall.sh)"; exit 1; }

echo "[uninstall] 目标: $PREFIX"

# 1. 停止并禁用 systemd 服务
for svc in traffic-engine traffic-view; do
  if systemctl is-active --quiet "$svc" 2>/dev/null; then
    echo "[uninstall] 停止服务 $svc..."
    systemctl stop "$svc"
  fi
  if systemctl is-enabled --quiet "$svc" 2>/dev/null; then
    systemctl disable "$svc"
  fi
  rm -f "/etc/systemd/system/${svc}.service"
done

# 停止并移除 logrotate 定时器
if systemctl is-active --quiet traffic-engine-logrotate.timer 2>/dev/null; then
  systemctl stop traffic-engine-logrotate.timer
fi
systemctl disable traffic-engine-logrotate.timer 2>/dev/null || true
rm -f /etc/systemd/system/traffic-engine-logrotate.timer
rm -f /etc/systemd/system/traffic-engine-logrotate.service

systemctl daemon-reload 2>/dev/null || true
echo "[uninstall] systemd 服务和定时器已移除"

# 2. 移除 logrotate 配置
rm -f "/etc/logrotate.d/traffic-engine"

# 3. 删除安装目录
if [[ -d "$PREFIX" ]]; then
  if [[ "$KEEP_LOGS" == "1" ]]; then
    echo "[uninstall] 保留日志目录 $PREFIX/logs/"
    find "$PREFIX" -mindepth 1 -maxdepth 1 -not -name logs -exec rm -rf {} +
  else
    rm -rf "$PREFIX"
  fi
  echo "[uninstall] 已删除 $PREFIX"
fi

# 4. 删除服务账户 (可选, 保守起见保留)
if id "$SVC_USER" &>/dev/null; then
  userdel "$SVC_USER" 2>/dev/null || true
  echo "[uninstall] 已删除服务账户 $SVC_USER"
fi

echo "[uninstall] 卸载完成"
