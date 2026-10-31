# Claude Conversation Log

Session ID: 7b4b4f02-0966-42fd-8477-1bab7ac643c4
Date: 2026-06-25 04:25:22

---

## 👤 User

deploy/package.sh、deploy/install_runtime.sh 各自是如何实现作用的？为什么要在目标服务器上打包？部署上之后，一直运行的引擎是哪个程序？
树的规则是怎么导出的？rules.yaml是怎么生成的？现在一共是 6类，一类4条规则是吗？树是怎么剪枝的？我还是不懂为什么光clash 就有 2486 条“满足精确率≥95%、命中样本≥50”的规则。

---

## 🤖 Claude

I'll investigate the deploy scripts, the rule export logic, and rules.yaml to answer accurately. Let me explore in parallel.

---

## 🤖 Claude

Now let me read the rule export tool to explain how rules are derived and pruned.

---

## 🤖 Claude

我把三个脚本和导出工具都读了,逐个回答你的问题。先纠正一个关键误解:**打包不是在目标服务器上做的**,而是在开发机/构建机上做的。下面分开讲。

## 一、部署的两个脚本各做什么

这是「构建机打包 → 拷到目标机安装」两步走,职责分得很清楚。

**`deploy/package.sh`(在开发机/构建机跑)** —— 产出一个自包含目录 `dist/traffic-engine/`:
1. 定位 `lib_lightgbm.so`(环境变量 → venv 默认路径 → 自动探测三级兜底)。
2. 用 `rpath=$ORIGIN/../lib` 重新编译引擎(`engine/build.sh`)。这是核心技巧:二进制运行时按「相对自己的位置找 `../lib`」加载 .so,所以目标机**不需要装 Python、不需要装 LightGBM**,把同捆的 `lib_lightgbm.so` 一起拷过去就能用。
3. 组装目录:`bin/`(引擎)、`lib/`(lightgbm.so)、`configs/`、`rules/rules.yaml`、`models/lgbm/*.txt`、`service`、`logrotate`、`install_runtime.sh`、`docs/`。
4. 打完后**立刻用普通 rpath 重建一次开发机本地二进制**(第 75 行),否则开发机原地的 `engine/build/traffic-engine` 会因为 `$ORIGIN/../lib` 下没有 .so 而跑不起来(rc=127)。
5. 把部署配置里的模型路径从 `outputs/models/lgbm/` 改写成部署约定的 `models/lgbm/`。

**`deploy/install_runtime.sh`(在目标服务器上跑,需 root)** —— 把这个包安装成系统服务:
1. 检查目标机有没有 `libpcap.so`(这是唯一依赖系统库的东西)。
2. 建无登录的专用账户 `traffic`。
3. 把文件铺到 `/opt/traffic-engine/`(幂等,可重复执行升级;`logs/` 保留;已存在的配置不覆盖,新版旁置成 `.new` 让你手动比对)。
4. `--iface`/`--mode` 可命令行覆盖网卡和运行模式(用 sed 改配置,并把 backend 从 `file` 改成 `libpcap`)。
5. 注册 systemd 服务 + logrotate,`daemon-reload`。

## 二、为什么(看起来)要在目标机上打包?

其实不是「在目标机打包」,而是 **打包机必须装 `libpcap-dev`(有 `pcap.h`)**。看 `package.sh` 第 50–56 行:
- 编译时能找到 `pcap.h` → 编出 **libpcap 实时抓包版**;
- 找不到 → 退化成**只能离线回放 pcap 文件的 file 模式**,并告警「如需实时抓包,在装了 libpcap-dev 的机器上打包」。

`lib_lightgbm.so` 可以同捆解决,但 libpcap 走的是目标机系统运行库(`libpcap.so.1`),编译期则需要构建机的 `pcap.h`。所以约束是:**在一台和目标机系统兼容、且装了 libpcap-dev 的构建机上打包**——这就是「为什么和目标环境强相关」的来源。这也是你记忆里 [[m5-deployment]] 标的「libpcap 待解」那一项。

## 三、一直运行的引擎是哪个程序

`/opt/traffic-engine/bin/traffic-engine`,由 systemd 单元 `traffic-engine.service` 拉起(`traffic-engine.service:17`):

