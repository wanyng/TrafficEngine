# 部署步骤 v2 - 使用 install_runtime.sh

生成时间: 2026-08-18 22:33
压缩包: traffic-deploy-v2.tar.gz (7.9MB)

## 修改内容

1. **cap_drop**: SO_RCVBUF 64MB→256MB, num_workers 8→16
2. **overflow**: capture_queue_size 128K, writer_queue_size 1M  
3. **e_drop**: 新增 `explain_sample_rate: 100` (采样1/100, SHAP负载降低99%)

## 部署命令 (标准流程)

### 开发机
```bash
# 已完成: bash deploy/package.sh && tar czf traffic-deploy-v2.tar.gz -C dist traffic-engine
scp traffic-deploy-v2.tar.gz <服务器IP>:/tmp/
```

### 目标机 (服务器)
```bash
# 1. 调整系统参数 (必须, 否则SO_RCVBUF不生效)
sudo sysctl -w net.core.rmem_max=268435456
sudo sysctl -w net.core.rmem_default=268435456
echo "net.core.rmem_max = 268435456" | sudo tee -a /etc/sysctl.conf
echo "net.core.rmem_default = 268435456" | sudo tee -a /etc/sysctl.conf

# 2. 停止旧服务
sudo systemctl stop traffic-engine

# 3. 备份旧版本 (可选但推荐)
sudo cp -r /opt/traffic-engine /opt/traffic-engine.bak.$(date +%Y%m%d-%H%M%S)

# 4. 解压并安装 (install_runtime.sh 会自动处理logs目录权限/systemd服务)
cd /tmp && tar xzf traffic-deploy-v2.tar.gz
sudo /tmp/traffic-engine/install_runtime.sh --iface enp0s6

# 5. 查看日志
sudo journalctl -u traffic-engine -f
```

## install_runtime.sh 做了什么

- ✅ 停止旧服务
- ✅ 复制文件到 /opt/traffic-engine (覆盖旧版本)
- ✅ **创建 logs 目录并设置正确权限** (解决你遇到的问题)
- ✅ 安装 systemd 服务文件
- ✅ reload daemon 并启动服务
- ✅ 设置开机自启

## 当前问题修复 (针对你手动部署的版本)

你现在的问题是logs目录权限不对,快速修复:

```bash
sudo mkdir -p /opt/traffic-engine/logs
sudo chmod 755 /opt/traffic-engine/logs
sudo systemctl start traffic-engine
sudo journalctl -u traffic-engine -f
```

或者直接重新用install_runtime.sh部署:

```bash
cd /tmp && tar xzf traffic-deploy-v2.tar.gz
sudo systemctl stop traffic-engine
sudo /tmp/traffic-engine/install_runtime.sh --iface enp0s6
```

## 监控指标

```
[stats] pkts=... cap_drop=... overflow=... e_drop=... e_ok=... flows=...
```

**预期**:
- cap_drop: 从380M降到<50M
- overflow: 0
- e_drop: 0 (从每秒4000降到0)
- e_ok: ≈ model_done / 100

## 回滚 (如果需要)

```bash
sudo systemctl stop traffic-engine
sudo rm -rf /opt/traffic-engine
sudo mv /opt/traffic-engine.bak.YYYYMMDD-HHMMSS /opt/traffic-engine
sudo systemctl start traffic-engine
```
