# PCAP Feature Ablation Report

Dataset: `outputs/datasets/cicids2017_fri_mon_2class_three_features.npz`
Samples used: 1470

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| pstats_only | 0.9977 | 0.9977 | 0.9977 | 0.9977 | 0.9977 | 0.9977 |
| behavior_only | 0.9955 | 0.9955 | 0.9955 | 0.9955 | 0.9955 | 0.9955 |
| flowstats_pstats | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| flowstats_behavior | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| all_features | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