```
ExecStart=/opt/traffic-engine/bin/traffic-engine --config /opt/traffic-engine/configs/engine_config.yaml
```

它以 `traffic` 账户常驻运行,靠 `AmbientCapabilities=CAP_NET_RAW CAP_NET_ADMIN` 拿到抓包权限(不用 root),`Restart=on-failure` 异常自动拉起,结果写 `logs/detection_result.jsonl`。就是你 [[lgbm-num-class-architecture-fix]] 里接好真后端的那个 C++ 引擎。

## 四、rules.yaml 是怎么生成的(树规则怎么导出)

`tools/export_lgbm_rules.py` 干的,流程(对应文件第 8–18 行注释和实现):

1. **遍历每棵树**。LightGBM 多分类是「每轮每类各一棵树」,所以 `tree_index % num_class == class_id` 就是属于某一类的全部树。
2. **从根走到「强正向叶子」**(`leaf_value >= leaf_value_min`)。一条根→叶路径就是一串阈值条件:走左孩子 = `feature <= thr`,走右孩子 = `feature > thr`。
3. **合并同特征条件**成最紧区间(`merge_conditions`):比如 `bwd_packet_length_max` 既 `>1486` 又 `<=1499.5`,合成一个区间,这就是 rules.yaml 里那种「上下界夹一个区间」的形态。
4. **在带标签的 flowstats 矩阵上实测**每条候选:`precision = 命中且真值==该类 / 命中总数`,`coverage = 命中且真值==该类 / 该类总样本`。
5. **过滤 + 排序 + 取头部**:留下 `precision≥0.95 且命中≥50`,按 `(precision, coverage)` 降序,每类取 `top_k=4`,按条件签名去重。
6. 特征索引→字段名、类索引→类名,生成中文 `explanation_zh`,`safe_dump` 成单行标量的 YAML(为了配合 C++ 那个不支持多行续行的轻量解析器)。

关键点:模型是用**原始 flowstats** 训练的,树对缩放不敏感,所以阈值就是原始空间,和 C++ 引擎输出口径一致,不用逆标准化。

## 五、确实是 6 类、每类 4 条 = 24 条吗

是的。文件里 id `0001–0024`,6 类:`clash / v2ray / shadowsocks / cobalt_strike / antsword / nikto`,每类正好 4 条(`top_k=4`,6×4=24)。

但注意:**模型本身是 18 类**(你记忆 [[m3-rule-export-outcome]] 里的「真 18 类模型」)。导出脚本第 186 行 `if cid not in class_total or class_total[cid]==0: continue`——当前标注 npz 里只有这 6 类有样本,其余 12 类没法实测精确率就跳过了。这正是 `_meta.note` 说的「未覆盖类别待 STEP-6 多源补充后重跑」。

## 六、「树怎么剪枝」+ 为什么光 clash 就有 2486 条达标规则

先分清两件事:**LightGBM 的树本身在这里不剪枝**(树是训练时用 `num_leaves` 等参数长出来的)。导出脚本做的「剪枝」其实是**对路径的筛选**,有六道闸:

1. `max_depth=4`:一条路径最多取前 4 个条件,深路径截断;
2. `leaf_value_min`:只要落在强正向叶子的路径;
3. 同特征条件合并成区间;
4. `precision≥0.95 且命中≥50`;
5. 条件签名去重;
6. 每类 `top_k=4`。

**为什么 clash 单类就有 2486 条「达标」?** 这个 2486 是导出日志里 `候选 N → 达标 2486 → 保留 4` 的中间那个数,含义是「同时满足精确率≥95%、命中≥50 的不同决策路径条数」。它大,是三个因素叠加的结果:

- **clash 样本最多**(看 rules.yaml,单条规则就能命中 900+ 流,全类上万流)。命中≥50 这个门槛对样本多的类几乎形同虚设,绝大多数路径都轻松过线。
- **树多 × 每树路径多**。多分类下 clash 独占「轮数」那么多棵树,每棵深 ≤4 的树有多条根→叶路径,基数本来就是几百上千级。
- **clash 在特征空间里高度可分**。`bwd_packet_length_max∈(1486,1499.5]`、`fwd_packet_length_max∈(54.5,57.5]` 这类区间几乎纯净,于是大量**互相重叠、只是换个特征组合描述同一片区域**的路径,精确率全都是 100%。

