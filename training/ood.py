"""
training/ood.py

未知类别拒识 (open-set): 一条流与"其判定类别"训练样本的最近邻距离超过阈值时, 判为 unknown。

做法:
  1. 特征变换 z = sign(x) * log1p(|x|), 再按训练集均值/标准差标准化 (流统计量跨越多个数量级,
     对数变换后欧氏距离才有意义);
  2. 每个类别随机保留至多 n_ref 个训练流作参考样本;
  3. 距离 = 流到其判定类别参考样本的最近邻欧氏距离 (只比判定类别, 每条流计算量 n_ref x 76);
  4. 阈值 = 验证集 (已知类别) 距离的 retain 分位数, 即验证集上约 (1 - retain) 的已知流被拒识。

方法选择依据见 docs (留一类、换环境正常流量、暗网流量三种未知场景下对比了模型置信度、
kNN、原型距离、马氏距离; 全局阈值的 kNN 最近邻效果最好)。

产物为二进制文件, 供 C++ 引擎 (engine/src/ood_detector.cpp) 直接加载, 格式 (小端):
  char[8]  magic "TCOOD001"
  uint32   dim, num_classes
  float32  threshold
  float32  mu[dim], sd[dim]
  每个类别: uint32 n; float32 refs[n * dim] (已变换+标准化)
"""
from __future__ import annotations

import json
import struct

import numpy as np

MAGIC = b"TCOOD001"


def transform(X: np.ndarray) -> np.ndarray:
    X = np.asarray(X, dtype=np.float64)
    return np.sign(X) * np.log1p(np.abs(X))


class KnnOod:
    def __init__(self, num_classes: int, n_ref: int = 1000, seed: int = 0):
        self.num_classes = num_classes
        self.n_ref = n_ref
        self.seed = seed
        self.mu = self.sd = None
        self.refs: list[np.ndarray] = []
        self.threshold = float("inf")
        self.retain = None

    def fit(self, X: np.ndarray, y: np.ndarray) -> "KnnOod":
        Z = transform(X)
        self.mu, self.sd = Z.mean(0), Z.std(0) + 1e-6
        Zs = ((Z - self.mu) / self.sd).astype(np.float32)
        rng = np.random.default_rng(self.seed)
        self.refs = []
        for c in range(self.num_classes):
            zc = Zs[y == c]
            if len(zc) > self.n_ref:
                zc = zc[np.sort(rng.choice(len(zc), self.n_ref, replace=False))]
            self.refs.append(np.ascontiguousarray(zc))
        return self

    def distance(self, X: np.ndarray, pred: np.ndarray) -> np.ndarray:
        """每条流到其判定类别参考样本的最近邻距离; 该类无参考样本时为 inf。"""
        Zs = ((transform(X) - self.mu) / self.sd).astype(np.float32)
        pred = np.asarray(pred)
        d = np.full(len(Zs), np.inf, dtype=np.float64)
        for c in np.unique(pred):
            ref = self.refs[int(c)] if 0 <= int(c) < self.num_classes else None
            if ref is None or not len(ref):
                continue
            sel = np.where(pred == c)[0]
            rn = (ref.astype(np.float64) ** 2).sum(1)
            for s in range(0, len(sel), 4096):
                q = Zs[sel[s:s + 4096]].astype(np.float64)
                d2 = (q ** 2).sum(1)[:, None] + rn[None, :] - 2.0 * q @ ref.T.astype(np.float64)
                d[sel[s:s + 4096]] = np.sqrt(np.maximum(d2.min(1), 0.0))
        return d

    def calibrate(self, X_val: np.ndarray, pred_val: np.ndarray, retain: float = 0.97) -> float:
        d = self.distance(X_val, pred_val)
        self.threshold = float(np.quantile(d[np.isfinite(d)], retain))
        self.retain = retain
        return self.threshold

    def is_unknown(self, X: np.ndarray, pred: np.ndarray) -> np.ndarray:
        return self.distance(X, pred) > self.threshold

    def save(self, path: str):
        dim = len(self.mu)
        with open(path, "wb") as fh:
            fh.write(MAGIC)
            fh.write(struct.pack("<IIf", dim, self.num_classes, self.threshold))
            fh.write(self.mu.astype("<f4").tobytes())
            fh.write(self.sd.astype("<f4").tobytes())
            for r in self.refs:
                fh.write(struct.pack("<I", len(r)))
                fh.write(np.asarray(r, dtype="<f4").tobytes())

    @classmethod
    def load(cls, path: str) -> "KnnOod":
        with open(path, "rb") as fh:
            buf = fh.read()
        if buf[:8] != MAGIC:
            raise ValueError(f"{path} 不是 TCOOD001 格式")
        dim, nc, thr = struct.unpack_from("<IIf", buf, 8)
        off = 20
        mu = np.frombuffer(buf, "<f4", dim, off).astype(np.float64); off += 4 * dim
        sd = np.frombuffer(buf, "<f4", dim, off).astype(np.float64); off += 4 * dim
        o = cls(nc)
        o.mu, o.sd, o.threshold = mu, sd, float(thr)
        for _ in range(nc):
            (n,) = struct.unpack_from("<I", buf, off); off += 4
            o.refs.append(np.frombuffer(buf, "<f4", n * dim, off).reshape(n, dim).copy()); off += 4 * n * dim
        return o


def fit_and_save(X_tr, y_tr, X_val, pred_val, y_val, num_classes, class_names, path, retain=0.97,
                 n_ref=1000, report_path=None) -> dict:
    """训练集建参考样本、验证集校准阈值并保存; 返回校准报告 (各类在验证集上的拒识率)。"""
    ood = KnnOod(num_classes, n_ref=n_ref).fit(X_tr, y_tr)
    thr = ood.calibrate(X_val, pred_val, retain)
    ood.save(path)
    unk = ood.is_unknown(X_val, pred_val)
    rep = {
        "method": "kNN 最近邻距离 (判定类别的训练参考样本, log1p + 标准化)",
        "retain": retain, "threshold": round(thr, 6), "n_ref_per_class": n_ref,
        "refs": {class_names[c]: int(len(r)) for c, r in enumerate(ood.refs)},
        "val_reject_rate": round(float(unk.mean()), 4),
        "val_reject_rate_by_class": {class_names[c]: round(float(unk[y_val == c].mean()), 4)
                                     for c in range(num_classes) if (y_val == c).any()},
        "val_errors_rejected": round(float(unk[pred_val != y_val].mean()), 4) if (pred_val != y_val).any() else None,
    }
    if report_path:
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=2)
    return rep
