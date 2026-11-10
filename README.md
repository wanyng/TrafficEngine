# 加密流量多类检测系统 (TrafficClassification)

面向加密流量的恶意工具 / 代理隧道检测。系统对每条双向流给出两层结论：

- **层 A 工具/协议**：15 个目标类 + `normal`，共 16 类；
- **层 B 行为阶段**：`B0_none` / `C1_tunnel` / `C2_control` / `C3_scan` / `C4_exfiltration`。

检测由 C++ 在线引擎 `traffic-engine` 完成（抓包 → 切流 → 76 维流统计特征与协议结构要素 → 专家规则 → 模型导出规则 → LightGBM 双层模型 → 未知类别拒识 → JSONL 结论与解释），模型与规则由本仓库的 Python 流程从已标注 pcap 训练、导出。Python 侧特征提取与引擎在线特征逐流对齐（全量 1356 个 pcap 的流集合 100% 一致，载荷字节 100% 一致，76 维流统计特征 99.9996% 一致；TLS 握手结构要素与 scapy 解析结果一致，详见第 4 节“提取一致率”）。

## 1. 环境

| 组件 | 要求 |
|---|---|
| 系统 | Linux x86_64 |
| Python | 3.12，`pip install -r requirements.txt` |
| C++ | g++ ≥ 9（C++17） |
| 系统库 | libpcap 运行库与开发文件（如 `apt-get install -y libpcap-dev`）：nfstream 读取 pcap，引擎离线回放应用抓包过滤 |

也可以直接使用容器，镜像内已装好全部依赖，见第 9 节。

`requirements.txt` 只含主线依赖；`torch` 等仅用于可选的 CNN 对比实验（`tools/train_lab_cnn.py`）。

## 2. 数据组织约定

```
<数据根目录>/
  <层A类名>/                    # 例如 clash/、nikto/、normal/
    [<行为子目录>/]             # 可选: tunnel | c2 | scan | exfil -> 层B
      *.pcap | *.pcapng
```

- 顶层目录名必须是 `configs/label_schema.yaml` 中的层 A 类名（另支持别名 `cs_beacon`→`cobalt_strike`、`ligolo`→`ligolo_ng`）。
- 没有行为子目录时，层 B 取默认值：恶意工具 `C2_control`，VPN/代理 `C1_tunnel`，`normal` 为 `B0_none`；最后按 schema 的层次约束校正。
- 同一 pcap 内的所有流使用该文件的标签。公开数据集的抓包常夹带采集机的背景流量（RDP、DNS、系统更新等），需先只保留标签可信的连接：`tools/clean_datasets.py` 按原样复制选中连接的报文生成新 pcap，并在输出目录写出清单与 `CLEANING.md`（当前 `tor/` 中的 CIC-Darknet2020 数据与 `normal/normal_https_*` 即由它生成）。`tor/private_chutney_*` 是在私有 Tor 网络中采集的会话，原样使用，说明见该目录的 `README_private_chutney.md`。

层 A 类别：

| 分组 | 类别 |
|---|---|
| VPN/翻墙/代理（层 B 固定 `C1_tunnel`） | clash, tor, v2ray, shadowsocks, openvpn_udp, openvpn_tls, netch, psiphon_tcp, psiphon_tls |
| 恶意工具（层 B 为 C1–C4） | cobalt_strike, behinder(冰蝎), antsword(蚁剑), godzilla(哥斯拉), ligolo_ng, nikto |
| 正常（层 B `B0_none`） | normal |

## 3. 一键运行

```bash
pip install -r requirements.txt
./run_all.sh                                   # 用 datasets/datasets 跑通全部步骤
```

常用参数：

```bash
./run_all.sh --data /path/to/labeled_pcaps     # 换成自己的已标注数据重新训练与评估
./run_all.sh --test-data /path/to/test_pcaps   # 另在一份独立的已标注数据上做系统级测试
./run_all.sh --from train                      # 从某一步续跑: build|dataset|train|rules|eval|verify
./run_all.sh --only eval --test-data DIR       # 只用现有模型在新数据上评估
PYTHON=/path/to/python WORKERS=16 ./run_all.sh # 指定解释器与并行度
SPLIT_METHOD=stratified ./run_all.sh --from train  # 旧的流级随机划分 (对比用)
```

