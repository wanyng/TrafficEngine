# PCAP Feature Ablation Report

Dataset: `outputs/datasets/cicids2017_fri_mon_4event_three_features.npz`
Samples used: 2940

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.9909 | 0.9909 | 0.9909 | 0.0000 | 0.0000 | 0.9909 |
| pstats_only | 0.9785 | 0.9785 | 0.9784 | 0.0000 | 0.0000 | 0.9785 |
| behavior_only | 0.9853 | 0.9853 | 0.9853 | 0.0000 | 0.0000 | 0.9853 |
| flowstats_pstats | 0.9921 | 0.9921 | 0.9921 | 0.0000 | 0.0000 | 0.9921 |
| flowstats_behavior | 0.9887 | 0.9887 | 0.9887 | 0.0000 | 0.0000 | 0.9887 |
| all_features | 0.9887 | 0.9887 | 0.9887 | 0.0000 | 0.0000 | 0.9887 |
