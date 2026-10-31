# PCAP Feature Ablation Report

Dataset: `outputs/datasets/cicids2017_fri_mon_3class_three_features.npz`
Samples used: 2205

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.9804 | 0.9803 | 0.9804 | 0.9804 | 0.9803 | 0.9804 |
| pstats_only | 0.9789 | 0.9788 | 0.9789 | 0.9789 | 0.9788 | 0.9789 |
| behavior_only | 0.9683 | 0.9683 | 0.9683 | 0.9683 | 0.9683 | 0.9683 |
| flowstats_pstats | 0.9773 | 0.9773 | 0.9773 | 0.9773 | 0.9773 | 0.9773 |
| flowstats_behavior | 0.9789 | 0.9788 | 0.9788 | 0.9789 | 0.9788 | 0.9789 |
| all_features | 0.9804 | 0.9803 | 0.9804 | 0.9804 | 0.9803 | 0.9804 |
