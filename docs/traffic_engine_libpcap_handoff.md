# TrafficClassification / traffic-engine：libpcap 动态库依赖排查与改造交接文档

## 1. 任务目标

请项目 AI 在开发机上继续探查并完成以下目标：

> **优先尝试让 `traffic-engine` 在开发机上链接 Ubuntu 系统自带的
> `libpcap.so.0.8`，使最终产物能够直接复用目标机 Ubuntu 22.04
> 的系统运行环境。**

允许修改：

- `build.sh`
- `package.sh`
- 必要时可修改其他构建/安装脚本
- 不建议首先修改目标机系统库，也不建议把 `.so.0.8` 重命名或软链接为
  `.so.1`

最终必须以 `readelf`、`ldd` 等工具验证，而不是仅凭文件名或 `pkg-config`
输出判断。

---

## 2. 已知背景

### 2.1 目标机环境

目标机：

```text
Ubuntu 22.04.5 LTS (Jammy)
x86_64
apt available
```

目标机系统中：

```text
libpcap.so.0.8 -> libpcap.so.1.10.1
libpcap.so.1.10.1
```

已安装：

```text
libpcap-dev:amd64 1.10.1-4ubuntu1.22.04.1
libpcap0.8:amd64 1.10.1-4ubuntu1.22.04.1
libpcap0.8-dev:amd64 1.10.1-4ubuntu1.22.04.1
```

目标机实际 SONAME：

```text
readelf -d /lib/x86_64-linux-gnu/libpcap.so.0.8 | grep SONAME
```

结果：

```text
Library soname: [libpcap.so.0.8]
```

因此，目标机系统提供的是：

```text
libpcap.so.0.8
```

不是：

```text
libpcap.so.1
```

注意：

- Ubuntu 22.04 官方包名是 `libpcap0.8`，即使底层 libpcap 版本为
  1.10.x，其 SONAME 仍然是 `libpcap.so.0.8`
- 不要执行以下危险做法：
  - 把 `libpcap.so.0.8` 重命名为 `libpcap.so.1`
  - 创建 `libpcap.so.1 -> libpcap.so.0.8`
  - 仅通过修改文件名掩盖 ABI/SONAME 不匹配

---

### 2.2 开发机构建环境

开发机项目目录：

```text
/data/YBJ/WY/TrafficClassification
```

使用的 Conda 环境：

```text
/data/YBJ/WY/env/TrafficC
```

Conda 环境中存在：

```text
libpcap.so.1 -> libpcap.so.1.10.6
libpcap.so -> libpcap.so.1.10.6
libpcap.so.1.10.6
```

开发机系统 `ldconfig` 只显示：

```text
libpcap.so.0.8 => /lib/x86_64-linux-gnu/libpcap.so.0.8
```

这并不代表 Conda 库不存在。`ldconfig -p`
主要反映系统动态链接器缓存，不会自动列出所有 Conda 环境库。

当前最终二进制：

```text
dist/traffic-engine/bin/traffic-engine
```

执行：

```bash
readelf -d dist/traffic-engine/bin/traffic-engine | grep NEEDED
```

得到：

```text
NEEDED libpcap.so.1
NEEDED lib_lightgbm.so
NEEDED libstdc++.so.6
NEEDED libm.so.6
NEEDED libgcc_s.so.1
NEEDED libc.so.6
```

因此当前构建产物明确依赖：

```text
libpcap.so.1
```

而目标机只有：

```text
libpcap.so.0.8
```

当前故障的直接原因就是这个动态库依赖不匹配。

---

## 3. 核心判断

### 3.1 期望方向

优先采用：

```text
使用开发机系统 libpcap.so.0.8
        ↓
重新编译 traffic-engine
        ↓
最终 NEEDED 中出现 libpcap.so.0.8
        ↓
目标机直接使用其系统库
```

但要特别注意：

> 不能假设"安装了系统开发包"后，程序就一定会链接到 `.so.0.8`。

必须检查真实的：

- `pkg-config` 来源
- 头文件来源
- `-L` 链接目录
- `-lpcap` 最终解析到的实际文件
- CMake/Meson/Makefile/自定义脚本是否优先使用 `$CONDA_PREFIX/lib`
- `LD_LIBRARY_PATH`
- `LIBRARY_PATH`
- `CMAKE_PREFIX_PATH`
- `PKG_CONFIG_PATH`
- 编译器和链接器参数

如果重新构建后仍然得到：

```text
NEEDED libpcap.so.1
```

说明构建链路仍然引用了 Conda 或其他 `.so.1` 版本库，不能认为方案成功。

