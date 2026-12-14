"""通用 CAniVisible 读写（2026-11-22，336 样本实测背书）。

与 可见动画归档.py 的区别：
- 旧工厂只支持 SUPPORTED_TYPES 的 4 类 + 动画数组 count<=1；
- 本模块支持所有「通用 common prefix + 动画数组」控件，且动画数组可含多个块
  （如 [CAniOutput, CAniVisible] 共存，336 实战样本实测存在 5 例）。

336 样本扫描结果（9 个工程中 8 个为 3.3.6.6354）：
  CAniVisible 出现在 0x5008标签 / 0x5005圆角矩形 / 0x5009位图 / 0x503a组(子控件)。
  块结构与 可见动画归档.VisibleObject 完全一致：
    CLASS_HEADER + float32 + CString(表达式) + u32(mode)
  mode 0=非零可见，1=非零不可见。

动画块通用解析复用 原生界面样式.animation(r)，它返回 (detail, raw)，
我们只用 detail.class_name/expression/mode 定位块，字节边界用 r.pos 精确记录。
变长写回由上层 native_tool 走 ACE SQL UPDATE（本模块只产出新 payload）。
"""
from __future__ import annotations

import copy
import struct

from mcs_window_archive import Reader, write_count, FormatError
from 原生界面样式 import animation
from 可见动画归档 import VisibleObject, CLASS_HEADER

# 支持「通用 common prefix + 动画数组」的控件（336 实测 + 结构同源推断）
# 0x5002直线/0x5004矩形/0x5005圆角矩形/0x5006椭圆/0x5008标签/0x5009位图/
# 0x5025输入框/0x5031百分比填充/0x503a组/0x503c组合框/0x503d外挂。
# 2026-11-22 实证：0x5031/0x503c 的 common-prefix + 动画数组同构（count 位置与
# 后续 base_word 布局一致，336 样本逐字节核对），纳入以支持「常驻可见度」。
# 动画类 0x5028/0x502a 不是此结构，禁止纳入。
SUPPORTED_TYPES = (0x5002, 0x5004, 0x5005, 0x5006, 0x5008, 0x5009, 0x5025,
                   0x5031, 0x503a, 0x503c, 0x503d)


def _anim_region(record):
    """解析通用前缀并返回 (count_start, count_end, [(detail, block_start, block_end), ...])。"""
    if record.type_id not in SUPPORTED_TYPES:
        raise FormatError(f"control {record.type_id:#x} not supported by generic visibility")
    r = Reader(record.payload)
    r.take(4); style = r.u32(); r.u32()
    if style & 0x100:
        r.take(8); r.cstring()
    r.take(16); r.take(18); r.take(14)      # rect + pen + brush
    cs = r.pos
    n = r.count()
    ce = r.pos
    if n > 1000:
        raise FormatError("animation count too large")
    blocks = []
    for _ in range(n):
        bs = r.pos
        detail, _raw = animation(r)
        blocks.append((detail, bs, r.pos))
    return cs, ce, n, blocks


def read_visibility(record):
    """读可见度：返回 {expression, mode, count, nonzero_visible} 或 None（无可见块）。"""
    _cs, _ce, n, blocks = _anim_region(record)
    vis = [d for d, _bs, _be in blocks if d.get("class_name") == "CAniVisible"]
    if not vis:
        return None
    d = vis[0]
    mode = d.get("mode")
    return {"expression": d.get("expression"), "mode": mode,
            "count": n, "nonzero_visible": (mode == 0)}


def set_visibility(record, expression, mode=0):
    """设置可见度（存在则替换表达式/mode，不存在则追加），返回新 record。

    - expression 非空字符串；mode 0=非零可见 / 1=非零不可见。
    - 保持其它动画块（CAniOutput 等）字节原样。
    - 追加时把动画数组之后的 base_word bit0 置 1（native 属性页 Apply 行为，
      与 可见动画归档.添加可见条件 一致）。
    """
    if not isinstance(expression, str) or not expression.strip() or "\0" in expression:
        raise ValueError("visibility expression must be nonempty native source")
    if mode not in (0, 1):
        raise ValueError("visibility mode must be 0 or 1")
    cs, ce, n, blocks = _anim_region(record)
    payload = record.payload
    newblock = VisibleObject.new(expression).to_bytes()
    newblock = newblock[:-4] + struct.pack("<I", mode)

    vis = [(d, bs, be) for d, bs, be in blocks if d.get("class_name") == "CAniVisible"]
    if vis:
        # 替换第一个可见块，删除其它重复可见块，其它动画块原样保留
        rebuilt = b""
        inserted = False
        for d, bs, be in blocks:
            if d.get("class_name") == "CAniVisible":
                if not inserted:
                    rebuilt += newblock
                    inserted = True
            else:
                rebuilt += payload[bs:be]
        new_count = n - (len(vis) - 1)
        tail = payload[blocks[-1][2]:]
    else:
        # 追加到动画数组末尾
        rebuilt = b""
        for d, bs, be in blocks:
            rebuilt += payload[bs:be]
        rebuilt += newblock
        new_count = n + 1
        tail = payload[blocks[-1][2]:] if blocks else payload[ce:]

    result = copy.deepcopy(record)
    new_payload = bytearray(payload[:cs] + write_count(new_count) + rebuilt + tail)
    # 追加可见块（从无到有）时置位 base_word bit0
    if not vis:
        base_pos = cs + len(write_count(new_count)) + len(rebuilt)
        if base_pos + 2 <= len(new_payload):
            bw = struct.unpack_from("<H", new_payload, base_pos)[0]
            struct.pack_into("<H", new_payload, base_pos, bw | 1)
    result.payload = bytes(new_payload)
    return result


def remove_visibility(record):
    """剥除可见度块（保留其它动画块），返回新 record。无可见块时原样返回。"""
    cs, ce, n, blocks = _anim_region(record)
    payload = record.payload
    vis = [(d, bs, be) for d, bs, be in blocks if d.get("class_name") == "CAniVisible"]
    if not vis:
        return copy.deepcopy(record)
    rebuilt = b""
    for d, bs, be in blocks:
        if d.get("class_name") == "CAniVisible":
            continue
        rebuilt += payload[bs:be]
    new_count = n - len(vis)
    result = copy.deepcopy(record)
    new_payload = bytearray(payload[:cs] + write_count(new_count) + rebuilt + payload[blocks[-1][2]:])
    # 剥除最后一个可见块后动画数组清空 → 清掉 base_word bit0，恢复「无动画」原状。
    # 否则取消可见度会留下 bit0=1 的脏字节（长度相同但内容不同，MCGS 属性页会误判有动画）。
    if new_count == 0 and base_pos_ok(new_payload, cs + len(write_count(new_count))):
        pos = cs + len(write_count(new_count))
        bw = struct.unpack_from("<H", new_payload, pos)[0]
        struct.pack_into("<H", new_payload, pos, bw & ~1)
    result.payload = bytes(new_payload)
    return result


def base_pos_ok(payload, pos):
    """置位/清位目标必须在 payload 内且为 2 字节可读。"""
    return pos + 2 <= len(payload)
