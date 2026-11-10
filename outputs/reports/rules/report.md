# 模型导出规则的训练/验证/测试表现

选择方法: 逐条覆盖。候选为 LightGBM 各树中通向正向叶子、至多 4 个条件的路径; 训练集与验证集精确率的 Wilson 95% 下界都不低于 95%、验证集命中不少于 20 条才合格; 每轮选新增覆盖最多的规则, 新增覆盖少于该类流的 2% 或达到每类 6 条时停止。测试集只用于本表, 不参与选择。

| 规则 | 层 | 类别 | 条件 | 训练集精确率 (命中) | 验证集精确率 (命中) | 置信度 (验证集下界) | 测试集精确率 (命中) | 新增覆盖 |
|---|---|---|---|---:|---:|---:|---:|---:|
| lgbm_clash_0001 | a | clash | max_packet_length>1484.5 且 max_packet_length<=1494.5 | 0.988 (1580) | 1.000 (395) | 0.990 | 0.992 (367) | 1956 |
| lgbm_shadowsocks_0002 | a | shadowsocks | bwd_packet_length_max>1472.5 且 max_packet_length>1415.0 且 max_packet_length<=1478.5 | 0.999 (720) | 1.000 (101) | 0.963 | 1.000 (137) | 820 |
| lgbm_shadowsocks_0003 | a | shadowsocks | min_packet_length<=57.5 且 max_packet_length>122.5 且 max_packet_length<=136.5 且 packet_length_variance>1128.8 | 0.985 (408) | 1.000 (124) | 0.970 | 1.000 (62) | 526 |
| lgbm_cobalt_strike_0004 | a | cobalt_strike | fwd_packet_length_min>57.5 且 bwd_packet_length_std>118.47 且 bwd_packets_per_sec>382.46 且 min_packet_length<=57.5 | 0.999 (2538) | 0.998 (526) | 0.989 | 0.996 (530) | 3061 |
| lgbm_behinder_0005 | a | behinder | fwd_packet_length_min>65.0 且 fwd_packet_length_std>1704.03 且 max_packet_length>5836.0 | 1.000 (410) | 1.000 (86) | 0.957 | 1.000 (80) | 496 |
| lgbm_nikto_0006 | a | nikto | fwd_packet_length_max>1641.5 且 fwd_packet_length_max<=1672.5 且 bwd_packet_length_min>63.0 | 1.000 (36226) | 1.000 (7764) | 1.000 | 1.000 (7763) | 43990 |
| lgbm_C1_tunnel_0001 | b | C1_tunnel | total_length_bwd_packets<=456.0 且 fwd_packet_length_min>57.5 且 packet_length_mean<=72.48 且 fin_flag_count>0.0 | 0.999 (721) | 1.000 (88) | 0.958 | 1.000 (104) | 808 |
| lgbm_C1_tunnel_0002 | b | C1_tunnel | fwd_packet_length_max>1128.5 且 packet_length_std<=723.95 且 syn_flag_count<=1.5 且 ack_flag_count>0.0 | 1.000 (457) | 1.000 (94) | 0.961 | 1.000 (103) | 551 |
| lgbm_C2_control_0003 | b | C2_control | fwd_packet_length_max>1128.5 且 fwd_header_length<=270.0 且 max_packet_length>4440.0 且 down_up_ratio<=1.0 | 0.991 (654) | 0.992 (130) | 0.958 | 0.986 (146) | 777 |
| lgbm_C2_control_0004 | b | C2_control | total_length_fwd_packets<=7355.5 且 total_length_bwd_packets<=2887.5 且 fwd_packet_length_max>1128.5 且 max_packet_length>2180.5 | 0.992 (622) | 0.992 (123) | 0.955 | 0.993 (147) | 68 |
| lgbm_C3_scan_0005 | b | C3_scan | bwd_packet_length_min>63.0 且 max_packet_length>1662.5 且 max_packet_length<=1667.5 且 down_up_ratio>0.89 | 1.000 (36176) | 1.000 (7754) | 1.000 | 1.000 (7753) | 43930 |
| lgbm_C4_exfiltration_0006 | b | C4_exfiltration | flow_bytes_per_sec>204204.9 且 flow_iat_std>4372.53 且 max_packet_length>15806.0 | 0.977 (865) | 0.989 (186) | 0.962 | 0.972 (179) | 1029 |