| 步骤 | 内容 | 主要产物 |
|---|---|---|
| build | 编译引擎（离线回放 + libpcap 抓包过滤 + LightGBM 后端） | `engine/build/traffic-engine` |
| dataset | pcap 按抓包过滤规则切流、提取特征（`tools/build_lab_dataset.py`） | `outputs/datasets/lab_integrated.npz` |
| train | 划分数据，训练层 A / 层 B LightGBM，测试集评估（`tools/train_lab_lgbm.py`） | `outputs/models/lgbm_integrated/`（模型、`reports/lgbm_test_report.json`、`split_info.json`、`split_test.npz`），并复制到 `outputs/models/lgbm/` |
| rules | 从模型决策路径导出规则：训练集生成候选、验证集检验、逐条覆盖去冗余（`tools/export_lgbm_rules.py`） | `rules/rules.yaml`、`outputs/reports/rules/report.md` |
| eval | 引擎回放测试集流做系统级评估；`datasets/unknown_eval` 存在时另做未知类别测试（`tools/evaluate_engine.py`） | `outputs/reports/engine_eval/`、`outputs/reports/engine_eval_unknown/`（`report.md`、`report.json`、`predictions.csv`） |
| verify | 专家规则逐条验证（`tools/validate_expert_rules.py`）；结构要素与行为特征提取一致率（`tools/check_extraction.py`） | `outputs/reports/expert_rules/`、`outputs/reports/extraction/` |

各步骤完整日志在 `outputs/run_logs/<步骤>.log`。参考耗时（64 核开发机，1356 个 pcap）：编译 16 s、建数据集约 175 s、训练约 45 s、导出规则约 140 s、系统级评估与未知类别测试约 35 s、验证约 220 s，全流程约 11 分钟。同样的数据与参数，每次运行得到的数据集、模型与指标完全一致。

## 4. 评估口径

- **样本单位**：双向流（nfstream 语义：空闲超时 120 s、活跃超时 1800 s、至少 2 个包；只统计 TCP/UDP）。
- **抓包过滤与线上一致**：`configs/engine_config.yaml` 的 `capture.bpf_filter`（默认排除 DNS/NTP/LLMNR、80、25、137–139 端口）在实时抓包、离线 pcap 回放（`capture.offline_bpf: true`）和训练数据提取中统一生效。待测 pcap 中这类流量与线上一样不进入检测，也不计入评估；如需分析这些流量，修改过滤规则后重新运行 `./run_all.sh --from dataset`。
- **无载荷流不参与分类**：双向没有任何应用数据的流（只有握手、断连或 TCP keepalive；TCP 中 ≤1 字节的段视为无载荷）不携带工具证据，引擎输出 `decision_source_a=no_payload`、`label_a=unknown`；训练与评估同样剔除。系统级报告中单独给出其数量。
- **数据划分**（`training/split.py`，`seed=42`，训练 70% / 验证 15% / 测试 15%）：剔除无载荷流后，以“层 A 类别 + 层 B 行为”为分层单位：
  - pcap 文件数 ≥ 10 的分层**按文件划分**：同一 pcap 的流只出现在一个集合，测试集文件在训练中完全未见；文件按流数比例分配，验证与测试至少各 1 个文件。
  - 文件数不足的分层（当前为 `nikto` 5 个文件）**按时间划分**：每个文件内按首包时间，前 70% 训练、中间 15% 验证、最后 15% 测试。
  - 各分层实际采用的方式与文件数、流数见 `outputs/models/lgbm_integrated/split_info.json`。
  - `SPLIT_METHOD=stratified ./run_all.sh` 可切回流级随机划分（同一 pcap 的流可跨集合，结果偏乐观，仅作对比）。
