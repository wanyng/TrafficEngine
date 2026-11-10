// engine/include/ood_detector.h
//
// 未知类别拒识 (open-set)。参考样本与阈值由 training/ood.py 生成 (ood_knn.bin):
// 流统计特征经 sign(x)*log1p(|x|) 变换、按训练集均值/标准差标准化后, 计算到"判定类别"
// 参考样本的最近邻欧氏距离; 超过阈值说明该流与训练中见过的此类流量都不相似, 判为 unknown。
#pragma once

#include <string>
#include <vector>

class OodDetector {
public:
    bool load(const std::string& path, int expect_dim, int expect_classes, std::string& err);
    bool loaded() const { return loaded_; }
    float threshold() const { return threshold_; }
    // 原始 flowstats 到类别 cls 参考样本的最近邻距离; 该类没有参考样本时返回 +inf。
    float distance(const std::vector<float>& flowstats, int cls) const;

private:
    bool loaded_ = false;
    int dim_ = 0;
    float threshold_ = 0;
    std::vector<float> mu_, sd_;
    std::vector<std::vector<float>> refs_;   // 每类 n * dim, 已变换+标准化
};
