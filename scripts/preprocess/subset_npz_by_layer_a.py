#!/usr/bin/env python3
"""按 layer_a 类别筛选 npz。"""

from __future__ import annotations

import argparse
import os

import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser(description="Subset npz by layer_a labels")
    parser.add_argument("--in", dest="input_path", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--classes", required=True,
                        help="逗号分隔 layer_a id，如 16,19")
    args = parser.parse_args()

    keep_classes = {int(x) for x in args.classes.split(",") if x.strip()}
    z = np.load(args.input_path, allow_pickle=True)
    keep = np.isin(z["layer_a"], sorted(keep_classes))
    if not keep.any():
        raise RuntimeError("No rows matched requested classes")

    payload = {}
    row_keys = {
        "flowstats", "pstats", "behavior", "layer_a", "layer_b", "flow_keys",
        "pcap_files", "timestamps", "raw_labels", "dns_qname",
    }
    for key in z.files:
        payload[key] = z[key][keep] if key in row_keys else z[key]

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    np.savez_compressed(args.out, **payload)
    labels, counts = np.unique(payload["layer_a"], return_counts=True)
    print({
        "input": args.input_path,
        "output": args.out,
        "kept": int(keep.sum()),
        "layer_a": dict(zip(labels.astype(int).tolist(), counts.astype(int).tolist())),
    })


if __name__ == "__main__":
    main()
