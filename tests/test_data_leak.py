"""
数据划分防泄漏验证

运行: /data/YBJ/WY/env/TrafficC/bin/python -m pytest tests/test_data_leak.py -v
或:   /data/YBJ/WY/env/TrafficC/bin/python tests/test_data_leak.py
"""

import os
import sys
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from evaluation.data_split import (
    temporal_split, entity_group_split, flow_key_stratified_split,
    make_splits, apply_splits,
)


def _fake_data(n=2000, seed=0):
    """构造 n 条合成流: 每条属于某个 pcap_file 实体, 属于某个 5 元组."""
    rng = np.random.RandomState(seed)
    # 100 个实体 (pcap 文件)
    pcap_files = [f"pcap_{i}.pcap" for i in range(100)]
    entities = [pcap_files[rng.randint(100)] for _ in range(n)]
    # 每条流独立的 5 元组 (但同一实体可共享源IP前缀)
    flow_keys = []
    for i, e in enumerate(entities):
        ent_id = int(e.split('_')[1].split('.')[0])
        src_ip = f"10.0.{ent_id % 255}.1"
        flow_keys.append((src_ip, 1000 + i, "8.8.8.8", 443, 6))
    timestamps = np.sort(rng.randint(0, 10**9, n))
    rng.shuffle(timestamps)  # 打乱, 确保切分真的按 ts
    labels_a = rng.choice(16, n)
    labels_b = np.zeros(n, dtype=np.int64)
    data = {
        "flowstats": rng.randn(n, 76).astype(np.float32),
        "pstats": rng.randn(n, 30, 3).astype(np.float32),
        "labels": {"layer_a": labels_a, "layer_b": labels_b},
        "feature_names": [f"f{i}" for i in range(76)],
        "flow_keys": flow_keys,
        "timestamps": timestamps,
        "entities": entities,
    }
    return data


# ---------- tests ----------

def test_temporal_no_time_leak():
    data = _fake_data()
    splits = temporal_split(data["timestamps"])
    tr_ts = data["timestamps"][splits["train"]]
    val_ts = data["timestamps"][splits["val"]]
    te_ts = data["timestamps"][splits["test"]]
    assert tr_ts.max() <= val_ts.min(), "train should precede val"
    assert val_ts.max() <= te_ts.min(), "val should precede test"
    print("[PASS] temporal_split preserves time order")


def test_entity_no_cross_leak():
    data = _fake_data()
    splits = entity_group_split(data["entities"], data["labels"]["layer_a"])
    tr_ent = {data["entities"][i] for i in splits["train"]}
    val_ent = {data["entities"][i] for i in splits["val"]}
    te_ent = {data["entities"][i] for i in splits["test"]}
    assert not (tr_ent & val_ent), f"train/val share entities: {tr_ent & val_ent}"
    assert not (tr_ent & te_ent), f"train/test share entities: {tr_ent & te_ent}"
    assert not (val_ent & te_ent), f"val/test share entities: {val_ent & te_ent}"
    print(f"[PASS] entity_group_split: "
          f"{len(tr_ent)}/{len(val_ent)}/{len(te_ent)} entities no overlap")


def test_flow_key_no_leak():
    data = _fake_data()
    splits = flow_key_stratified_split(data["flow_keys"], data["labels"]["layer_a"])
    tr = {tuple(data["flow_keys"][i]) for i in splits["train"]}
    val = {tuple(data["flow_keys"][i]) for i in splits["val"]}
    te = {tuple(data["flow_keys"][i]) for i in splits["test"]}
    assert not (tr & val)
    assert not (tr & te)
    assert not (val & te)
    print("[PASS] flow_key_stratified_split: no 5-tuple overlap")


def test_all_samples_accounted():
    data = _fake_data()
    for strategy, kwargs in [
        ("temporal", {}),
        ("entity", {"entity_key": "entities"}),
        ("flow", {}),
    ]:
        splits = make_splits(data, strategy=strategy, **kwargs)
        total = sum(len(v) for v in splits.values())
        assert total == len(data["flowstats"]), \
            f"{strategy}: lost samples {total} vs {len(data['flowstats'])}"
        # 索引互不相交
        all_idx = np.concatenate(list(splits.values()))
        assert len(all_idx) == len(set(all_idx.tolist())), \
            f"{strategy}: duplicated indices"
    print("[PASS] all splits partition samples without loss or overlap")


def test_apply_splits_shapes():
    data = _fake_data(500)
    splits = make_splits(data, strategy="flow")
    subs = apply_splits(data, splits)
    for name, sub in subs.items():
        n = len(sub["flowstats"])
        assert sub["pstats"].shape[0] == n
        assert sub["labels"]["layer_a"].shape[0] == n
        assert sub["labels"]["layer_b"].shape[0] == n
    print("[PASS] apply_splits preserves shape alignment")


if __name__ == "__main__":
    test_temporal_no_time_leak()
    test_entity_no_cross_leak()
    test_flow_key_no_leak()
    test_all_samples_accounted()
    test_apply_splits_shapes()
    print("\nAll data-leak tests passed.")