---

## 4. 请项目 AI 首先执行的环境探查

请在开发机项目根目录执行以下命令，并完整记录结果。

### 4.1 基础环境

```bash
cd /data/YBJ/WY/TrafficClassification

echo "PWD=$PWD"
echo "CONDA_PREFIX=$CONDA_PREFIX"
which gcc
gcc --version
which g++
g++ --version
which ld
ld --version | head -n 1
which pkg-config || true
```

### 4.2 环境变量

```bash
env | sort | grep -E \
'^(CONDA|PATH|LD_LIBRARY_PATH|LIBRARY_PATH|CPATH|C_INCLUDE_PATH|CPLUS_INCLUDE_PATH|PKG_CONFIG_PATH|CMAKE_PREFIX_PATH|LDFLAGS|CPPFLAGS)=' \
|| true
```

重点关注：

- `LD_LIBRARY_PATH` 是否包含 `$CONDA_PREFIX/lib`
- `LIBRARY_PATH` 是否包含 `$CONDA_PREFIX/lib`
- `PKG_CONFIG_PATH` 是否指向 Conda
- `CMAKE_PREFIX_PATH` 是否指向 Conda
- `LDFLAGS` 是否包含 `-L$CONDA_PREFIX/lib`
- `CPPFLAGS` 是否包含 Conda include 路径

### 4.3 系统与 Conda 的 libpcap 文件

```bash
echo "=== system libpcap ==="
find /usr/lib/x86_64-linux-gnu /lib/x86_64-linux-gnu \
  -maxdepth 1 -name 'libpcap.so*' -ls 2>/dev/null || true

echo "=== conda libpcap ==="
find "$CONDA_PREFIX" -name 'libpcap.so*' -ls 2>/dev/null || true
```

### 4.4 检查两个库的 SONAME

```bash
echo "=== system SONAME ==="
readelf -d /usr/lib/x86_64-linux-gnu/libpcap.so.1.10.1 \
  | grep -E 'SONAME|NEEDED' || true

echo "=== conda SONAME ==="
readelf -d "$CONDA_PREFIX/lib/libpcap.so.1.10.6" \
  | grep -E 'SONAME|NEEDED' || true
```

预期需要确认：

```text
系统库：SONAME libpcap.so.0.8
Conda 库：SONAME libpcap.so.1
```

### 4.5 检查 pkg-config

```bash
echo "=== pkg-config executable ==="
which pkg-config
pkg-config --version

echo "=== pkg-config search path ==="
pkg-config --variable=pc_path pkg-config

echo "=== libpcap pkg-config ==="
pkg-config --modversion libpcap || true
pkg-config --cflags libpcap || true
pkg-config --libs libpcap || true
pkg-config --variable=prefix libpcap || true
pkg-config --variable=libdir libpcap || true
pkg-config --variable=includedir libpcap || true
```

还要查找实际的 `.pc` 文件：

```bash
find "$CONDA_PREFIX" /usr/lib /usr/share \
  -path '*/pkgconfig/libpcap.pc' -print 2>/dev/null || true
```

如果 `pkg-config --variable=prefix libpcap` 输出 Conda
路径，说明构建很可能正在使用 Conda 的 libpcap。

---

## 5. 必须探查 build.sh、package.sh

请完整阅读并分析：

```bash
sed -n '1,240p' build.sh
sed -n '1,300p' package.sh
```

如果脚本更长，继续输出全部内容：

```bash
wc -l build.sh package.sh
```

同时搜索所有可能影响 libpcap 来源的配置：

```bash
grep -RInE \
'libpcap|pcap|pkg-config|PKG_CONFIG|CMAKE_PREFIX_PATH|LD_LIBRARY_PATH|LIBRARY_PATH|LDFLAGS|CPPFLAGS|-L|rpath|RPATH|RUNPATH|conda|CONDA_PREFIX' \
. \
--exclude-dir=.git \
--exclude='*.o' \
--exclude='*.so' \
2>/dev/null || true
```

重点确认：

1. 是 CMake、Makefile、Autotools，还是自定义 g++ 命令
2. 是否使用：
   - `find_package(PCAP)`
   - `pkg_check_modules`
   - `pkg-config --libs libpcap`
   - `-lpcap`
   - `-L"$CONDA_PREFIX/lib"`
   - `CMAKE_PREFIX_PATH="$CONDA_PREFIX"`
