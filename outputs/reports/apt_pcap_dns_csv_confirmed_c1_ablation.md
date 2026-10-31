# PCAP Feature Ablation Report

Dataset: `outputs/datasets/apt_pcap_dns_csv_confirmed_c1.npz`
Samples used: 44

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.5000 | 0.3750 | 0.6250 | 0.0000 | 0.0000 | 0.5000 |
| pstats_only | 0.6250 | 0.4167 | 0.7500 | 0.0000 | 0.0000 | 0.6250 |
| behavior_only | 0.6250 | 0.2778 | 0.6250 | 0.0000 | 0.0000 | 0.6250 |
| flowstats_pstats | 0.6250 | 0.4167 | 0.7500 | 0.0000 | 0.0000 | 0.6250 |
| flowstats_behavior | 0.7500 | 0.4500 | 0.8500 | 0.0000 | 0.0000 | 0.7500 |
| all_features | 0.7500 | 0.4500 | 0.8500 | 0.0000 | 0.0000 | 0.7500 |
