// engine/include/json_writer.h
//
// 零依赖的极简 JSON 行 (JSONL) 构造器。
// 仅用于输出, 不做解析。按插入顺序生成对象, 方便日志可读、可 grep、可 jq。
//
// 用法:
//   JsonBuilder b;
//   b.add("ts", "2026-06-16T10:00:00Z").add("conf", 0.91).add_raw("rule_ids", "[\"a\"]");
//   std::string line = b.str();   // {"ts":"...","conf":0.910000,"rule_ids":["a"]}
#pragma once

#include <string>
#include <sstream>
#include <vector>
#include <cstdint>
#include <cmath>

class JsonBuilder {
public:
    JsonBuilder& add(const std::string& key, const std::string& val) {
        sep(); buf_ += quote(key); buf_ += ':'; buf_ += quote(val); return *this;
    }
    JsonBuilder& add(const std::string& key, const char* val) {
        return add(key, std::string(val));
    }
    JsonBuilder& add(const std::string& key, bool val) {
        sep(); buf_ += quote(key); buf_ += ':'; buf_ += (val ? "true" : "false"); return *this;
    }
    JsonBuilder& add(const std::string& key, int val) {
        sep(); buf_ += quote(key); buf_ += ':'; buf_ += std::to_string(val); return *this;
    }
    JsonBuilder& add(const std::string& key, long long val) {
        sep(); buf_ += quote(key); buf_ += ':'; buf_ += std::to_string(val); return *this;
    }
    JsonBuilder& add(const std::string& key, uint64_t val) {
        sep(); buf_ += quote(key); buf_ += ':'; buf_ += std::to_string(val); return *this;
    }
    JsonBuilder& add(const std::string& key, double val, int precision = 6) {
        sep(); buf_ += quote(key); buf_ += ':';
        if (std::isnan(val) || std::isinf(val)) { buf_ += "0"; return *this; }
        std::ostringstream os; os.setf(std::ios::fixed); os.precision(precision); os << val;
        buf_ += os.str();
        return *this;
    }
    // 直接拼接已构造好的 JSON 片段 (数组/对象), 调用方保证合法。
    JsonBuilder& add_raw(const std::string& key, const std::string& raw_json) {
        sep(); buf_ += quote(key); buf_ += ':'; buf_ += raw_json; return *this;
    }

    std::string str() const { return "{" + buf_ + "}"; }

    // 工具: 把字符串向量拼成 JSON 数组字符串。
    static std::string array_of_strings(const std::vector<std::string>& items) {
        std::string s = "[";
        for (size_t i = 0; i < items.size(); ++i) {
            if (i) s += ',';
            s += quote(items[i]);
        }
        s += ']';
        return s;
    }

    static std::string quote(const std::string& s) {
        std::string out = "\"";
        for (char c : s) {
            switch (c) {
                case '"': out += "\\\""; break;
                case '\\': out += "\\\\"; break;
                case '\n': out += "\\n"; break;
                case '\r': out += "\\r"; break;
                case '\t': out += "\\t"; break;
                default:
                    if (static_cast<unsigned char>(c) < 0x20) {
                        char buf[8]; std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                        out += buf;
                    } else out += c;
            }
        }
        out += '"';
        return out;
    }

private:
    void sep() { if (!buf_.empty()) buf_ += ','; }
    std::string buf_;
};