3. 是否在构建前自动激活 Conda
4. 是否把 Conda 的 `bin`、`lib` 放进了环境变量
5. 是否使用了 `RPATH` 或 `RUNPATH`
6. package.sh 是否只检查 `ldd`，但没有检查 `readelf -d` 的 `NEEDED`
7. 是否将 Conda 库复制到 dist
8. 是否对所有依赖执行了 `ldd` 检查，尤其是 `lib_lightgbm.so` 的传递依赖

---

## 6. 推荐的构建策略

### 策略 A：使用 Ubuntu 系统 libpcap 重新构建

优先目标：

```text
最终 traffic-engine 的 NEEDED：
libpcap.so.0.8
```

建议构建时明确使用系统路径：

```text
头文件：
/usr/include/pcap.h
或
/usr/include/pcap/

库目录：
/usr/lib/x86_64-linux-gnu
```

但不要在未分析 build.sh 之前盲目硬编码。应根据项目实际构建系统选择：

- CMake：设置 `CMAKE_PREFIX_PATH`、`PCAP_INCLUDE_DIR`、`PCAP_LIBRARY`
- pkg-config：确保读取系统的 `libpcap.pc`
- Makefile：确保 `-L/usr/lib/x86_64-linux-gnu` 排在 Conda
  路径前，或移除 Conda libpcap 路径
- 自定义 g++：显式指定系统 include/lib 路径，并检查链接顺序

重要：

> 只设置 `-L/usr/lib/x86_64-linux-gnu` 不一定足够。如果命令行中更早出现
> `-L$CONDA_PREFIX/lib`，或者使用了绝对路径
> `$CONDA_PREFIX/lib/libpcap.so`，仍可能链接到 Conda 库。

### 策略 B：在干净的 Ubuntu 22.04 构建环境中编译

如果当前 Conda 环境干扰严重，推荐使用：

- Ubuntu 22.04 x86_64 容器
- Ubuntu 22.04 虚拟机
- 与目标机相同版本的独立构建机

在该环境中安装：

```bash
sudo apt update
sudo apt install -y \
  build-essential \
  pkg-config \
  libpcap-dev \
  libpcap0.8-dev
```

然后按项目依赖安装其他开发包，再构建。

这样比在已经包含 Conda `.so.1` 的环境中强行混用更可控。

---

## 7. 重新构建后的强制验收

重新执行构建后，必须找到最终二进制：

```bash
find dist -type f -name 'traffic-engine' -print
```

假设路径仍为：

```bash
dist/traffic-engine/bin/traffic-engine
```

执行：

```bash
BIN=dist/traffic-engine/bin/traffic-engine

echo "=== NEEDED ==="
readelf -d "$BIN" | grep NEEDED

echo "=== RPATH/RUNPATH ==="
readelf -d "$BIN" | grep -E 'RPATH|RUNPATH' || true

echo "=== ldd ==="
ldd "$BIN"

echo "=== unresolved ==="
ldd "$BIN" | grep 'not found' && exit 1 || true
```

### 成功标准

至少满足：

```text
NEEDED libpcap.so.0.8
```

并且：

```text
ldd "$BIN"
```

中：

```text
libpcap.so.0.8 => /lib/x86_64-linux-gnu/libpcap.so.0.8
```

或解析到同一套 Ubuntu 系统库。

### 失败标准

如果出现：

```text
NEEDED libpcap.so.1
```

则方案 A 尚未成功。

如果出现：

```text
libpcap.so.1 => not found
```

则不能交付。

如果 `ldd` 没有 `not found`，但 `readelf` 仍显示
`libpcap.so.1`，也不能认为与目标机兼容。

---

## 8. package.sh 应增加的检查

package.sh
不应只检查"当前构建机能否运行"，还应检查最终产物的动态依赖名称。

建议增加类似逻辑，具体实现由项目 AI 根据脚本风格改写：

```bash
set -euo pipefail

BIN="${DIST_DIR}/bin/traffic-engine"

test -x "$BIN"

echo "[check] dynamic dependencies:"
readelf -d "$BIN" | grep NEEDED

echo "[check] libpcap dependency:"
if readelf -d "$BIN" | grep -q 'Shared library: \[libpcap.so.1\]'; then
    echo "ERROR: binary depends on libpcap.so.1"
    echo "Target Ubuntu 22.04 provides libpcap.so.0.8"
    echo "Please rebuild against the system libpcap."
    exit 1
fi

if ! readelf -d "$BIN" | grep -q 'Shared library: \[libpcap.so.0.8\]'; then
    echo "ERROR: expected libpcap.so.0.8 dependency was not found"
    exit 1
fi

echo "[check] ldd:"
ldd "$BIN"

if ldd "$BIN" | grep -q 'not found'; then
    echo "ERROR: unresolved shared library dependency"
    exit 1
fi
```

