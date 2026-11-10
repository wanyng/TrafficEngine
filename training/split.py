"""
训练 / 验证 / 测试划分。

method="group" (默认, 交付评估口径):
  以 (层A, 层B) 为分层单位, 每层内:
  - pcap 文件数 >= min_files: 按文件划分, 同一 pcap 的流只落在一个集合, 避免同一会话
    的流同时出现在训练与测试中; 文件随机排序后按流数缺口贪心分配, 使各集合的流数
    接近目标比例, 且验证/测试至少各有 1 个文件。
  - 文件数不足 (如只有一份长时间抓包): 每个文件内按首包时间切分, 前段训练、
    中段验证、末段测试, 测试集只含"未来"的流。
method="stratified": 旧口径, 按层A分层的流级随机划分 (同一 pcap 的流可跨集合, 偏乐观)。
"""
from __future__ import annotations

import collections

import numpy as np
from sklearn.model_selection import train_test_split

SPLITS = ("train", "val", "test")


def _flow_level_stratified(layer_a: np.ndarray, ratios, seed: int) -> dict:
    idx = np.arange(len(layer_a))
    counts = np.bincount(layer_a)
    strat = layer_a if counts[counts > 0].min() >= 3 else None
    train_idx, temp_idx = train_test_split(idx, train_size=ratios[0], stratify=strat, random_state=seed)
    rel = ratios[1] / (ratios[1] + ratios[2])
    try:
        val_idx, test_idx = train_test_split(temp_idx, train_size=rel,
                                             stratify=layer_a[temp_idx] if strat is not None else None,
                                             random_state=seed)
    except ValueError:
        val_idx, test_idx = train_test_split(temp_idx, train_size=rel, random_state=seed)
    return {"train": train_idx, "val": val_idx, "test": test_idx}


def make_split(layer_a, layer_b, pcap_files, timestamps, method: str = "group",
               ratios=(0.7, 0.15, 0.15), min_files: int = 10, seed: int = 42) -> tuple[dict, dict]:
    """返回 ({train,val,test: 下标数组}, 划分说明)。结果只依赖输入与 seed, 可复现。"""
    layer_a = np.asarray(layer_a, dtype=np.int64)
    layer_b = np.asarray(layer_b, dtype=np.int64)
    if method == "stratified":
        split = _flow_level_stratified(layer_a, ratios, seed)
        return split, {"method": "stratified", "strata": {}}
    if method != "group":
        raise ValueError(f"未知划分方式: {method}")

    pcap_files = np.asarray([str(x) for x in pcap_files])
    timestamps = np.asarray(timestamps, dtype=np.int64)
    ratios = np.asarray(ratios, dtype=np.float64)
    assign = np.full(len(layer_a), -1, dtype=np.int64)
    info = {"method": "group", "min_files": min_files, "ratios": ratios.tolist(), "strata": {}}

    strata = collections.defaultdict(list)
    for i, key in enumerate(zip(layer_a.tolist(), layer_b.tolist())):
        strata[key].append(i)

    for (a, b), rows in sorted(strata.items()):
        rows = np.asarray(rows)
        by_file = collections.defaultdict(list)
        for i in rows:
            by_file[pcap_files[i]].append(i)
        files = sorted(by_file)
        if len(files) >= min_files:
            rng = np.random.default_rng([seed, a, b])
            order = [files[k] for k in rng.permutation(len(files))]
            target = ratios * len(rows)
            got = np.zeros(3)
            for pos, f in enumerate(order):
                # 先保证测试、验证各有 1 个文件, 其余按流数缺口最大的集合分配
                k = 2 if pos == 0 else 1 if pos == 1 else int(np.argmax(target - got))
                assign[by_file[f]] = k
                got[k] += len(by_file[f])
            mode = "file"
        else:
            for f in files:
                idx = np.asarray(by_file[f])
                idx = idx[np.lexsort((idx, timestamps[idx]))]     # 首包时间升序, 同时刻按原顺序
                c1 = int(round(len(idx) * ratios[0]))
                c2 = int(round(len(idx) * (ratios[0] + ratios[1])))
                assign[idx[:c1]], assign[idx[c1:c2]], assign[idx[c2:]] = 0, 1, 2
            mode = "time"
        n = np.bincount(assign[rows], minlength=3)
        nf = [len({pcap_files[i] for i in rows[assign[rows] == k]}) for k in range(3)]
        info["strata"][f"{a}/{b}"] = {"mode": mode, "files": len(files),
                                      "flows": dict(zip(SPLITS, n.tolist())),
                                      "files_per_split": dict(zip(SPLITS, nf))}

    assert (assign >= 0).all()
    split = {name: np.where(assign == k)[0] for k, name in enumerate(SPLITS)}
    return split, info


def row_identities(pcap_files, flow_keys, timestamps) -> list[tuple]:
    """流在数据集中的身份: (pcap 文件, 五元组, 首包毫秒)。用于跨步骤 (训练/规则/评估) 对齐同一批流。"""
    return [(str(f), tuple(str(x) for x in k), int(t)) for f, k, t in zip(pcap_files, flow_keys, timestamps)]


def split_mask(d: dict, split_npz: str) -> np.ndarray:
    """返回 d 中属于 split_npz (如 split_test.npz) 的行掩码。"""
    sp = np.load(split_npz, allow_pickle=True)
    want = collections.Counter(row_identities(sp["pcap_files"], sp["flow_keys"], sp["timestamps"]))
    mask = np.zeros(len(d["pcap_files"]), dtype=bool)
    for i, ident in enumerate(row_identities(d["pcap_files"], d["flow_keys"], d["timestamps"])):
        if want[ident] > 0:
            want[ident] -= 1
            mask[i] = True
    return mask