而第 5 步去重**只按精确条件签名去重**,两条「几乎重叠但阈值差一点点」的路径会被当成两条分别计数。所以 2486 不代表「2486 个独立现象」,而是「同一片干净区域被切了 2486 种几乎等价的说法」。最后 `top_k=4` 按精确率+覆盖率挑了覆盖面最大的 4 条(clash 那 4 条覆盖率 8.7%/7.7%/6.8%/5.5%),其余 2482 条因为信息冗余被丢掉。

一句话总结这点:2486 是「可用切法的数量」,不是「需要的规则数量」;脚本本意就是从海量等价路径里挑出覆盖最广的少数几条落地。

---

需要的话我可以帮你做两件事之一:把导出日志里每类的「候选 / 达标 / 保留」数完整跑一遍贴出来,或者评估一下「按区域去重(而非按签名去重)」来压缩冗余候选——你想看哪个?

---

## 👤 User

1. 我还是不明白你说的“打完后立刻用普通 rpath 重建一次开发机本地二进制(第 75 行),否则开发机原地的 engine/build/traffic-engine 会因为 $ORIGIN/../lib 下没有 .so 而跑不起来(rc=127)”，我没有在开发机运行package.sh，我使用了：
tar czf /tmp/traffic-src.tar.gz \
engine/ deploy/ \
configs/engine_config.yaml configs/label_schema.yaml \
configs/feature_contract.yaml configs/hash_salt \
rules/rules.yaml \
outputs/models/lgbm/lgbm_layer_a.txt \
outputs/models/lgbm/lgbm_layer_b.txt \
-C /data/YBJ/WY/env/TrafficC/lib/python3.12/site-packages/lightgbm/lib lib_lightgbm.so
弄成压缩包后，在目标机解压缩，并执行的 bash deploy/package.sh。这不就是在目标机或者你说的构建机打包的吗？既然没有开发机的事，为什么要还原开发机的环境什么的？没有必要啊？
所以说，deploy/package.sh 负责：
- 定位 lib_lightgbm.so 模型文件；
- 重新编译一遍打包的文件
对吗？
2. 看不懂你说的“/opt/traffic-engine/bin/traffic-engine”，你一直都只给我一个名字，我想知道traffic-engine这个二进制文件从何而来，怎么生成的，内部逻辑是怎样？用什么文件编译成的二进制？

---

## 🤖 Claude

好问题,我之前的表述确实让你迷糊了。先把第 1 点的认知校正,再去把引擎源码读清楚回答第 2 点。

## 第 1 点:你做的就是「在目标机当构建机打包」,我那句「还原开发机」对你的流程不适用

你的实操是:开发机打 tar 包 → 目标机解压 → 在**目标机**上 `bash deploy/package.sh`。这时候**目标机就同时扮演了「构建机」**。所以:

- 你说的对——**这个场景里没有「开发机」的事**。
- 那么 `package.sh` 第 75 行「立刻用普通 rpath 重建开发机本地二进制」对你**没有意义、也没有坏处**,它只是把刚刚为打包而编译的 `engine/build/traffic-engine` 又按 venv 路径的 rpath 重编一次。在目标机上你根本不会去跑 `engine/build/` 里那个原地二进制(你跑的是 `dist/` 里打好的那个),所以这一步对你纯属空转,删掉也不影响你的部署。

  它存在的唯一原因是为「真有独立开发机、且开发者打完包还想在源码树里直接 `./engine/build/traffic-engine` 调试」的人兜底。你的流程不是这个,忽略它即可。

**关于「为什么打包要和目标机相关」的真正原因**,跟开发机无关,是 libpcap:`package.sh` 第 50 行检测构建机上有没有 `pcap.h`(`libpcap-dev`)。有 → 编出能实时抓包的版本;没有 → 只能编出离线回放版。所以才要求「在和目标机兼容、且装了 libpcap-dev 的机器上编」。你直接在目标机上编,天然满足兼容性,这是最稳的做法。

你对 `package.sh` 职责的概括,我再补全一点:

> `deploy/package.sh` 负责:
> 1. 定位 `lib_lightgbm.so`;
> 2. 用 `rpath=$ORIGIN/../lib` **重新编译引擎**(检测 libpcap 决定要不要带实时抓包);
> 3. **把编译产物 + lib_lightgbm.so + 模型(.txt)+ 规则 + 配置 + service/logrotate/install 脚本组装成 `dist/traffic-engine/` 自包含目录**。