注意：

- 如果未来需要支持多个发行版，不要永远硬编码 `.so.0.8`
- 当前目标平台明确是 Ubuntu 22.04，因此可以在 Ubuntu 22.04
  专用包流程中做此检查
- 如果同时支持其他平台，建议按平台分别构建和验收

---

## 9. 不要忽略 lib_lightgbm.so

当前 `traffic-engine` 还依赖：

```text
lib_lightgbm.so
```

因此不能只检查 libpcap。

必须检查：

```bash
readelf -d dist/traffic-engine/bin/lib_lightgbm.so | grep NEEDED
ldd dist/traffic-engine/bin/lib_lightgbm.so
```

并检查其传递依赖是否也来自 Conda：

```bash
ldd dist/traffic-engine/bin/traffic-engine
ldd dist/traffic-engine/bin/lib_lightgbm.so
```

重点关注：

- `libstdc++.so.6`
- `libgcc_s.so.1`
- `libgomp.so.1`
- `libpthread.so.0`
- `libm.so.6`
- `libc.so.6`
- 其他 Conda 专属库

如果 `lib_lightgbm.so` 仍然依赖 Conda 专属库，单独解决 libpcap
仍然可能无法在目标机运行。

---

## 10. 如果系统库方案不可行

只有在以下情况之一成立时，才考虑应用随包携带 `libpcap.so.1`：

- 项目代码或第三方库确实要求 `.so.1`
- 只能在 Conda 环境中构建
- 使用系统 `.so.0.8` 后出现 ABI/API 兼容问题
- 无法在 Ubuntu 22.04 环境中完成完整验证

此时应采用"应用自带精确版本库"的方式，而不是伪造 SONAME：

```text
dist/traffic-engine/
├── bin/
│   └── traffic-engine
└── lib/
    └── libpcap.so.1
```

并让程序通过 `$ORIGIN` 相关的 RPATH/RUNPATH 查找自己的 `lib` 目录。

但这不是当前第一选择，因为用户希望：

```text
直接复用目标机 Ubuntu 22.04 的系统环境
```

**最重要的是，用户没有root权限，无法通过用**`apt`或`yum`这类系统包管理器安装`libpcap-dev`。

---

## 11. 项目 AI 最终需要输出的报告

请项目 AI 最终给出一份明确报告，至少包含：

### A. 环境结论

- `pkg-config` 当前使用的是系统还是 Conda 的 libpcap
- 编译器/链接器是否被 Conda 路径影响
- 系统 `.so.0.8` 是否可用于重新构建
- 是否需要独立 Ubuntu 22.04 构建环境

### B. 脚本修改

列出：

- `build.sh` 修改前后的关键差异
- `package.sh` 修改前后的关键差异
- 是否修改其他脚本
- 是否改变环境变量
- 是否增加依赖检查

### C. 构建结果

提供以下命令的真实输出：

```bash
readelf -d dist/traffic-engine/bin/traffic-engine | grep NEEDED
ldd dist/traffic-engine/bin/traffic-engine
```

以及：

```bash
readelf -d dist/traffic-engine/bin/lib_lightgbm.so | grep NEEDED
ldd dist/traffic-engine/bin/lib_lightgbm.so
```

### D. 最终判断

只能从以下结论中选择一个：

1. **成功：已链接系统 `libpcap.so.0.8`，可以面向目标机打包**
2. **部分成功：libpcap 已匹配，但仍有其他 Conda/系统依赖未解决**
3. **失败：仍然依赖 `libpcap.so.1`**
4. **不可行：必须采用应用随包携带 `libpcap.so.1` 的方案**

---

## 12. 关键原则总结

1. 不修改目标机的 `.so.0.8` 文件名。
2. 不创建 `.so.1 -> .so.0.8` 的伪兼容软链接。
3. 不以"文件存在"代替 SONAME 验证。
4. 不以"开发机能运行"代替目标机兼容性验证。
5. 必须检查最终 ELF 的 `DT_NEEDED`。
6. 必须检查 `ldd` 的 `not found`。
7. 必须检查 `lib_lightgbm.so` 的传递依赖。
8. 如果目标平台固定为 Ubuntu 22.04，优先在 Ubuntu 22.04 环境构建。
9. 如果构建结果仍为 `libpcap.so.1`，说明系统库方案没有真正生效。
10. 所有修改都应保留可回滚性，并在提交前记录构建命令和依赖结果。
