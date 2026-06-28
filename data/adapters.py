"""
公开数据集适配器 (2026-06 v5: 层A=23类工具/实现, 层B=5类行为/阶段)

将不同数据集的格式统一为项目标准格式:
- flowstats: np.ndarray (N, D)
- pstats: np.ndarray (N, seq_len, 3) 或 None
- labels: dict {"layer_a": np.ndarray, "layer_b": np.ndarray}
"""

import os
import numpy as np
import pandas as pd
import yaml
import logging

from data.label_utils import coerce_layer_b, enforce_layer_b_hierarchy

logger = logging.getLogger(__name__)


def load_label_schema(schema_path: str = "configs/label_schema.yaml") -> dict:
    with open(schema_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


class CICIDSAdapter:
    """
    CIC-IDS2017 数据集适配器
    数据下载后应放在: datasets/cicIDS2017/MachineLearningCSV/

    CIC-IDS2017提供78个流特征 + 1个Label列, 可直接作为FLOWSTATS使用
    无PSTATS（无原始包序列）
    """

    # 需要排除的非特征列 (兼容 2017 长列名 + 2018 缩写列名)
    # 2017: Flow ID, Source IP, Source Port, Destination IP, Destination Port, Protocol, Timestamp, Label
    # 2018 (CSE-CIC-IDS2018): Dst Port, Protocol, Timestamp, Label (无 Flow ID / Source IP)
    EXCLUDE_COLS = ["Flow ID", "Source IP", "Source Port",
                    "Destination IP", "Destination Port", "Dst Port",
                    "Protocol", "Timestamp", "Label",
                    # 2017 MachineLearningCVE 有重复列, pandas 重命名为 .1
                    "Fwd Header Length.1",
                    # External IP 仅在部分 2017 预处理版里
                    "External IP"]

    def __init__(self, data_dir: str, schema_path: str = "configs/label_schema.yaml"):
        self.data_dir = data_dir
        self.schema = load_label_schema(schema_path)
        self.num_classes_a = self.schema["layer_a"]["num_classes"]
        mapping = self.schema["dataset_mappings"]["cicIDS2017"]
        self.label_map_a = mapping["layer_a_map"]
        self.default_b = int(mapping.get("layer_b_default", 1))
        self.layer_b_overrides = mapping.get("layer_b_overrides", {}) or {}
        # 解析分组信息
        groups = self.schema.get("layer_a_groups", {})
        self.vpn_indices = set(groups.get("vpn_indices", []))
        self.benign_indices = set(groups.get("benign_indices", []))

    def load(self, max_samples: int = 0) -> dict:
        csv_dir = self.data_dir
        if os.path.isdir(os.path.join(self.data_dir, "MachineLearningCSV")):
            csv_dir = os.path.join(self.data_dir, "MachineLearningCSV")

        csv_files = sorted([
            os.path.join(csv_dir, f)
            for f in os.listdir(csv_dir)
            if f.endswith(".csv")
        ])

        if not csv_files:
            raise FileNotFoundError(f"No CSV files found in {csv_dir}")

        logger.info(f"Found {len(csv_files)} CSV files in {csv_dir}")

        dfs = []
        for csv_file in csv_files:
            logger.info(f"Loading {os.path.basename(csv_file)}...")
            try:
                df = pd.read_csv(csv_file, encoding="utf-8", low_memory=False)
            except UnicodeDecodeError:
                df = pd.read_csv(csv_file, encoding="latin-1", low_memory=False)
            df.columns = df.columns.str.strip()
            dfs.append(df)

        data = pd.concat(dfs, ignore_index=True)
        logger.info(f"Total samples: {len(data)}")

        # 提取原始标签
        label_col = None
        for col in ["Label", "label", " Label"]:
            if col in data.columns:
                label_col = col
                break
        if label_col is None:
            raise ValueError("Cannot find Label column")

        raw_labels = data[label_col].astype(str).str.strip().values

        # 提取 Timestamp 列 (用于防泄漏的 temporal split)
        timestamps = None
        for ts_col in ["Timestamp", "timestamp", " Timestamp"]:
            if ts_col in data.columns:
                try:
                    timestamps = pd.to_datetime(
                        data[ts_col], errors="coerce", dayfirst=True
                    ).astype("int64").values  # ns since epoch; NaT -> min int
                    # 清理 NaT (转为 0, 随机打在最前)
                    timestamps = np.where(timestamps < 0, 0, timestamps)
                except Exception as e:
                    logger.warning(f"Failed to parse Timestamp column: {e}")
                    timestamps = None
                break

        # 确定特征列
        feature_cols = [
            c for c in data.columns
            if c.strip() not in self.EXCLUDE_COLS
            and c.strip() != label_col.strip()
        ]

        # 提取特征矩阵
        flowstats = data[feature_cols].apply(pd.to_numeric, errors="coerce")
        flowstats = flowstats.fillna(0).values.astype(np.float32)
        flowstats = np.where(np.isinf(flowstats), 0, flowstats)

        # ----- 标签映射 -----
        normal_a_idx = next(
            (int(i) for i, c in self.schema["layer_a"]["classes"].items() if c == "normal"),
            self.num_classes_a - 1,
        )
        labels_a = np.array([
            int(self.label_map_a.get(lbl, normal_a_idx)) for lbl in raw_labels
        ], dtype=np.int64)

        labels_b = np.array([
            int(self.layer_b_overrides.get(lbl, self.default_b)) for lbl in raw_labels
        ], dtype=np.int64)

        # 层次约束: VPN 强制 C1_tunnel, benign 强制 B0_none
        labels_b = self._enforce_hierarchy(labels_a, labels_b)

        # 采样
        if max_samples > 0 and len(flowstats) > max_samples:
            indices = np.random.choice(len(flowstats), max_samples, replace=False)
            flowstats = flowstats[indices]
            labels_a = labels_a[indices]
            labels_b = labels_b[indices]
            raw_labels = raw_labels[indices]
            if timestamps is not None:
                timestamps = timestamps[indices]

        feature_names = [c.strip() for c in feature_cols]

        logger.info(f"Loaded {len(flowstats)} samples, {len(feature_names)} features")

        out = {
            "flowstats": flowstats,
            "pstats": None,
            "labels": {
                "layer_a": labels_a,
                "layer_b": labels_b,
            },
            "feature_names": feature_names,
            "raw_labels": raw_labels,
        }
        if timestamps is not None:
            out["timestamps"] = timestamps
        return out

    def _enforce_hierarchy(self, labels_a: np.ndarray, labels_b: np.ndarray) -> np.ndarray:
        """对 Layer B 做旧标签折叠并应用 schema 层次约束。"""
        return enforce_layer_b_hierarchy(labels_a, labels_b, self.schema)


class PCAPAdapter:
    """
    PCAP 数据集适配器

    两种使用模式:
    1. data_dir 指向已预处理的 .npz 文件 -> 直接加载
    2. data_dir 指向原始 pcap 目录 -> 调用 nfstream 现场提取

    输出对齐 SyntheticAdapter / CICIDSAdapter 的标准字典格式,
    另额外携带 flow_keys / timestamps 供 data_split 防泄漏切分使用。
    """

    def __init__(self, data_dir: str, schema_path: str = "configs/label_schema.yaml",
                 seq_len: int = 30, manifest_path: str = None):
        self.data_dir = data_dir
        self.schema_path = schema_path
        self.seq_len = seq_len
        self.manifest_path = manifest_path

    def load(self, max_samples: int = 0) -> dict:
        from data.pcap_loader import (
            process_pcap_dir, load_dataset,
        )

        # 单个 .npz -> 直接加载
        if os.path.isfile(self.data_dir) and self.data_dir.endswith(".npz"):
            logger.info(f"Loading pre-processed dataset: {self.data_dir}")
            data = load_dataset(self.data_dir)
        else:
            # 解析 manifest
            manifest = None
            if self.manifest_path and os.path.exists(self.manifest_path):
                from scripts.preprocess.pcap_to_dataset import load_manifest
                manifest = load_manifest(self.manifest_path, self.schema_path)
            data = process_pcap_dir(
                pcap_dir=self.data_dir,
                schema_path=self.schema_path,
                seq_len=self.seq_len,
                manifest=manifest,
            )

        # 采样
        if max_samples > 0 and len(data["flowstats"]) > max_samples:
            idx = np.random.choice(len(data["flowstats"]), max_samples, replace=False)
            data["flowstats"] = data["flowstats"][idx]
            if data.get("pstats") is not None:
                data["pstats"] = data["pstats"][idx]
            if data.get("behavior") is not None:
                data["behavior"] = data["behavior"][idx]
            data["labels"]["layer_a"] = data["labels"]["layer_a"][idx]
            data["labels"]["layer_b"] = data["labels"]["layer_b"][idx]
            if "timestamps" in data:
                data["timestamps"] = data["timestamps"][idx]
            if "flow_keys" in data:
                data["flow_keys"] = [data["flow_keys"][i] for i in idx]
            if "pcap_files" in data and data["pcap_files"] is not None:
                data["pcap_files"] = data["pcap_files"][idx]
            if "raw_labels" in data:
                data["raw_labels"] = data["raw_labels"][idx]

        schema = load_label_schema(self.schema_path)
        data["labels"]["layer_b"] = enforce_layer_b_hierarchy(
            data["labels"]["layer_a"],
            data["labels"]["layer_b"],
            schema,
        )

        return data


class SyntheticAdapter:
    """
    合成数据生成器, 用于快速测试pipeline (无需下载任何数据集)
    生成符合层次约束的随机特征和标签 (基于 label_schema 动态读取类数)
    """

    def __init__(self, n_samples: int = 10000, n_flowstats_features: int = 76,
                 seq_len: int = 30,
                 schema_path: str = "configs/label_schema.yaml"):
        self.n_samples = n_samples
        self.n_flowstats_features = n_flowstats_features
        self.seq_len = seq_len

        # 从 label_schema 动态读取类数和分组
        try:
            schema = load_label_schema(schema_path)
            self.num_classes_a = schema["layer_a"]["num_classes"]
            self.num_classes_b = schema["layer_b"]["num_classes"]
            groups = schema.get("layer_a_groups", {})
            self.vpn_indices = set(groups.get("vpn_indices", [0, 1, 2, 3]))
            self.attack_indices = set(groups.get("attack_indices", []))
            self.benign_indices = set(groups.get("benign_indices", []))
        except Exception:
            # Fallback: 默认值 (2026-06-16 由23类裁剪为18类后的索引)
            self.num_classes_a = 18
            self.num_classes_b = 5
            self.vpn_indices = {0, 1, 2, 3}
            self.attack_indices = set(range(4, 16))
            self.benign_indices = {16, 17}

    def load(self, max_samples: int = 0) -> dict:
        n = max_samples if max_samples > 0 else self.n_samples
        logger.info(f"Generating synthetic data: {n} samples "
                    f"(A={self.num_classes_a}类, B={self.num_classes_b}类)")

        from features.pstats import PSTATSExtractor

        # 层A: 工具/实现标签 (不平衡分布)
        labels_a = np.random.choice(
            self.num_classes_a, n,
            p=self._make_imbalanced_dist(self.num_classes_a)
        ).astype(np.int64)

        # 层B: 按层次约束生成
        labels_b = np.zeros(n, dtype=np.int64)
        is_attack = np.isin(labels_a, list(self.attack_indices))
        n_attack = int(is_attack.sum())
        if n_attack > 0:
            attack_b_dist = self._make_imbalanced_dist(self.num_classes_b - 1)
            labels_b[is_attack] = np.random.choice(
                np.arange(1, self.num_classes_b), n_attack, p=attack_b_dist
            ).astype(np.int64)
        labels_b = coerce_layer_b(labels_b, self.num_classes_b)
        labels_b = enforce_layer_b_hierarchy(
            labels_a, labels_b, {
                "layer_b": {"num_classes": self.num_classes_b},
                "layer_a_groups": {
                    "vpn_indices": list(self.vpn_indices),
                    "attack_indices": list(self.attack_indices),
                    "benign_indices": list(self.benign_indices),
                },
            }
        )

        # 为不同类别生成不同分布的特征
        flowstats = np.zeros((n, self.n_flowstats_features), dtype=np.float32)
        for cls in range(self.num_classes_a):
            mask = labels_a == cls
            n_cls = int(mask.sum())
            if n_cls > 0:
                mean = np.random.randn(self.n_flowstats_features) * (cls + 1) * 0.5
                std = np.abs(np.random.randn(self.n_flowstats_features)) + 0.5
                flowstats[mask] = np.random.normal(
                    mean, std, (n_cls, self.n_flowstats_features)
                ).astype(np.float32)

        pstats = PSTATSExtractor.generate_synthetic(n, self.seq_len)

        feature_names = [f"feature_{i}" for i in range(self.n_flowstats_features)]

        return {
            "flowstats": flowstats,
            "pstats": pstats,
            "labels": {
                "layer_a": labels_a,
                "layer_b": labels_b,
            },
            "feature_names": feature_names,
            "raw_labels": np.array([f"class_{a}" for a in labels_a]),
        }

    @staticmethod
    def _make_imbalanced_dist(n_classes: int) -> np.ndarray:
        """生成不平衡分布（模拟真实场景）"""
        probs = np.random.dirichlet(np.ones(n_classes) * 0.5)
        return probs