注意第 1、2 点里「模型文件 / 规则 / 配置」不是被「编译」,而是被**拷贝**进包。真正编译的只有引擎 C++ 源码。这就引出第 2 点。

## 第 2 点:`traffic-engine` 这个二进制到底怎么来的

它是 `engine/` 下的 **C++ 源码**编译出来的。`package.sh` 自己不写编译命令,而是调 `engine/build.sh`(`package.sh:61`)。我去把这两样读出来给你看。

---

## 🤖 Claude

现在两个脚本都清楚了。我再读一下引擎的入口和核心模块,把「内部逻辑」讲实,而不是只给名字。

---

## 🤖 Claude

现在我把第 2 点彻底讲清楚。

## `traffic-engine` 二进制从何而来

它**不是某个现成文件,是一组 C++ 源码现编出来的**。源码全在 `engine/` 下,共 28 个文件、约 2600 行(`include/` 头文件 + `src/` 实现)。

**编译链路是:**

```
deploy/package.sh  ──调用──▶  engine/build.sh  ──调用──▶  g++  ──产出──▶  engine/build/traffic-engine
        │                                                                      │
        └────────────────────── 拷进 ──────────────────────────────▶  dist/traffic-engine/bin/traffic-engine
```

`engine/build.sh` 是个**零依赖纯 g++ 脚本**(不用 cmake),核心就是第 83 行那一条命令:

```bash
g++ -std=c++17 -O2 -I include  <12~13个.cpp>  -o build/traffic-engine  [-lpcap] [-l_lightgbm -rpath ...]
```

它把这些源文件编进去(`build.sh:44-57`):
`engine_config / packet_parser / flow_manager / feature_contract / label_schema / rule_engine / result_writer / capture_file_pcap / capture_libpcap / capture_dpdk_stub / capture_factory / main`,再按编译选项二选一加上一个模型后端:

- 找得到 `lib_lightgbm.so` → 编进 `model_backend_lightgbm.cpp` 并链接 `.so`(真后端);
- 找不到 → 编进 `model_backend_stub.cpp`(占位,引擎仍能在 rules_only 模式跑)。

这正是你记忆 [[lgbm-num-class-architecture-fix]] 里「C++ 真后端接入」的那部分。`--libpcap` 决定是否链接 `-lpcap` 拿到实时抓包能力。

## 二进制内部逻辑(`main.cpp` 实现的链路)

`main.cpp:10` 一行注释就是全貌:

```
capture → parser → flow_manager → (rule_engine | model_backend) → result_writer
```

按运行时顺序:

1. **加载配置/契约**(`main.cpp:128-141`):读 `engine_config.yaml`、`label_schema.yaml`、`feature_contract.yaml`。命令行 `--pcap/--iface/--mode` 可覆盖。
2. **装规则引擎**(`:147-154`):`rules.load(...)` 把你那份 `rules.yaml`(24 条)读进内存。
3. **装模型后端**(`:157-163`):LightGBM,加载失败就降级为「不可用」。
4. **打开结果写出 + 抓包源**(`:166-174`):抓包源由 `capture_factory` 按 backend 选 libpcap(实时)还是 file(离线 pcap)。
5. **主循环**(`:197-220`):每来一个包 → `parser.parse` 解析 → `fm.process` 进流表 → 按「包时间」周期性 `age_out` 老化 → `harvest` 出已完结的流 → 对每条流跑 `decide(...)` → 写 `detection_result.jsonl`。

**`decide()` 是判决核心(`:45-104`)**,体现「规则优先、模型兜底」(你记忆里 service 描述的 `rule-first, model-fallback`)。四种模式:

- `rules_only`:只用规则;命中即出结论,没命中标 `unknown` 且 `is_suspicious`。
- `model_shadow`:规则驱动结论,模型旁路跑一遍只记录、不影响判定(用于离线比对)。
- `rule_then_model`:规则**高置信**(≥`high_conf_threshold`)就直接定,**省掉模型推理**;只有规则缺失/置信不足才跑模型兜底(`:66-68`,注释明确写「用户明确要求省算力」)。
- `diagnostic`:只跑链路不判决。

