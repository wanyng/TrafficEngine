#!/bin/bash
# =============================================================================
# 公开数据集下载脚本
# 使用方法: bash scripts/download/download_datasets.sh [dataset_name]
# 支持: cicIDS2017, iscx_vpn, iscx_tor
# =============================================================================

set -e

DATASETS_DIR="datasets"
mkdir -p "$DATASETS_DIR"

download_cicIDS2017() {
    echo "=== Downloading CIC-IDS2017 ==="
    local dir="$DATASETS_DIR/cicIDS2017"
    mkdir -p "$dir"

    echo "CIC-IDS2017 数据集需要手动下载:"
    echo ""
    echo "方式1 - 从 Kaggle 下载 (推荐, 更快):"
    echo "  1. 安装 kaggle CLI: pip install kaggle"
    echo "  2. 配置 Kaggle API key (~/.kaggle/kaggle.json)"
    echo "  3. 运行: kaggle datasets download -d cicdataset/cicIDS2017 -p $dir --unzip"
    echo ""
    echo "方式2 - 从 UNB 官网下载:"
    echo "  1. 访问 https://www.unb.ca/cic/datasets/ids-2017.html"
    echo "  2. 下载 MachineLearningCSV.zip"
    echo "  3. 解压到 $dir/"
    echo ""
    echo "方式3 - 从 Kaggle Web 下载:"
    echo "  1. 访问 https://www.kaggle.com/datasets/cicdataset/cicIDS2017"
    echo "  2. 下载并解压到 $dir/"
    echo ""
    echo "下载后目录结构应为:"
    echo "  $dir/"
    echo "  └── MachineLearningCSV/"
    echo "      ├── Friday-WorkingHours-Afternoon-DDos.pcap_ISCX.csv"
    echo "      ├── Friday-WorkingHours-Afternoon-PortScan.pcap_ISCX.csv"
    echo "      ├── ..."
    echo "      └── Wednesday-workingHours.pcap_ISCX.csv"

    # 尝试用kaggle下载
    if command -v kaggle &> /dev/null; then
        echo ""
        echo "检测到 kaggle CLI, 尝试自动下载..."
        kaggle datasets download -d cicdataset/cicIDS2017 -p "$dir" --unzip 2>/dev/null || {
            echo "Kaggle 下载失败, 请手动下载 (可能需要配置 API key)"
        }
    fi
}

download_iscx_vpn() {
    echo "=== ISCX VPN-nonVPN 2016 ==="
    local dir="$DATASETS_DIR/iscx_vpn"
    mkdir -p "$dir"

    echo "ISCX VPN 数据集需要手动下载:"
    echo "  1. 访问 https://www.unb.ca/cic/datasets/vpn.html"
    echo "  2. 按照页面指示下载 (可能需要注册)"
    echo "  3. 解压到 $dir/"
}

download_iscx_tor() {
    echo "=== ISCX Tor-nonTor 2016 ==="
    local dir="$DATASETS_DIR/iscx_tor"
    mkdir -p "$dir"

    echo "ISCX Tor 数据集需要手动下载:"
    echo "  1. 访问 https://www.unb.ca/cic/datasets/tor.html"
    echo "  2. 按照页面指示下载"
    echo "  3. 解压到 $dir/"
}

case "${1:-all}" in
    cicIDS2017)
        download_cicIDS2017
        ;;
    iscx_vpn)
        download_iscx_vpn
        ;;
    iscx_tor)
        download_iscx_tor
        ;;
    all)
        download_cicIDS2017
        echo ""
        download_iscx_vpn
        echo ""
        download_iscx_tor
        ;;
    *)
        echo "Usage: $0 [cicIDS2017|iscx_vpn|iscx_tor|all]"
        exit 1
        ;;
esac

echo ""
echo "=== 完成 ==="
echo "提示: 也可以使用合成数据直接测试 pipeline:"
echo "  python main.py --dataset synthetic --mode all"
