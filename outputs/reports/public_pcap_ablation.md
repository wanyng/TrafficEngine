# PCAP Feature Ablation Report

Dataset: `outputs/datasets/public_pcap_test.npz`
Samples used: 3000

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.7111 | 0.7105 | 0.7105 | 0.7111 | 0.7105 | 0.7111 |
| pstats_only | 0.7078 | 0.7074 | 0.7074 | 0.7078 | 0.7074 | 0.7078 |
| behavior_only | 0.6933 | 0.6925 | 0.6925 | 0.6933 | 0.6925 | 0.6933 |
| flowstats_pstats | 0.7122 | 0.7120 | 0.7120 | 0.7122 | 0.7120 | 0.7122 |
| flowstats_behavior | 0.7033 | 0.7029 | 0.7029 | 0.7033 | 0.7029 | 0.7033 |
| all_features | 0.7200 | 0.7197 | 0.7197 | 0.7200 | 0.7197 | 0.7200 |
