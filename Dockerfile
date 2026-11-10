# 复现镜像: 在容器内按 README 一次跑通 pcap 处理、训练、规则导出、系统级评估与验证。
#
#   docker build -t traffic-classification:2026.11 .
#   docker build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple \
#                --build-arg DEBIAN_MIRROR=mirrors.aliyun.com \
#                --build-arg BASE_IMAGE=<镜像仓库>/python:3.12-slim-bookworm -t traffic-classification:2026.11 .
#
# 代码位于容器内 /opt/TrafficClassification (与仓库结构相同, 不改源码路径);
# 数据与结果通过卷挂载, 用法见 README 第 9 节。
ARG BASE_IMAGE=python:3.12-slim-bookworm
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=
ARG PIP_TRUSTED_HOST=
ARG DEBIAN_MIRROR=
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHON=python3

# g++: 编译引擎; libpcap: 离线回放的抓包过滤与 nfstream; libgomp1: lib_lightgbm.so 的 OpenMP 运行库
RUN if [ -n "$DEBIAN_MIRROR" ]; then \
      sed -i "s|http://deb.debian.org|https://$DEBIAN_MIRROR|g" /etc/apt/sources.list.d/debian.sources; fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends g++ libpcap-dev libpcap0.8 libgomp1 binutils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/TrafficClassification
COPY requirements.txt .
RUN pip install ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} ${PIP_TRUSTED_HOST:+--trusted-host "$PIP_TRUSTED_HOST"} \
    -r requirements.txt

COPY . .
# 构建期编译引擎, 并确认二进制可执行 (run_all.sh 运行时仍会重新编译, 约 20 s)
RUN ./run_all.sh --only build && ./engine/build/traffic-engine --help > /dev/null \
 && chmod -R a+rwX /opt/TrafficClassification
# 上面的 chmod 让容器可以用调用者身份运行 (docker run -u, 见 deploy/docker_run.sh), 结果文件不归 root

CMD ["./run_all.sh"]
