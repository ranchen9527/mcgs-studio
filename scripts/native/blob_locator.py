"""BLOB 写入路径判定。

同一个 `.MCP` 里的窗口 BLOB 有两种物理形态，写入方式必须区分：

- **contiguous（连续）**：整个 BLOB 在文件里连续存放。可以直接改文件字节，
  文件大小与页结构不变，原厂软件无感。
- **paged（分页）**：BLOB 被切成多页存放（原厂软件保存过的工程）。此时
  `file.find(blob)` 找不到完整 BLOB，**禁止直改字节**——会写到错误位置把工程打坏。
  必须走数据库读改写。

用法：
    info = locate(mcp_path, blob)
    if info["mode"] == "contiguous":
        ...直改文件字节...
    else:
        ...走 database.ps1 read/write...
"""
from __future__ import annotations
from pathlib import Path


def locate(mcp_path, blob: bytes, probe: int = 64) -> dict:
    """判断 BLOB 在文件中的存放形态。

    返回：
        mode        'contiguous' | 'paged' | 'absent'
        offset      连续时的绝对偏移；分页时为 -1
        head_hits   头部 probe 字节的命中位置
        tail_hits   尾部 probe 字节的命中位置
    """
    raw = Path(mcp_path).read_bytes()
    n = len(blob)
    if n == 0:
        return {"mode": "absent", "offset": -1, "head_hits": [], "tail_hits": [], "file_size": len(raw)}

    pos = raw.find(blob)
    if pos >= 0:
        return {"mode": "contiguous", "offset": pos, "head_hits": [pos], "tail_hits": [pos + n - probe],
                "file_size": len(raw)}

    p = min(probe, n)
    head = blob[:p]
    tail = blob[-p:]
    head_hits, tail_hits = [], []
    st = 0
    while True:
        k = raw.find(head, st)
        if k < 0:
            break
        head_hits.append(k)
        st = k + 1
    st = 0
    while True:
        k = raw.find(tail, st)
        if k < 0:
            break
        tail_hits.append(k)
        st = k + 1

    mode = "paged" if (head_hits or tail_hits) else "absent"
    return {"mode": mode, "offset": -1, "head_hits": head_hits,
            "tail_hits": tail_hits, "file_size": len(raw)}


def require_contiguous(mcp_path, blob: bytes) -> int:
    """直改字节前调用：连续则返回偏移，否则抛错中止。"""
    info = locate(mcp_path, blob)
    if info["mode"] != "contiguous":
        raise ValueError(
            f"BLOB 不是连续存放（mode={info['mode']}），禁止直改文件字节；"
            f"请走数据库读改写。head_hits={info['head_hits'][:3]} "
            f"tail_hits={info['tail_hits'][:3]}"
        )
    return info["offset"]


def replace_once(data: bytes, old: bytes, new: bytes) -> tuple[bytes, int]:
    """在 data 中把唯一出现的 old 替换为 new（必须等长），返回 (新字节, 偏移)。

    直改回写的原子操作。任何前置条件不满足就抛错，绝不猜位置：
    - 长度不等 → 无法原位替换
    - old 未连续出现 → BLOB 分页（或文件已变），直改会写坏工程
    - old 出现多次 → 无法唯一确定目标
    """
    if len(old) != len(new):
        raise ValueError(f"直改要求等长替换：before={len(old)}B, after={len(new)}B")
    if not old:
        raise ValueError("空 BLOB 不能作为直改目标")
    pos = data.find(old)
    if pos < 0:
        raise ValueError("BLOB 未在文件中连续出现（分页或内容已变更），禁止直改")
    if data.find(old, pos + 1) >= 0:
        raise ValueError("BLOB 在文件中出现多次，无法唯一确定写入位置")
    return data[:pos] + new + data[pos + len(old):], pos
