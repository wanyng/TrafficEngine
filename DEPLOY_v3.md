# 优化 cap_drop - v3 (28 workers + 网卡调优)

生成时间: 2026-08-18 22:55
压缩包: traffic-deploy-v3-28workers.tar.gz

## 诊断结果总结

**当前状态** (v2, 16 workers):
- cap_drop: 43M (25%丢包率)
- CPU: 24/32核 (75%,还有余量)
- 丢包来源:
  - 网卡层 rx_missed_errors: 11M (26%)
  - AF_PACKET tp_drops: 32M (74%)

**根因**: worker处理速度不够 + 网卡中断延迟

## v3 改进

1. **num_workers: 16 → 28** (充分利用32核,留4核给系统/model/writer)
2. **网卡中断优化脚本**: 降低rx中断延迟

## 部署步骤

### 1. 上传并安装新版本
```bash
# 开发机
scp traffic-deploy-v3-28workers.tar.gz uts-test:/tmp/
scp optimize_nic.sh uts-test:/tmp/

# 服务器
cd /tmp && tar xzf traffic-deploy-v3-28workers.tar.gz
sudo systemctl stop traffic-engine
sudo /tmp/traffic-engine/install_runtime.sh --iface enp0s6
```

### 2. 优化网卡 (降低中断延迟)
```bash
bash /tmp/optimize_nic.sh
```

**优化原理**: 
- 降低 `rx-usecs` (中断合并延迟) 到 1us
- 降低 `rx-frames` (触发阈值) 到 1包
- 牺牲少量CPU换取更低延迟,减少网卡层丢包

### 3. 重启服务观察
```bash
sudo systemctl restart traffic-engine
sudo journalctl -u traffic-engine -f
```

## 预期效果

### 网卡层 (rx_missed_errors)
- 优化中断延迟后,预期从 **11M 降到 < 2M**

### AF_PACKET层 (tp_drops)
- 28 workers (vs 16) = 1.75倍并行度
- 预期 tp_drops 从 **32M 降到 < 10M**

### 总 cap_drop
- **目标**: 从 43M (25%) 降到 < 12M (< 8%)

## 监控指标

```
[stats] pkts=... cap_drop=... e_drop=... e_ok=...
```

运行一段时间后,在服务器上执行:
```bash
# 查看网卡统计变化
ethtool -S enp0s6 | grep rx_missed_errors
```

## 如果仍然丢包严重 (> 10%)

### 选项A: 进一步增加 worker
```yaml
threads:
  num_workers: 30  # 或 32 (打满所有核)
```

### 选项B: 启用 XDP/eBPF 预过滤
在网卡/驱动层用 eBPF 程序预过滤,只让感兴趣的包进AF_PACKET:
- 过滤已知端口 (80/443/53等)
- 只保留TCP/UDP
- 可减少50%+无效包

### 选项C: 迁移到 DPDK (终极方案)
- 用户态直接读网卡DMA,绕过内核
- 零拷贝,零上下文切换
- 可达到 10Mpps+ (目前 ~500Kpps)
- 但需要专用网卡和驱动支持

## 回滚
```bash
sudo systemctl stop traffic-engine
sudo rm -rf /opt/traffic-engine
sudo mv /opt/traffic-engine.bak.YYYYMMDD-HHMMSS /opt/traffic-engine
sudo systemctl start traffic-engine
```