- **专家规则**（`rules/expert_rules.yaml`）：依据协议机制人工编写（OpenVPN TCP/UDP 帧头、Tor 链路握手与 cell 记录长度、高频探测等），条件引用引擎提取的协议结构要素（`ev_*`）与跨流行为统计（`bh_*`），不从训练数据学习，因此在全部已标注数据与未知数据上逐条验证（`outputs/reports/expert_rules/report.md`：命中数、精确率、目标类召回率、normal 与未知流量命中数）。命中即采用（`decision_source_a=expert`，不做未知类别拒识）；只带 `tags` 的规则只作证据标记，不改变结论。
- **模型导出规则不接触测试集**（不导出 normal / B0_none 的规则：判为正常等于放行，交给模型与拒识）：候选为 LightGBM 各树通向正向叶子的路径（至多 4 个条件），训练集与验证集精确率的 Wilson 95% 置信下界都不低于 95% 才合格；逐条覆盖选择（每轮选新增覆盖最多的规则，新增少于该类流 2% 或每类满 6 条时停止），避免多条规则命中同一批流；规则置信度取验证集精确率下界。测试集只用于 `outputs/reports/rules/report.md` 中的报告。样本少的类别通常没有达标规则，由专家规则与模型处理。
- **未知类别拒识**（`training/ood.py`）：规则或模型给出层 A 结论后，若该流与此类训练流量的最近邻距离（特征取 `sign·log1p` 后标准化）超过阈值，改判 `unknown`。阈值在验证集上校准，默认保留 97% 的已知验证流（`tools/train_lab_lgbm.py --ood-retain`）。保留比例越高，已知类别被误拒越少，但未知流量漏拒越多。已知类别数据上，被拒识的流在准确率中计为错误，报告另给出拒识率与已接受部分的准确率。
- **未知类别测试**：`datasets/unknown_eval/<来源>/*.pcap` 为训练中没有的流量（当前为 CIC-Darknet2020 的 freenet/i2p/zeronet），期望全部判为 `unknown`，报告按来源统计拒识率。
- **结构要素与行为特征提取一致率**（`tools/check_extraction.py`，`outputs/reports/extraction/report.md`）：引擎提取的值与独立参考实现逐项比对——切流、载荷字节、76 维流统计特征对照 nfstream，TLS 握手要素（ClientHello/ServerHello、SNI 类型、ALPN、TLS1.3、密码套件数、扩展数、JA3、协商版本）对照 scapy。每条流的每个字段为一个提取要素，报告分维度给出一致率并给出全部要素的总体一致率。两边按同一抓包口径取数（每个报文前 `capture.snaplen` 字节）。
- **模型级报告**（`lgbm_test_report.json`）：只看 LightGBM 在测试集上的输出。
- **系统级报告**（`engine_eval/report.md`）：真实引擎回放 pcap，规则、模型、层次约束与无载荷判定全部生效，引擎输出与测试集流逐条配对后统计。
- **指标**：准确率、Macro F1、各类 Precision/Recall/F1 与拒识率；误报率 = `normal` 被判为具体攻击/代理类（产生告警）的比例，`normal` 被判为 `unknown` 的比例单独列出；漏报率 = 非 `normal` 被判为 `normal` 的比例。样本最多的 nikto 会抬高整体准确率，建议同时看 Macro F1。

## 5. 在其他数据上测试

用已训练的模型直接评估一份新的已标注数据（目录约定同第 2 节，该目录内全部流参与评估）：

```bash
python tools/evaluate_engine.py --pcap-dir /path/to/test_pcaps --out-dir outputs/reports/engine_eval_new
```

评估使用 `configs/engine_config.yaml` 中的引擎配置，可用 `--layer-a / --layer-b / --rules` 指定其他模型与规则。评估时多个引擎进程并行回放，会占用较多 CPU（`--workers`、`--engine-threads` 可调）。

## 6. 新增类别

1. 在 `configs/label_schema.yaml` 的 `layer_a.classes` 末尾追加类名，同步 `num_classes`、`layer_a_groups` 与 `hierarchy`；
2. 新建 `<数据根目录>/<类名>/` 放入 pcap；
3. 运行 `./run_all.sh --from dataset`。

引擎启动时校验模型输出类数与 schema 一致，不一致会拒绝启动，避免标签错位。

## 7. 单独使用引擎

```bash
./run_all.sh --only build                 # 编译 (自动定位 lib_lightgbm.so 与 libpcap)
./engine/build/traffic-engine --config configs/engine_config.yaml --pcap input.pcap
```

- 离线回放支持 classic pcap 与 pcapng；回放时各级队列满则等待，不丢包，结果与线程数无关；按 `capture.bpf_filter` 过滤报文（编译时未带 libpcap 会拒绝运行，避免与线上口径不一致）。
- 读取中途出错（文件损坏、过滤规则无法编译）时，已处理的结果照常写出，进程退出码为 2。
- 专家规则读取 `rule_engine.expert_rules_path`（默认 `rules/expert_rules.yaml`）。协议结构要素只在每条流的前 6 个载荷包、每方向至多 4096 字节上解析，解析后立即丢弃载荷；日志只写结构字段（`ev`，SNI 只记类型、JA3 只记哈希），不写载荷与明文 SNI。每个报文只取前 `capture.snaplen`（1600）字节，经 GRO/TSO 合并的超长报文中，握手尾部对引擎不可见（线上抓包同样如此）。
- 未知类别拒识读取 `model.ood_path`（默认 `outputs/models/lgbm/ood_knn.bin`），文件缺失时拒绝启动；不需要时设 `model.unknown_enabled: false`。
- 结论写入 `logs/detection_result.jsonl`，规则与 SHAP 解释写入 `logs/explain.jsonl`，字段见 `docs/日志字段说明.docx`。
- 主要配置：`model.mode`（`rule_then_model` 等运行模式）、`flow.*`（切流超时、`no_payload_unclassified`）、`rule_engine.*`（规则置信度阈值）、`threads.*`。
- 实时抓包（libpcap / AF_PACKET）版本的打包与部署见 `deploy/package.sh` 和 `docs/部署说明.docx`。

## 8. 目录结构

