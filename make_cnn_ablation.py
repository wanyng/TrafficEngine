import yaml
import numpy as np

src = "outputs/datasets/cicids2017_fri_mon_3class_three_features.npz"
z = np.load(src, allow_pickle=True)

sets = {
    "flowstats_only": {
        "flowstats": z["flowstats"],
        "pstats": np.zeros_like(z["pstats"]),
        "behavior": np.zeros_like(z["behavior"]),
    },
    "pstats_only": {
        "flowstats": np.zeros_like(z["flowstats"]),
        "pstats": z["pstats"],
        "behavior": np.zeros_like(z["behavior"]),
    },
    "behavior_only": {
        "flowstats": np.zeros_like(z["flowstats"]),
        "pstats": np.zeros_like(z["pstats"]),
        "behavior": z["behavior"],
    },
    "flowstats_pstats": {
        "flowstats": z["flowstats"],
        "pstats": z["pstats"],
        "behavior": np.zeros_like(z["behavior"]),
    },
    "flowstats_behavior": {
        "flowstats": z["flowstats"],
        "pstats": np.zeros_like(z["pstats"]),
        "behavior": z["behavior"],
    },
    "all_features": {
        "flowstats": z["flowstats"],
        "pstats": z["pstats"],
        "behavior": z["behavior"],
    },
}

base_cfg = yaml.safe_load(
    open("configs/cicids2017_fri_mon_3class_cnn_config.yaml", encoding="utf-8")
)

for name, arrays in sets.items():
    ds = f"outputs/datasets/cnn_ablation_{name}.npz"

    np.savez_compressed(
        ds,
        flowstats=arrays["flowstats"],
        pstats=arrays["pstats"],
        behavior=arrays["behavior"],
        layer_a=z["layer_a"],
        layer_b=z["layer_b"],
        feature_names=z["feature_names"],
        flow_keys=z["flow_keys"],
        pcap_files=z["pcap_files"] if "pcap_files" in z.files else np.array(["cicids2017"] * len(z["layer_a"])),
        timestamps=z["timestamps"],
        raw_labels=z["raw_labels"],
    )

    cfg = dict(base_cfg)
    cfg["data"] = dict(base_cfg["data"])
    cfg["output"] = dict(base_cfg["output"])

    cfg["data"]["data_dir"] = ds
    cfg["output"]["model_dir"] = f"outputs/models/cnn_ablation_{name}"
    cfg["output"]["log_dir"] = f"outputs/logs/cnn_ablation_{name}"
    cfg["output"]["report_dir"] = f"outputs/reports/cnn_ablation_{name}"
    cfg["output"]["export_onnx"] = False

    cfg_path = f"configs/cnn_ablation_{name}.yaml"

    with open(cfg_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)

    print(cfg_path)
