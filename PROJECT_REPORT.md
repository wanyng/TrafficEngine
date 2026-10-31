# 项目文档：流量模型解释可视化面板（Traffic Model Explain View）

## 项目概述

这是一个基于 **Streamlit** 的交互式可解释性仪表盘，用于分析网络流量检测系统（绿盟）的双层模型推理结果。项目全称为 "Traffic Model Explain View"（流量模型解释），它提供了从规则引擎、LightGBM 决策树到 SHAP 归因的全链条可解释性可视化。

核心能力：**对于一个企业级流量检测系统（C++ 在线引擎），该项目展示每一条网络流量的检测判定来源、模型推理路径、特征归因证据**，并支持通过大模型生成自然语言可解释性报告。

---

## 系统架构

```
┌─────────────────────────────────────────────────────────┐
│                    Python + Streamlit                    │
├─────────────────────────────────────────────────────────┤
│  app.py          → Streamlit 主入口，驱动整个 UI 流程       │
│  app_core/                                                │
│    config.py     → 配置文件读取（YAML + 环境变量）          │
│    data.py       → 数据加载层（DuckDB + JSONL）            │
│    features.py   → 特征契约 + 语义映射                     │
│    models.py     → 数据模型（dataclass）                   │
│    modeling.py   → LightGBM 模型加载 + 决策路径追踪         │
│    views.py      → 可视化渲染层（SHAP / 决策树 / 规则）      │
│    llm.py        → LLM 可解释性报告生成                    │
│    utils.py      → 通用工具函数                             │
├─────────────────────────────────────────────────────────┤
│  配置文件                                                 │
│    config.yaml              → LLM 设置 + 数据路径           │
│    feature_contract.yaml    → 76 维流量特征的契约定义       │
│    flowstats_semantic_mappings.yaml  → 特征的语义描述       │
│    label_schema.yaml        → 双层标签体系与层次约束        │
├─────────────────────────────────────────────────────────┤
│  数据层                                                   │
│    real_data/explain.jsonl  → 推理结果（SHAP + 规则 + 模型） │
│    mock_data/*.jsonl        → 模拟测试数据                  │
│    outputs/model/lgbm/      → LightGBM 模型文件            │
└─────────────────────────────────────────────────────────┘
```

---

## 双层检测架构

这是本项目最重要的设计：**两层分类器级联**。

### 层 A（Layer A）：工具/协议识别

- **18 类**：包括 4 个 VPN/翻墙工具（clash、tor、v2ray、shadowsocks）、6 个攻击工具/远控（cobalt_strike、behinder、antsword、godzilla、ligolo_ng、nikto）、6 个 APT 模拟家族（sidewinder、apt_c_23、apt32、lazarus、gallium、turla）、1 个难负样本（hard_negative）、1 个正常类（normal）
- 可使用的判定来源：规则（rule）或模型（model）

### 层 B（Layer B）：行为/阶段识别

- **5 类**：B0_none（无行为）、C1_tunnel（隧道）、C2_control（命令控制/心跳）、C3_scan（扫描探测）、C4_exfiltration（数据回传）
- 可使用的判定来源：规则（rule）、模型（model）或层级继承（hierarchy）

### 判定来源组合

每层独立决定判定来源，组合后形成 5 种模式：

| A 层来源 | B 层来源 | 含义 |
|---------|---------|------|
| rule | rule | 两层都走规则引擎 |
| rule | model | A 层规则判定 → B 层模型预测 |
| model | model | 两层都走 LightGBM 模型 |
| rule | hierarchy | A 层规则判定 → B 层由 A 标签的层次约束继承 |
| model | hierarchy | A 层模型判定 → B 层由 A 标签的层次约束继承 |

**层次约束**定义在 `label_schema.yaml` 的 `hierarchy` 字段中：例如 VPN 工具只能映射到 C1_tunnel，攻击工具可以映射到 C1-C4 的任何阶段，normal/hard_negative 只能映射到 B0_none。

