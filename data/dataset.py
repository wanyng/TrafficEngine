import numpy as np
import torch
from torch.utils.data import Dataset, DataLoader, WeightedRandomSampler
from sklearn.model_selection import train_test_split
import logging
from .label_utils import schema_num_classes

logger = logging.getLogger(__name__)


def _split_by_group(indices: np.ndarray, labels_a: np.ndarray, groups: np.ndarray,
                    train_ratio: float, val_ratio: float, seed: int) -> tuple:
    rng = np.random.default_rng(seed)
    train_groups, val_groups, test_groups = set(), set(), set()

    unique_groups = np.array(sorted(set(groups.tolist())))
    group_to_label = {}
    for g in unique_groups:
        y = labels_a[groups == g]
        vals, counts = np.unique(y, return_counts=True)
        group_to_label[g] = int(vals[np.argmax(counts)])

    for cls in sorted(set(group_to_label.values())):
        cls_groups = [g for g, y in group_to_label.items() if y == cls]
        rng.shuffle(cls_groups)
        n = len(cls_groups)
        if n == 1:
            train_groups.update(cls_groups)
            continue

        n_train = max(1, int(round(n * train_ratio)))
        n_val = int(round(n * val_ratio))
        if n >= 3:
            n_val = max(1, n_val)
        n_train = min(n_train, n - n_val - 1 if n - n_val > 1 else n - 1)
        n_train = max(1, n_train)

        train_groups.update(cls_groups[:n_train])
        val_groups.update(cls_groups[n_train:n_train + n_val])
        test_groups.update(cls_groups[n_train + n_val:])

    train_idx = indices[np.isin(groups, list(train_groups))]
    val_idx = indices[np.isin(groups, list(val_groups))]
    test_idx = indices[np.isin(groups, list(test_groups))]
    return train_idx, val_idx, test_idx


def make_split_indices(data: dict, config: dict) -> dict:
    """Create train/val/test indices before feature normalization."""
    data_cfg = config.get("data", {})
    labels = data["labels"]
    n = len(data["flowstats"])

    train_ratio = data_cfg.get("train_ratio", 0.7)
    val_ratio = data_cfg.get("val_ratio", 0.15)
    seed = data_cfg.get("random_seed", 42)
    split_method = data_cfg.get("split_method", "stratified")

    indices = np.arange(n)

    if split_method == "group" and data.get("pcap_files") is not None:
        groups = np.asarray(data["pcap_files"]).astype(str)
        train_idx, val_idx, test_idx = _split_by_group(
            indices, labels["layer_a"], groups, train_ratio, val_ratio, seed
        )
    elif split_method == "stratified":
        stratify_labels = labels["layer_a"]
        counts = np.bincount(stratify_labels.astype(int))
        present_counts = counts[counts > 0]
        min_count = int(present_counts.min()) if present_counts.size else 0
        use_stratify = stratify_labels if min_count >= 3 else None

        train_idx, temp_idx = train_test_split(
            indices, train_size=train_ratio,
            stratify=use_stratify, random_state=seed
        )
        val_relative = val_ratio / (1 - train_ratio)
        strat_temp = stratify_labels[temp_idx] if use_stratify is not None else None
        try:
            val_idx, test_idx = train_test_split(
                temp_idx, train_size=val_relative,
                stratify=strat_temp, random_state=seed
            )
        except ValueError:
            val_idx, test_idx = train_test_split(
                temp_idx, train_size=val_relative, random_state=seed
            )
    else:
        np.random.seed(seed)
        np.random.shuffle(indices)
        n_train = int(n * train_ratio)
        n_val = int(n * val_ratio)
        train_idx = indices[:n_train]
        val_idx = indices[n_train:n_train + n_val]
        test_idx = indices[n_train + n_val:]

    return {
        "train": np.asarray(train_idx, dtype=np.int64),
        "val": np.asarray(val_idx, dtype=np.int64),
        "test": np.asarray(test_idx, dtype=np.int64),
    }


class TrafficDataset(Dataset):

    def __init__(self, flowstats: np.ndarray, labels: dict,
                 pstats: np.ndarray = None, behavior: np.ndarray = None,
                 augmentor=None):
        """
        Args:
            flowstats: (N, D)
            labels: {"layer_a": (N,), "layer_b": (N,)}
            pstats: (N, seq_len, 3)
            augmentor: 数据增强器，optional
        """
        self.flowstats = torch.FloatTensor(flowstats)
        self.labels_a = torch.LongTensor(labels["layer_a"])
        self.labels_b = torch.LongTensor(labels["layer_b"])

        if pstats is not None:
            self.pstats = torch.FloatTensor(pstats)
            self.has_pstats = True
        else:
            self.has_pstats = False

        if behavior is not None:
            self.behavior = torch.FloatTensor(behavior)
            self.has_behavior = True
        else:
            self.has_behavior = False

        self.augmentor = augmentor

    def __len__(self):
        return len(self.flowstats)

    def __getitem__(self, idx):
        flowstats = self.flowstats[idx]
        label_a = self.labels_a[idx]
        label_b = self.labels_b[idx]

        if self.has_pstats:
            pstats = self.pstats[idx]
            if self.augmentor is not None:
                pstats_np = pstats.numpy()
                pstats_np = self.augmentor.augment_pstats(pstats_np)
                pstats = torch.FloatTensor(pstats_np)
        else:
            pstats = torch.zeros(30, 3)

        if self.has_behavior:
            behavior = self.behavior[idx]
        else:
            behavior = torch.zeros(0)

        if self.augmentor is not None:
            fs_np = flowstats.numpy()
            fs_np = self.augmentor.augment_flowstats(fs_np)
            flowstats = torch.FloatTensor(fs_np)

        return {
            "flowstats": flowstats,
            "pstats": pstats,
            "behavior": behavior,
            "label_a": label_a,
            "label_b": label_b,
        }


