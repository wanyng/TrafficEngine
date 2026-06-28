#!/usr/bin/env python3
"""
最小化pipeline测试 - 验证所有模块可正常运行
适用于内存受限环境
"""
import os
import sys
import numpy as np
import torch
import yaml
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("test")

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)


def test_features():
    """测试特征提取模块"""
    logger.info("=== Testing Feature Modules ===")

    from features.pstats import PSTATSExtractor
    from features.flowstats import FLOWSTATSExtractor
    from features.behavior import BehaviorFeatureExtractor

    # PSTATS
    ext = PSTATSExtractor(seq_len=30)
    pstats = PSTATSExtractor.generate_synthetic(100, 30)
    normed, stats = ext.normalize(pstats)
    logger.info(f"  PSTATS: input={pstats.shape}, output={normed.shape}, stats={list(stats.keys())}")

    # FLOWSTATS
    fext = FLOWSTATSExtractor()
    fs = FLOWSTATSExtractor.generate_synthetic(100, 76)
    fs_normed = fext.fit_transform(fs)
    logger.info(f"  FLOWSTATS: input={fs.shape}, output={fs_normed.shape}")

    # Behavior
    bext = BehaviorFeatureExtractor()
    pkt_sizes = np.random.uniform(40, 1460, 50).astype(np.float32)
    directions = np.random.choice([-1, 1], 50).astype(np.float32)
    timestamps = np.cumsum(np.random.exponential(0.1, 50)).astype(np.float32)
    bfeat = bext.extract(pkt_sizes, directions, timestamps)
    logger.info(f"  Behavior: output={bfeat.shape} ({bext.get_feature_dim()} dims)")

    return True


def test_model():
    """测试模型前向传播"""
    logger.info("=== Testing Model Forward Pass ===")

    from models.multi_task_classifier import MultiTaskClassifier, MultiTaskLoss

    config = {
        "model": {
            "flowstats_dim": 76,
            "behavior_dim": 0,
            "pstats_out_dim": 64,
            "flowstats_out_dim": 32,
            "shared_dim": 128,
            "dropout": 0.3,
            "num_classes_a": 18,
            "num_classes_b": 5,
        }
    }

    model = MultiTaskClassifier(config)
    n_params = sum(p.numel() for p in model.parameters())
    logger.info(f"  Model params: {n_params:,}")

    # Forward pass
    batch = 4
    pstats = torch.randn(batch, 30, 3)
    flowstats = torch.randn(batch, 76)

    model.eval()
    with torch.no_grad():
        out = model(pstats, flowstats)

    logger.info(f"  logits_a: {out['logits_a'].shape}")
    logger.info(f"  logits_b: {out['logits_b'].shape}")
    logger.info(f"  energy_ood: {out['energy_ood'].shape}")
    logger.info(f"  embedding: {out['embedding'].shape}")

    # Loss
    targets = {
        "label_a": torch.randint(0, 18, (batch,)),
        "label_b": torch.randint(0, 5, (batch,)),
    }
    criterion = MultiTaskLoss(alpha=0.6, beta=0.4)
    loss, loss_dict = criterion(out, targets)
    logger.info(f"  Loss: {loss.item():.4f} (a={loss_dict['loss_a']:.4f}, "
                f"b={loss_dict['loss_b']:.4f})")

    return True


def test_training_loop():
    """测试一个batch的训练（内存受限版）"""
    logger.info("=== Testing Training Loop (1 batch) ===")

    from models.multi_task_classifier import MultiTaskClassifier, MultiTaskLoss

    config = {
        "model": {
            "flowstats_dim": 76, "behavior_dim": 0,
            "pstats_out_dim": 64, "flowstats_out_dim": 32,
            "shared_dim": 128, "dropout": 0.3,
            "num_classes_a": 18, "num_classes_b": 5,
        }
    }
    model = MultiTaskClassifier(config)
    criterion = MultiTaskLoss(alpha=0.6, beta=0.4)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001)

    # 单batch训练
    batch_size = 16
    pstats = torch.randn(batch_size, 30, 3)
    flowstats = torch.randn(batch_size, 76)
    targets = {
        "label_a": torch.randint(0, 18, (batch_size,)),
        "label_b": torch.randint(0, 5, (batch_size,)),
    }

    model.train()
    optimizer.zero_grad()
    out = model(pstats, flowstats)
    loss, loss_dict = criterion(out, targets)
    loss.backward()
    optimizer.step()
    logger.info(f"  Train step: loss={loss.item():.4f}")

    # 验证梯度
    has_grad = all(p.grad is not None for p in model.parameters() if p.requires_grad)
    logger.info(f"  All gradients computed: {has_grad}")

    # 推理
    model.eval()
    with torch.no_grad():
        out2 = model(pstats, flowstats)
        pred_a = out2["logits_a"].argmax(dim=-1)
        logger.info(f"  Predictions (layer_a): {pred_a.tolist()}")

    return True


