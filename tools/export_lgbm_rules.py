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
  4. 选择 (--select cover, 默认; 需 --split-dir 指向训练输出目录):
       - 合格: 训练集命中 >= --min-support、验证集命中 >= --min-val-support, 且训练集与验证集精确率的
         Wilson 95% 置信下界都 >= --min-precision (样本少的规则自动更保守);
       - 逐条覆盖: 每轮选能新覆盖最多"训练+验证集中该类流"的合格规则, 新增覆盖少于该类流的
         --min-gain-frac 或达到 --max-rules 条时停止 (避免多条规则命中同一批流);
       - confidence = 验证集精确率的 Wilson 下界; 测试集不参与选择, 只写入 --report 报告。
     旧方法 (--select topk): 在训练+验证集上按 (precision, coverage) 排序, 每类取前 --top-k 条。
  5. 特征索引 -> 契约字段名; 类索引 -> schema 类名; 生成中文解释。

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
from data.label_utils import load_npz_arrays  # noqa: E402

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


def wilson_lower(tp: int, n: int, z: float = 1.96) -> float:
    """命中 n 条中 tp 条正确时, 精确率的 Wilson 95% 置信下界 (样本少时自动保守)。"""
    if n == 0:
        return 0.0
    p = tp / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return float((centre - margin) / denom)


def select_cover(cands, Xtr, ytr, Xva, yva, cid, args):
    """逐条覆盖 (sequential covering) 选规则。

    合格: 验证集命中 >= min_val_support, 且训练集与验证集精确率的 Wilson 下界都 >= min_precision;
    每轮选能新覆盖最多"训练+验证集中该类流"的合格规则, 新增覆盖不足 min_gain 或达到 max_rules 时停止。
    规则置信度 = 验证集精确率的 Wilson 下界。"""
    scored = []
    for conds in cands:
        mtr, mva = rule_mask(Xtr, conds), rule_mask(Xva, conds)
        htr, hva = int(mtr.sum()), int(mva.sum())
        if hva < args.min_val_support or htr < args.min_support:
            continue
        tptr, tpva = int((ytr[mtr] == cid).sum()), int((yva[mva] == cid).sum())
        lb_tr, lb_va = wilson_lower(tptr, htr), wilson_lower(tpva, hva)
        if lb_tr < args.min_precision or lb_va < args.min_precision:
            continue
        pos = np.concatenate([mtr & (ytr == cid), mva & (yva == cid)])
        scored.append({"conds": conds, "pos": pos, "train": (tptr, htr), "val": (tpva, hva), "conf": lb_va})
    total = int((ytr == cid).sum() + (yva == cid).sum())
    covered = np.zeros(len(ytr) + len(yva), dtype=bool)
    kept = []
    min_gain = max(args.min_support, int(np.ceil(args.min_gain_frac * total)))
    while scored and len(kept) < args.max_rules:
        gains = [int((s["pos"] & ~covered).sum()) for s in scored]
        best = int(np.argmax(gains))
        if gains[best] < min_gain:
            break
        s = scored.pop(best)
        s["gain"] = gains[best]
        covered |= s["pos"]
        kept.append(s)
    return kept, len(scored) + len(kept), (int(covered.sum()), total)


