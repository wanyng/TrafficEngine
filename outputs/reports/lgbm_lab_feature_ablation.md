# LightGBM Lab Feature Ablation

Dataset: `outputs/datasets/lab_integrated.npz`
Split: `stratified`; train/val/test = 62836/13464/13466

| Feature Set | Dim | A Acc | A Macro F1 | A Weighted F1 | B Acc | B Macro F1 | Path Acc |
|---|---:|---:|---:|---:|---:|---:|---:|
| flowstats_only | 76 | 0.9938 | 0.9918 | 0.9938 | 0.9943 | 0.9690 | 0.9885 |
| pstats_only | 90 | 0.9952 | 0.9912 | 0.9952 | 0.9977 | 0.9880 | 0.9932 |
| behavior_only | 30 | 0.9868 | 0.9763 | 0.9868 | 0.9912 | 0.9562 | 0.9793 |
| flowstats_pstats | 166 | 0.9970 | 0.9958 | 0.9970 | 0.9975 | 0.9875 | 0.9949 |
| flowstats_behavior | 106 | 0.9959 | 0.9938 | 0.9959 | 0.9958 | 0.9775 | 0.9921 |
| all_features | 196 | 0.9967 | 0.9948 | 0.9967 | 0.9974 | 0.9865 | 0.9945 |

## Top Features

### flowstats_only

| Rank | Layer A feature | Gain |
|---:|---|---:|
| 1 | `fwd_packet_length_max` | 297142.72 |
| 2 | `fwd_packet_length_min` | 216116.54 |
| 3 | `bwd_packet_length_min` | 171602.54 |
| 4 | `fwd_packet_length_std` | 143280.47 |
| 5 | `ack_flag_count` | 141407.50 |
| 6 | `bwd_packet_length_max` | 134736.86 |
| 7 | `fwd_psh_flags` | 125368.34 |
| 8 | `max_packet_length` | 97661.96 |
| 9 | `bwd_packet_length_mean` | 89238.81 |
| 10 | `total_length_fwd_packets` | 80216.10 |

### pstats_only

| Rank | Layer A feature | Gain |
|---:|---|---:|
| 1 | `pstats_pkt3_size` | 417726.73 |
| 2 | `pstats_pkt1_ipt` | 287952.92 |
| 3 | `pstats_pkt7_size` | 228983.63 |
| 4 | `pstats_pkt1_size` | 228754.14 |
| 5 | `pstats_pkt0_size` | 210578.36 |
| 6 | `pstats_pkt8_size` | 126947.22 |
| 7 | `pstats_pkt2_size` | 86128.58 |
| 8 | `pstats_pkt4_size` | 84853.51 |
| 9 | `pstats_pkt16_ipt` | 80508.95 |
| 10 | `pstats_pkt5_size` | 79665.05 |

### behavior_only

| Rank | Layer A feature | Gain |
|---:|---|---:|
| 1 | `behavior_15` | 344753.34 |
| 2 | `behavior_10` | 316678.84 |
| 3 | `behavior_9` | 247551.30 |
| 4 | `behavior_11` | 214981.98 |
| 5 | `behavior_28` | 160659.17 |
| 6 | `behavior_19` | 107886.18 |
| 7 | `behavior_17` | 98757.75 |
| 8 | `behavior_8` | 96891.99 |
| 9 | `behavior_13` | 95689.60 |
| 10 | `behavior_1` | 92613.85 |

### flowstats_pstats

| Rank | Layer A feature | Gain |
|---:|---|---:|
| 1 | `pstats_pkt3_size` | 296589.98 |
| 2 | `pstats_pkt7_size` | 194979.41 |
| 3 | `bwd_packet_length_min` | 175847.45 |
| 4 | `pstats_pkt1_ipt` | 150171.15 |
| 5 | `fwd_packet_length_min` | 146148.81 |
| 6 | `pstats_pkt8_size` | 133833.78 |
| 7 | `fwd_psh_flags` | 102072.28 |
| 8 | `min_packet_length` | 89066.05 |
| 9 | `ack_flag_count` | 86515.62 |
| 10 | `pstats_pkt12_size` | 81943.94 |

### flowstats_behavior

| Rank | Layer A feature | Gain |
|---:|---|---:|
| 1 | `fwd_packet_length_max` | 208512.99 |
| 2 | `fwd_packet_length_min` | 191985.18 |
| 3 | `behavior_9` | 190901.52 |
| 4 | `bwd_packet_length_min` | 170134.39 |
| 5 | `max_packet_length` | 150530.34 |
| 6 | `fwd_packet_length_std` | 124369.42 |
| 7 | `ack_flag_count` | 109636.05 |
| 8 | `bwd_packet_length_max` | 103173.22 |
| 9 | `bwd_packet_length_mean` | 101944.42 |
| 10 | `min_packet_length` | 87047.75 |

### all_features

| Rank | Layer A feature | Gain |
|---:|---|---:|
| 1 | `pstats_pkt3_size` | 272775.65 |
| 2 | `pstats_pkt7_size` | 202433.75 |
| 3 | `behavior_9` | 197781.75 |
| 4 | `pstats_pkt1_ipt` | 185690.85 |
| 5 | `pstats_pkt8_size` | 156242.49 |
| 6 | `bwd_packet_length_min` | 150215.16 |
| 7 | `fwd_packet_length_min` | 122343.78 |
| 8 | `ack_flag_count` | 89482.35 |
| 9 | `pstats_pkt12_size` | 76583.88 |
| 10 | `min_packet_length` | 72141.37 |
