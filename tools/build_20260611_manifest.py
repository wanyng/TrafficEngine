#!/usr/bin/env python3
"""Build an explicit manifest for the 20260611 lab PCAP directory."""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml


LABELS = {
    "antsword": ("antsword", None),
    "behinder": ("behinder", None),
    "godzilla": ("godzilla", None),
    "cs_beacon": ("cobalt_strike", None),
    "ligolo": ("ligolo_ng", "C1_tunnel"),
    "nikto": ("nikto", "C3_scan"),
    "clash": ("clash", "C1_tunnel"),
    "v2ray": ("v2ray", "C1_tunnel"),
    "shadowsocks": ("shadowsocks", "C1_tunnel"),
    "tor": ("tor", "C1_tunnel"),
}

BEHAVIOR_TO_LAYER_B = {
    "tunnel": "C1_tunnel",
    "c2": "C2_control",
    "scan": "C3_scan",
    "exfil": "C4_exfiltration",
}


def infer_labels(root: Path, pcap: Path) -> tuple[str, str]:
    rel = pcap.relative_to(root)
    parts = rel.parts
    tool = parts[0]
    if tool not in LABELS:
        raise ValueError(f"Unsupported tool directory: {pcap}")

    layer_a, default_b = LABELS[tool]
    layer_b = default_b
    if len(parts) > 2:
        behavior = parts[1]
        layer_b = BEHAVIOR_TO_LAYER_B.get(behavior, layer_b)
    if layer_b is None:
        raise ValueError(f"Missing behavior label for: {pcap}")
    return layer_a, layer_b


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default="datasets/20260611/dataset/dataset/raw_pcap",
        help="Root PCAP directory.",
    )
    parser.add_argument(
        "--out",
        default="datasets/20260611/dataset/dataset/manifest.yaml",
        help="Output manifest path.",
    )
    args = parser.parse_args()

    root = Path(args.root)
    pcaps = sorted(root.rglob("*.pcap"))
    basenames = [p.name for p in pcaps]
    duplicates = sorted({name for name in basenames if basenames.count(name) > 1})
    if duplicates:
        raise ValueError(f"Duplicate PCAP basenames not supported: {duplicates[:10]}")

    manifest = {}
    for pcap in pcaps:
        layer_a, layer_b = infer_labels(root, pcap)
        manifest[pcap.name] = {"layer_a": layer_a, "layer_b": layer_b}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        yaml.safe_dump(manifest, f, allow_unicode=False, sort_keys=True)
    print(f"wrote {len(manifest)} entries to {out}")


if __name__ == "__main__":
    main()
