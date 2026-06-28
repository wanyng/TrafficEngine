#!/usr/bin/env python3
"""按流规则过滤已抽取的 PCAP npz 数据集。"""

from __future__ import annotations

import argparse
import os

import numpy as np


def _flow_matches_pair(flow_key, endpoint_a: str, endpoint_b: str) -> bool:
    src, _sp, dst, _dp, _proto = flow_key.tolist() if hasattr(flow_key, "tolist") else flow_key
    return {str(src), str(dst)} == {endpoint_a, endpoint_b}


def main() -> None:
    parser = argparse.ArgumentParser(description="过滤 npz 中的流并可重写 layer_b")
    parser.add_argument("--in", dest="input_path", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--endpoint-a", default="192.168.100.10")
    parser.add_argument("--endpoint-b", default="192.169.100.1")
    parser.add_argument("--layer-b", type=int, default=None,
                        help="可选: 将保留流的 layer_b 重写为指定值，如 C2_control=2")
    args = parser.parse_args()

    z = np.load(args.input_path, allow_pickle=True)
    flow_keys = z["flow_keys"]
    keep = np.array([
        _flow_matches_pair(k, args.endpoint_a, args.endpoint_b)
        for k in flow_keys
    ], dtype=bool)

    if not keep.any():
        raise RuntimeError("No flows matched the requested endpoint pair")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    payload = {}
    for key in z.files:
        value = z[key]
        if key in {"flowstats", "pstats", "behavior", "layer_a", "layer_b",
                   "flow_keys", "pcap_files", "timestamps", "raw_labels"}:
            payload[key] = value[keep]
        else:
            payload[key] = value

    if args.layer_b is not None:
        payload["layer_b"] = np.full(len(payload["layer_a"]), args.layer_b, dtype=np.int64)

    np.savez_compressed(args.out, **payload)

    labels, counts = np.unique(payload["layer_a"], return_counts=True)
    print({
        "input": args.input_path,
        "output": args.out,
        "kept": int(keep.sum()),
        "dropped": int((~keep).sum()),
        "layer_a": dict(zip(labels.astype(int).tolist(), counts.astype(int).tolist())),
        "layer_b": dict(zip(*[x.astype(int).tolist() for x in np.unique(payload["layer_b"], return_counts=True)])),
    })


if __name__ == "__main__":
    main()
