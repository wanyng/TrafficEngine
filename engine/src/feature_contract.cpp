// engine/src/feature_contract.cpp
#include "feature_contract.h"
#include "yaml_lite.h"
#include <stdexcept>

FeatureContract FeatureContract::load(const std::string& path) {
    yaml_lite::Node root = yaml_lite::parse_file(path);
    FeatureContract c;
    c.version = root["version"].as_string("v1");

    const auto& fs = root["flowstats"];
    if (!fs.is_map()) throw std::runtime_error("feature_contract 缺少 flowstats: " + path);
    c.flowstats_dim = fs["dim"].as_int(76);

    const auto& fields = fs["fields"];
    if (!fields.is_seq()) throw std::runtime_error("feature_contract flowstats.fields 非序列");
    c.flowstats_names.resize(c.flowstats_dim);
    for (const auto& fld : fields.seq_items) {
        int idx = fld["idx"].as_int(-1);
        std::string name = fld["name"].as_string();
        if (idx < 0 || idx >= c.flowstats_dim) continue;
        c.flowstats_names[idx] = name;
        c.flowstats_name2idx[name] = idx;
    }

    const auto& ps = root["pstats"];
    if (ps.is_map()) c.pstats_seq_len = ps["seq_len"].as_int(30);

    return c;
}