def test_evaluation():
    """测试评估模块"""
    logger.info("=== Testing Evaluation Module ===")

    from evaluation.metrics import MultiTaskEvaluator

    evaluator = MultiTaskEvaluator()
    preds = {
        "layer_a": np.random.randint(0, 16, 100),
        "layer_b": np.random.randint(0, 5, 100),
    }
    targets = {
        "layer_a": np.random.randint(0, 16, 100),
        "layer_b": np.random.randint(0, 5, 100),
    }
    results = evaluator.evaluate(preds, targets)
    evaluator.print_summary(results)

    return True


def test_adapters():
    """测试数据适配器"""
    logger.info("=== Testing Data Adapters ===")

    from data.adapters import SyntheticAdapter

    adapter = SyntheticAdapter(n_samples=500, n_flowstats_features=76)
    data = adapter.load()
    logger.info(f"  flowstats: {data['flowstats'].shape}")
    logger.info(f"  pstats: {data['pstats'].shape}")
    logger.info(f"  labels_a unique: {np.unique(data['labels']['layer_a'])}")
    logger.info(f"  labels_b unique: {np.unique(data['labels']['layer_b'])}")

    return True


def test_onnx_export():
    """测试ONNX导出"""
    logger.info("=== Testing ONNX Export ===")

    from models.multi_task_classifier import MultiTaskClassifier

    config = {
        "model": {
            "flowstats_dim": 76, "behavior_dim": 0,
            "pstats_out_dim": 64, "flowstats_out_dim": 32,
            "shared_dim": 128, "dropout": 0.3,
            "num_classes_a": 18, "num_classes_b": 5,
        }
    }
    model = MultiTaskClassifier(config)
    model.eval()

    os.makedirs("outputs/models", exist_ok=True)
    onnx_path = "outputs/models/test_model.onnx"

    dummy_pstats = torch.randn(1, 30, 3)
    dummy_flowstats = torch.randn(1, 76)

    torch.onnx.export(
        model, (dummy_pstats, dummy_flowstats), onnx_path,
        input_names=["pstats", "flowstats"],
        output_names=["logits_a", "logits_b", "energy_ood", "embedding"],
        dynamic_axes={"pstats": {0: "batch"}, "flowstats": {0: "batch"},
                      "logits_a": {0: "batch"}, "logits_b": {0: "batch"},
                      "energy_ood": {0: "batch"}, "embedding": {0: "batch"}},
        opset_version=14,
    )
    size_kb = os.path.getsize(onnx_path) / 1024
    logger.info(f"  ONNX exported: {onnx_path} ({size_kb:.1f} KB)")

    return True


if __name__ == "__main__":
    tests = [
        ("Feature Extraction", test_features),
        ("Model Forward Pass", test_model),
        ("Training Loop", test_training_loop),
        ("Evaluation", test_evaluation),
        ("Data Adapters", test_adapters),
        ("ONNX Export", test_onnx_export),
    ]

    results = []
    for name, fn in tests:
        try:
            success = fn()
            results.append((name, "PASS" if success else "FAIL"))
        except Exception as e:
            logger.error(f"  {name} FAILED: {e}")
            import traceback
            traceback.print_exc()
            results.append((name, f"FAIL: {e}"))

    print("\n" + "=" * 50)
    print("  TEST RESULTS")
    print("=" * 50)
    for name, status in results:
        marker = "[OK]" if status == "PASS" else "[FAIL]"
        print(f"  {marker} {name}: {status}")
    print("=" * 50)

    all_pass = all(s == "PASS" for _, s in results)
    print(f"\n  {'ALL TESTS PASSED' if all_pass else 'SOME TESTS FAILED'}")
    sys.exit(0 if all_pass else 1)
