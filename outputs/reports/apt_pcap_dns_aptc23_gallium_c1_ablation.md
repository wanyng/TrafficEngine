# PCAP Feature Ablation Report

Dataset: `outputs/datasets/apt_pcap_dns_aptc23_gallium_c1.npz`
Samples used: 36

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 1.0000 |
| pstats_only | 0.7500 | 0.7333 | 0.7667 | 0.0000 | 0.0000 | 0.7500 |
| behavior_only | 0.6250 | 0.3846 | 0.5769 | 0.0000 | 0.0000 | 0.6250 |
| flowstats_pstats | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 1.0000 |
| flowstats_behavior | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 1.0000 |
| all_features | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 1.0000 |
