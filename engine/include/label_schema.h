// engine/include/label_schema.h
//
// 加载 configs/label_schema.yaml: 提供 layerA / layerB 的 id<->name 映射、
// 分组 (vpn/attack/benign)、层次约束 (layerA 允许的 layerB 集合)。
// 引擎完全由该 schema 驱动, 不硬编码类别数; 启动时校验模型输出类数与 schema 一致。
#pragma once

#include <string>
#include <vector>
#include <unordered_map>
#include <unordered_set>

struct LabelSchema {
    int num_classes_a = 0;
    int num_classes_b = 0;
    std::unordered_map<int, std::string> a_id2name;
    std::unordered_map<std::string, int> a_name2id;
    std::unordered_map<int, std::string> b_id2name;
    std::unordered_map<std::string, int> b_name2id;
    std::unordered_set<int> vpn_indices, attack_indices, benign_indices;
    // layerA id -> 允许的 layerB id 集合
    std::unordered_map<int, std::vector<int>> hierarchy;

    std::string a_name(int id) const {
        auto it = a_id2name.find(id);
        return it == a_id2name.end() ? "unknown" : it->second;
    }
    std::string b_name(int id) const {
        auto it = b_id2name.find(id);
        return it == b_id2name.end() ? "unknown" : it->second;
    }
    int a_id(const std::string& n) const {
        auto it = a_name2id.find(n);
        return it == a_name2id.end() ? -1 : it->second;
    }
    int b_id(const std::string& n) const {
        auto it = b_name2id.find(n);
        return it == b_name2id.end() ? -1 : it->second;
    }

    static LabelSchema load(const std::string& path);
    void print_summary() const;
};