def main():
    ap = argparse.ArgumentParser(description="LightGBM -> 可解释规则导出")
    ap.add_argument("--model", required=True)
    ap.add_argument("--npz", required=True, help="带标签的特征集 (实测 precision/coverage)")
    ap.add_argument("--schema", default="configs/label_schema.yaml")
    ap.add_argument("--contract", default="configs/feature_contract.yaml")
    ap.add_argument("--out", default="rules/rules.yaml")
    ap.add_argument("--keep-no-payload", action="store_true",
                    help="保留无载荷流 (默认剔除, 与引擎在线口径一致)")
    ap.add_argument("--split-dir", default=None,
                    help="train_lab_lgbm.py 的输出目录 (含 split_val.npz / split_test.npz): 按训练/验证集筛选, "
                         "测试集只用于报告")
    ap.add_argument("--exclude-split", default=None, help="(旧参数) 只排除此 npz 中的流, 不区分训练/验证")
    ap.add_argument("--select", choices=["cover", "topk"], default="cover",
                    help="cover: 逐条覆盖 + 验证集 Wilson 下界 (默认); topk: 旧方法, 每类按精确率取前 k 条")
    ap.add_argument("--min-precision", type=float, default=0.95)
    ap.add_argument("--min-support", type=int, default=50, help="训练集最少命中流数")
    ap.add_argument("--min-val-support", type=int, default=20, help="cover: 验证集最少命中流数")
    ap.add_argument("--min-gain-frac", type=float, default=0.02, help="cover: 每条规则至少新覆盖该类流的比例")
    ap.add_argument("--max-rules", type=int, default=6, help="cover: 每类最多规则数")
    ap.add_argument("--top-k", type=int, default=4, help="topk: 每类保留规则数")
    ap.add_argument("--max-depth", type=int, default=4, help="路径最大条件数")
    ap.add_argument("--leaf-value-min", type=float, default=0.0,
                    help="强正向叶子阈值 (leaf_value >= 此值才视为该类证据)")
    ap.add_argument("--layer", default="a", choices=["a", "b"],
                    help="导出哪一层的规则: a=layer_a, b=layer_b")
    ap.add_argument("--append", action="store_true",
                    help="追加到已有规则文件 (用于先导出 a 再追加 b)")
    ap.add_argument("--report", default=None, help="逐条规则的训练/验证/测试表现 (Markdown); 追加模式下续写")
    ap.add_argument("--skip-labels", default="",
                    help="不导出这些类别的规则 (逗号分隔类名)。run_all.sh 传 normal,B0_none: 判为正常等于放行, "
                         "不用统计阈值规则直接放行 (这类规则常依赖采集环境特点, 如 SYN 重传), 交给模型与拒识")
    args = ap.parse_args()

    import lightgbm as lgb
    from training.split import split_mask
    model = lgb.Booster(model_file=args.model)
    num_class = model.num_model_per_iteration()

    contract_names = load_contract_names(args.contract)
    id2name_a, id2name_b, groups = load_schema(args.schema)

    d = load_npz_arrays(args.npz, args.keep_no_payload)
    X = d["flowstats"].astype(np.float64)
    layer_key = "layer_a" if args.layer == "a" else "layer_b"
    id2name = id2name_a if args.layer == "a" else id2name_b
    y = d[layer_key]
    test = np.zeros(len(y), dtype=bool)
    val = np.zeros(len(y), dtype=bool)
    if args.split_dir:
        test = split_mask(d, os.path.join(args.split_dir, "split_test.npz"))
        val = split_mask(d, os.path.join(args.split_dir, "split_val.npz"))
    elif args.exclude_split:
        test = split_mask(d, args.exclude_split)
    if args.select == "cover" and not val.any():
        raise SystemExit("cover 选择需要 --split-dir (含 split_val.npz)")
    train = ~(test | val)
    print(f"[export] layer={args.layer} 训练 {int(train.sum())} / 验证 {int(val.sum())} / 测试 {int(test.sum())} (测试集只用于报告)")
    Xtr, ytr, Xva, yva, Xte, yte = X[train], y[train], X[val], y[val], X[test], y[test]
    Xsel, ysel = (X[~test], y[~test]) if args.select == "topk" else (None, None)

    skip_labels = {x.strip() for x in args.skip_labels.split(",") if x.strip()}
    all_rules, report_rows = [], []
    rid = 0
    for cid in range(num_class):
        if not (y == cid).any():
            continue
        cname = id2name.get(cid, f"class_{cid}")
        if cname in skip_labels:
            print(f"  类 {cid:>2} {cname:<16}: 跳过 (--skip-labels)")
            continue
        seen, candidates = set(), []
        for p in extract_paths(model, cid, num_class, args.max_depth, args.leaf_value_min):
            conds = merge_conditions(p)
            sig = cond_signature(conds) if conds else None
            if conds and sig not in seen:
                seen.add(sig)
                candidates.append(conds)

        if args.select == "cover":
            kept, n_ok, (cov, tot) = select_cover(candidates, Xtr, ytr, Xva, yva, cid, args)
            print(f"  类 {cid:>2} {cname:<16}: 候选 {len(candidates):>4} -> 合格 {n_ok:>4} -> 保留 {len(kept)}"
                  f" (覆盖训练+验证集该类流 {cov}/{tot})")
        else:
            total = max(1, int((ysel == cid).sum()))
            scored = []
            for conds in candidates:
                m = rule_mask(Xsel, conds)
                hit = int(m.sum())
                tp = int((ysel[m] == cid).sum())
                if hit >= args.min_support and tp / hit >= args.min_precision:
                    scored.append({"conds": conds, "conf": tp / hit, "cov": tp / total})
            scored.sort(key=lambda s: (s["conf"], s["cov"]), reverse=True)
            kept = scored[: args.top_k]
            print(f"  类 {cid:>2} {cname:<16}: 候选 {len(candidates):>4} -> 达标 {len(scored):>3} -> 保留 {len(kept)}")

        for s in kept:
            rid += 1
            conds = s["conds"]
            cond_list, human = [], []
            for fidx, op, val_ in conds:
                fname = contract_names[fidx] if fidx < len(contract_names) else f"f{fidx}"
                cond_list.append({"feature": fname, "op": op, "value": round(float(val_), 4)})
                human.append(f"{fname}{op}{round(float(val_), 2)}")
            mte = rule_mask(Xte, conds) if len(Xte) else np.zeros(0, dtype=bool)
            te = (int((yte[mte] == cid).sum()), int(mte.sum()))
            if args.select == "cover":
                (tptr, htr), (tpva, hva) = s["train"], s["val"]
                expl = (f"{cname}: 满足 {' 且 '.join(human)}; 训练集精确率{tptr / htr:.1%} (命中{htr}流), "
                        f"验证集精确率{tpva / hva:.1%} (命中{hva}流, 95%下界{s['conf']:.1%}; 由LightGBM导出)")
                report_rows.append((f"lgbm_{cname}_{rid:04d}", args.layer, cname, " 且 ".join(human),
                                    f"{tptr / htr:.3f} ({htr})", f"{tpva / hva:.3f} ({hva})", f"{s['conf']:.3f}",
                                    f"{te[0] / te[1]:.3f} ({te[1]})" if te[1] else "- (0)", s["gain"]))
            else:
                expl = (f"{cname}: 满足 {' 且 '.join(human)}; 实测精确率{s['conf']:.1%} 覆盖率{s['cov']:.1%} "
                        f"(由LightGBM导出)")
            all_rules.append({
                "id": f"lgbm_{cname}_{rid:04d}",
                "layer": args.layer,
                "label": cname,
                "confidence": round(float(s["conf"]), 4),
                "explanation_zh": expl,
                "conditions": cond_list,
            })

    existing_rules = []
    if args.append and os.path.exists(args.out):
        with open(args.out, "r", encoding="utf-8") as fh:
            existing_doc = yaml.safe_load(fh)
        if existing_doc and "rules" in existing_doc:
            existing_rules = existing_doc["rules"]
    out_doc = {
        "version": "v2-lgbm-cover" if args.select == "cover" else "v1-lgbm",
        "_meta": {
            "generated_by": "tools/export_lgbm_rules.py",
            "model": os.path.basename(args.model),
            "layer": args.layer,
            "select": args.select,
            "min_precision": args.min_precision,
            "min_support": args.min_support,
            "note": ("规则由 LightGBM 决策路径导出, 阈值为原始 flowstats 空间 (与引擎一致)。"
                     "cover: 在训练集上生成候选、验证集上检验精确率 (Wilson 95% 下界), 逐条覆盖去冗余; "
                     "confidence 为验证集精确率下界。测试集不参与选择。"),
        },
        "rules": existing_rules + all_rules,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        yaml.safe_dump(out_doc, fh, allow_unicode=True, sort_keys=False, width=10**9)
    if args.report and report_rows:
        new = not (args.append and os.path.exists(args.report))
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w" if new else "a", encoding="utf-8") as fh:
            if new:
                fh.write("# 模型导出规则的训练/验证/测试表现\n\n"
                         "选择方法: 逐条覆盖。候选为 LightGBM 各树中通向正向叶子、至多 "
                         f"{args.max_depth} 个条件的路径; 训练集与验证集精确率的 Wilson 95% 下界都不低于 "
                         f"{args.min_precision:.0%}、验证集命中不少于 {args.min_val_support} 条才合格; 每轮选新增覆盖最多的规则, "
                         f"新增覆盖少于该类流的 {args.min_gain_frac:.0%} 或达到每类 {args.max_rules} 条时停止。"
                         "测试集只用于本表, 不参与选择。\n\n"
                         "| 规则 | 层 | 类别 | 条件 | 训练集精确率 (命中) | 验证集精确率 (命中) | 置信度 (验证集下界) | "
                         "测试集精确率 (命中) | 新增覆盖 |\n|---|---|---|---|---:|---:|---:|---:|---:|\n")
            for r in report_rows:
                fh.write("| " + " | ".join(str(x) for x in r) + " |\n")
    print(f"\n[export] 共导出 {len(all_rules)} 条 layer_{args.layer} 规则"
          f" (文件总计 {len(existing_rules) + len(all_rules)} 条) -> {args.out}")


if __name__ == "__main__":
    main()