```
configs/        label_schema.yaml (类别与层次约束)、feature_contract.yaml (76 维特征契约)、engine_config.yaml
data/           pcap 读取与切流 (pcap_loader.py)、标签工具 (label_utils.py)
features/       flowstats / pstats / behavior 特征
models/         lgbm_baseline.py (主线)、multi_task_classifier.py (可选 CNN)
training/       训练流程
evaluation/     指标计算
tools/          build_lab_dataset / clean_datasets / train_lab_lgbm / export_lgbm_rules / evaluate_engine /
                validate_expert_rules / check_extraction 等
engine/         C++ 在线引擎 (src/, include/, build.sh)
rules/          expert_rules.yaml (人工专家规则)、rules.yaml (模型导出规则)
view/           Streamlit 可解释面板 (docs/可解释面板说明.md)
deploy/         打包、安装与 systemd 服务
Dockerfile      复现镜像 (第 9 节)
tests/          引擎回归测试与目标机诊断脚本
docs/           技术报告、代码说明文档、部署说明、日志字段说明等
```

## 9. 容器

镜像内包含代码（位于 `/opt/TrafficClassification`，与仓库结构相同）、Python 依赖、编译好的引擎，以及交付模型与参考报告；不含数据。数据通过卷挂载到容器内的 `datasets/`，命令与第 3、5 节相同。

交付包中的 `run.sh`（即本仓库 `deploy/docker_run.sh`）自动导入镜像，并把下面几条命令封装为 `bash run.sh reproduce | evaluate | train | detect`，用法见交付包 `START_HERE.md`。

**数据包**：交付的 pcap 数据由 `tools/slim_pcaps.py` 从原始数据生成（约 2 GB，原始数据约 15 GB）。每条连接开头的报文（每个方向前 16 个载荷包）保留完整，其余报文只保留到 TCP/UDP 头之后 16 字节，pcap 记录中的时间戳与原始长度不变。引擎与训练数据提取的包长、字节数取自 IP 头与原始长度，协议结构要素只读取连接开头的报文，因此在数据包上运行得到的数据集、模型、规则和全部报告与原始数据逐字节一致（逐流明细的行顺序除外）。原始数据可另行提供。

```bash
# 构建 (在仓库根目录; 内网环境可指定 pip 源与基础镜像)
docker build -t traffic-classification:2026.11 .
docker build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple \
             --build-arg DEBIAN_MIRROR=mirrors.aliyun.com \
             --build-arg BASE_IMAGE=<镜像仓库>/python:3.12-slim-bookworm -t traffic-classification:2026.11 .

# 或载入交付的镜像文件
docker load -i traffic-classification_2026.11.tar.gz
```

复现全部结果（数据目录内含 `datasets/` 与 `unknown_eval/`，结构同第 2 节）：

```bash
docker run --rm \
  -v /path/to/datasets:/opt/TrafficClassification/datasets:ro \
  -v $PWD/results:/opt/TrafficClassification/outputs/reports \
  -v $PWD/run_logs:/opt/TrafficClassification/outputs/run_logs \
  traffic-classification:2026.11 ./run_all.sh
```

用交付模型直接评估自己的已标注数据（不重新训练）：

```bash
docker run --rm \
  -v /path/to/test_pcaps:/data/test:ro \
  -v $PWD/results:/opt/TrafficClassification/outputs/reports \
  traffic-classification:2026.11 \
  python3 tools/evaluate_engine.py --pcap-dir /data/test --out-dir outputs/reports/engine_eval_new
```

用自己的数据重新训练并评估：

```bash
docker run --rm \
  -v /path/to/labeled_pcaps:/data/train:ro \
  -v $PWD/results:/opt/TrafficClassification/outputs/reports \
  traffic-classification:2026.11 ./run_all.sh --data /data/train
```

- 结果写到挂载的 `results/`（即容器内 `outputs/reports/`），各步骤日志写到 `run_logs/`。
- 默认并行度为 min(32, CPU 核数)，可用 `-e WORKERS=16` 调整。
- 训练产生的模型保存在容器内，容器退出后丢弃；如需保留，再挂载 `outputs/models`（会遮盖镜像内的交付模型）。
- 容器只做离线回放，不需要特权；实时抓包部署见 `docs/部署说明.docx`。

## 10. 文档

| 文档 | 内容 |
|---|---|
| `docs/技术报告.docx` | 背景、研究现状、技术路线、系统实现、数据、指标、结果、合同指标对照、后续计划 |
| `docs/代码说明文档.docx` | 源码结构、各模块职责与接口、文件格式、配置、扩展方法 |
| `docs/日志字段说明.docx` | 引擎输出字段 |
| `docs/部署说明.docx` | 目标服务器部署（实时抓包） |