## 一句话串起来回答你的两个问题

1. **你的流程对**:你在目标机上解压并 `bash deploy/package.sh`,目标机就是构建机。`package.sh` 第 75 行「重建本地二进制」是给「有独立开发机源码树」的人兜底的,对你纯属空转,**可忽略**。`package.sh` 的真实职责 = 定位 lib_lightgbm.so + 调 `engine/build.sh` 重编引擎(检测 libpcap 决定抓包能力)+ 把编译产物和模型/规则/配置/脚本**拷**成自包含包。模型和规则是拷贝进去的,不是编译的;**唯一被编译的是 `engine/` 的 C++ 源码**。

2. **`traffic-engine` = `engine/` 下 ~2600 行 C++ 用 g++ 编出来的二进制**,内部是 `capture→parser→flow_manager→(规则|模型)→result_writer` 的流水线,常驻抓包、逐流判决、写 JSONL 日志。

要不要我把 `engine/build.sh` 第 75 行那段对你无用的「重建本地二进制」逻辑加个注释说明「目标机自打包场景可忽略」,或者干脆让它在检测到 rpath 非 venv 时跳过?这样以后你或同事再看就不迷糊了。

---

## 👤 User

能否为我总结一下当前进行到什么状态了？取得的成果、当前存在的问题、拟解决思路

---

## 🤖 Claude

让我把记忆里的里程碑记录读全,再结合刚才看到的代码现状,给你一份准确的总结。

---

## 🤖 Claude

记忆里 M1–M5 的里程碑记录很完整,结合刚才读的代码,给你一份当前状态总结。

## 一、整体进展:M1–M5 已完成,M6 待数据

这是个「加密流量在线检测引擎」,规则优先 + 模型兜底。五个里程碑都已落地(均在 2026-06-17 收口):

| 阶段 | 内容 | 状态 |
|---|---|---|
| M2 | LightGBM 真后端接入 C++ 引擎 | ✅ 完成 |
| M3 | 决策路径导出可解释规则 → rules.yaml | ✅ 完成 |
| M4 | C++ 引擎特征对齐 nfstream | ✅ 完成 |
| M5 | 部署化(自包含 bundle + systemd) | ✅ 完成 |
| M6 | 多源靶场/真实数据接入 | ⏳ 数据未齐,暂停 |

## 二、已取得的成果

**模型与架构(M2)**:修了一个架构级 bug —— LightGBM 原来从数据推 `num_class`(`max(y)+1`),导致模型类数(17/10)和 18 类权威 schema 不符,训练集缺席的类永远预测不出来。改为从 schema 固定读类数,缺数据的类记为"死列"并告警。重训得到真 18 类对齐模型(layer_a acc 0.992),C++ 后端直链 venv 内 `lib_lightgbm.so`。

**特征一致性(M4,关键成果)**:C++ 引擎特征对齐 nfstream,**全 9 家族 76/76 维平均误差 <2%,流数逐家族精确相等**。修了四个根因:流切分(FIN/RST 不再立即断流、统一 120s idle 超时)、L2 包长(取 pcap 原始线长 wirelen)、IAT 毫秒量化、样本标准差(÷N-1)。358 个 pcap 回归全绿,ASan/UBSan 干净。这是规则准确性的地基。

**规则导出(M3)**:`tools/export_lgbm_rules.py` 从决策路径导出 24 条规则,6 类。阈值就是原始 flowstats 空间,和引擎口径一致,不用逆标准化。

**部署化(M5)**:`$ORIGIN/../lib` rpath 把 `lib_lightgbm.so` 同捆,目标机无需装 Python/LightGBM。完整的 `package.sh` / `install_runtime.sh` / systemd 单元(非 root + CAP_NET_RAW 抓包)/ logrotate / docs 三件套。

## 三、当前存在的问题

1. **数据是最大短板(根因)**。靶场 npz 共 45147 流但**极不均衡**(nikto 20692,ligolo_ng 仅 3),且 18 类里**只有 9 类有数据**,缺 tor、6 个 APT、normal、hard_negative。直接后果:
   - 规则只覆盖 6 类(behinder/godzilla/ligolo_ng 因 support<50 正确地 0 规则);
   - 模型指标偏乐观(靶场来源单一);
   - 你之前问的"clash 单类 2486 条达标规则"也是这个数据特性的副产物 —— 样本多 + 高度可分,导致海量近似等价路径都过线。