---

## 可解释性核心机制

项目提供 **五种渐进深入的可解释性视图**（用户通过分段选择控件切换）：

### 1. SHAP 证据视图

**位置：** `views.py` -> `show_shap()`, `data.py` -> `shap_vector_frame()`

对于每一条流量记录，JSONL 数据中包含 `shap_a` 和 `shap_b` 两个数组（长度 76，对应 76 个流量特征），存储每个特征对"层 A"和"层 B"推理结果的 SHAP 归因值。

- 从 `feature_values` 或 `flowstats` 字段读取实际的 76 维特征向量
- 根据 `feature_contract.yaml` 定义的 idx 顺序，将 SHAP 值与特征名一一绑定
- 默认取绝对值最大的 10 个特征，用 **Plotly 水平柱状图** 展示（红色支持判定方向，蓝色反对判定方向）
- SHAP 值 > 0 代表将结果推向"当前判定类别"，< 0 代表推向相反方向

### 2. 决策路径视图

**位置：** `modeling.py` -> `trace_class_paths()`, `trace_tree()`, `views.py` -> `show_decision_paths()`

这里是核心功能：**将 LightGBM 的每一棵决策树还原为可视化的判定路径。**

流程：
1. 加载预训练的 LightGBM `.txt` 模型文件（A 层和 B 层各一个）
2. 用 `model_matches_contract()` 校验模型的特征顺序是否与 `feature_contract.yaml` 一致（防止模型版本错位）
3. 用 `predict_leaf_indices()` 调用 LightGBM 的 `pred_leaf=True` 获取该流量在各棵树的真实落叶子索引
4. 用 `trace_class_paths()` 追踪"对当前类别投票的所有树"的决策路径
   - 对于多分类模型，通过 `num_tree_per_iteration` 计算出哪些树属于目标类别
   - 每棵树从根节点开始，沿着 `tree_structure` 递归追踪，记录每一步的：分裂特征、阈值、左/右走向、实际特征值
   - 支持处理缺失值（按 `default_left` 规则）
   - 返回按叶子值（即得分贡献）绝对值排序的 Top-8 决策路径
5. 路径通过 `pred_leaf=True` 验证一致性：不一致的路径标记为 `verified=False` 并给出警告

渲染方式支持两种：
- **仅路径**：只展示从根到叶子的分支路径（`path_to_dot()`），用 Graphviz DOT 格式渲染
- **完整树**：渲染整棵决策树，高亮当前路径（`tree_to_dot()`）

### 3. 规则证据视图

**位置：** `views.py` -> `show_rule_evidence()`, `llm.py` -> `rule_evidence_items()`

展示 JSONL 中 `matched_rules` 和 `evidence` 字段：

- **规则来源的流量**：直接展示触发规则的名称列表和匹配条件文本（如 `fwd_packet_length_max > 107.5 (actual=680)`）
- 每条证据自动提取其中出现的特征名，绑定语义映射和维度分类

### 4. LLM 报告视图

**位置：** `llm.py` -> `show_llm_report()`, `build_llm_evidence_bundle()`

这是最复杂的可解释性方案——**将 SHAP、决策路径、规则证据打包为结构化内容，送入大模型生成自然语言可解释性报告。**

构建证据包（`build_llm_evidence_bundle()`）：
- **SHAP 证据**：正向/反向各最多 6 个特征，包含特征名、实际值、SHAP 值、语义描述、维度边界约束
- **决策路径证据**：最多 3 条决策树路径，包含每步的分裂条件、特征语义、叶子得分
- **规则证据**：匹配的规则名和条件文本
- **特征语义链聚合**：按 4 个语义维度（时间/节奏、负载/空间、协议控制、速率/吞吐）对证据分组

