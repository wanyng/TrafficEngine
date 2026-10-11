#!/usr/bin/env python3
"""
tools/export_lgbm_rules.py

从训练好的 LightGBM 模型导出高置信、可解释的规则到 rules/rules.yaml,
供 C++ 规则引擎 (engine/src/rule_engine.cpp) 加载。

当前 layer_a / layer_b 分别是两个 LightGBM 模型文件, 因此规则导出也分两次执行:
  1. 先用 lgbm_layer_a.txt 导出 layerA 规则;
  2. 再用 lgbm_layer_b.txt 加 --layer b --append 追加 layerB 规则。

方法 (经确认: 在标注特征集上实测精确率):
  1. 遍历每棵树, 树 t 属于类别 (t % num_class)。
  2. 从根到"强正向叶子" (leaf_value 高, 代表该类强证据) 的路径 = 一组对特征的阈值条件。
     decision_type 恒为 '<=': 走左孩子 => feature <= thr; 走右孩子 => feature > thr。
  3. 同一特征多次出现的条件合并为区间 (取最紧的上下界), 降低冗余、提升可读性。
  4. 在带标签的 flowstats 矩阵上实测每条候选规则的 precision / coverage:
       precision = 命中且真值==该类 / 命中总数
       coverage  = 命中且真值==该类 / 该类样本总数
  5. 保留 precision >= --min-precision 且命中数 >= --min-support 的规则;
     按 (precision, coverage) 排序, 每类取前 --top-k 条; 按条件签名去重。
  6. 特征索引 -> 契约字段名; 类索引 -> schema 类名; 生成中文解释。

关键: 模型用原始 flowstats 训练 (树对缩放不敏感), 阈值即原始空间, 与 C++ 引擎
      输出口径一致, 无需逆标准化。

用法:
  python tools/export_lgbm_rules.py \
      --model    outputs/models/lgbm_lab/lgbm/lgbm_layer_a.txt \
      --npz      outputs/datasets/lab_20260611.npz \
      --schema   configs/label_schema.yaml \
      --contract configs/feature_contract.yaml \
      --out      rules/rules.yaml \
      --layer a \
      --min-precision 0.95 --min-support 50 --top-k 4 --max-depth 4

  python tools/export_lgbm_rules.py \
      --model    outputs/models/lgbm_lab/lgbm/lgbm_layer_b.txt \
      --npz      outputs/datasets/lab_20260611.npz \
      --schema   configs/label_schema.yaml \
      --contract configs/feature_contract.yaml \
      --out      rules/rules.yaml \
      --layer b --append \
      --min-precision 0.95 --min-support 50 --top-k 4 --max-depth 4
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import yaml


def load_contract_names(contract_path: str) -> list[str]:
    with open(contract_path, "r", encoding="utf-8") as fh:
        c = yaml.safe_load(fh)
    fields = c["flowstats"]["fields"]
    dim = int(c["flowstats"].get("dim", len(fields)))
    names = [None] * dim
    for fld in fields:
        names[int(fld["idx"])] = fld["name"]
    return names


def load_schema(schema_path: str):
    with open(schema_path, "r", encoding="utf-8") as fh:
        s = yaml.safe_load(fh)
    id2name_a = {int(i): c for i, c in s["layer_a"]["classes"].items()}
    id2name_b = {int(i): c for i, c in s["layer_b"]["classes"].items()}
    groups = s.get("layer_a_groups", {})
    return id2name_a, id2name_b, groups


def extract_paths(model, class_id: int, num_class: int, max_depth: int,
                  leaf_value_min: float):
    """返回类别 class_id 的候选路径列表, 每条路径是 [(feat_idx, op, thr), ...]。

    op ∈ {'<=','>'}; 直接用模型特征顺序的索引 (== 契约/CIC 顺序)。
    """
    df = model.trees_to_dataframe()
    feat_names = model.feature_name()
    name2idx = {n: i for i, n in enumerate(feat_names)}

    paths = []
    # 该类拥有的树: tree_index % num_class == class_id
    tree_ids = [t for t in df.tree_index.unique() if int(t) % num_class == class_id]
    for t in tree_ids:
        tdf = df[df.tree_index == t]
        node_by_idx = {row.node_index: row for row in tdf.itertuples()}
        # 找根: parent_index 为 NaN
        roots = [r for r in tdf.itertuples()
                 if (not isinstance(r.parent_index, str) and r.parent_index != r.parent_index)
                 or r.parent_index is None]
        if not roots:
            # 退化树 (单叶), 跳过
            continue
        root = roots[0]

        def walk(node, conds):
            # 叶子: split_feature 为 NaN
            sf = node.split_feature
            is_leaf = not isinstance(sf, str)
            if is_leaf:
                if float(node.value) >= leaf_value_min and conds:
                    paths.append(list(conds))
                return
            if len(conds) >= max_depth:
                return
            fidx = name2idx.get(sf, None)
            thr = float(node.threshold)
            # 左 = <= thr ; 右 = > thr
            lc = node_by_idx.get(node.left_child)
            rc = node_by_idx.get(node.right_child)
            if fidx is not None and lc is not None:
                walk(lc, conds + [(fidx, "<=", thr)])
            if fidx is not None and rc is not None:
                walk(rc, conds + [(fidx, ">", thr)])

        walk(root, [])
    return paths


def merge_conditions(path):
    """同一特征多条件合并为最紧区间。返回 [(feat_idx, op, value), ...] 精简列表。

    对每个特征维护 (lower_exclusive, upper_inclusive):
      '>' thr  -> lower = max(lower, thr)
      '<=' thr -> upper = min(upper, thr)
    输出时: 有下界出 '>'; 有上界出 '<='。
    """
    lo = {}  # feat -> 最大下界 (exclusive)
    hi = {}  # feat -> 最小上界 (inclusive)
    for fidx, op, thr in path:
        if op == ">":
            lo[fidx] = max(lo.get(fidx, -np.inf), thr)
        else:
            hi[fidx] = min(hi.get(fidx, np.inf), thr)
    out = []
    feats = sorted(set(list(lo.keys()) + list(hi.keys())))
    for f in feats:
        if f in lo and np.isfinite(lo[f]):
            out.append((f, ">", float(lo[f])))
        if f in hi and np.isfinite(hi[f]):
            out.append((f, "<=", float(hi[f])))
    return out


def rule_mask(X, conds):
    """布尔命中掩码。"""
    m = np.ones(len(X), dtype=bool)
    for fidx, op, val in conds:
        col = X[:, fidx]
        m &= (col <= val) if op == "<=" else (col > val)
    return m


def cond_signature(conds, ndp=4):
    return tuple(sorted((f, op, round(v, ndp)) for f, op, v in conds))


def main():
    ap = argparse.ArgumentParser(description="LightGBM -> 可解释规则导出")
    ap.add_argument("--model", required=True)
    ap.add_argument("--npz", required=True, help="带标签的特征集 (实测 precision/coverage)")
    ap.add_argument("--schema", default="configs/label_schema.yaml")
    ap.add_argument("--contract", default="configs/feature_contract.yaml")
    ap.add_argument("--out", default="rules/rules.yaml")
    ap.add_argument("--min-precision", type=float, default=0.95)
    ap.add_argument("--min-support", type=int, default=50)
    ap.add_argument("--top-k", type=int, default=4, help="每类保留规则数")
    ap.add_argument("--max-depth", type=int, default=4, help="路径最大条件数")
    ap.add_argument("--leaf-value-min", type=float, default=0.0,
                    help="强正向叶子阈值 (leaf_value >= 此值才视为该类证据)")
    ap.add_argument("--layer", default="a", choices=["a", "b"],
                    help="导出哪一层的规则: a=layer_a, b=layer_b")
    ap.add_argument("--append", action="store_true",
                    help="追加到已有规则文件 (用于先导出 a 再追加 b)")
    args = ap.parse_args()

    import lightgbm as lgb
    model = lgb.Booster(model_file=args.model)
    num_class = model.num_model_per_iteration()

    contract_names = load_contract_names(args.contract)
    id2name_a, id2name_b, groups = load_schema(args.schema)

    d = np.load(args.npz, allow_pickle=True)
    X = d["flowstats"].astype(np.float64)

    layer_key = "layer_a" if args.layer == "a" else "layer_b"
    id2name = id2name_a if args.layer == "a" else id2name_b
    y = d[layer_key]
    present = sorted(set(y.tolist()))
    class_total = {c: int((y == c).sum()) for c in present}

    print(f"[export] layer={args.layer} 模型类数={num_class}; 标注集类别={present}")
    print(f"[export] precision>={args.min_precision} support>={args.min_support} "
          f"top_k={args.top_k} max_depth={args.max_depth}\n")

    all_rules = []
    rid = 0
    for cid in range(num_class):
        if cid not in class_total or class_total[cid] == 0:
            continue
        cname = id2name.get(cid, f"class_{cid}")
        raw_paths = extract_paths(model, cid, num_class, args.max_depth,
                                  args.leaf_value_min)
        seen = set()
        candidates = []
        for p in raw_paths:
            conds = merge_conditions(p)
            if not conds:
                continue
            sig = cond_signature(conds)
            if sig in seen:
                continue
            seen.add(sig)
            candidates.append(conds)

        scored = []
        for conds in candidates:
            m = rule_mask(X, conds)
            hit = int(m.sum())
            if hit < args.min_support:
                continue
            tp = int((y[m] == cid).sum())
            precision = tp / hit if hit else 0.0
            coverage = tp / class_total[cid] if class_total[cid] else 0.0
            if precision >= args.min_precision:
                scored.append((precision, coverage, hit, conds))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        kept = scored[: args.top_k]
        print(f"  类 {cid:>2} {cname:<14}: 候选 {len(candidates):>4} -> "
              f"达标 {len(scored):>3} -> 保留 {len(kept)}")

        for precision, coverage, hit, conds in kept:
            rid += 1
            cond_list = []
            human = []
            for fidx, op, val in conds:
                fname = contract_names[fidx] if fidx < len(contract_names) else f"f{fidx}"
                cond_list.append({"feature": fname, "op": op, "value": round(float(val), 4)})
                human.append(f"{fname}{op}{round(float(val),2)}")
            expl = (f"{cname}: 满足 {' 且 '.join(human)}; "
                    f"实测精确率{precision:.1%} 覆盖率{coverage:.1%} (命中{hit}流, 由LightGBM导出)")
            all_rules.append({
                "id": f"lgbm_{cname}_{rid:04d}",
                "layer": args.layer,
                "label": cname,
                "confidence": round(float(precision), 4),
                "explanation_zh": expl,
                "conditions": cond_list,
            })

    # 追加模式: 读取已有规则并合并
    existing_rules = []
    if args.append and os.path.exists(args.out):
        with open(args.out, "r", encoding="utf-8") as fh:
            existing_doc = yaml.safe_load(fh)
        if existing_doc and "rules" in existing_doc:
            existing_rules = existing_doc["rules"]

    out_doc = {
        "version": "v1-lgbm",
        "_meta": {
            "generated_by": "tools/export_lgbm_rules.py",
            "model": os.path.basename(args.model),
            "layer": args.layer,
            "min_precision": args.min_precision,
            "min_support": args.min_support,
            "note": ("规则由 LightGBM 决策路径导出, 阈值为原始 flowstats 空间 (与引擎一致)。"
                     "未覆盖的类别表示当前标注数据中无样本, 待补充后重跑本工具。"),
        },
        "rules": existing_rules + all_rules,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        yaml.safe_dump(out_doc, fh, allow_unicode=True, sort_keys=False, width=10**9)
    print(f"\n[export] 共导出 {len(all_rules)} 条 layer_{args.layer} 规则"
          f" (文件总计 {len(existing_rules) + len(all_rules)} 条) -> {args.out}")


if __name__ == "__main__":
    main()