2. **开发机无法编实时抓包二进制**:开发机缺 `libpcap-dev`(`pcap.h`)。已优雅退化(在目标机打包即可),但本质是个环境约束,不是 bug。

3. **残留陈旧产物未清**:`cnn_ablation_*`、`cicids2017*`、`apt_pcap*`、`*.pth/onnx` 等公开数据产物还在,等你确认是否删。

4. **小残留**:godzilla 偶发单流误判 cobalt_strike(1/9),属 ≥95% 精确率规则的正常误报包络,非特征问题。

## 四、拟解决思路

- **核心是 M6 补数据**:多源补齐缺失的 9 类(尤其 tor/APT/normal/hard_negative),平衡样本量,然后**重跑 `train_lab_lgbm.py` → `export_lgbm_rules.py`** 一条链,规则自然从 6 类扩到全 18 类。这是 `_meta.note` 里写明的计划。
- **规则去冗余(可选优化)**:针对你关心的"2486 条等价路径"问题,可以把导出脚本的去重从"按条件签名"改成"按命中样本集合/区域"去重,压掉近似重复的候选,让"达标数"更有解释意义。
- **产物清理**:确认后删掉残留的公开数据模型/数据集。

要不要我帮你做其中一件具体的:(a) 跑一遍导出工具、把每类"候选→达标→保留"的完整数字列出来,看清数据偏斜;(b) 起草 M6 的数据补齐 + 重训清单;还是 (c) 实现规则的"按区域去重"优化?

---

## 👤 User

不是，我要的是昨天解决的问题，比如日志轮转的问题，后来如何解决的；为什么关闭了feature.jsonl日志；以及丢包率高的问题，问题根源在哪，可以怎么解决。系统当前吞吐量为6.9Gbps，离10Gbps还差一段距离，从哪里入手优化

---

## 🤖 Claude

这些是昨天(06-24)做的工作,我的记忆里没有记录。让我从 git 历史和最近改动的文件里把实情查出来,而不是凭空回答。

---

## 🤖 Claude

git 似乎没有可用历史。我换个方式查最近改动的文件和相关代码。

---

## 🤖 Claude

昨天的工作没进记忆,我从最近改动的文件里把实情查出来。重点看 logrotate 配置、engine_config(feature 日志开关)、抓包路径(丢包)和吞吐相关代码。

---

## 🤖 Claude

这三件事在文件里都有印证,但「丢包率」和「吞吐」属于运行期行为,代码里看不到测量数据。我先把抓包路径和写日志路径的实现读全,再如实回答——哪些是文件能证实的,哪些是我无法从代码确认的。

---

## 🤖 Claude

昨天(06-24)的三件事在文件里都能印证。我把代码/配置依据贴出来,逐个回答;丢包率和 6.9Gbps 是运行期实测数据,代码里看不到数值,这部分我从**架构**上给根因和优化方向,并标明哪些是我无法从代码确认的。

## 一、日志轮转问题:怎么解决的

根因是 **logrotate 的 `size` 规则默认一天才被检查一次**,高速流量下单文件几分钟就撑爆,等不到第二天的检查。解决方式是两层:

1. **改成按大小轮转,不按天**(`logrotate_traffic_engine.conf:8-36`):三个日志都 `size 500M` 即轮转;用 `copytruncate`——因为引擎是 append 模式持续写,不持有可重开的 fd,所以不能用 `create+postrotate-reload`,而是「复制后清空原文件」让引擎继续写同名文件。结论/解释各留 20 代(≈10G),features 留 5 代。
2. **加 cron 高频触发**(`部署说明.md:177-183`):这是关键补丁。配一条每 10 分钟跑一次的 cron 让 logrotate 真正去检查 size,否则 `size` 规则形同虚设:
   ```
   */10 * * * * root /usr/sbin/logrotate /etc/logrotate.d/traffic-engine --state ...
   ```

## 二、为什么关掉 feature.jsonl

`engine_config.yaml:63` 把 `write_features: false`,原因写在同行注释和 `部署说明.md:175-176`:

> flow_features.jsonl **单行含 76 维特征,是三类日志里最肥的**,高速流量下一天可达 TB 级。

