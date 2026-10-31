# 部署步骤 - 丢包优化版本

生成时间: 2026-08-18 22:10

## 本次修改内容

### 1. 解决 cap_drop (网卡层丢包)
- **文件**: `engine/src/capture_afpacket.cpp`
- **修改**: SO_RCVBUF 从 64MB 提升到 256MB
- **配置**: `num_workers` 从 8 提升到 16 (更多 FANOUT socket 分摊负载)

### 2. 解决 overflow (worker队列溢出)
- **配置**: `capture_queue_size` 从 65536 提升到 131072 (128K)
- **配置**: `writer_queue_size` 从 131072 提升到 1048576 (1M)

### 3. 解决 e_drop (SHAP队列溢出) - **关键修改**
- **新增配置项**: `explain_sample_rate: 100` (只对1/100的流计算SHAP)
- **代码修改**: 
  - `engine/include/engine_config.h` 添加 `explain_sample_rate` 字段
  - `engine/src/engine_config.cpp` 解析新配置项
  - `engine/src/main.cpp` Writer线程添加采样逻辑
- **统计输出**: 新增 `e_ok` 指标显示成功采样数

## 部署命令 (在服务器上执行)

```bash
# 1. 上传压缩包到服务器
scp traffic-engine-20260818-221022.tar.gz uts-test:/tmp/

# 2. SSH登录服务器
ssh uts-test

# 3. 停止服务
sudo systemctl stop traffic-engine

# 4. 备份旧版本
sudo mv /opt/traffic-engine /opt/traffic-engine.bak.$(date +%Y%m%d-%H%M%S)

# 5. 解压新版本
cd /tmp
tar xzf traffic-engine-20260818-221022.tar.gz
sudo mv traffic-engine /opt/

# 6. 调整系统参数 (解决 SO_RCVBUF 限制)
sudo sysctl -w net.core.rmem_max=268435456
sudo sysctl -w net.core.rmem_default=268435456

# 持久化配置
echo "net.core.rmem_max = 268435456" | sudo tee -a /etc/sysctl.conf
echo "net.core.rmem_default = 268435456" | sudo tee -a /etc/sysctl.conf

# 7. 启动服务
sudo systemctl start traffic-engine

# 8. 查看日志
sudo journalctl -u traffic-engine -f
```

## 预期效果

### cap_drop 减少
- 从 **380M** 降低至 < 50M (取决于系统参数是否生效)
- 每个 worker 的 SO_RCVBUF 从 64MB → 256MB
- worker 数量从 8 → 16, 每个 socket 负载减半

### overflow 消失
- `capture_queue_size` 翻倍, 缓冲更多包

### e_drop **大幅降低** (最关键)
- 采样率 1/100: SHAP 计算负载降低到原来的 **1%**
- 预期 e_drop 从 **每秒4000** 降低到 **0** 或极小值
- 新指标 `e_ok` 显示实际采样数 (约为 model_done / 100)

## 监控指标

部署后观察 `journalctl` 输出:

```
[stats] pkts=... cap_drop=... overflow=... e_drop=... e_ok=... flows=...
```

- **cap_drop**: 应显著降低 (目标 < 5% 包量)
- **overflow**: 应保持 0
- **e_drop**: 应保持 0 或极小 (< 100)
- **e_ok**: 应约等于 (model_done / 100)

## 回滚命令

如果出现问题:

```bash
sudo systemctl stop traffic-engine
sudo rm -rf /opt/traffic-engine
sudo mv /opt/traffic-engine.bak.YYYYMMDD-HHMMSS /opt/traffic-engine
sudo systemctl start traffic-engine
```

## 后续优化建议

如果 cap_drop 仍然严重:

1. **检查系统参数**: `sysctl net.core.rmem_max` 是否生效
2. **进一步扩大缓冲**: 修改 `capture_afpacket.cpp` 中 `rcvbuf` 到 512MB
3. **增加 worker**: 将 `num_workers` 提升到 24 或 32
4. **迁移到 DPDK**: 零拷贝用户态收包 (需要专用网卡和驱动)

如果需要更多 SHAP 详细日志:

- 降低 `explain_sample_rate` 到 10 (采样1/10) 或 50 (采样1/50)
- 但注意: 采样率越低, e_drop 越容易再次出现

## 配置文件最终状态

`configs/engine_config.yaml`:

```yaml
threads:
  num_workers: 16           # 从 8 提升
  capture_queue_size: 131072 # 从 65536 提升
  writer_queue_size: 1048576 # 从 131072 提升

logging:
  explain_sample_rate: 100   # 新增: 采样率 1/100
```
