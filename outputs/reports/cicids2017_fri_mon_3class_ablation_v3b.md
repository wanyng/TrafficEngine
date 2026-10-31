# PCAP Feature Ablation Report

Dataset: `outputs/datasets/cicids2017_fri_mon_3class_three_features.npz`
Samples used: 2205

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.9804 | 0.9803 | 0.9804 | 0.9789 | 0.9763 | 0.9743 |
| pstats_only | 0.9789 | 0.9788 | 0.9789 | 0.9622 | 0.9584 | 0.9532 |
| behavior_only | 0.9683 | 0.9683 | 0.9683 | 0.9683 | 0.9642 | 0.9622 |
| flowstats_pstats | 0.9773 | 0.9773 | 0.9773 | 0.9789 | 0.9763 | 0.9713 |
| flowstats_behavior | 0.9789 | 0.9788 | 0.9788 | 0.9789 | 0.9763 | 0.9728 |
| all_features | 0.9804 | 0.9803 | 0.9804 | 0.9789 | 0.9763 | 0.9743 |
