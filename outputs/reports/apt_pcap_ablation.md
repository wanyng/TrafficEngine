# PCAP Feature Ablation Report

Dataset: `outputs/datasets/apt_pcap_dataset.npz`
Samples used: 796

| Feature Set | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|
| flowstats_only | 0.1623 | 0.1477 | 0.1659 | 0.0000 | 0.0000 | 0.1623 |
| pstats_only | 0.1948 | 0.1567 | 0.2027 | 0.0000 | 0.0000 | 0.1948 |
| behavior_only | 0.1558 | 0.1483 | 0.1487 | 0.0000 | 0.0000 | 0.1558 |
| flowstats_pstats | 0.1688 | 0.1466 | 0.1796 | 0.0000 | 0.0000 | 0.1688 |
| flowstats_behavior | 0.1883 | 0.1621 | 0.1977 | 0.0000 | 0.0000 | 0.1883 |
| all_features | 0.1948 | 0.1626 | 0.1981 | 0.0000 | 0.0000 | 0.1948 |
