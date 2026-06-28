"""
可解释性: SHAP(LightGBM) + IntegratedGradients(多任务CNN)
"""

from typing import Optional

import numpy as np
import logging

logger = logging.getLogger(__name__)


def _integrated_gradients_torch(model, inputs: tuple, target_output: str,
                                 target_class: int, baselines: tuple = None,
                                 steps: int = 32) -> tuple:
    """
    纯 PyTorch 实现的 Integrated Gradients (替代 captum 的离线 fallback).

    Args:
        model: nn.Module, forward 返回 dict (含 target_output 键)
        inputs: tuple of (pstats, flowstats, [behavior]) — 单样本, shape (1, ...)
        target_output: "logits_a" | "logits_b"
        target_class: 目标类别索引
        baselines: 同 shape 的基线 (默认全零)
        steps: 积分步数
    Returns:
        tuple of 归因张量 (与 inputs 一一对应, numpy float32)
    """
    import torch

    if baselines is None:
        baselines = tuple(torch.zeros_like(x) for x in inputs)

    model.eval()
    device = next(model.parameters()).device
    inputs = tuple(x.to(device) for x in inputs)
    baselines = tuple(b.to(device) for b in baselines)

    alphas = torch.linspace(0.0, 1.0, steps=steps, device=device)
    grads_sum = [torch.zeros_like(x) for x in inputs]

    for a in alphas:
        interp = tuple(
            (b + a * (x - b)).detach().requires_grad_(True)
            for x, b in zip(inputs, baselines)
        )
        out = model(*interp)
        score = out[target_output][:, target_class].sum()
        grads = torch.autograd.grad(score, interp, retain_graph=False)
        for i, g in enumerate(grads):
            grads_sum[i] = grads_sum[i] + g.detach()

    avg_grads = [g / steps for g in grads_sum]
    attributions = tuple(
        ((x - b) * g).detach().cpu().numpy().astype(np.float32)
        for x, b, g in zip(inputs, baselines, avg_grads)
    )
    return attributions


