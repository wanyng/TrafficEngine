// engine/include/yaml_lite.h
//
// 零依赖的 YAML 子集解析器。
//
// 设计目标: 不引入 yaml-cpp 等外部库, 保证在目标服务器 (可能无网络/无 root)
//           上仅凭 g++ 即可编译。仅支持本项目配置文件实际用到的 YAML 子集:
//   - 缩进式嵌套 map (任意一致的空格缩进; 不支持 Tab)
//   - "key: value" 标量
//   - "key:" 后接缩进块 (子 map 或序列)
//   - "- item" 块序列 (标量项)
//   - 行内流式序列 "[a, b, c]"
//   - 注释 (# 之后到行尾; 不处理引号内的 #, 见下方限制)
//   - 双引号 / 单引号字符串
//   - 整数 / 浮点 / bool / null 标量
//   - 整数作为 map key (如 label_schema 的 "0: clash")
//
// 明确不支持 (本项目配置未使用): 锚点&别名, 多文档---, 折叠/字面块标量(| >),
//   复杂流式 map "{a: 1}", 行内 # 出现在未加引号的 value 中段。
//
// 任何超出子集的写法都应避免在配置文件中使用。解析失败时抛 std::runtime_error,
// 调用方负责给出清晰的文件名与上下文。
#pragma once

#include <string>
#include <vector>
#include <map>
#include <memory>
#include <stdexcept>
#include <fstream>
#include <sstream>
#include <cstdint>
#include <algorithm>

namespace yaml_lite {

// YAML 节点: 标量 / 映射 / 序列 三选一。
class Node {
public:
    enum class Type { Null, Scalar, Map, Sequence };

    Type type = Type::Null;
    std::string scalar;                       // Scalar 时有效
    std::vector<std::pair<std::string, Node>> map_items;  // Map 时有效 (保序)
    std::vector<Node> seq_items;              // Sequence 时有效

    bool is_null() const { return type == Type::Null; }
    bool is_scalar() const { return type == Type::Scalar; }
    bool is_map() const { return type == Type::Map; }
    bool is_seq() const { return type == Type::Sequence; }

    // ---- Map 访问 ----
    bool has(const std::string& key) const {
        for (const auto& kv : map_items) if (kv.first == key) return true;
        return false;
    }
    const Node& operator[](const std::string& key) const {
        for (const auto& kv : map_items) if (kv.first == key) return kv.second;
        static Node null_node;
        return null_node;
    }

