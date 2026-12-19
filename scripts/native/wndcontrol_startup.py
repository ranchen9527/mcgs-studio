# -*- coding: utf-8 -*-
"""WndControl/1 启动窗口的读写。

结构来自原生 3.3.6 骨架。浏览器重建与兼容命令共用此解析器。

    blob[:796]
    + 启动窗口列表
    + 内存窗口列表
    + 主控窗口属性数组（25 个 OLE Variant）
    + 子窗口 ID 列表（u16 数量，逐项 u32）

两个列表均为 u16 名称数量、CString 名称数组、u16 ID 数量、u32 ID 数组。
空模板里内存窗口的两个数量均为 0。

启动窗口名称与 ID 必须与实际窗口记录一致，变长字段通过数据库事务写入。
"""
from __future__ import annotations

import struct

PREFIX_SIZE = 796          # 800×480 与 1024×600 骨架实测相同


def _decode_text(blob: bytes, pos: int):
    """按原生 CString 编码读取，返回 (值, 结束位置)。"""
    if pos + 4 > len(blob) or blob[pos:pos + 3] != b"\xff\xfe\xff":
        raise ValueError("启动窗口名缺少 ff fe ff 标记 @%d" % pos)
    pos += 3
    n = blob[pos]
    pos += 1
    if n == 0xFF:
        if pos + 2 > len(blob):
            raise ValueError("窗口名称长度字段不完整")
        n = struct.unpack_from("<H", blob, pos)[0]
        pos += 2
    if n == 0 or pos + n * 2 > len(blob):
        raise ValueError("启动窗口名长度非法: n=%d @%d" % (n, pos))
    return blob[pos:pos + n * 2].decode("utf-16le"), pos + n * 2


def _encode_text(value: str) -> bytes:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("启动窗口名必须是无 NUL 的字符串")
    b = value.encode("utf-16le")
    n = len(b) // 2
    if n == 0 or n >= 65535:
        raise ValueError("启动窗口名长度非法: %d" % n)
    head = bytes([n]) if n < 255 else b"\xff" + struct.pack("<H", n)
    return b"\xff\xfe\xff" + head + b


def _read_windows(blob, pos, label):
    if pos + 2 > len(blob):
        raise ValueError(f"主控窗口的{label}名称数量字段不完整")
    count, = struct.unpack_from("<H", blob, pos)
    pos += 2
    names = []
    for _ in range(count):
        start = pos
        name, pos = _decode_text(blob, pos)
        names.append((name, start, pos))
    if pos + 2 + 4 * count > len(blob):
        raise ValueError(f"主控窗口的{label} ID 列表不完整")
    id_count, = struct.unpack_from("<H", blob, pos)
    if id_count != count:
        raise ValueError(f"主控窗口的{label}名称与 ID 数量不一致")
    pos += 2
    ids = struct.unpack_from(f"<{count}I", blob, pos)
    return [(name, wid, start, end) for (name, start, end), wid in zip(names, ids)], pos + 4 * count


def read_startup(blob: bytes) -> dict:
    """读取启动列表，后续归档不参与启动字段的识别。"""
    startup, end = _read_windows(blob, PREFIX_SIZE, "启动窗口")
    name, wid = startup[0][:2] if startup else ("", 0)
    return {"name": name, "wid": wid, "record_end": end,
            "startup_windows": [(name, wid) for name, wid, _, _ in startup]}


def parse(blob: bytes) -> dict:
    """返回启动窗口、内存窗口，以及两组列表的独立边界。"""
    startup = read_startup(blob)
    memory, memory_end = _read_windows(blob, startup["record_end"], "内存窗口")
    return {**startup, "memory_windows": [(name, wid) for name, wid, _, _ in memory],
            "memory_end": memory_end}


def _child_list(blob):
    """Locate the final array structurally, including variable-length strings."""
    from mcs_window_archive import Reader, OleVariant
    r = Reader(blob, parse(blob)["memory_end"])
    if r.u16() != 25:
        raise ValueError("主控窗口属性数量无法识别，不能定位子窗口名单")
    for _ in range(25):
        OleVariant.parse(r)
    offset = r.pos
    count = r.u16()
    if r.pos + 4 * count != len(blob):
        raise ValueError("主控窗口子窗口名单长度异常")
    ids = [r.u32() for _ in range(count)]
    if 0 in ids or len(set(ids)) != count:
        raise ValueError("主控窗口子窗口名单含无效或重复 ID")
    return offset, ids


def child_ids(blob):
    return _child_list(blob)[1]


def set_children(blob, flags, *, rebuild=False):
    """Preserve unpaired entries and relative order during incremental export."""
    offset, old = _child_list(blob)
    if any(type(k) is not int or not 0 < k <= 0xffffffff or type(v) is not bool
           for k, v in flags.items()):
        raise ValueError("子窗口 ID 或标志无效")
    ids = [] if rebuild else [k for k in old if flags.get(k, True)]
    existing = set(ids)
    ids.extend(k for k, child in flags.items() if child and k not in existing)
    if len(ids) > 65535:
        raise ValueError("子窗口数量超出范围")
    if ids == old:
        return blob
    updated = blob[:offset] + struct.pack(f"<H{len(ids)}I", len(ids), *ids)
    if child_ids(updated) != ids:
        raise ValueError("子窗口名单回环失败")
    return updated


def set_startup(blob: bytes, name: str, wid: int) -> bytes:
    """替换启动窗口名与 ID，返回新 blob（长度可变）。"""
    item = read_startup(blob)
    if type(wid) is not int or not 0 < wid <= 0xFFFFFFFF:
        raise ValueError("启动窗口 ID 必须是正整数")
    if len(item["startup_windows"]) > 1:
        raise ValueError("MCP 配置了多个启动窗口，请在 McgsPro 中调整启动窗口列表")
    if (name, wid) == (item["name"], item["wid"]):
        return blob
    record = struct.pack("<H", 1) + _encode_text(name) + struct.pack("<HI", 1, wid)
    out = bytes(blob[:PREFIX_SIZE]) + record + bytes(blob[item["record_end"]:])
    got = read_startup(out)
    if got["name"] != name or got["wid"] != wid:
        raise ValueError("启动窗口改写回环不一致: %r" % got)
    return out


def rename_references(blob, window_ids, renames):
    """Keep both lists linked to their original window IDs during a window rename."""
    startup, end = _read_windows(blob, PREFIX_SIZE, "启动窗口")
    memory, _ = _read_windows(blob, end, "内存窗口")
    out = blob
    for name, wid, start, stop in reversed(startup + memory):
        if name in renames and window_ids.get(name) == wid:
            out = out[:start] + _encode_text(renames[name]) + out[stop:]
    return out
