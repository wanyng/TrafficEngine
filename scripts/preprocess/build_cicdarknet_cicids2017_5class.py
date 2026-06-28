#!/usr/bin/env python3
"""Build a 5-class public-data NPZ from CICDarknet2020 and CIC-IDS2017.

Layer A:
  0=vpn, 1=tor, 2=emotet, 3=nikto, 4=normal

By default this emits a flowstats-only dataset. PSTATS and behavior are set to
zero for every row so the model cannot infer the class from source modality.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from features.flowstats import FLOWSTATSExtractor


CLASS_NAMES = {
    0: "vpn",
    1: "tor",
    2: "emotet",
    3: "nikto",
    4: "normal",
}

OLD_CIC_TO_NEW = {
    14: 2,  # emotet
    13: 3,  # nikto
    22: 4,  # normal
}


def _sample_indices(labels: np.ndarray, label: int, n: int, rng: np.random.Generator) -> np.ndarray:
    idx = np.flatnonzero(labels == label)
    if len(idx) < n:
        raise RuntimeError(f"class {label} has only {len(idx)} rows, need {n}")
    return rng.choice(idx, size=n, replace=False)


def _stringify_rows(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=object)
    if values.ndim == 1:
        return np.array([str(x) for x in values], dtype=object)
    return np.array([":".join(str(x) for x in row) for row in values], dtype=object)


def _load_darknet(path: str, samples_per_class: int, rng: np.random.Generator) -> dict:
    df = pd.read_parquet(path)
    if "Label" not in df.columns:
        raise ValueError("CICDarknet2020 parquet must contain a Label column")

    feature_cols = [c for c in df.columns if c not in {"Protocol", "Label", "Label.1"}]
    if len(feature_cols) != len(FLOWSTATSExtractor.STANDARD_FEATURES):
        raise ValueError(
            f"expected {len(FLOWSTATSExtractor.STANDARD_FEATURES)} flow feature columns, "
            f"got {len(feature_cols)}"
        )

    raw = df["Label"].astype(str).str.strip().values
    out_parts = []
    for raw_label, layer_a in [("VPN", 0), ("Tor", 1)]:
        idx = _sample_indices(raw, raw_label, samples_per_class, rng)
        flowstats = df.iloc[idx][feature_cols].apply(pd.to_numeric, errors="coerce")
        flowstats = flowstats.fillna(0).to_numpy(dtype=np.float32)
        flowstats = np.nan_to_num(flowstats, nan=0.0, posinf=0.0, neginf=0.0)
        out_parts.append({
            "flowstats": flowstats,
            "layer_a": np.full(samples_per_class, layer_a, dtype=np.int64),
            "layer_b": np.full(samples_per_class, 1, dtype=np.int64),
            "raw_labels": np.array([CLASS_NAMES[layer_a]] * samples_per_class),
            "source_dataset": np.array(["CICDarknet2020"] * samples_per_class),
            "source_format": np.array(["parquet_flowstats"] * samples_per_class),
            "flow_keys": np.array(
                [f"cicdarknet2020:{CLASS_NAMES[layer_a]}:{int(i)}" for i in idx],
                dtype=object,
            ),
            "pcap_files": np.array([path] * samples_per_class),
            "timestamps": np.zeros(samples_per_class, dtype=np.int64),
            "mapping_confidence": np.array(["direct"] * samples_per_class),
        })

    return _concat_parts(out_parts)


def _load_cicids(path: str, samples_per_class: int, rng: np.random.Generator) -> dict:
    z = np.load(path, allow_pickle=True)
    old_a = z["layer_a"].astype(np.int64)

    selected = []
    new_labels = []
    for old_label, new_label in OLD_CIC_TO_NEW.items():
        idx = _sample_indices(old_a, old_label, samples_per_class, rng)
        selected.append(idx)
        new_labels.extend([new_label] * samples_per_class)

    idx = np.concatenate(selected)
    flowstats = z["flowstats"][idx].astype(np.float32)
    flowstats = np.nan_to_num(flowstats, nan=0.0, posinf=0.0, neginf=0.0)
    layer_a = np.asarray(new_labels, dtype=np.int64)
    layer_b = np.where(layer_a == 4, 0, 2).astype(np.int64)

    def _take_or_default(key: str, default):
        if key in z.files:
            return z[key][idx]
        return default

    return {
        "flowstats": flowstats,
        "layer_a": layer_a,
        "layer_b": layer_b,
        "raw_labels": np.array([CLASS_NAMES[int(x)] for x in layer_a]),
        "source_dataset": np.array(["CIC-IDS2017"] * len(idx)),
        "source_format": np.array(["pcap_npz_flowstats"] * len(idx)),
        "flow_keys": _stringify_rows(_take_or_default(
            "flow_keys",
            np.array([f"cicids2017:{i}" for i in range(len(idx))], dtype=object),
        )),
        "pcap_files": _take_or_default(
            "pcap_files",
            np.array([path] * len(idx)),
        ),
        "timestamps": _take_or_default(
            "timestamps",
            np.zeros(len(idx), dtype=np.int64),
        ).astype(np.int64),
        "mapping_confidence": np.array(["proxy"] * len(idx)),
    }


def _concat_parts(parts: list[dict]) -> dict:
    keys = parts[0].keys()
    return {k: np.concatenate([p[k] for p in parts]) for k in keys}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build CICDarknet2020 + CIC-IDS2017 5-class NPZ")
    parser.add_argument(
        "--darknet",
        default="datasets/cicdarknet2020/datasets/dhoogla/cicdarknet2020/versions/3/cicdarknet2020.parquet",
    )
    parser.add_argument(
        "--cicids",
        default="outputs/datasets/cicids2017_fri_mon_3class_three_features.npz",
    )
    parser.add_argument(
        "--out",
        default="outputs/datasets/cicdarknet_cicids2017_5class_735.npz",
    )
    parser.add_argument("--samples-per-class", type=int, default=735)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rng = np.random.default_rng(args.seed)
    darknet = _load_darknet(args.darknet, args.samples_per_class, rng)
    cicids = _load_cicids(args.cicids, args.samples_per_class, rng)
    data = _concat_parts([darknet, cicids])

    order = rng.permutation(len(data["layer_a"]))
    for key in list(data.keys()):
        data[key] = data[key][order]

    n = len(data["layer_a"])
    pstats = np.zeros((n, 30, 3), dtype=np.float32)
    behavior = np.zeros((n, 30), dtype=np.float32)
    modality_mask = np.tile(np.array([[1, 0, 0]], dtype=np.int64), (n, 1))

    out_path = Path(args.out)
    os.makedirs(out_path.parent, exist_ok=True)
    np.savez_compressed(
        out_path,
        flowstats=data["flowstats"],
        pstats=pstats,
        behavior=behavior,
        layer_a=data["layer_a"],
        layer_b=data["layer_b"],
        feature_names=np.array(FLOWSTATSExtractor.STANDARD_FEATURES),
        flow_keys=data["flow_keys"],
        pcap_files=data["pcap_files"],
        timestamps=data["timestamps"],
        raw_labels=data["raw_labels"],
        source_dataset=data["source_dataset"],
        source_format=data["source_format"],
        mapping_confidence=data["mapping_confidence"],
        modality_mask=modality_mask,
    )

    labels, counts = np.unique(data["layer_a"], return_counts=True)
    print({
        "output": str(out_path),
        "samples": int(n),
        "layer_a": {CLASS_NAMES[int(k)]: int(v) for k, v in zip(labels, counts)},
        "layer_b": dict(zip(*[x.astype(int).tolist() for x in np.unique(data["layer_b"], return_counts=True)])),
    })


if __name__ == "__main__":
    main()