构建提示词（`build_llm_prompt()`）：
- 固定格式的系统提示 + 语义边界约束 + 证据包 JSON
- 要求 LLM 在语义维度边界内解释，不跨维度推断

解析与渲染：
- 调用 `config.yaml` 中配置的 LLM 接口（默认 deepseek，可切换 OpenAI）
- 返回 JSON 格式的 `{"overall": {...}, "layer_a_explanation": {...}, "layer_b_explanation": {...}, "correlation_audit": {...}}`
- 通过 `render_llm_report()` 渲染为结构化的三层报告

### 5. 原始数据视图

直接以 JSON 格式展示该流量记录的所有原始字段。

---

## 数据流全景

```
C++ 在线引擎
    │
    │  flowstats (76维特征向量, JSON数组)
    │  + SHAP values (shap_a, shap_b)
    │  + matched_rules / evidence
    │  + decision_source_a / decision_source_b
    │  + label_a / label_b / conf_a / conf_b
    ▼
explain.jsonl (每行一条流量记录)
    │
    ├─▶ DuckDB 读取 (union_by_name=true, 自动合并多文件)
    │       │
    │       ├─▶ 侧边栏筛选 (时间/流ID/IP/端口/协议/标签/判定来源)
    │       ├─▶ 分页表格 (每页100条)
    │       ▼
    ├─▶ 选中单条流量
    │       │
    │       ├─▶ SHAP 视图: shap_a/shap_b → Plotly 柱状图
    │       ├─▶ 决策路径: feature_values + LightGBM → 树路径追踪 → Graphviz/DOT
    │       ├─▶ 规则证据: matched_rules/evidence → 文本+特征关联
    │       ├─▶ LLM 报告: SHAP + 决策路径 + 规则 → LLM → 结构化报告
    │       └─▶ 原始数据: 完整 JSON 预览
    │
    ├─▶ LightGBM 模型 (A层 + B层)
    │       ├─▶ feature_contract.yaml (76维, 锁定特征顺序)
    │       ├─▶ lgbm_layer_a.txt / lgbm_layer_b.txt
    │       └─▶ 模型校验: feature_names 与契约一致
    │
    └─▶ LLM 配置 (config.yaml)
            ├─▶ base_url, model, api_key
            └─▶ 请求: 证据包 → 大模型 → 结构化解释报告
```

---

## 特征契约体系

### feature_contract.yaml

定义 76 维流量特征的"契约"，锁定以下信息：
- `idx`：特征在数组中的位置索引（0-75）
- `name`：特征名（如 `flow_duration`、`fwd_packet_length_max`）
- `status`：特征状态，分为：
  - `implemented`：C++ 在线引擎已按相同口径计算
  - `zero_fill`：nfstream 本身不支持，恒置 0
  - `approx`：双方使用相同近似公式
- `note`：可选的说明（如单位、计算公式）

`load_feature_contract()` 读取该文件，返回按 idx 排序的 `FeatureSpec` 列表。模型加载时用 `model_matches_contract()` 严格校验 LightGBM 的特征顺序是否与契约一致。

### flowstats_semantic_mappings.yaml

为每个特征提供人可读的语义描述，用于 LLM 提示词和规则证据展示。例如：
```yaml
flow_duration: "会话持续时间。极短会话常见于自动化探测、握手失败或心跳..."
```

### 语义维度分类（自动推导）

`semantic_dimension()` 通过特征名关键词自动归入 4 个维度：
1. **时间/节奏维度**：duration、iat、active、idle
2. **负载/空间维度**：length、packet、bytes、segment、size
3. **协议控制维度**：flag、header、init_win、protocol
4. **速率/吞吐维度**：per_sec、bulk_rate、rate、throughput

LLM 生成报告时被要求**仅在各维度边界内解释**，不能跨维度推断。

---

## 双层标签体系

`label_schema.yaml` 定义了完整的语义体系：