class TrafficExplainer:
    """多层次可解释性"""

    def explain_lgbm(self, model, X_sample: np.ndarray,
                     feature_names: list = None) -> dict:
        """
        LightGBM SHAP解释

        Args:
            model: LGBMBaseline实例
            X_sample: (N, D) 待解释样本
            feature_names: 特征名列表
        Returns:
            各层的SHAP值
        """
        try:
            import shap
        except ImportError:
            logger.warning("shap not installed, skipping SHAP explanation")
            return {}

        results = {}
        for layer_name, lgb_model in model.models.items():
            logger.info(f"Computing SHAP for {layer_name}...")
            explainer = shap.TreeExplainer(lgb_model)
            shap_values = explainer.shap_values(X_sample)

            results[layer_name] = {
                "shap_values": shap_values,
                "expected_value": explainer.expected_value,
                "feature_names": feature_names,
            }

            # 打印top特征
            # 兼容新版 SHAP (ndarray with extra class axis) 和老版 (list of per-class ndarrays)
            if isinstance(shap_values, list):
                mean_abs = np.mean([np.abs(sv).mean(axis=0) for sv in shap_values], axis=0)
            else:
                arr = np.abs(shap_values)
                # 按样本轴聚合
                arr = arr.mean(axis=0) if arr.ndim >= 2 else arr
                # 若还剩类别轴, 再平均一次 -> 最终 (n_features,)
                if arr.ndim > 1:
                    arr = arr.mean(axis=tuple(range(1, arr.ndim)))
                mean_abs = arr
            mean_abs = np.asarray(mean_abs).flatten()

            top_idx = np.argsort(mean_abs)[::-1][:10]
            logger.info(f"  Top 10 SHAP features for {layer_name}:")
            for idx in top_idx:
                idx = int(idx)
                name = feature_names[idx] if feature_names else f"feature_{idx}"
                logger.info(f"    {name}: {mean_abs[idx]:.4f}")

        return results

    def explain_single_sample(self, model, X_single: np.ndarray,
                              feature_names: list = None) -> dict:
        """
        解释单个样本的预测（用于生成证据卡片）
        """
        try:
            import shap
        except ImportError:
            return {}

        results = {}
        for layer_name, lgb_model in model.models.items():
            explainer = shap.TreeExplainer(lgb_model)
            shap_values = explainer.shap_values(X_single.reshape(1, -1))

            # 预测
            pred_proba = lgb_model.predict(X_single.reshape(1, -1))
            pred_class = int(np.argmax(pred_proba))
            confidence = float(pred_proba[0, pred_class])

            # 该类的SHAP值 (兼容新旧版 SHAP)
            if isinstance(shap_values, list):
                class_shap = shap_values[pred_class][0]
            else:
                sv = np.asarray(shap_values)
                # (1, n_features) -> (n_features,)
                if sv.ndim == 2:
                    class_shap = sv[0]
                # (1, n_features, n_classes) -> (n_features,)
                elif sv.ndim == 3:
                    class_shap = sv[0, :, pred_class]
                else:
                    class_shap = sv.flatten()

            # Top正贡献和负贡献特征
            top_positive_idx = np.argsort(class_shap)[::-1][:5]
            top_negative_idx = np.argsort(class_shap)[:5]

            def _feat_name(idx):
                return feature_names[idx] if feature_names and idx < len(feature_names) else f"f_{idx}"

            results[layer_name] = {
                "predicted_class": pred_class,
                "confidence": confidence,
                "top_positive_features": [
                    {"feature": _feat_name(i), "contribution": float(class_shap[i])}
                    for i in top_positive_idx
                ],
                "top_negative_features": [
                    {"feature": _feat_name(i), "contribution": float(class_shap[i])}
                    for i in top_negative_idx
                ],
            }

        return results

    # ======================================================================
    # 深度模型 (MultiTaskClassifier) 的 IntegratedGradients 归因
    # ======================================================================
    def explain_cnn_ig(self, model, pstats, flowstats, behavior=None,
                       target_output: str = "logits_a",
                       target_class: Optional[int] = None,
                       steps: int = 32,
                       feature_names: list = None) -> dict:
        """
        对单个样本运行 IntegratedGradients, 返回 PSTATS 序列 + FLOWSTATS 的归因。

        Args:
            model: MultiTaskClassifier (已加载权重, eval 模式)
            pstats:    ndarray 或 Tensor, shape (seq_len, 3) 或 (1, seq_len, 3)
            flowstats: ndarray 或 Tensor, shape (D,) 或 (1, D)
            behavior:  可选, (D_beh,) / (1, D_beh)
            target_output: "logits_a" 或 "logits_b"
            target_class: 若为 None, 取 argmax
        Returns:
            {
              "predicted_class": int,
              "confidence": float,
              "pstats_attr": ndarray (seq_len, 3),
              "flowstats_attr": ndarray (D,),
              "flowstats_top": [{"feature": name, "contribution": val}, ...],
              "behavior_attr": ndarray 或 None,
            }
        """
        import torch

        device = next(model.parameters()).device
        model.eval()

        def _to_batch(x):
            if x is None:
                return None
            t = torch.as_tensor(x, dtype=torch.float32)
            if t.ndim == 1 or (t.ndim == 2 and target_output in ("logits_a", "logits_b")
                               and t.shape[0] != 1 and len(t.shape) < 3):
                t = t.unsqueeze(0)
            if t.ndim == 2 and t.shape[0] != 1 and t.shape[1] == 3:
                # 按序列特殊处理: (seq, 3) -> (1, seq, 3)
                t = t.unsqueeze(0)
            return t.to(device)

        # 规范化为 batch 维度
        pstats_t = torch.as_tensor(pstats, dtype=torch.float32)
        if pstats_t.ndim == 2:
            pstats_t = pstats_t.unsqueeze(0)
        flowstats_t = torch.as_tensor(flowstats, dtype=torch.float32)
        if flowstats_t.ndim == 1:
            flowstats_t = flowstats_t.unsqueeze(0)
        pstats_t = pstats_t.to(device)
        flowstats_t = flowstats_t.to(device)

        behavior_t = None
        if behavior is not None:
            behavior_t = torch.as_tensor(behavior, dtype=torch.float32)
            if behavior_t.ndim == 1:
                behavior_t = behavior_t.unsqueeze(0)
            behavior_t = behavior_t.to(device)

        # 目标类别
        with torch.no_grad():
            out = model(pstats_t, flowstats_t, behavior_t) \
                if behavior_t is not None else model(pstats_t, flowstats_t)
            probs = torch.softmax(out[target_output], dim=-1)
        if target_class is None:
            target_class = int(torch.argmax(probs, dim=-1).item())
        confidence = float(probs[0, target_class].item())

        # IG: 优先用 captum, 否则 fallback
        inputs = (pstats_t, flowstats_t) if behavior_t is None \
            else (pstats_t, flowstats_t, behavior_t)

        try:
            from captum.attr import IntegratedGradients

            def _fwd(*xs):
                if len(xs) == 2:
                    return model(xs[0], xs[1])[target_output]
                return model(xs[0], xs[1], xs[2])[target_output]

            ig = IntegratedGradients(_fwd)
            attrs = ig.attribute(inputs, target=target_class, n_steps=steps)
            attrs = tuple(a.detach().cpu().numpy().astype(np.float32) for a in attrs)
        except ImportError:
            logger.info("captum not installed, using pure-torch IG fallback")
            attrs = _integrated_gradients_torch(
                model, inputs, target_output, target_class, steps=steps,
            )

        pstats_attr = attrs[0][0]     # (seq_len, 3)
        flowstats_attr = attrs[1][0]  # (D,)
        behavior_attr = attrs[2][0] if len(attrs) == 3 else None

        # Top flowstats
        top_idx = np.argsort(np.abs(flowstats_attr))[::-1][:10]
        flowstats_top = [
            {
                "feature": feature_names[i] if feature_names and i < len(feature_names) else f"f_{i}",
                "contribution": float(flowstats_attr[i]),
            }
            for i in top_idx.tolist()
        ]

        return {
            "predicted_class": target_class,
            "confidence": confidence,
            "pstats_attr": pstats_attr,
            "flowstats_attr": flowstats_attr,
            "flowstats_top": flowstats_top,
            "behavior_attr": behavior_attr,
        }
