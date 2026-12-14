"""组合框 0x503c 安全属性读写（按 McgsPro 原生构件记录核验）。

content 尾部布局（相对 content 长度 L）：
    [使能表达式 CString: ff fe ff <len u8> <UTF-16LE>]  ← 变长，len=0 时占 4 字节
    when: u8 @ L-10   0=表达式为0时失效 / 1=表达式非0时失效
    style: u8 @ L-9   0=构件不可见 / 1=变灰不可用 / 2=加禁用图标
    @ L-8..L-5: 00 00 00 00
    @ L-4..L-1: u32 行高（实测 50）

16 个样本控件实证：前 6 个表达式为空（ff fe ff 00），
控件8-13='数值'，14-15='数值 = 2'，16='字符串 = "你好"'，17='字符串 = ""'；
when/style 覆盖 0/1 × 0/1/2 六种组合。

变长写回由上层 native_tool 走 ACE SQL UPDATE；本模块只产出新 payload。
"""
from __future__ import annotations
import copy
import struct

from mcs_window_archive import FormatError

MARK = b"\xff\xfe\xff"


def _parse(content: bytes):
    """返回 (expr_start, expr_end, expression, when, style) 或抛 FormatError。"""
    L = len(content)
    if L < 20:
        raise FormatError("组合框 content 过短")
    when, style = content[L - 10], content[L - 9]
    if when not in (0, 1) or style not in (0, 1, 2):
        raise FormatError(f"组合框安全属性字节非法: when={when} style={style}")
    if content[L - 8:L - 4] != b"\x00\x00\x00\x00":
        raise FormatError("组合框安全属性保留字节不是 0")
    row = struct.unpack_from("<I", content, L - 4)[0]
    if not 1 <= row <= 400:
        raise FormatError(f"组合框行高异常: {row}")
    # 表达式串紧邻 when 之前：从 L-10 往前找合法的 ff fe ff <n> <2n>
    for n in range(0, 100):
        start = L - 10 - 4 - 2 * n
        if start < 0:
            break
        if content[start:start + 3] == MARK and content[start + 3] == n:
            expr = content[start + 4:start + 4 + 2 * n].decode("utf-16le")
            return start, L - 10, expr, when, style
    raise FormatError("组合框使能表达式 CString 锚点不匹配")


def read(record):
    """返回 {expression, when, style}；解析失败抛 FormatError。"""
    from control_patch import CommonEnvelope
    cm = CommonEnvelope.parse(record)
    if record.type_id != 0x503c:
        raise FormatError("不是组合框 0x503c")
    _s, _e, expr, when, style = _parse(cm.content)
    return {"expression": expr, "when": when, "style": style}


def set_security(record, expression=None, when=None, style=None):
    """设置使能表达式/条件/失效样式，返回新 record（长度可变化）。"""
    from control_patch import CommonEnvelope
    if record.type_id != 0x503c:
        raise FormatError("不是组合框 0x503c")
    cm = CommonEnvelope.parse(record)
    start, end, expr, w, s = _parse(cm.content)
    if when is not None:
        if when not in (0, 1):
            raise ValueError("组合框条件只能是 0/1")
        w = when
    if style is not None:
        if style not in (0, 1, 2):
            raise ValueError("组合框失效样式只能是 0/1/2")
        s = style
    if expression is not None:
        if "\0" in expression:
            raise ValueError("表达式不能含 NUL")
        expr = expression
    newstr = MARK + bytes([len(expr)]) + expr.encode("utf-16le")
    if len(expr) > 99:
        raise ValueError("组合框使能表达式过长")
    # 严格断言：只替换表达式串 + when/style，其余字节原样（含图片区）
    tail = cm.content[end:]
    tail = bytearray(tail)
    tail[0], tail[1] = w, s
    new_content = cm.content[:start] + newstr + bytes(tail)
    out = CommonEnvelope(cm.record, cm.prefix, cm.rect_offset, cm.pen_offset,
                         cm.brush_offset, cm.animation_start, cm.animation_end,
                         cm.animations, cm.name, cm.metadata, new_content).to_record()
    if CommonEnvelope.parse(out).to_record().payload != out.payload:
        raise FormatError("组合框安全属性写回 roundtrip 不一致")
    return out