看 `result_writer.cpp:73-98` 的 `write_features` 就明白了——它每条流要序列化完整 `flowstats`(76 维)+ `pstats` 展平数组。`detection_result`(每流一行结论)和 `explain`(仅命中规则才写)都小得多。所以高速场景默认只留结论和解释,特征日志只在排查特征对齐时临时开。这是磁盘 + 写盘 I/O 的双重考虑,关掉它本身也能减轻吞吐压力(见下)。

## 三、丢包率高 + 6.9Gbps→10Gbps:根因在架构,从哪入手

先说清楚:**6.9Gbps、丢包率这些是你实测的运行数据,代码里没有,我无法从文件确认具体数值**。但丢包的**结构性根因在抓包/处理架构里看得很清楚**——`main.cpp` 和 `capture_libpcap.cpp` 是**单线程同步流水线**:

```
while: pcap_next_ex(逐包) → parse → flow_manager.process → decide → write   ——全在一个线程
```

这套结构在 10Gbps 下必然丢包,瓶颈按影响排序:

**1. 单线程 + 逐包 syscall(最大瓶颈)。** `capture_libpcap.cpp:46` 用 `pcap_next_ex` 一次取一个包,每包一次用户/内核态往返。10Gbps 小包可达上千万 pps,单核根本喂不动,内核 ring buffer 一满就丢。这是 libpcap 默认路径的经典天花板。
- **解法(收益最大)**:换 `AF_PACKET v3 + mmap`(`PACKET_RX_RING`,块批量收包)或 `PF_RING/DPDK`。代码里 `capture_dpdk_stub.cpp` 已经预留了 DPDK 接口位,这是为 10Gbps 留的路。
- **次选**:抓包线程和处理线程分离,中间放无锁队列——抓包线程只管把包搬进队列,绝不被解析/写盘阻塞。

**2. 没有多队列/多核并行(RSS)。** 现在一块网卡一个流送一个线程处理。
- **解法**:开网卡 RSS 多队列,每队列绑一个 CPU 核,按五元组哈希分流并行处理。这是把单核吞吐线性放大到多核的标准做法,通常是逼近 10Gbps 的决定性一步。

**3. 内核 ring buffer 太小 + 没收丢包计数。** `pcap_open_live`(`capture_libpcap.cpp:21`)没设 buffer size,丢包默默发生,代码里也没调 `pcap_stats` 把 ps_drop 打出来。
- **解法**:`pcap_set_buffer_size` 调到几十~上百 MB;并周期性 `pcap_stats()` 把 `ps_recv/ps_drop` 写进运行统计,**先让丢包可观测**,再谈优化。这个改动小、收益立竿见影,建议第一步就做。

**4. 同步处理里的重活。** `model_shadow` 模式下 `decide()` 对**每条流都跑模型推理**(`main.cpp:64-65`),在抓包同一线程里。虽然是按流不是按包,但流结束时的推理尖峰会顶住抓包。
- **解法**:生产用 `rule_then_model`(规则高置信就跳过推理),推理移到独立线程池。

**5. 写盘阻塞(已部分缓解)。** 关掉 feature.jsonl(上面第二点)已经卸掉最重的写负载;但 `flush_interval_sec: 3` 的刷盘若在主线程,仍可能造成周期性卡顿。
- **解法**:日志写出移到独立线程 + 更大缓冲。

**优先级建议**:先做 **(3) 让丢包可观测 + 调大 buffer**(几行代码),再做 **(2) RSS 多队列多核**(吞吐翻倍的关键),最后上 **(1) AF_PACKET/DPDK 零拷贝**(冲 10Gbps 的天花板)。(4)(5) 是配合项。从 6.9→10Gbps 这段差距,(2) 多核并行通常是性价比最高的突破口。

---

这三件事和「单线程抓包是 10Gbps 瓶颈」都没进我的记忆。我建议把它们各记一条 project 记忆(轮转方案、feature 日志关闭原因、抓包架构瓶颈与优化路线),免得下次又得重新查。要我现在写进去吗?另外如果你愿意,我可以直接动手做第(3)步——给 `capture_libpcap.cpp` 加 buffer size 设置和 `pcap_stats` 丢包计数输出,这是最快能看到效果的一步。

---