    // ---- 标量取值 (带默认) ----
    std::string as_string(const std::string& def = "") const {
        return type == Type::Scalar ? scalar : def;
    }
    int as_int(int def = 0) const {
        if (type != Type::Scalar) return def;
        try { return std::stoi(scalar); } catch (...) { return def; }
    }
    double as_double(double def = 0.0) const {
        if (type != Type::Scalar) return def;
        try { return std::stod(scalar); } catch (...) { return def; }
    }
    bool as_bool(bool def = false) const {
        if (type != Type::Scalar) return def;
        std::string s = scalar;
        std::transform(s.begin(), s.end(), s.begin(), ::tolower);
        if (s == "true" || s == "yes" || s == "on" || s == "1") return true;
        if (s == "false" || s == "no" || s == "off" || s == "0") return false;
        return def;
    }
};

namespace detail {

// 去掉行尾注释 (简化: 不处理引号内 #; 本项目配置不在未引用 value 中段用 #)。
inline std::string strip_comment(const std::string& line) {
    bool in_squote = false, in_dquote = false;
    for (size_t i = 0; i < line.size(); ++i) {
        char c = line[i];
        if (c == '\'' && !in_dquote) in_squote = !in_squote;
        else if (c == '"' && !in_squote) in_dquote = !in_dquote;
        else if (c == '#' && !in_squote && !in_dquote) {
            // # 前需为行首或空白, 才算注释起点
            if (i == 0 || line[i-1] == ' ' || line[i-1] == '\t')
                return line.substr(0, i);
        }
    }
    return line;
}

inline std::string rstrip(const std::string& s) {
    size_t e = s.find_last_not_of(" \t\r\n");
    return e == std::string::npos ? "" : s.substr(0, e + 1);
}
inline std::string strip(const std::string& s) {
    size_t b = s.find_first_not_of(" \t\r\n");
    if (b == std::string::npos) return "";
    size_t e = s.find_last_not_of(" \t\r\n");
    return s.substr(b, e - b + 1);
}

// 去引号 (若两端有匹配引号)。
inline std::string unquote(const std::string& s) {
    if (s.size() >= 2) {
        char f = s.front(), b = s.back();
        if ((f == '"' && b == '"') || (f == '\'' && b == '\'')) {
            std::string inner = s.substr(1, s.size() - 2);
            // 双引号内处理最常见的转义: 反斜杠+引号, 反斜杠+反斜杠, 反斜杠+n
            if (f == '"') {
                std::string out; out.reserve(inner.size());
                for (size_t i = 0; i < inner.size(); ++i) {
                    if (inner[i] == '\\' && i + 1 < inner.size()) {
                        char n = inner[i+1];
                        if (n == '"') { out += '"'; ++i; continue; }
                        if (n == '\\') { out += '\\'; ++i; continue; }
                        if (n == 'n') { out += '\n'; ++i; continue; }
                    }
                    out += inner[i];
                }
                return out;
            }
            return inner;
        }
    }
    return s;
}

// 解析行内流式序列 "[a, b, c]" -> Sequence of Scalar
inline Node parse_flow_seq(const std::string& s);
inline Node parse_flow_map(const std::string& s);

// 按 depth==0 的逗号切分 (尊重 []{}"" 嵌套)。
inline std::vector<std::string> split_top_commas(const std::string& inner) {
    std::vector<std::string> out;
    std::string cur; int depth = 0; bool sq = false, dq = false;
    for (char c : inner) {
        if (c == '\'' && !dq) sq = !sq;
        else if (c == '"' && !sq) dq = !dq;
        if (!sq && !dq) {
            if (c == '[' || c == '{') depth++;
            else if (c == ']' || c == '}') depth--;
        }
        if (c == ',' && depth == 0 && !sq && !dq) { out.push_back(cur); cur.clear(); }
        else cur += c;
    }
    if (!strip(cur).empty()) out.push_back(cur);
    return out;
}

// 解析行内流式 map "{a: 1, b: 2}" -> Map
inline Node parse_flow_map(const std::string& s) {
    Node n; n.type = Node::Type::Map;
    std::string inner = strip(s);
    if (inner.size() >= 2 && inner.front() == '{' && inner.back() == '}')
        inner = inner.substr(1, inner.size() - 2);
    for (auto& part : split_top_commas(inner)) {
        std::string p = strip(part);
        if (p.empty()) continue;
        size_t colon = std::string::npos;
        int depth = 0; bool sq = false, dq = false;
        for (size_t i = 0; i < p.size(); ++i) {
            char c = p[i];
            if (c == '\'' && !dq) sq = !sq;
            else if (c == '"' && !sq) dq = !dq;
            else if (!sq && !dq) {
                if (c == '[' || c == '{') depth++;
                else if (c == ']' || c == '}') depth--;
                else if (c == ':' && depth == 0) { colon = i; break; }
            }
        }
        if (colon == std::string::npos) continue;
        std::string key = strip(p.substr(0, colon));
        std::string val = strip(p.substr(colon + 1));
        Node vn;
        if (!val.empty() && val.front() == '[') vn = parse_flow_seq(val);
        else if (!val.empty() && val.front() == '{') vn = parse_flow_map(val);
        else { vn.type = Node::Type::Scalar; vn.scalar = unquote(val); }
        n.map_items.emplace_back(unquote(key), std::move(vn));
    }
    return n;
}

// 解析行内流式序列 "[a, b, c]" -> Sequence of Scalar
inline Node parse_flow_seq(const std::string& s) {
    Node n; n.type = Node::Type::Sequence;
    std::string inner = strip(s);
    if (inner.size() >= 2 && inner.front() == '[' && inner.back() == ']')
        inner = inner.substr(1, inner.size() - 2);
    std::string cur;
    int depth = 0;
    auto flush = [&]() {
        std::string item = strip(cur);
        if (!item.empty()) {
            Node e; e.type = Node::Type::Scalar; e.scalar = unquote(item);
            n.seq_items.push_back(std::move(e));
        }
        cur.clear();
    };
    for (char c : inner) {
        if (c == '[') depth++;
        else if (c == ']') depth--;
        if (c == ',' && depth == 0) { flush(); }
        else cur += c;
    }
    flush();
    return n;
}

// 把标量字符串包成 Scalar 节点; 识别行内流式序列/映射。
inline Node make_scalar_or_flow(const std::string& raw) {
    std::string s = strip(raw);
    if (!s.empty() && s.front() == '[') return parse_flow_seq(s);
    if (!s.empty() && s.front() == '{') return parse_flow_map(s);
    Node n;
    if (s.empty() || s == "~" || s == "null") { n.type = Node::Type::Null; return n; }
    n.type = Node::Type::Scalar; n.scalar = unquote(s);
    return n;
}

struct Line {
    int indent;
    std::string content;  // 去注释、去尾空白后的内容 (保留前导用于 indent 计算前已剥离)
    int lineno;
};

// 预处理: 读入所有非空行, 记录缩进与内容。
inline std::vector<Line> tokenize(const std::string& text) {
    std::vector<Line> lines;
    std::istringstream iss(text);
    std::string raw;
    int lineno = 0;
    while (std::getline(iss, raw)) {
        ++lineno;
        std::string nocomment = strip_comment(raw);
        std::string body = rstrip(nocomment);
        // 计算缩进 (空格数)
        size_t first = body.find_first_not_of(' ');
        if (first == std::string::npos) continue;  // 空行/纯注释跳过
        Line ln;
        ln.indent = static_cast<int>(first);
        ln.content = body.substr(first);
        ln.lineno = lineno;
        lines.push_back(std::move(ln));
    }
    return lines;
}

// 递归解析一个缩进块, [i, end) 范围内、缩进 >= base_indent 的行。
// 返回解析出的节点, 并通过引用推进 i。
inline Node parse_block(const std::vector<Line>& lines, size_t& i, int base_indent);

inline Node parse_block(const std::vector<Line>& lines, size_t& i, int base_indent) {
    Node node;  // 默认 Null, 按首行决定 Map / Sequence

    while (i < lines.size()) {
        const Line& ln = lines[i];
        if (ln.indent < base_indent) break;             // 退出当前块
        if (ln.indent > base_indent) {
            throw std::runtime_error("YAML 缩进异常 (line " + std::to_string(ln.lineno) + "): " + ln.content);
        }

        if (ln.content[0] == '-') {
            // 序列项
            if (node.type == Node::Type::Null) node.type = Node::Type::Sequence;
            if (node.type != Node::Type::Sequence)
                throw std::runtime_error("YAML 混合 map/序列 (line " + std::to_string(ln.lineno) + ")");
            std::string item = strip(ln.content.substr(1));
            ++i;
            if (item.empty()) {
                // "-" 后接缩进块
                if (i < lines.size() && lines[i].indent > base_indent) {
                    Node child = parse_block(lines, i, lines[i].indent);
                    node.seq_items.push_back(std::move(child));
                } else {
                    Node nn; nn.type = Node::Type::Null;
                    node.seq_items.push_back(std::move(nn));
                }
            } else if (item.front() == '{' || item.front() == '[') {
                // "- {流式map}" 或 "- [流式seq]"
                node.seq_items.push_back(make_scalar_or_flow(item));
            } else if (item.find(": ") != std::string::npos || item.back() == ':') {
                // "- key: value" 形式: 当作一个 map 项的内联起始
                // 构造一个临时块: 把该 item 当作 map 的第一行, 后续更深缩进归入它
                Node child; child.type = Node::Type::Map;
                // 解析这一行的 key:value
                size_t colon = item.find(':');
                std::string key = strip(item.substr(0, colon));
                std::string val = strip(item.substr(colon + 1));
                // "- key:..." 的内联键缩进 = base_indent + 2 ("- " 占两列)
                int item_indent = base_indent + 2;
                if (val.empty()) {
                    // 嵌套块属于该 key
                    if (i < lines.size() && lines[i].indent > item_indent) {
                        Node sub = parse_block(lines, i, lines[i].indent);
                        child.map_items.emplace_back(unquote(key), std::move(sub));
                    } else {
                        Node nn; nn.type = Node::Type::Null;
                        child.map_items.emplace_back(unquote(key), std::move(nn));
                    }
                } else {
                    child.map_items.emplace_back(unquote(key), make_scalar_or_flow(val));
                }
                // 继续吸收同属该序列项的更深缩进 map 行 (缩进 >= item_indent 且 > base_indent)
                while (i < lines.size() && lines[i].indent >= item_indent) {
                    const Line& kl = lines[i];
                    if (kl.content[0] == '-') break;
                    size_t c2 = kl.content.find(':');
                    if (c2 == std::string::npos) break;
                    std::string k2 = strip(kl.content.substr(0, c2));
                    std::string v2 = strip(kl.content.substr(c2 + 1));
                    ++i;
                    if (v2.empty()) {
                        if (i < lines.size() && lines[i].indent > kl.indent) {
                            Node sub = parse_block(lines, i, lines[i].indent);
                            child.map_items.emplace_back(unquote(k2), std::move(sub));
                        } else if (i < lines.size() && lines[i].indent == kl.indent
                                   && lines[i].content[0] == '-') {
                            // 同缩进块序列作为该 key 的值 (safe_dump 风格)
                            Node sub = parse_block(lines, i, kl.indent);
                            child.map_items.emplace_back(unquote(k2), std::move(sub));
                        } else {
                            Node nn; nn.type = Node::Type::Null;
                            child.map_items.emplace_back(unquote(k2), std::move(nn));
                        }
                    } else {
                        child.map_items.emplace_back(unquote(k2), make_scalar_or_flow(v2));
                    }
                }
                node.seq_items.push_back(std::move(child));
            } else {
                // "- scalar"
                node.seq_items.push_back(make_scalar_or_flow(item));
            }
        } else {
            // map 项 "key: value" 或 "key:"
            size_t colon = ln.content.find(':');
            if (colon == std::string::npos)
                throw std::runtime_error("YAML 期望 'key: value' (line " + std::to_string(ln.lineno) + "): " + ln.content);
            if (node.type == Node::Type::Null) node.type = Node::Type::Map;
            if (node.type != Node::Type::Map) {
                // 当前块已是序列, 遇到同级 map 键 => 序列在此结束, 交还上层。
                break;
            }
            std::string key = strip(ln.content.substr(0, colon));
            std::string val = strip(ln.content.substr(colon + 1));
            ++i;
            if (val.empty()) {
                // 子块: 可能是嵌套 map 或序列
                if (i < lines.size() && lines[i].indent > base_indent) {
                    Node child = parse_block(lines, i, lines[i].indent);
                    node.map_items.emplace_back(unquote(key), std::move(child));
                } else if (i < lines.size() && lines[i].indent == base_indent
                           && lines[i].content[0] == '-') {
                    // YAML 允许块序列与父键同缩进 (yaml.safe_dump 默认输出):
                    //   rules:
                    //   - id: ...
                    // 此时该序列即该 key 的值。
                    Node child = parse_block(lines, i, base_indent);
                    node.map_items.emplace_back(unquote(key), std::move(child));
                } else {
                    // 空值
                    Node nn; nn.type = Node::Type::Null;
                    node.map_items.emplace_back(unquote(key), std::move(nn));
                }
            } else {
                node.map_items.emplace_back(unquote(key), make_scalar_or_flow(val));
            }
        }
    }
    return node;
}

}  // namespace detail

// 解析 YAML 文本。
inline Node parse(const std::string& text) {
    auto lines = detail::tokenize(text);
    if (lines.empty()) { Node n; n.type = Node::Type::Map; return n; }
    size_t i = 0;
    return detail::parse_block(lines, i, lines[0].indent);
}

// 从文件解析。
inline Node parse_file(const std::string& path) {
    std::ifstream f(path);
    if (!f.is_open())
        throw std::runtime_error("无法打开 YAML 文件: " + path);
    std::stringstream ss;
    ss << f.rdbuf();
    return parse(ss.str());
}

}  // namespace yaml_lite