```
层A: tool_impl（18类）
  ├── VPN/翻墙  (0-3): clash, tor, v2ray, shadowsocks
  ├── 远控C2    (4):   cobalt_strike
  ├── WebShell  (5-7): behinder, antsword, godzilla
  ├── 扫描/隧道 (8-9): ligolo_ng, nikto
  ├── APT家族   (10-15): sidewinder, apt_c_23, apt32, lazarus, gallium, turla
  ├── 难负样本  (16):   hard_negative
  └── 正常     (17):   normal

层B: behavior_stage（5类）
  ├── B0_none (0):      正常/难负样本
  ├── C1_tunnel (1):    隧道
  ├── C2_control (2):   心跳/上线/命令控制
  ├── C3_scan (3):      扫描探测
  └── C4_exfiltration (4): 数据回传
```

层次约束：VPN 工具只能→C1，攻击工具→C1~C4，良性→B0。

---

## 关键技术细节

### DuckDB 数据层

使用 DuckDB 的 `read_json_auto()` 直接读取 JSONL，具有以下特点：
- `union_by_name=true`：自动合并多文件的不同列
- `ignore_errors=true`：容忍单行解析失败
- 通过 `_source_columns()` 动态探测列名，自适应不同版本的 JSONL 格式（如 `descion_source_a` 拼写错误也能兼容）
- `jsonl_signature()` 通过文件大小 + 修改时间 + 路径生成缓存指纹，实现增量刷新

### LightGBM 决策路径追踪

`trace_tree()` 是核心函数，递归遍历 `Booster.dump_model()` 输出的 `tree_structure` JSON：

```
从根节点开始:
  for depth in 0..max_steps:
    如果是叶子节点 → 返回 {leaf_index, leaf_value, steps}
    否则:
      读取 split_index, split_feature, threshold, decision_type
      获取该特征的实际值
      根据 decision_type (<= / ==) 判断走向
        缺失值 → 走 default_left 方向
        <= threshold → 左子树
        > threshold → 右子树
      记录这次分裂到 steps
      继续下一层
```

`pred_leaf=True` 做验证：LightGBM 原生返回的叶子索引与追踪到的叶子索引不一致时标记 `verified=False`。

### 流式缓存

项目利用了 Streamlit 的 `@st.cache_data` 和 `@st.cache_resource` 做缓存：
- `load_jsonl_frame()`：3 秒 TTL 的热缓存
- `load_feature_contract()` / `load_semantic_mappings()` / `load_lgbm_model()`：单次加载缓存
- `jsonl_signature()` + 过滤器签名：实现增量刷新，只在数据变化时重新查询

---

## 运行方式

```powershell
# 启动（项目根目录）
uv run streamlit run app.py

# 使用自定义数据
$env:EXPLAIN_JSONL_PATH = "D:\data\explain.jsonl"
uv run streamlit run app.py
```

配置文件 `config.yaml` 控制数据路径和 LLM 设置：
```yaml
llm:
  base_url: https://api.deepseek.com
  model: deepseek-v4-flash
  api_key: "sk-..."

data:
  explain_jsonl: real_data/explain.jsonl
```

---

## 可解释性方法论总结

本项目为网络流量检测提供了**四层递进的可解释性方案**：

| 层次 | 方法 | 粒度 | 用户 |
|------|------|------|------|
| 1 | 规则证据文本 | 粗粒度：命中规则名+条件 | 运维/快速排查 |
| 2 | SHAP 归因柱状图 | 特征粒度：每个特征对判定的贡献 | 分析人员 |
| 3 | LightGBM 决策树路径 | 树粒度：从根到叶子的完整决策链条 | 算法/安全专家 |
| 4 | LLM 语义化报告 | 自然语言：融合多维度证据的结构化解释 | 管理/跨团队沟通 |

这种分层设计使不同角色的用户都能从自己关心的粒度理解模型推理逻辑，**不仅是"模型给出了什么结果"，更核心的是"模型为什么给出这个结果"**。
