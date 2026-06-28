"""
防泄漏数据划分 (方案 §5)

公开数据集的常见陷阱:
- 随机切分会让 同一 5 元组 / 同一靶场会话 的流同时出现在 train/test,
  造成指标虚高 (表面上是泛化, 实际是背诵 IP/端口/SNI).

本模块提供三种切分策略:
1. temporal_split        — 按 timestamp 升序切分 (真实生产: 用过去预测未来)
2. entity_group_split    — 按"实体键"分组切分 (同一 src_ip / SNI / pcap 文件不得跨集)
3. flow_key_stratified   — 按 5 元组 + 类分层切分 (流级分离 + 类别平衡)

同时保证 stratify by layer_a 分布, 避免某类在测试集缺失。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Iterable, Optional

import numpy as np

logger = logging.getLogger(__name__)


def _indices_by_key(keys: list, labels_a: np.ndarray) -> dict:
    """按 key 聚合样本索引, 同时记录每个 key 的主类标签 (众数)"""
    key2idx: dict = defaultdict(list)
    for i, k in enumerate(keys):
        key2idx[k].append(i)
    key_major_label = {}
    for k, idxs in key2idx.items():
        vals, counts = np.unique(labels_a[idxs], return_counts=True)
        key_major_label[k] = int(vals[np.argmax(counts)])
    return key2idx, key_major_label


def temporal_split(timestamps: np.ndarray, ratios=(0.7, 0.15, 0.15)) -> dict:
    """
    按时间戳升序切分: 最早 70% 训练, 次 15% 验证, 最新 15% 测试
    """
    assert abs(sum(ratios) - 1.0) < 1e-6, "ratios must sum to 1"
    order = np.argsort(timestamps)
    n = len(order)
    n_train = int(n * ratios[0])
    n_val = int(n * ratios[1])
    return {
        "train": order[:n_train],
        "val":   order[n_train:n_train + n_val],
        "test":  order[n_train + n_val:],
    }


def entity_group_split(group_keys: list, labels_a: np.ndarray,
                       ratios=(0.7, 0.15, 0.15),
                       seed: int = 42) -> dict:
    """
    按 group_keys (如 src_ip / SNI / pcap 文件名) 分组切分:
    同组样本全部落入同一子集, 保证"实体不跨集"。

    为尽量保持类别平衡, 先按实体主类分层, 再逐层随机分配实体到子集。
    """
    rng = np.random.RandomState(seed)
    key2idx, key_major = _indices_by_key(group_keys, labels_a)

    keys_by_label: dict = defaultdict(list)
    for k, lbl in key_major.items():
        keys_by_label[lbl].append(k)

    train_idx, val_idx, test_idx = [], [], []
    for lbl, keys in keys_by_label.items():
        keys = list(keys)
        rng.shuffle(keys)
        n = len(keys)
        n_train = max(1, int(n * ratios[0]))
        n_val = max(0, int(n * ratios[1]))
        train_keys = keys[:n_train]
        val_keys = keys[n_train:n_train + n_val]
        test_keys = keys[n_train + n_val:]
        # 小类保证测试集非空
        if len(test_keys) == 0 and n_train > 1:
            test_keys.append(train_keys.pop())
        for k in train_keys:
            train_idx.extend(key2idx[k])
        for k in val_keys:
            val_idx.extend(key2idx[k])
        for k in test_keys:
            test_idx.extend(key2idx[k])

    return {
        "train": np.array(sorted(train_idx), dtype=np.int64),
        "val":   np.array(sorted(val_idx), dtype=np.int64),
        "test":  np.array(sorted(test_idx), dtype=np.int64),
    }


def flow_key_stratified_split(flow_keys: list, labels_a: np.ndarray,
                              ratios=(0.7, 0.15, 0.15),
                              seed: int = 42) -> dict:
    """
    以 5 元组为分组键的分层切分 (最基础的防重切分)。
    等价于 entity_group_split(flow_keys=5tuple, ...)
    """
    return entity_group_split(flow_keys, labels_a, ratios=ratios, seed=seed)


def make_splits(data: dict,
                 strategy: str = "entity",
                 entity_key: str = "flow_keys",
                 ratios=(0.7, 0.15, 0.15),
                 seed: int = 42) -> dict:
    """
    统一入口. data 来自 PCAPAdapter / CICIDSAdapter.

    strategy:
      - "temporal": 需 data["timestamps"]
      - "entity":   需 data[entity_key] (默认 flow_keys)
      - "flow":     按 5 元组
    """
    labels_a = data["labels"]["layer_a"]
    if strategy == "temporal":
        if "timestamps" not in data:
            raise ValueError("temporal split requires data['timestamps']")
        splits = temporal_split(data["timestamps"], ratios=ratios)
    elif strategy == "entity":
        keys = data.get(entity_key)
        if keys is None:
            raise ValueError(f"entity split requires data['{entity_key}']")
        splits = entity_group_split(keys, labels_a, ratios=ratios, seed=seed)
    elif strategy == "flow":
        keys = data.get("flow_keys")
        if keys is None:
            raise ValueError("flow split requires data['flow_keys']")
        splits = flow_key_stratified_split(keys, labels_a, ratios=ratios, seed=seed)
    else:
        raise ValueError(f"unknown strategy: {strategy}")

    # 摘要日志
    for name, idx in splits.items():
        uniq, cnts = np.unique(labels_a[idx], return_counts=True)
        logger.info(f"  [{strategy}] {name}: {len(idx)} samples, "
                    f"class counts = {dict(zip(uniq.tolist(), cnts.tolist()))}")
    return splits


def apply_splits(data: dict, splits: dict) -> dict:
    """返回 {"train": subset_dict, "val": ..., "test": ...}"""
    out = {}
    for name, idx in splits.items():
        sub = {
            "flowstats": data["flowstats"][idx],
            "labels": {
                "layer_a": data["labels"]["layer_a"][idx],
                "layer_b": data["labels"]["layer_b"][idx],
            },
        }
        if data.get("pstats") is not None:
            sub["pstats"] = data["pstats"][idx]
        if "timestamps" in data:
            sub["timestamps"] = data["timestamps"][idx]
        if "flow_keys" in data:
            sub["flow_keys"] = [data["flow_keys"][i] for i in idx]
        if "feature_names" in data:
            sub["feature_names"] = data["feature_names"]
        out[name] = sub
    return out
