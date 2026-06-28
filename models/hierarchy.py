"""
层次约束解码
"""

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import torch
import yaml


def load_hierarchy_mask(
    schema_path: str = "configs/label_schema.yaml",
    num_classes_a: int = 18,
    num_classes_b: int | None = None,
) -> torch.Tensor:
    """
    return bool mask
    """
    schema_file = Path(schema_path)
    if not schema_file.exists():
        schema_file = Path(__file__).resolve().parent.parent / "configs" / "label_schema.yaml"

    with open(schema_file, "r", encoding="utf-8") as f:
        schema = yaml.safe_load(f)

    if num_classes_b is None:
        num_classes_b = int(schema["layer_b"]["num_classes"])

    hierarchy = schema.get("hierarchy", {})
    mask = torch.zeros((num_classes_a, num_classes_b), dtype=torch.bool)
    for a_idx, allowed_b_list in hierarchy.items():
        a_idx = int(a_idx)
        if a_idx >= num_classes_a:
            continue
        for b_idx in allowed_b_list:
            if 0 <= int(b_idx) < num_classes_b:
                mask[a_idx, int(b_idx)] = True

    no_constraint = ~mask.any(dim=-1)
    mask[no_constraint] = True

    return mask


def constrained_decode(
    logits_a: torch.Tensor,
    logits_b: torch.Tensor,
    hierarchy_mask: torch.Tensor,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """
    Args:
        logits_a: (batch, num_classes_a)
        logits_b: (batch, num_classes_b)
        hierarchy_mask: (num_classes_a, num_classes_b) bool tensor

    Returns:
        pred_a: (batch,)
        pred_b: (batch,)
    """
    pred_a = logits_a.argmax(dim=-1)
    # 取出batch中每个样本对应的允许mask
    allowed_b = hierarchy_mask.to(logits_b.device)[pred_a]
    masked_logits_b = logits_b.masked_fill(~allowed_b, float("-inf"))
    pred_b = masked_logits_b.argmax(dim=-1)
    return pred_a, pred_b


def joint_decode(
    logits_a: torch.Tensor,
    logits_b: torch.Tensor,
    hierarchy_mask: torch.Tensor,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """
    联合解码 (optional): 在 logp_a + logp_b 联合空间下取最大,
    比 constrained_decode 更鲁棒, 但计算量更高.
    """
    log_p_a = torch.log_softmax(logits_a, dim=-1)  # (B, A)
    log_p_b = torch.log_softmax(logits_b, dim=-1)  # (B, B)
    # joint[i, a, b] = log_p_a[i, a] + log_p_b[i, b]
    joint = log_p_a.unsqueeze(-1) + log_p_b.unsqueeze(-2)  # (B, A, B)
    mask = hierarchy_mask.to(joint.device).unsqueeze(0)    # (1, A, B)
    joint = joint.masked_fill(~mask, float("-inf"))
    flat = joint.view(joint.size(0), -1)
    flat_idx = flat.argmax(dim=-1)
    pred_a = flat_idx // joint.size(-1)
    pred_b = flat_idx % joint.size(-1)
    return pred_a, pred_b


def is_consistent(
    pred_a: torch.Tensor,
    pred_b: torch.Tensor,
    hierarchy_mask: torch.Tensor,
) -> torch.Tensor:
    return hierarchy_mask.to(pred_a.device)[pred_a, pred_b]
