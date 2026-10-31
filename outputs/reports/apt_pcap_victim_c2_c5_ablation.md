# PCAP Feature Ablation Report

Dataset: `outputs/datasets/apt_pcap_victim_c2_c5.npz`
Samples used: 732

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.2057 | 0.1819 | 0.2131 | 0.0000 | 0.0000 | 0.2057 |
| pstats_only | 0.1773 | 0.1502 | 0.1863 | 0.0000 | 0.0000 | 0.1773 |
| behavior_only | 0.1986 | 0.1779 | 0.1984 | 0.0000 | 0.0000 | 0.1986 |
| flowstats_pstats | 0.1915 | 0.1714 | 0.2062 | 0.0000 | 0.0000 | 0.1915 |
| flowstats_behavior | 0.2128 | 0.1869 | 0.2175 | 0.0000 | 0.0000 | 0.2128 |
| all_features | 0.1844 | 0.1562 | 0.1915 | 0.0000 | 0.0000 | 0.1844 |
