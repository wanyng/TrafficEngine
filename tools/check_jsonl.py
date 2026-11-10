#!/usr/bin/env python3
"""逐行校验引擎输出的 JSONL 日志 (只用 Python 标准库, 目标机无需 jq)。

用法:
  python3 tools/check_jsonl.py /opt/traffic-engine/logs/detection_result.jsonl
  python3 tools/check_jsonl.py --tail 1000 /opt/traffic-engine/logs/*.jsonl
  python3 tools/check_jsonl.py /opt/traffic-engine/logs/detection_result.jsonl.1.gz   # 支持 .gz

判定:
  - 每行必须是一个 JSON 对象; NaN/Infinity 不是合法 JSON, 也算无效;
  - 文件最后一行没有换行符时单独报告为"未写完的末行": 引擎正在写或进程被强杀,
    不计入无效行;
  - 含 NUL 字节的行单独计数 (copytruncate 轮转与非追加写配合时的典型痕迹)。
退出码: 0 全部合法; 1 有无效行; 2 参数或文件错误。
"""
import argparse
import gzip
import json
import os
import sys


def _reject_constant(name):
    raise ValueError(f"非法常量 {name}")


def read_lines(path: str, tail: int):
    """返回 [(行号, bytes)], 以及末行是否缺换行符。tail>0 时只读文件末尾附近。"""
    if path.endswith(".gz"):
        with gzip.open(path, "rb") as fh:
            data = fh.read()
        start_line = 1
    elif tail > 0:
        size = os.path.getsize(path)
        block = max(1 << 20, tail * 8192)
        with open(path, "rb") as fh:
            off = max(0, size - block)
            fh.seek(off)
            data = fh.read()
        if off > 0:  # 丢掉被截断的第一行
            nl = data.find(b"\n")
            data = data[nl + 1:] if nl >= 0 else b""
        start_line = None  # 行号未知, 输出倒数位置
    else:
        with open(path, "rb") as fh:
            data = fh.read()
        start_line = 1
    unterminated = bool(data) and not data.endswith(b"\n")
    lines = data.split(b"\n")
    if not unterminated:
        lines = lines[:-1]
    if tail > 0:
        lines = lines[-tail:]
    if start_line is None:
        n = len(lines)
        numbered = [(i - n, ln) for i, ln in enumerate(lines)]  # -n..-1 = 倒数第 n..1 行
    else:
        numbered = list(enumerate(lines, start_line))
    return numbered, unterminated


def check(path: str, tail: int, show: int) -> int:
    numbered, unterminated = read_lines(path, tail)
    last = numbered[-1] if unterminated and numbered else None
    body = numbered[:-1] if last else numbered
    bad = nul = empty = 0
    samples = []
    for no, raw in body:
        if not raw:
            empty += 1
            continue
        reason = None
        if b"\x00" in raw:
            nul += 1
            reason = "含 NUL 字节"
        else:
            try:
                obj = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
                if not isinstance(obj, dict):
                    reason = "不是 JSON 对象"
            except UnicodeDecodeError as e:
                reason = f"非 UTF-8: {e}"
            except ValueError as e:
                reason = str(e)
        if reason:
            bad += 1
            if len(samples) < show:
                samples.append((no, reason, raw[:160]))
    scope = f"末尾 {len(numbered)} 行" if tail > 0 else f"{len(numbered)} 行"
    print(f"{path}: {scope}, 无效 {bad} (含 NUL {nul}), 空行 {empty}"
          + (", 末行未写完 (不计入)" if last else ""))
    for no, reason, head in samples:
        pos = f"倒数第 {-no} 行" if no < 0 else f"第 {no} 行"
        print(f"  {pos}: {reason}\n    {head!r}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--tail", type=int, default=0, help="只检查最后 N 行 (默认整个文件)")
    ap.add_argument("--show", type=int, default=5, help="每个文件最多打印几条无效行")
    args = ap.parse_args()
    total, missing = 0, 0
    for p in args.files:
        if not os.path.isfile(p):
            print(f"{p}: 文件不存在", file=sys.stderr)
            missing += 1
            continue
        total += check(p, args.tail, args.show)
    if missing:
        return 2
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
