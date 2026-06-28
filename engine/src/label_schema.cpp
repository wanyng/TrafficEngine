// engine/src/label_schema.cpp
#include "label_schema.h"
#include "yaml_lite.h"
#include <iostream>

LabelSchema LabelSchema::load(const std::string& path) {
    yaml_lite::Node root = yaml_lite::parse_file(path);
    LabelSchema s;

    const auto& la = root["layer_a"];
    if (!la.is_map()) throw std::runtime_error("label_schema 缺少 layer_a: " + path);
    s.num_classes_a = la["num_classes"].as_int(0);
    for (const auto& kv : la["classes"].map_items) {
        int id = std::stoi(kv.first);
        std::string name = kv.second.as_string();
        s.a_id2name[id] = name;
        s.a_name2id[name] = id;
    }

    const auto& lb = root["layer_b"];
    if (lb.is_map()) {
        s.num_classes_b = lb["num_classes"].as_int(0);
        for (const auto& kv : lb["classes"].map_items) {
            int id = std::stoi(kv.first);
            std::string name = kv.second.as_string();
            s.b_id2name[id] = name;
            s.b_name2id[name] = id;
        }
    }

    const auto& g = root["layer_a_groups"];
    auto load_set = [&](const char* key, std::unordered_set<int>& out) {
        const auto& n = g[key];
        if (n.is_seq()) for (const auto& e : n.seq_items) out.insert(std::stoi(e.scalar));
    };
    if (g.is_map()) {
        load_set("vpn_indices", s.vpn_indices);
        load_set("attack_indices", s.attack_indices);
        load_set("benign_indices", s.benign_indices);
    }

    const auto& h = root["hierarchy"];
    if (h.is_map()) {
        for (const auto& kv : h.map_items) {
            int aid = std::stoi(kv.first);
            std::vector<int> allowed;
            if (kv.second.is_seq())
                for (const auto& e : kv.second.seq_items) allowed.push_back(std::stoi(e.scalar));
            s.hierarchy[aid] = allowed;
        }
    }

    // 完整性校验
    if (static_cast<int>(s.a_id2name.size()) != s.num_classes_a) {
        throw std::runtime_error("label_schema layer_a: num_classes(" +
            std::to_string(s.num_classes_a) + ") 与实际类目数(" +
            std::to_string(s.a_id2name.size()) + ") 不一致");
    }
    return s;
}

void LabelSchema::print_summary() const {
    std::cout << "==================== 标签体系 ====================\n";
    std::cout << "  layerA: " << num_classes_a << " 类  | layerB: " << num_classes_b << " 类\n";
    std::cout << "  layerA: ";
    for (int i = 0; i < num_classes_a; ++i) std::cout << i << "=" << a_name(i) << " ";
    std::cout << "\n  分组: vpn=" << vpn_indices.size()
              << " attack=" << attack_indices.size()
              << " benign=" << benign_indices.size() << "\n";
    std::cout << "==================================================\n";
}
