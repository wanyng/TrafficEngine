// engine/include/feature_contract.h
//
// 加载 configs/feature_contract.yaml: 提供 flowstats 字段名 -> 索引 映射,
// 供规则引擎按字段名引用特征, 以及特征日志输出 top 字段名。
#pragma once

#include <string>
#include <vector>
#include <unordered_map>

struct FeatureContract {
    std::string version;
    std::vector<std::string> flowstats_names;     // 按 idx 顺序, size==76
    std::unordered_map<std::string, int> flowstats_name2idx;
    int flowstats_dim = 76;
    int pstats_seq_len = 30;

    int idx_of(const std::string& name) const {
        auto it = flowstats_name2idx.find(name);
        return it == flowstats_name2idx.end() ? -1 : it->second;
    }
    const std::string& name_of(int idx) const {
        static std::string empty;
        if (idx < 0 || idx >= static_cast<int>(flowstats_names.size())) return empty;
        return flowstats_names[idx];
    }

    static FeatureContract load(const std::string& path);
};
