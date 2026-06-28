"""
模型导出为ONNX格式（用于高性能引擎推理）
"""

import torch
import os
import logging

logger = logging.getLogger(__name__)


def export_to_onnx(model, config: dict, save_path: str):
    """
    导出PyTorch模型为ONNX格式

    Args:
        model: MultiTaskClassifier实例
        config: 模型配置
        save_path: ONNX文件保存路径
    """
    model.eval()

    # ONNX 导出用 CPU 侧模型 + CPU dummy 输入, 避免 "Tensor on cuda is not on cpu" 错误
    export_device = torch.device("cpu")
    model = model.to(export_device)

    model_cfg = config.get("model", config)
    batch_size = 1
    seq_len = model_cfg.get("pstats_seq_len", 30)
    flowstats_dim = model_cfg.get("flowstats_dim", 76)

    # 构造dummy输入 (CPU)
    dummy_pstats = torch.randn(batch_size, seq_len, 3, device=export_device)
    dummy_flowstats = torch.randn(batch_size, flowstats_dim, device=export_device)

    input_names = ["pstats", "flowstats"]
    output_names = ["logits_a", "logits_b", "energy_ood", "embedding"]
    inputs = (dummy_pstats, dummy_flowstats)

    if model.behavior_encoder is not None:
        behavior_dim = model_cfg.get("behavior_dim", 30)
        dummy_behavior = torch.randn(batch_size, behavior_dim, device=export_device)
        inputs = (dummy_pstats, dummy_flowstats, dummy_behavior)
        input_names.append("behavior")

    os.makedirs(os.path.dirname(save_path), exist_ok=True)

    torch.onnx.export(
        model, inputs, save_path,
        input_names=input_names,
        output_names=output_names,
        dynamic_axes={
            name: {0: "batch_size"} for name in input_names + output_names
        },
        opset_version=14,
        do_constant_folding=True,
    )

    logger.info(f"Model exported to {save_path}")

    # 验证导出的模型
    try:
        import onnxruntime as ort
        session = ort.InferenceSession(save_path)
        feed = {name: inp.numpy() for name, inp in zip(input_names, inputs)}
        outputs = session.run(None, feed)
        logger.info(f"ONNX validation passed. Output shapes: {[o.shape for o in outputs]}")
    except ImportError:
        logger.warning("onnxruntime not installed, skipping ONNX validation")
