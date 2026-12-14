# -*- coding: utf-8 -*-
"""动画类（0x5028 动画按钮 / 0x502a 动画显示）的「安全属性 / 可见度」读写通道。

2026-11-22 实证（原生可见度与安全属性记录）：

  0x5028 动画按钮：`MultiState.tail` → `MultiButtonTail`
      rest = 40B 固定头 + **CString 安全属性(使能表达式)** + u32取反 + u32失效样式 + 2B保留
      （空串 = 未设置；实测 54B 空 / 58B "数值" / 90B 长表达式，尾恒 10B）

  0x502a 动画显示：`MultiState.tail`
      tail = u32(0) + CString_a + 16B + **CString 可见度表达式** + 4B
      （实测 32B 双空串 / 38B 第二个串="数值1"，16B 与 4B 固定）

这两个字段**不在 common 动画数组里**（399 个工程 / 10248 个动画类控件，animations 全为空），
所以 `可见动画通用.py` 覆盖不到，必须走本模块的类专属通道。

用法：
    info = read(record)                       # {'security': '表达式', 'visible': '表达式'}
    new  = write(record, security='数值=1')    # 只改变长的那个串，其余字节原样
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from 原生界面样式 import MultiState, MultiButtonTail  # noqa: E402

MARK = b"\xff\xfe\xff"
BTN_REST_HEAD = 40        # 0x5028: rest 固定头长度
BTN_REST_TAIL = 10        # 0x5028: rest 固定尾长度
DISP_A_OFF = 4            # 0x502a: 第一个 CString 起点
DISP_MID = 16             # 0x502a: 两个 CString 之间的固定段
DISP_TAIL = 4             # 0x502a: 末尾固定段

ANIM_TYPES = (0x5028, 0x502A)


def _read_cs(buf: bytes, pos: int):
    """读 CString（3B 标记 + u8 长度 + len*2 的 UTF-16LE），返回 (文本, 结束位置)。"""
    if buf[pos:pos + 3] != MARK:
        raise ValueError("不是 CString 标记 @%d: %s" % (pos, buf[pos:pos + 8].hex()))
    n = buf[pos + 3]
    end = pos + 4 + n * 2
    if end > len(buf):
        raise ValueError("CString 越界 @%d（len=%d, buf=%d）" % (pos, n, len(buf)))
    return buf[pos + 4:end].decode("utf-16-le"), end


def _write_cs(text: str) -> bytes:
    s = str(text or "")
    raw = s.encode("utf-16-le")
    if len(s) > 255:
        raise ValueError("表达式过长（%d 字符，上限 255）" % len(s))
    return MARK + bytes([len(s)]) + raw


def read(record) -> dict:
    """读动画类的安全属性/可见度表达式（+ 0x502a 的取反/失效样式）。非动画类抛 ValueError。"""
    if record.type_id not in ANIM_TYPES:
        raise ValueError("只支持动画按钮(0x5028)/动画显示(0x502a)")
    m = MultiState.parse(record)
    if record.type_id == 0x5028:
        rest = MultiButtonTail.parse(m.tail).rest
        s, end = _read_cs(rest, BTN_REST_HEAD)
        return {"security": s, "visible": "", "rest_tail": len(rest) - end, "invert": struct.unpack_from("<I", rest, end)[0], "style": struct.unpack_from("<I", rest, end+4)[0]}
    tail = m.tail
    a, a_end = _read_cs(tail, DISP_A_OFF)
    v, v_end = _read_cs(tail, a_end + DISP_MID)
    # 2026-11-22 实证（动画显示原生记录）：tail 开头 u32 = 表达式取反(0/1)，
    # 安全属性 CString 之后的 u32 = 失效样式(0/1/2)。
    return {"security": a, "visible": v,
            "invert": struct.unpack_from("<I", tail, 0)[0],
            "style": struct.unpack_from("<I", tail, a_end)[0],
            "tail_tail": len(tail) - v_end}


def write(record, *, security=None, visible=None, invert=None, style=None):
    """写安全属性/可见度/取反/失效样式。None = 不改。返回新 record。"""
    if record.type_id not in ANIM_TYPES:
        raise ValueError("只支持动画按钮(0x5028)/动画显示(0x502a)")
    if record.type_id == 0x5028:
        if visible is not None:
            raise ValueError("动画按钮没有可见度通道（只有安全属性）")
        if security is None and invert is None and style is None:
            return record
        m = MultiState.parse(record)
        t = MultiButtonTail.parse(m.tail)
        rest = t.rest
        _old, end = _read_cs(rest, BTN_REST_HEAD)
        head, tailb = rest[:BTN_REST_HEAD], rest[end:]
        if len(tailb) != BTN_REST_TAIL:
            raise ValueError("动画按钮 rest 固定尾应为 %d 字节，实际 %d" % (BTN_REST_TAIL, len(tailb)))
        tailbuf=bytearray(tailb)
        if invert is not None:struct.pack_into('<I',tailbuf,0,int(bool(invert)))
        if style is not None:
            if int(style) not in (0,1,2):raise ValueError('失效样式须0/1/2')
            struct.pack_into('<I',tailbuf,4,int(style))
        t.rest = head + _write_cs(_old if security is None else security) + bytes(tailbuf)
        m.tail = t.to_bytes()
        return m.to_record()

    # 0x502a：tail = u32(取反) + CString(安全属性) + 16B(首 u32=失效样式) + CString(可见度) + 4B
    if security is None and visible is None and invert is None and style is None:
        return record
    m = MultiState.parse(record)
    tail = bytearray(m.tail)
    a, a_end = _read_cs(bytes(tail), DISP_A_OFF)
    v, v_end = _read_cs(bytes(tail), a_end + DISP_MID)
    mid = bytes(tail[a_end:a_end + DISP_MID])
    tailb = bytes(tail[v_end:])
    if len(tailb) != DISP_TAIL:
        raise ValueError("动画显示 tail 固定尾应为 %d 字节，实际 %d" % (DISP_TAIL, len(tailb)))
    new_a = a if security is None else str(security)
    new_v = v if visible is None else str(visible)
    inv_val = struct.unpack_from("<I", tail, 0)[0] if invert is None else (1 if invert else 0)
    sty_val = struct.unpack_from("<I", tail, a_end)[0] if style is None else int(style)
    if sty_val not in (0, 1, 2):
        raise ValueError("失效样式只能是 0/1/2（0 构件不可见 / 1 变灰不可用 / 2 加禁用图标）")
    mid_mut = bytearray(mid)
    struct.pack_into("<I", mid_mut, 0, sty_val)
    m.tail = struct.pack("<I", inv_val) + _write_cs(new_a) + bytes(mid_mut) + _write_cs(new_v) + tailb
    return m.to_record()
