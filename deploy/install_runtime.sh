#!/usr/bin/env bash
# install_runtime.sh
#
# 在【目标服务器】上执行 (需 root 或 sudo)。
# 把当前部署包安装到 /opt/traffic-engine, 注册 systemd 服务与 logrotate。
# 幂等: 可重复执行以升级 (覆盖二进制/模型/规则/配置, 保留 logs/ 和 hash_salt)。
#
# 用法:  sudo ./install_runtime.sh [--iface <网卡名>] [--mode <运行模式>] [--backend <后端>]
set -euo pipefail

PREFIX=/opt/traffic-engine
SVC_USER=traffic
IFACE=""
MODE=""
BACKEND=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --iface)   IFACE="$2";   shift 2 ;;
    --mode)    MODE="$2";    shift 2 ;;
    --backend) BACKEND="$2"; shift 2 ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "错误: 需 root 运行 (sudo ./install_runtime.sh)"; exit 1; }
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "[install] 源包: $SRC"
echo "[install] 目标: $PREFIX"
[[ -f "$SRC/VERSION" ]] && sed 's/^/[install] 新包 /' "$SRC/VERSION"
[[ -f "$PREFIX/VERSION" ]] && sed 's/^/[install] 已装 /' "$PREFIX/VERSION"

# 读取配置 capture 段的某个键 (去掉引号与行尾注释)
cap_value() {
  awk -v k="$2" '/^capture:/{c=1; next} /^[^ #]/{c=0}
    c && $1 == k":" {v=$2; gsub(/"/, "", v); print v; exit}' "$1" 2>/dev/null || true
}

# 0. 收包设置。安装会用包内配置覆盖 engine_config.yaml, 包内默认 backend=file
#    (离线回放, 作为服务会立即退出)。命令行未指定时沿用已安装配置的网卡与后端。
OLD_CFG="$PREFIX/configs/engine_config.yaml"
if [[ -z "$IFACE" && -z "$BACKEND" && -f "$OLD_CFG" ]]; then
  old_backend="$(cap_value "$OLD_CFG" backend)"
  old_iface="$(cap_value "$OLD_CFG" interface)"
  if [[ -n "$old_backend" && "$old_backend" != "file" ]]; then
    BACKEND="$old_backend"
    IFACE="$old_iface"
    echo "[install] 未指定 --iface, 沿用已安装配置: backend=$BACKEND interface=$IFACE"
  fi
fi
FINAL_BACKEND="${BACKEND:-$(cap_value "$SRC/configs/engine_config.yaml" backend)}"
[[ -n "$IFACE" && -z "$BACKEND" ]] && FINAL_BACKEND="afpacket"
if [[ "$FINAL_BACKEND" == "file" || -z "$FINAL_BACKEND" ]]; then
  echo "[install] 错误: 收包后端为 file (离线回放), 作为服务启动会立即退出。" >&2
  echo "[install]       请指定镜像网卡: sudo ./install_runtime.sh --iface <网卡名>" >&2
  echo "[install]       (未做任何改动, 正在运行的旧服务不受影响)" >&2
  exit 2
fi
if [[ -n "$IFACE" && ! -d "/sys/class/net/$IFACE" ]]; then
  echo "[install] 错误: 网卡 $IFACE 不存在 (可用: $(ls /sys/class/net | tr '\n' ' '))" >&2
  exit 2
fi

# 1. 确定最终后端并检查二进制的精确动态依赖。
# 不能只用 ldconfig 模糊匹配 libpcap.so；例如目标机可能只有
# libpcap.so.0.8，而新二进制实际需要 libpcap.so.1。
if [[ -n "$IFACE" && -z "$BACKEND" ]]; then
  BACKEND="afpacket"
fi

MISSING_DEPS=""
if [[ -x "$SRC/bin/traffic-engine" ]]; then
  MISSING_DEPS="$(ldd "$SRC/bin/traffic-engine" 2>&1 | awk '/not found/{print}')"
fi
if [[ -n "$MISSING_DEPS" ]]; then
  echo "[install] 错误: 部署包存在未满足的动态库依赖:" >&2
  echo "$MISSING_DEPS" >&2
  echo "[install] 请安装与 NEEDED 中 SONAME 完全匹配的运行库，或重新打包为无该依赖的版本。" >&2
  exit 1
fi

# AF_PACKET 收包本身不依赖 libpcap，但配置 BPF 的编译需要目标机提供
# libpcap 运行库。安装阶段明确告知降级行为，避免把成功收包误认为过滤已生效。
if [[ "$BACKEND" == "afpacket" ]]; then
  PCAP_RUNTIME=0
  if command -v ldconfig >/dev/null 2>&1 && ldconfig -p 2>/dev/null | grep -qE 'libpcap\.so(\.|$)'; then
    PCAP_RUNTIME=1
  fi
  if [[ "$PCAP_RUNTIME" == "0" ]]; then
    echo "[install] 警告: 本机没有 libpcap 环境，libpcap 模式无法启用。" >&2
    echo "[install]        AF_PACKET V3 可实时收包，但本包不会应用 capture.bpf_filter 配置。" >&2
    echo "[install]        如需 BPF 过滤，请安装 libpcap 运行库后重新安装/启动。" >&2
  fi
fi

# 2. 停止旧服务 (避免 Text file busy)
if systemctl is-active --quiet traffic-engine 2>/dev/null; then
  systemctl stop traffic-engine
  echo "[install] 已停止旧服务"
fi

# 2.5 备份旧版本 (便于回滚)
if [[ -f "$PREFIX/bin/traffic-engine" ]]; then
  BACKUP_DIR="$PREFIX/.backup_$(date +%Y%m%d_%H%M%S)"
  mkdir -p "$BACKUP_DIR"
  cp -a "$PREFIX/bin" "$BACKUP_DIR/" 2>/dev/null || true
  cp -a "$PREFIX/lib" "$BACKUP_DIR/" 2>/dev/null || true
  cp -a "$PREFIX/configs" "$BACKUP_DIR/" 2>/dev/null || true
  cp -a "$PREFIX/models" "$BACKUP_DIR/" 2>/dev/null || true
  cp -a "$PREFIX/rules" "$BACKUP_DIR/" 2>/dev/null || true
  cp -a "$PREFIX/VERSION" "$BACKUP_DIR/" 2>/dev/null || true
  echo "[install] 旧版本已备份到 $BACKUP_DIR"
  echo "[install]   回滚方法: systemctl stop traffic-engine && cp -a $BACKUP_DIR/* $PREFIX/ && systemctl start traffic-engine"
fi

# 3. 创建服务账户 (无登录, 无家目录)
if ! id "$SVC_USER" &>/dev/null; then
  useradd --system --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
  echo "[install] 已创建服务账户: $SVC_USER"
fi

# 4. 安装文件 (保留既有 logs/)
mkdir -p "$PREFIX"/{bin,lib,configs,rules,models/lgbm,logs,docs,tools}
cp -f "$SRC/bin/traffic-engine"      "$PREFIX/bin/"
cp -f "$SRC/lib/"*.so                "$PREFIX/lib/"
cp -f "$SRC/rules/rules.yaml"        "$PREFIX/rules/"
cp -f "$SRC/rules/expert_rules.yaml" "$PREFIX/rules/"
cp -f "$SRC/models/lgbm/"*.txt       "$PREFIX/models/lgbm/"
cp -f "$SRC/models/lgbm/ood_knn.bin" "$PREFIX/models/lgbm/"   # 未知类别拒识 (缺失时引擎拒绝启动)
cp -rf "$SRC/docs/."                 "$PREFIX/docs/" 2>/dev/null || true
[[ -f "$SRC/uninstall.sh" ]] && cp -f "$SRC/uninstall.sh" "$PREFIX/" && chmod +x "$PREFIX/uninstall.sh"
[[ -f "$SRC/VERSION" ]] && cp -f "$SRC/VERSION" "$PREFIX/"
for t in check_jsonl.py perf_test.sh nic_rx_diagnostics.sh; do       # 运维检查脚本
  [[ -f "$SRC/$t" ]] && cp -f "$SRC/$t" "$PREFIX/tools/" && chmod +x "$PREFIX/tools/$t"
done

# 5. 配置文件策略:
#    - engine_config / feature_contract / label_schema: 总是覆盖 (跟模型/二进制耦合)
#    - hash_salt: 首次安装才拷 (保持 flow_id 脱敏一致性)
for c in engine_config.yaml label_schema.yaml feature_contract.yaml; do
  [[ -f "$SRC/configs/$c" ]] || continue
  cp -f "$SRC/configs/$c" "$PREFIX/configs/$c"
done
if [[ -f "$SRC/configs/hash_salt" && ! -f "$PREFIX/configs/hash_salt" ]]; then
  cp -f "$SRC/configs/hash_salt" "$PREFIX/configs/hash_salt"
fi

# 6. 命令行覆盖: 网卡 / 运行模式 / 收包后端 (sed patch 部署配置)
if [[ -n "$IFACE" ]]; then
  sed -i -E "s|^( *interface: *).*|\1\"$IFACE\"|" "$PREFIX/configs/engine_config.yaml"
  echo "[install] 已设置抓包网卡=$IFACE"
fi
if [[ -n "$BACKEND" ]]; then
  # 只替换 capture 段下的 backend, 不动 model.backend
  sed -i -E "/^capture:/,/^[a-z]/ s|^( *backend: *).*|\1\"$BACKEND\"|" "$PREFIX/configs/engine_config.yaml"
  echo "[install] 已设置收包后端=$BACKEND"
fi
if [[ -n "$MODE" ]]; then
  sed -i -E "s|^( *mode: *).*|\1\"$MODE\"|" "$PREFIX/configs/engine_config.yaml"
  echo "[install] 已设置运行模式=$MODE"
fi

# 7. 权限
chown -R "$SVC_USER:$SVC_USER" "$PREFIX"
chmod +x "$PREFIX/bin/traffic-engine"

# 8. systemd + logrotate + 高频轮转定时器
cp -f "$SRC/traffic-engine.service" /etc/systemd/system/
cp -f "$SRC/logrotate_traffic_engine.conf" /etc/logrotate.d/traffic-engine

# 按大小轮转需要高频触发 (系统默认每天才检查一次, 10Gbps下远远不够)
# 创建 systemd timer 每10分钟触发一次 logrotate
cat > /etc/systemd/system/traffic-engine-logrotate.service <<'EOF'
[Unit]
Description=Logrotate for traffic-engine logs

[Service]
Type=oneshot
ExecStart=/usr/sbin/logrotate /etc/logrotate.d/traffic-engine
EOF

cat > /etc/systemd/system/traffic-engine-logrotate.timer <<'EOF'
[Unit]
Description=Run traffic-engine logrotate every 10 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
EOF

systemctl enable --now traffic-engine-logrotate.timer
echo "[install] 已安装日志轮转定时器 (每10分钟检查一次)"

# 9. 安装可解释性面板文件 (仅拷贝, 不自动装依赖)
VIEW_PREFIX="$PREFIX/view"
if [[ -d "$SRC/view" && -f "$SRC/view/app.py" ]]; then
  echo "[install] 安装可解释性面板..."
  mkdir -p "$VIEW_PREFIX"
  cp -rf "$SRC/view/." "$VIEW_PREFIX/"
  chmod +x "$VIEW_PREFIX/start.sh"
  chown -R "$SVC_USER:$SVC_USER" "$VIEW_PREFIX"
  if [[ -f "$SRC/traffic-view.service" ]]; then
    cp -f "$SRC/traffic-view.service" /etc/systemd/system/
  fi
  echo "[install] 可解释面板文件已安装到 $VIEW_PREFIX"
fi

systemctl daemon-reload

# 10. 启动引擎服务
systemctl enable traffic-engine
START_TS=$(date +%s)
systemctl restart traffic-engine

# 10.5 启动后健康检查: 连续观察 15 秒。restart 后服务先短暂处于 active, 进程若因
# 配置错误退出会被 Restart=on-failure 拉起, 只看一次 is-active 会误判为成功。
# 要求: 一直 active、主进程不变、没有自动重启、日志中没有 [fatal]。
echo "[install] 等待引擎启动 (观察 15 秒)..."
svc_prop() { systemctl show -p "$1" --value traffic-engine 2>/dev/null || true; }
R0="$(svc_prop NRestarts)"; PID0=""; ENGINE_OK=true
for _ in $(seq 1 15); do
  sleep 1
  state="$(svc_prop ActiveState)"; pid="$(svc_prop MainPID)"
  [[ -z "$PID0" && -n "$pid" && "$pid" != "0" ]] && PID0="$pid"
  if [[ "$state" != "active" || "$(svc_prop NRestarts)" != "$R0" || "$pid" != "$PID0" ]]; then
    ENGINE_OK=false; break
  fi
done
FATAL="$(journalctl -u traffic-engine --since "@$START_TS" --no-pager 2>/dev/null | grep '\[fatal\]' || true)"
if [[ "$ENGINE_OK" != true || -n "$FATAL" ]]; then
  systemctl stop traffic-engine || true      # 避免反复重启
  echo "[install] 错误: 引擎未能稳定运行, 已停止服务。启动日志:" >&2
  journalctl -u traffic-engine --since "@$START_TS" --no-pager -l | tail -n 40 >&2 || true
  if [[ -n "${BACKUP_DIR:-}" ]]; then
    echo "[install]   回滚: cp -a $BACKUP_DIR/* $PREFIX/ && systemctl start traffic-engine" >&2
  fi
  exit 1
fi
echo "[install] 引擎启动成功, 已稳定运行 15 秒 (backend=$FINAL_BACKEND${IFACE:+, interface=$IFACE})"

# 11. 可解释面板依赖诊断 (仅检查, 不自动安装)
if [[ -d "$VIEW_PREFIX" ]]; then
  echo ""
  echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  echo "[view] 可解释面板依赖检查:"
  echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  VIEW_READY=true

  if command -v uv &>/dev/null; then
    echo "  [OK] uv $(uv --version 2>/dev/null | awk '{print $2}')"
  else
    echo "  [缺失] uv"
    echo "         安装: curl -LsSf https://astral.sh/uv/install.sh | sh"
    VIEW_READY=false
  fi

  PY_OK=false
  for py in python3.11 python3.12 python3.13 python3.14; do
    if command -v "$py" &>/dev/null; then
      echo "  [OK] $py"
      PY_OK=true
      break
    fi
  done
  if [[ "$PY_OK" == false ]]; then
    echo "  [缺失] Python >=3.11"
    echo "         安装: apt install -y python3.11 python3.11-venv"
    echo "         或:   uv python install 3.11"
    VIEW_READY=false
  fi

  if ldconfig -p 2>/dev/null | grep -q "libgomp.so"; then
    echo "  [OK] libgomp1"
  else
    echo "  [缺失] libgomp1 (lightgbm 运行时依赖)"
    echo "         安装: apt install -y libgomp1"
    VIEW_READY=false
  fi

  if [[ -x "$VIEW_PREFIX/.venv/bin/streamlit" ]]; then
    echo "  [OK] .venv 已就绪"
  else
    echo "  [未创建] .venv"
    echo "         创建: cd $VIEW_PREFIX"
    echo "               sudo -u $SVC_USER uv venv .venv --python 3.11"
    echo "               sudo -u $SVC_USER uv pip install -p .venv -r pyproject.toml"
    VIEW_READY=false
  fi

  echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  if [[ "$VIEW_READY" == true ]]; then
    systemctl enable --now traffic-view
    echo "[view] 依赖完备, 面板服务已启动 (端口 8501)"
  else
    echo "[view] 依赖不完整, 面板服务未启动。"
    echo "[view] 请按上述提示手动安装后执行:"
    echo "       systemctl enable --now traffic-view"
  fi
fi

echo ""
echo "[install] 完成。引擎服务已启动。"
echo "  查看状态: systemctl status traffic-engine"
echo "  查看日志: journalctl -u traffic-engine -f"
echo "           tail -f $PREFIX/logs/detection_result.jsonl"
if [[ -d "$VIEW_PREFIX" ]]; then
  echo "  可解释面板: systemctl status traffic-view"
fi
