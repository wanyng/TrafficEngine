"""
多任务加密流量分类器
层A: 工具/协议实现 (15类目标 + 1正常 = 16类, 以 configs/label_schema.yaml 为准)
层B: 行为/阶段 (无行为/隧道/控制/扫描/回传 = 5类)
"""

import torch
import torch.nn as nn
import torch.nn.functional as F


class FocalLoss(nn.Module):
    """处理类别不平衡"""

    def __init__(self, gamma: float = 2.0, weight: torch.Tensor = None,
                 reduction: str = "mean"):
        super().__init__()
        self.gamma = gamma
        self.weight = weight
        self.reduction = reduction

    def forward(self, input: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
        ce_loss = F.cross_entropy(input, target, weight=self.weight, reduction="none")
        pt = torch.exp(-ce_loss)
        focal_loss = ((1 - pt) ** self.gamma) * ce_loss

        if self.reduction == "mean":
            return focal_loss.mean()
        elif self.reduction == "sum":
            return focal_loss.sum()
        return focal_loss


class PSTATSEncoder(nn.Module):
    """1D-CNN 编码包序列特征"""

    def __init__(self, in_channels: int = 3, out_dim: int = 128):
        super().__init__()
        self.conv_layers = nn.Sequential(
            nn.Conv1d(in_channels, 32, kernel_size=3, padding=1),
            nn.BatchNorm1d(32),
            nn.ReLU(inplace=True),
            nn.Conv1d(32, 64, kernel_size=3, padding=1),
            nn.BatchNorm1d(64),
            nn.ReLU(inplace=True),
            nn.Conv1d(64, 128, kernel_size=3, padding=1),
            nn.BatchNorm1d(128),
            nn.ReLU(inplace=True),
            nn.AdaptiveAvgPool1d(1),
        )
        self.fc = nn.Sequential(
            nn.Linear(128, out_dim),
            nn.ReLU(inplace=True),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (batch, seq_len, channels) -> (batch, channels, seq_len)
        x = x.transpose(1, 2)
        x = self.conv_layers(x).squeeze(-1)
        return self.fc(x)


class MLPEncoder(nn.Module):
    """MLP 编码流统计/行为特征"""

    def __init__(self, in_dim: int, out_dim: int = 64, hidden_dim: int = 128,
                 dropout: float = 0.3):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.BatchNorm1d(hidden_dim),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout),
            nn.Linear(hidden_dim, out_dim),
            nn.ReLU(inplace=True),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class MultiTaskClassifier(nn.Module):
    """ 双任务头 """

    def __init__(self, config: dict):
        super().__init__()
        model_cfg = config.get("model", config)

        self.flowstats_dim = model_cfg.get("flowstats_dim", 76)
        self.behavior_dim = model_cfg.get("behavior_dim", 0)
        pstats_out = model_cfg.get("pstats_out_dim", 128)
        flowstats_out = model_cfg.get("flowstats_out_dim", 64)
        behavior_out = model_cfg.get("behavior_out_dim", 64)
        shared_dim = model_cfg.get("shared_dim", 256)
        dropout = model_cfg.get("dropout", 0.3)

        num_a = model_cfg.get("num_classes_a", 16)
        num_b = model_cfg.get("num_classes_b", 5)
        self.num_classes_a = num_a
        self.num_classes_b = num_b

        self.pstats_encoder = PSTATSEncoder(in_channels=3, out_dim=pstats_out)
        self.flowstats_encoder = MLPEncoder(self.flowstats_dim, flowstats_out, dropout=dropout)

        concat_dim = pstats_out + flowstats_out
        if self.behavior_dim > 0:
            self.behavior_encoder = MLPEncoder(self.behavior_dim, behavior_out, dropout=dropout)
            concat_dim += behavior_out
        else:
            self.behavior_encoder = None

        # 融合层
        self.fusion = nn.Sequential(
            nn.Linear(concat_dim, shared_dim),
            nn.BatchNorm1d(shared_dim),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout),
        )

        # layer A: 工具/家族
        self.head_a = nn.Sequential(
            nn.Linear(shared_dim, shared_dim // 2),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout),
            nn.Linear(shared_dim // 2, num_a),
        )

        # layer B: 行为/阶段
        self.head_b = nn.Sequential(
            nn.Linear(shared_dim, shared_dim // 2),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout),
            nn.Linear(shared_dim // 2, num_b),
        )

        self._init_weights()

    def _init_weights(self):
        for m in self.modules():
            if isinstance(m, nn.Linear):
                nn.init.kaiming_normal_(m.weight, mode="fan_out", nonlinearity="relu")
                if m.bias is not None:
                    nn.init.zeros_(m.bias)
            elif isinstance(m, nn.BatchNorm1d):
                nn.init.ones_(m.weight)
                nn.init.zeros_(m.bias)

    def forward(self, pstats: torch.Tensor, flowstats: torch.Tensor,
                behavior: torch.Tensor = None) -> dict:
        """
        pstats: (batch, seq_len, 3)
        flowstats: (batch, D)
        (optional) behavior: (batch, D_beh)
        """
        z_seq = self.pstats_encoder(pstats)
        z_stat = self.flowstats_encoder(flowstats)

        parts = [z_seq, z_stat]
        if self.behavior_encoder is not None and behavior is not None:
            z_beh = self.behavior_encoder(behavior)
            parts.append(z_beh)

        z_concat = torch.cat(parts, dim=-1)
        z_shared = self.fusion(z_concat)

        logits_a = self.head_a(z_shared)
        logits_b = self.head_b(z_shared)

        # OOD: layer A 的 Energy Score 拒绝未知类
        energy_a = -torch.logsumexp(logits_a, dim=-1)

        return {
            "logits_a": logits_a,
            "logits_b": logits_b,
            "energy_ood": energy_a,   # 若Energy过高，则OOD/未知工具
            "embedding": z_shared,
        }

    def get_embedding(self, pstats, flowstats, behavior=None):
        """只获取共享嵌入用于可解释性"""
        with torch.no_grad():
            return self.forward(pstats, flowstats, behavior)["embedding"]


class MultiTaskLoss(nn.Module):
    """多任务损失"""

    def __init__(self, alpha: float = 0.6, beta: float = 0.4,
                 class_weights: dict = None, use_focal: bool = True,
                 focal_gamma: float = 2.0):
        super().__init__()
        self.alpha = alpha
        self.beta = beta

        w_a = class_weights.get("layer_a") if class_weights else None
        w_b = class_weights.get("layer_b") if class_weights else None

        if use_focal:
            self.loss_a = FocalLoss(gamma=focal_gamma, weight=w_a)
            self.loss_b = FocalLoss(gamma=focal_gamma, weight=w_b)
        else:
            self.loss_a = nn.CrossEntropyLoss(weight=w_a)
            self.loss_b = nn.CrossEntropyLoss(weight=w_b)

    def forward(self, outputs: dict, targets: dict) -> tuple:
        l_a = self.loss_a(outputs["logits_a"], targets["label_a"])
        l_b = self.loss_b(outputs["logits_b"], targets["label_b"])

        total = self.alpha * l_a + self.beta * l_b

        return total, {
            "loss_a": l_a.item(),
            "loss_b": l_b.item(),
            "loss_total": total.item(),
        }