def create_dataloaders(data: dict, config: dict, augmentor=None) -> dict:
    """
    创建训练/验证/测试集
    """
    data_cfg = config.get("data", {})
    train_cfg = config.get("training", {})

    flowstats = data["flowstats"]
    pstats = data.get("pstats")
    behavior = data.get("behavior")
    labels = data["labels"]
    split_indices = data.get("_split_indices")
    if split_indices is None:
        split_indices = make_split_indices(data, config)

    train_idx = split_indices["train"]
    val_idx = split_indices["val"]
    test_idx = split_indices["test"]

    logger.info(f"Split: train={len(train_idx)}, val={len(val_idx)}, test={len(test_idx)}")

    def _make_subset(idx):
        sub_labels = {k: v[idx] for k, v in labels.items()}
        sub_pstats = pstats[idx] if pstats is not None else None
        sub_behavior = behavior[idx] if behavior is not None else None
        return flowstats[idx], sub_pstats, sub_behavior, sub_labels

    train_fs, train_ps, train_beh, train_labels = _make_subset(train_idx)
    val_fs, val_ps, val_beh, val_labels = _make_subset(val_idx)
    test_fs, test_ps, test_beh, test_labels = _make_subset(test_idx)

    train_dataset = TrafficDataset(train_fs, train_labels, train_ps, train_beh, augmentor)
    val_dataset = TrafficDataset(val_fs, val_labels, val_ps, val_beh, augmentor=None)
    test_dataset = TrafficDataset(test_fs, test_labels, test_ps, test_beh, augmentor=None)

    batch_size = train_cfg.get("batch_size", 256)

    # 类别平衡采样器optional
    train_sampler = None
    shuffle = True
    if train_cfg.get("class_balanced_sampling", False):
        class_counts = np.bincount(train_labels["layer_a"])
        class_weights = 1.0 / (class_counts + 1)
        sample_weights = class_weights[train_labels["layer_a"]]
        train_sampler = WeightedRandomSampler(
            weights=torch.DoubleTensor(sample_weights),
            num_samples=len(train_dataset),
            replacement=True,
        )
        shuffle = False

    train_loader = DataLoader(
        train_dataset, batch_size=batch_size,
        shuffle=shuffle, sampler=train_sampler,
        num_workers=0, pin_memory=True, drop_last=True,
    )
    val_loader = DataLoader(
        val_dataset, batch_size=batch_size * 2,
        shuffle=False, num_workers=0, pin_memory=True,
    )
    test_loader = DataLoader(
        test_dataset, batch_size=batch_size * 2,
        shuffle=False, num_workers=0, pin_memory=True,
    )

    model_cfg = config.get("model", {})
    num_classes = {
        "a": max(int(labels["layer_a"].max()) + 1, model_cfg.get("num_classes_a", schema_num_classes()[0])),
        "b": max(int(labels["layer_b"].max()) + 1, model_cfg.get("num_classes_b", schema_num_classes()[1])),
    }

    # 计算类别权重算loss,sqrt(1/freq) 缩放, 再 clip 到 [1/max_ratio, max_ratio]
    min_samples = train_cfg.get("class_weight_min_samples", 50)
    max_ratio = train_cfg.get("class_weight_max_ratio", 10.0)
    disable_class_weight = train_cfg.get("disable_class_weight", False)

    class_weights = {}
    for layer, n_cls in [("layer_a", num_classes["a"]), ("layer_b", num_classes["b"])]:
        counts = np.bincount(train_labels[layer], minlength=n_cls).astype(np.float64)
        usable = counts >= min_samples
        weights = np.zeros(n_cls, dtype=np.float64)

        if disable_class_weight or not usable.any():
            weights[counts > 0] = 1.0 
        else:
            inv = 1.0 / np.sqrt(counts[usable])
            inv = inv / inv.mean()
            inv = np.clip(inv, 1.0 / max_ratio, max_ratio)
            weights[usable] = inv
            weights[(counts > 0) & ~usable] = 1.0

        class_weights[layer] = torch.FloatTensor(weights)

    for layer in ["layer_a", "layer_b"]:
        counts = np.bincount(train_labels[layer], minlength=class_weights[layer].shape[0])
        dropped = [int(i) for i, c in enumerate(counts) if 0 < c < min_samples]
        if dropped:
            logger.info(f"  {layer}: classes {dropped} have <{min_samples} samples, "
                        f"weight=1.0 (no amplification)")

    return {
        "train": train_loader,
        "val": val_loader,
        "test": test_loader,
        "num_classes": num_classes,
        "class_weights": class_weights,
        "feature_dim": flowstats.shape[1],
        "behavior_dim": 0 if behavior is None else behavior.shape[1],
    }
