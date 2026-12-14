"""外挂构件外观字段读写（公共封套层）。

覆盖构件的颜色 / 开关字段，按 `(type_id, payload 长度)` 分派。
只改目标字节，其余原样保留；读取与写入共用同一张字段表，避免文档与代码脱节。

颜色统一用 `0xRRGGBB` 整数表示，内部按构件格式转换：
- `rgb3`      RGB 正序 3 字节（报警条/报警浏览/配方/组合框文字）
- `colorref`  COLORREF 4 字节 `0x00BBGGRR`（曲线/存盘浏览）
"""
from __future__ import annotations
import struct
from mcs_window_archive import write_cstring   # 组合框使能表达式（宽 cstring，变长）

NONE = None          # 无填充（只动开关）
TRANS = 0x77A470FC   # 透明魔数（COLORREF 形态）


# ---------- 基础读写 ----------
def _u32(p, off):
    return struct.unpack_from("<I", p, off)[0]


def _get_cref(p, off):
    v = _u32(p, off)
    return ((v & 0xFF) << 16) | (((v >> 8) & 0xFF) << 8) | ((v >> 16) & 0xFF)


def _put_cref(buf, off, rgb):
    r, g, b = (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
    struct.pack_into("<I", buf, off, r | (g << 8) | (b << 16))


def _norm(v):
    """接受 0xRRGGBB(int) / '#RRGGBB' / None"""
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip().lstrip("#")
        if len(s) != 6:
            raise ValueError("颜色需为 #RRGGBB")
        return int(s, 16)
    if isinstance(v, int) and 0 <= v <= 0xFFFFFF:
        return v
    raise ValueError("颜色需为 0..0xFFFFFF 或 #RRGGBB")


# ---------- 构件分派 ----------
# 七类构件全部改为结构定位（core / content / base 序列 / 封套），
# 不再使用「长度白名单 + payload 绝对偏移」静态表。
# 未命中任何解析器一律拒绝，绝不按长度范围猜。

# ---------- 外挂构件：core 相对偏移 ----------
# PluginControl 解析出 core（path 之后的长度块），core 内部偏移与控件名、path 长度无关。
# 换算：core_off = 旧 payload 绝对偏移 - core_start（旧样本 362-160=0xCA / 715-497=0xDA）。
# 颜色统一按 COLORREF（0x00BBGGRR）存。
_CORE_TABLES = {
    "alarm_bar": {          # AlarmScrollBar.ui
        "fill": (0x14, 0x77),      # 旧 +0xDE / 开关 +0x141
        "text": (0x18, None),      # 旧 +0xE2
        "border": (147, 150, "rgb3"),  # 边线 RGB 正序 3B @147 + 开关 @150（0xff=有/0=无）
    },
    "alarm_table": {        # AlarmTableView.ui
        "odd": (0x9E, 0x150),      # 旧 +0x178 / +0x22A
        "title_bg": (0xA2, 0x154), # 旧 +0x17C / +0x22E
        "even": (0x170, 0x180),    # 旧 +0x24A / +0x25A
        "grid": (0x17C, 0x18C),    # 网格线 COLORREF @0x17C + 开关 @0x18C
    },
}


def core_view(payload):
    """返回 (PluginControl, core)；解析失败返回 None。"""
    try:
        from mcs_window_archive import ControlRecord, write_count
        from mcs_plugin_controls import PluginControl
        rec = ControlRecord(0x503D, payload, write_count(len(payload)), 0)
        pc = PluginControl.parse(rec)
        return pc, pc.core
    except Exception:
        return None


def _core_kind(path):
    from pathlib import PureWindowsPath
    from mcs_plugin_controls import PLUGIN_TYPES
    module, _, descriptor = path.partition("#")
    kind = PLUGIN_TYPES.get((PureWindowsPath(module).name.casefold(), descriptor))
    return {"alarm_bar": "alarm_bar", "alarm_browser": "alarm_table"}.get(kind)


def _core_shift(kind, core):
    """报警条/报警浏览 core 在 0x24 处有「绑定变量名」变长字符串，其后字段整体平移。

    - 报警条：flag u8 @0x24 + len u32 @0x25 + UTF-8 @0x29
    - 报警浏览：len u32 @0x24 + UTF-8 @0x28
    返回平移量（其他构件为 0）。
    """
    if kind == "alarm_bar" and len(core) >= 0x29:
        ln = struct.unpack_from("<I", core, 0x25)[0]
        if 0 <= ln <= 500 and 0x29 + ln <= len(core):
            return ln
    elif kind == "alarm_table" and len(core) >= 0x28:
        ln = struct.unpack_from("<I", core, 0x24)[0]
        if 0 <= ln <= 500 and 0x28 + ln <= len(core):
            return ln
    return 0


def _sh(off, shift):
    """字符串之后的字段偏移要加平移量；0x24 之前（fill/text 颜色）不动。"""
    return off + shift if (off is not None and off > 0x24) else off


def _core_fields(kind, core):
    out = {}
    shift = _core_shift(kind, core)
    for name, spec in _CORE_TABLES[kind].items():
        off, sw = _sh(spec[0], shift), _sh(spec[1], shift)
        rgb3 = len(spec) > 2 and spec[2] == "rgb3"
        swv = core[sw] if sw is not None else None
        if sw is not None and swv > 1 and not rgb3:  # 非 rgb3 的开关只可能是 0/1，其他值说明布局已变
            swv = None
        if rgb3:
            out[name] = None if swv == 0 else ((core[off] << 16) | (core[off + 1] << 8) | core[off + 2])
        else:
            out[name] = None if swv == 0 else _get_cref(core, off)
        if sw is not None:
            out[name + "_switch"] = swv
    return out


def _core_patch(kind, core, changes):
    buf = bytearray(core)
    shift = _core_shift(kind, core)
    for name, raw in changes.items():
        if name not in _CORE_TABLES[kind]:
            raise ValueError(f"{kind} 不支持字段: {name}")
        spec = _CORE_TABLES[kind][name]
        off, sw = _sh(spec[0], shift), _sh(spec[1], shift)
        rgb3 = len(spec) > 2 and spec[2] == "rgb3"
        rgb = _norm(raw)
        if rgb is None:
            if sw is not None:
                buf[sw] = 0x00
        elif rgb3:
            buf[off] = (rgb >> 16) & 0xFF
            buf[off + 1] = (rgb >> 8) & 0xFF
            buf[off + 2] = rgb & 0xFF
            if sw is not None:
                buf[sw] = 0xFF
        else:
            _put_cref(buf, off, rgb)
            if sw is not None:
                buf[sw] = 0x01
    return bytes(buf)


# ---------- 原生构件：content 相对偏移 ----------
# CommonEnvelope 解析出 content（prefix + name + metadata 之后），
# 所以 content 内偏移与控件名长度无关。
# 存盘浏览(0x5033) 列定义是变长字符串（列名/变量名），字段偏移随列数漂移，
# 故用「数据标记 0x60626e」锚点动态定位颜色字段（708/1014/1006 布局均验证）。
_SAVE_MARK = b"\x60\x62\x6e"   # 0x60626e 数据标记（title_fg 之后固定值）
_SAVE_REL = {
    "title_bg": (-12, -8),
    "title_fg": (-4, None),
    "odd": (16, 20),
    "data_fg": (24, None),
    "grid": (28, 32),      # 颜色 + 开关（0=不画网格线，写 TRANS 会被渲染成黑色）
    "even": (92, 96),
}


def content_view(payload, type_id):
    """返回 CommonEnvelope 或 None。"""
    try:
        from mcs_window_archive import ControlRecord, write_count
        from 原生界面样式 import CommonEnvelope
        rec = ControlRecord(type_id, payload, write_count(len(payload)), 0)
        return CommonEnvelope.parse(rec)
    except Exception:
        return None


def _content_kind(type_id):
    return "save_browse" if type_id == 0x5033 else None


def _content_table(kind, content):
    if kind == "save_browse":
        i = content.find(_SAVE_MARK)
        if i < 0:
            return None
        return {name: (i + dc, (i + ds if ds is not None else None))
                for name, (dc, ds) in _SAVE_REL.items()}
    return None


def _content_fields(table, content):
    out = {}
    for name, (off, sw) in table.items():
        if off + 4 > len(content):
            continue
        swv = content[sw] if sw is not None else None
        if sw is not None and swv > 1:
            swv = None
        is_trans = _u32(content, off) == TRANS
        out[name] = None if (swv == 0 or is_trans) else _get_cref(content, off)
        if sw is not None:
            out[name + "_switch"] = swv
    return out


def _content_patch(kind, table, content, changes):
    buf = bytearray(content)
    for name, raw in changes.items():
        if name not in table:
            raise ValueError(f"{kind} 不支持字段: {name}")
        off, sw = table[name]
        rgb = _norm(raw)
        if rgb is None:
            struct.pack_into("<I", buf, off, TRANS)
            if sw is not None:
                buf[sw] = 0x00
        else:
            _put_cref(buf, off, rgb)
            if sw is not None:
                buf[sw] = 0x01
    return bytes(buf)


# ---------- 曲线：封套色 + content 内标志 ----------
# 边线色/背景色在公共封套的 pen/brush 里。
# ⚠️ 实时曲线(0x502d)与历史曲线(0x502e)的 content 结构不同：
#   实时曲线：曲线描述符组之后有 1 个 u32「渲染枚举」，**背景透明与不显示网格是同一位枚举的两个 bit**
#             （bit1=背景透明、bit0=不显示网格），偏移随曲线条数变化 → 动态定位 `_rt_grid_offset()`。
#   历史曲线：`flags3` 三个 u32 独立（[0]=不显示网格、[1]=透明），动态定位 `_hist_flags_offset()`。
# ⚠️ 实时曲线 content+0x5C 实测是 **float（Y 轴上限，常见 100.0 = 0x42C80000）**，不是任何标志位。
CURVE_FLAGS_REL = {}   # 两条曲线的标志都已改为动态定位，不再使用固定偏移表


def _hist_pen_widths(content):
    """历史曲线：解析 4 个默认画笔线宽（16B 描述符 +0，值域 1~6）。"""
    if len(content) < 6:
        return None
    n = struct.unpack_from("<H", content, 0)[0]
    off = 2
    for _ in range(n):
        if content[off:off + 3] != b"\xff\xfe\xff":
            return None
        off += 4 + 2 * content[off + 3]
        if off > len(content):
            return None
    widths = []
    for _ in range(4):
        if off + 4 > len(content):
            break
        widths.append(_u32(content, off))
        off += 16
    return widths or None


def _hist_bg_offset(content):
    """历史曲线：动态定位背景色字段（COLORREF u32，0xFFFFFFFF=默认黑）。

    结构：u16 字符串数 n → n 个 UTF-16 字符串（变量名）→ 4×16B 画笔 →
          1 字符串（画笔组名）→ 4×u32 网格间距 → 3×u32 → 1 字符串（X轴标注）→ 背景色 u32。
    """
    if len(content) < 6:
        return None
    n = struct.unpack_from("<H", content, 0)[0]
    off = 2
    for _ in range(n):  # n 个变量名字符串
        if content[off:off + 3] != b"\xff\xfe\xff":
            return None
        off += 4 + 2 * content[off + 3]
        if off > len(content):
            return None
    off += 4 * 16          # 4 个画笔
    if content[off:off + 3] != b"\xff\xfe\xff":  # 1 个画笔组名字符串
        return None
    off += 4 + 2 * content[off + 3]
    off += 4 * 4 + 4 * 3   # 网格间距 4×u32 + 3×u32
    if content[off:off + 3] != b"\xff\xfe\xff":  # 1 个 X轴标注字符串
        return None
    off += 4 + 2 * content[off + 3]
    if off + 4 > len(content):
        return None
    return off


def _hist_flags_offset(content):
    """历史曲线：动态定位 flags3（3×u32，flags3[0]=不显示网格 0/1）偏移。

    结构同 _hist_bg_offset，但返回 3×u32 的起点（网格间距之后）。
    """
    if len(content) < 6:
        return None
    n = struct.unpack_from("<H", content, 0)[0]
    off = 2
    for _ in range(n):  # n 个变量名字符串
        if content[off:off + 3] != b"\xff\xfe\xff":
            return None
        off += 4 + 2 * content[off + 3]
        if off > len(content):
            return None
    off += 4 * 16          # 4 个画笔
    if content[off:off + 3] != b"\xff\xfe\xff":  # 1 个画笔组名字符串
        return None
    off += 4 + 2 * content[off + 3]
    off += 4 * 4           # 网格间距 4×u32
    if off + 4 > len(content):
        return None
    return off             # flags3 起点


def _rt_grid_offset(content):
    """实时曲线：**背景/网格渲染枚举**字段偏移（content 相对，动态定位）。

    结构：content 开头是 n 个「曲线描述符」，每组 5×u32（第2个恒 6、第3/4 恒 1、第5 恒 0），
    紧接其后 1 个 u32 就是渲染枚举：
        bit1 (0x2) = 背景透明
        bit0 (0x1) = **不显示网格**（1=不显示 / 0=显示）
    实测组合（窗口0 四条曲线，content 长度 1062/1130 两种布局）：
        `0` = 实色背景 + 显示网格（新建默认，brush 为实色）
        `1` = 实色背景 + 不显示网格
        `2` = 透明背景 + 显示网格
        `3` = 透明背景 + 不显示网格
    4 条曲线时该字段固定在 content+0x50（4×20B）。曲线条数不同则偏移随之变化，故按组数动态推算。
    定位失败返回 None（调用方 fail-closed）。
    """
    off = 0
    groups = 0
    while off + 20 <= len(content):
        v = struct.unpack_from("<5I", content, off)
        if v[1] == 6 and v[2] == 1 and v[3] == 1 and v[4] == 0:
            off += 20
            groups += 1
        else:
            break
    if groups == 0 or off + 4 > len(content):
        return None
    return off


def _rt_pen_widths(content):
    """实时曲线：每条画笔线宽（u32，值域 1~6）。

    有名画笔（绑定变量）= 变量名结束 + 39；空名画笔 = 变量名结束 + 8。
    返回 [(线宽偏移, 线宽值)]，偏移相对 content。
    """
    out = []
    off = 0
    limit = len(content) - 60
    while off < limit:
        if content[off:off + 3] != b"\xff\xfe\xff":
            off += 1
            continue
        n = content[off + 3]
        noff = off + 4 + 2 * n
        if noff + 43 <= len(content):
            w = _u32(content, noff + (39 if n > 0 else 8))
            if 1 <= w <= 6:
                out.append((noff + (39 if n > 0 else 8), w))
        off = noff
    return out or None


def _curve_fields(ce, type_id):
    p = ce.prefix
    out = {
        "pen_color": _get_cref(p, ce.pen_offset + 14),
        "bg": _get_cref(p, ce.brush_offset + 6),
    }
    for name, off in CURVE_FLAGS_REL.get(type_id, {}).items():
        if off < len(ce.content):
            out[name] = ce.content[off]
    if type_id == 0x502E:
        w = _hist_pen_widths(ce.content)
        if w is not None:
            out["pen_widths"] = w
        fo = _hist_flags_offset(ce.content)
        if fo is not None:
            out["no_grid"] = ce.content[fo]
    elif type_id == 0x502D:
        w = _rt_pen_widths(ce.content)
        if w is not None:
            out["pen_widths"] = [v for _, v in w]
        go = _rt_grid_offset(ce.content)
        if go is not None:
            v = ce.content[go]
            out["bg_mode"] = v
            out["transparent"] = 1 if v & 0x2 else 0
            out["no_grid"] = 1 if v & 0x1 else 0
    return out


def _curve_patch(ce, type_id, changes):
    prefix = bytearray(ce.prefix)
    content = bytearray(ce.content)
    flags = CURVE_FLAGS_REL.get(type_id, {})
    for name, raw in changes.items():
        if name == "pen_color":
            rgb = _norm(raw)
            if rgb is None:
                raise ValueError("曲线边线色不能为无填充")
            _put_cref(prefix, ce.pen_offset + 14, rgb)
            continue
        if name == "pen_width":  # 边线宽（pen wx/wy，边框线宽）
            if type(raw) is not int or not 1 <= raw <= 6:
                raise ValueError("pen_width 需为 1..6 的整数")
            struct.pack_into("<I", prefix, ce.pen_offset + 6, raw)
            struct.pack_into("<I", prefix, ce.pen_offset + 10, raw)
            continue
        if name == "bg":
            rgb = _norm(raw)
            if type_id == 0x502E:
                # 历史曲线（含绑组对象）：背景透明 = brush 写透明魔数 + flags3[1]=1（透明曲线位）
                fo = _hist_flags_offset(content)
                if rgb is None:
                    struct.pack_into("<I", prefix, ce.brush_offset + 6, TRANS)
                    if fo is not None:
                        struct.pack_into("<I", content, fo + 4, 1)   # flags3[1] = 透明曲线
                else:
                    _put_cref(prefix, ce.brush_offset + 6, rgb)
                    if fo is not None:
                        struct.pack_into("<I", content, fo + 4, 0)
                continue
            go = _rt_grid_offset(content)
            if rgb is None:
                struct.pack_into("<I", prefix, ce.brush_offset + 6, TRANS)
                if go is not None:                     # 只置「背景透明」位，**不动网格位**
                    content[go] = content[go] | 0x2
                continue
            _put_cref(prefix, ce.brush_offset + 6, rgb)
            if go is not None:                         # 只清透明位，保留网格位
                content[go] = content[go] & 0xFD
            continue
        if name == "pen_widths" and type_id == 0x502E:
            if not isinstance(raw, (list, tuple)) or len(raw) != 4:
                raise ValueError("pen_widths 需为长度 4 的线宽列表（1..6）")
            n = struct.unpack_from("<H", content, 0)[0]
            off = 2
            for _ in range(n):
                off += 4 + 2 * content[off + 3]
            for i, w in enumerate(raw):
                if type(w) is not int or not 1 <= w <= 6:
                    raise ValueError("线宽需为 1..6 的整数")
                struct.pack_into("<I", content, off + i * 16, w)
            continue
        if name == "pen_widths" and type_id == 0x502D:
            locs = _rt_pen_widths(content)
            if locs is None:
                raise ValueError("实时曲线画笔线宽解析失败")
            if not isinstance(raw, (list, tuple)) or len(raw) != len(locs):
                raise ValueError(f"pen_widths 需为长度 {len(locs)} 的线宽列表")
            for (off, _), w in zip(locs, raw):
                if type(w) is not int or not 1 <= w <= 6:
                    raise ValueError("线宽需为 1..6 的整数")
                struct.pack_into("<I", content, off, w)
            continue
        if name == "no_grid" and type_id == 0x502E:
            off = _hist_flags_offset(content)
            if off is None:
                raise ValueError("历史曲线网格开关定位失败")
            content[off] = 0x01 if raw else 0x00   # flags3[0] = 不显示网格
            continue
        if name == "no_grid" and type_id == 0x502D:
            go = _rt_grid_offset(content)
            if go is None:
                raise ValueError("实时曲线渲染枚举定位失败，无法设置 no_grid")
            # bit0 = 不显示网格；只改这一位，保留 bit1（背景透明）
            content[go] = (content[go] | 0x1) if raw else (content[go] & 0xFE)
            continue
        if name == "bg_mode" and type_id == 0x502D:
            # 底层直写渲染枚举（高级用法）：bit1=背景透明、bit0=不显示网格
            # 一般应改用 `bg`（None/颜色）与 `no_grid`（true/false），二者正交且不会互相覆盖
            if type(raw) is not int or not 0 <= raw <= 3:
                raise ValueError("bg_mode 需为 0..3（bit1=背景透明、bit0=不显示网格）")
            go = _rt_grid_offset(content)
            if go is None:
                raise ValueError("实时曲线渲染枚举定位失败，无法设置 bg_mode")
            content[go] = raw
            continue
        if name not in flags:
            raise ValueError(f"曲线不支持字段: {name}")
        off = flags[name]
        if isinstance(raw, bool):
            content[off] = 0x01 if raw else 0x00
        elif type(raw) is int and 0 <= raw <= 0xFF:
            content[off] = raw
        else:
            raise ValueError(f"{name} 需为 bool 或 0..255")
    ce.prefix = bytes(prefix)
    ce.content = bytes(content)
    return ce.to_record().payload


# ---------- 组合框：锚点定位 ----------
# content 里选项列表和图名字符串都是变长的，固定偏移必失效。
# 实测锚点（CMB 工程 6 样本验证）：
#   首个 `fc 70 a4`（透明色 0x77A470FC 的前 3 字节）之后 +5 = 文本色 3 字节；
#   第二个 `fc 70 a4` 之后 +4 = 行高（u32）。
COMBO_MARK = b"\xfc\x70\xa4"


def combo_base(content):
    """跳过选项列表（u16 count + count×(ff fe ff + u8 len + UTF-16)），返回结束位置。"""
    if len(content) < 8:
        return None
    n = struct.unpack_from("<H", content, 0)[0]
    if not 1 <= n <= 500:
        return None
    off = 2
    for _ in range(n):
        if content[off:off + 3] != b"\xff\xfe\xff":
            return None
        off += 4 + 2 * content[off + 3]
        if off > len(content):
            return None
    return off


def combo_anchors(content):
    out = {}
    # 路线一：按结构顺序走（覆盖没有透明色的变体）
    off = combo_base(content)
    base = off
    if off is not None:
        ok = True
        for _ in range(2):                      # 两个字符串
            if content[off:off + 3] != b"\xff\xfe\xff":
                ok = False
                break
            off += 4 + 2 * content[off + 3]
        if ok:
            off += 8                            # 两个 u32
            if content[off:off + 3] == b"\xff\xfe\xff":   # 图名字符串
                nm_len = 4 + 2 * content[off + 3]
                off += nm_len + 12              # 之后三个 u32 = 文本色
                if off + 4 <= len(content):
                    out["text"] = off
                # 行高 = base + 0x5A + (图名字符串长度 - 4)，实测 30/25/35 三个样本
                row = base + 0x5A + (nm_len - 4)
                if row + 4 <= len(content):
                    out["row_height"] = row
                # 偶行色 = row_height + 0x2a（RGB3 + 标志字节）；该偏移不可靠，仅作回退，实测会漂
                even = row + 0x2a
                if even + 4 <= len(content):
                    out["even"] = even
                # 图名串之后的结构（name_end = 图名结束位置）：
                #   +0 图片ID(u32, FFFFFFFF=无图)  +4 图片开关(u32 0/1)
                #   +8 列表背景色(RGB3 + 标志字节, 标志1=有填充)  +12 文本色(RGB3)
                name_end = off - 12
                if name_end + 16 <= len(content):
                    out["image_id"] = name_end
                    out["image"] = name_end + 4
                    out["bg"] = name_end + 8
    # 路线二：透明色锚点（兜底补文本色）
    hits, st, limit = [], 0, min(len(content), 0x240)
    while True:
        k = content.find(COMBO_MARK, st, limit)
        if k < 0:
            break
        hits.append(k)
        st = k + 1
    if "text" not in out and hits and hits[0] + 7 <= len(content):
        out["text"] = hits[0] + 4
    return out or None


def _combo_fields(content, anchors):
    out = {}
    # text / bg / image 统一走 E 反推（对绑定变量数免疫），失败才回退结构化遍历的 anchors
    offs = combo_field_offsets(content, anchors)
    off = offs.get("text")
    if off is not None and off + 3 <= len(content):
        # 组合框文本色是 RGB 正序 3 字节（区别于配方/存盘浏览的 COLORREF 4 字节）
        out["text"] = (content[off] << 16) | (content[off + 1] << 8) | content[off + 2]
    area = combo_image_area(content)
    if area is not None:
        # 行高 / 偶行背景都以 E 为准（anchors 的 base+0x5A 公式与 row+0x2a 会漂移）
        out["row_height"] = area["row_height"]
        E = area["font_end"]
        out["even"] = None if content[E + 4] == 0 else \
            (content[E + 1] << 16) | (content[E + 2] << 8) | content[E + 3]
    elif anchors.get("row_height") is not None:
        out["row_height"] = _u32(content, anchors["row_height"])
    off = offs.get("bg")
    if off is not None and off + 4 <= len(content):
        # 奇行背景 = RGB3 + 标志字节（标志 0=无填充）
        out["bg"] = None if content[off + 3] == 0 else \
            (content[off] << 16) | (content[off + 1] << 8) | content[off + 2]
    off = offs.get("image")
    if off is not None and off + 4 <= len(content):
        out["image"] = _u32(content, off)
    return out


COMBO_FONT = b"\xff\xfe\xff\x02\x8b\x5b\x53\x4f"  # 「宋体」串（2 码元，UTF-16LE）


def combo_image_area(content):
    """动态定位组合框「背景图」区（偏移相对 content）。

    多组样本交叉验证（绑定变量 / 未绑定各一组，覆盖「都不勾 / 勾显示栏 / 勾下拉栏 / 都勾」
    四态，字节两两一致）：

        E = 最后一个「宋体」串 `fffeff02 8b5b534f` 的结束位置（rfind 定位，
            与前面的绑定变量数、下拉选项数、控件名长度完全无关）
        E+0       01
        E+1..3    偶行背景颜色 RGB3
        E+4       偶行背景开关（0=无填充 / 1=有填充）
        E+5..8    u32 行高（22 / 30）
        E+9       u8  显示栏背景图勾选（0/1）
        E+10      u8  下拉栏背景图勾选（0/1）
        E+11      图片区 = 按勾选顺序（先显示栏、后下拉栏）的容器 + 尾部 4 字节 `00000000`

    容器有两种形态（同一位置按 mode 区分长度）：

        mode=2（已选真实图）：`02 00 00 00` + u32 宽 + u32 高 + u32 字节长 + PNG 数据
                              共 16 + 字节长；宽/高取 PNG IHDR 原图尺寸
        mode=3（勾选但未选图）：`03 00 00 00` + u32 0 + u32 0，共 12 字节（无 size 字段）

    勾选数与容器数相等（都不勾 = 0 个容器，只剩尾部 4 字节）。真实图（mode=2，含双图）
    与空占位（mode=3）两种形态均已逐字节验证。
    """
    i = content.rfind(COMBO_FONT)
    if i < 0:
        return None
    E = i + len(COMBO_FONT)
    if E + 15 > len(content):
        return None
    if content[E] != 0x01:
        return None
    # E+4 是偶行背景开关（0=无填充/1=有填充），不参与门控，别当强校验
    row = _u32(content, E + 5)
    if not 1 <= row <= 400:
        return None
    show, drop = content[E + 9], content[E + 10]
    if show not in (0, 1) or drop not in (0, 1):
        return None
    pos = E + 11
    images = []
    for _ in range(show + drop):
        if pos + 12 > len(content):
            return None
        mode = _u32(content, pos)
        if mode == 3:
            if struct.unpack_from("<2I", content, pos + 4) != (0, 0):
                return None
            images.append(bytes(content[pos:pos + 12]))
            pos += 12
        elif mode == 2:
            if pos + 16 > len(content):
                return None
            size = _u32(content, pos + 12)
            if size <= 0 or pos + 16 + size > len(content):
                return None
            images.append(bytes(content[pos:pos + 16 + size]))
            pos += 16 + size
        else:
            return None
    if pos + 4 > len(content):
        return None
    if _u32(content, pos) != 0:
        return None
    pos += 4
    return {"font_end": E, "row_height": row, "show": show, "drop": drop,
            "start": E + 9, "end": pos, "images": images}


COMBO_EMPTY_IMAGE = b"\x03\x00\x00\x00" + b"\x00\x00\x00\x00" * 2  # mode=3 勾选但未选图

# 「最后一个宋体串结束 E」到「name_end（图片ID 起始）」的固定距离，按宋体串数量分档。
# 实测：1 串 → 65、2 串 → 105（多组样本交叉验证）。
COMBO_NAME_END_GAP = {1: 65, 2: 105}


def _combo_song_count(content):
    n, st = 0, 0
    while True:
        i = content.find(COMBO_FONT, st)
        if i < 0:
            return n
        n += 1
        st = i + 1


def combo_name_end(content, area=None):
    """从动态锚点 E 反推 name_end（图片ID 起始），不依赖前面的绑定变量数/选项数/控件名长度。

    这是 `text` / `bg` / `image` 字段的定位基准：`E` 由 `rfind(最后一个宋体串)` 得到，
    对前面的任何变长内容（绑定变量、下拉选项、对象名）天然免疫；再从 E 按结构距离回推，
    避免「多绑两个变量 → name_end 漂移 → 文本色/奇行背景写错」。

    回退链：E 反推（gap 查表）→ 自洽校验失败则返回 None，由调用方退回结构化遍历。
    """
    area = combo_image_area(content) if area is None else area
    if area is None:
        return None
    E = area["font_end"]
    gap = COMBO_NAME_END_GAP.get(_combo_song_count(content))
    if gap is None:
        return None
    ne = E - gap
    if ne < 0 or ne + 16 > len(content):
        return None
    # 自洽校验：name_end+4 图片开关是 u32 0/1；name_end+11 奇行背景标志是 0/1
    if _u32(content, ne + 4) > 1 or content[ne + 11] > 1:
        return None
    return ne


def combo_field_offsets(content, anchors=None):
    """组合框 text/bg/image 三个字段的落点（全部相对 content）。

    优先 E 反推（`combo_name_end`，对绑定变量数免疫）；失败时回退结构化遍历的 anchors。
    返回 `{"text": .., "bg": .., "image": .., "image_id": ..}`（缺失的键不出现）。
    """
    out = {}
    ne = combo_name_end(content)
    if ne is None and anchors:
        ne = anchors.get("image_id")
    if ne is None:
        return out
    if ne + 16 <= len(content):
        out["image_id"] = ne
        out["image"] = ne + 4
        out["bg"] = ne + 8
        out["text"] = ne + 12
    return out


def combo_png_container(source):
    """PNG 路径 / PNG 原始字节 → mode=2 内嵌图片容器（`02+w+h+size+PNG`）。

    已经是容器形态（前 4 字节 == 2 且长度自洽）时原样返回，便于上层共用。
    """
    if isinstance(source, str):
        with open(source, "rb") as fh:
            source = fh.read()
    if not isinstance(source, (bytes, bytearray)):
        raise ValueError("组合框背景图需要 PNG 路径或字节")
    data = bytes(source)
    if len(data) >= 16 and _u32(data, 0) == 2:
        w, h, size = struct.unpack_from("<3I", data, 4)
        if size and len(data) == 16 + size:
            return data
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("组合框背景图必须是 PNG（文件魔数不符）")
    if len(data) < 24:
        raise ValueError("PNG 头部不完整")
    w, h = struct.unpack(">II", data[16:24])
    if not (0 < w <= 8192 and 0 < h <= 8192):
        raise ValueError("PNG 尺寸超出支持范围")
    return struct.pack("<IIII", 2, w, h, len(data)) + data


def combo_images(content, area=None):
    """把图片区的容器按栏拆开返回 `{"show": 容器|None, "drop": 容器|None}`。"""
    area = combo_image_area(content) if area is None else area
    if area is None:
        raise ValueError("组合框未找到背景图区，拒绝改写")
    out, idx = {}, 0
    imgs = area.get("images") or []
    if area["show"]:
        out["show"] = imgs[idx]
        idx += 1
    if area["drop"]:
        out["drop"] = imgs[idx]
    return out


def combo_set_images(content, show=None, drop=None, show_img=None, drop_img=None):
    """设置组合框显示栏/下拉栏背景图。变长操作，返回新 content。

    - `show` / `drop`：0/1，`None` 表示保持原勾选状态
    - `show_img` / `drop_img`：
        `None`  → 保持该栏原有容器（原来是空占位就仍是空占位）
        `False` → 清成 mode=3 空容器（勾选但未选图）
        路径/PNG 字节/已构造容器 → 写 mode=2 真实内嵌图（宽高取 PNG IHDR）
    只改勾选位与图片区，其余字节原样保留。
    """
    if not isinstance(content, (bytes, bytearray)):
        raise ValueError("组合框内容需为字节串")
    area = combo_image_area(content)
    if area is None:
        raise ValueError("组合框未找到背景图区（最后一个宋体串后结构不匹配），拒绝改写")
    show = area["show"] if show is None else show
    drop = area["drop"] if drop is None else drop
    if show not in (0, 1) or drop not in (0, 1):
        raise ValueError("show/drop 需为 0/1")
    cur = combo_images(content, area)

    def pick(key, spec):
        if spec is None:
            return cur.get(key) or COMBO_EMPTY_IMAGE
        if spec is False:
            return COMBO_EMPTY_IMAGE
        return combo_png_container(spec)

    body = b""
    if show:
        body += pick("show", show_img)
    if drop:
        body += pick("drop", drop_img)
    body += b"\x00\x00\x00\x00"
    return bytes(content[:area["start"]]) + bytes((show, drop)) + body + content[area["end"]:]


def combo_set_bg(content, show, drop):
    """只改显示栏/下拉栏背景图勾选（保留各自原有容器）。变长操作，返回新 content。"""
    return combo_set_images(content, show, drop)


def combo_image_patch(content, container):
    """兼容旧入口：container 为 None 表示取消显示栏图，否则勾选显示栏（保持下拉栏原状）。"""
    area = combo_image_area(content)
    if area is None:
        raise ValueError("组合框未找到背景图区，拒绝改写")
    show = 0 if container is None else 1
    return combo_set_bg(content, show, area["drop"])


def _combo_patch(content, anchors, changes):
    buf = bytearray(content)
    # text / bg / image 统一走 E 反推（对绑定变量数免疫），失败才回退结构化遍历的 anchors
    offs = combo_field_offsets(content, anchors)
    for name, raw in changes.items():
        if name == "bg":
            off = offs.get("bg")
            if off is None:
                raise ValueError("组合框未找到背景色位置")
            rgb = _norm(raw)
            if rgb is None:
                buf[off + 3] = 0
            else:
                buf[off] = (rgb >> 16) & 0xFF
                buf[off + 1] = (rgb >> 8) & 0xFF
                buf[off + 2] = rgb & 0xFF
                buf[off + 3] = 1
            continue
        if name == "even":
            # 偶行背景在「最后一个宋体串」之后：E+1..3 = RGB3、E+4 = 开关
            area = combo_image_area(content)
            if area is None:
                raise ValueError("组合框未找到偶行背景区（宋体串后结构不匹配）")
            base = area["font_end"] + 1
            rgb = _norm(raw)
            if rgb is None:
                buf[base + 3] = 0        # 无填充：开关写 0，颜色槽保留残留值
            else:
                buf[base] = (rgb >> 16) & 0xFF
                buf[base + 1] = (rgb >> 8) & 0xFF
                buf[base + 2] = rgb & 0xFF
                buf[base + 3] = 1
            continue
        if name == "image":
            off = offs.get("image")
            if off is None:
                raise ValueError("组合框未找到图片开关位置")
            v = 1 if raw is True else 0 if raw is False else raw
            if v not in (0, 1):
                raise ValueError("image 需为 bool 或 0/1")
            struct.pack_into("<I", buf, off, v)
            continue
        if name == "text":
            off = offs.get("text")
            if off is None:
                raise ValueError("组合框未找到文本色锚点")
            rgb = _norm(raw)
            if rgb is None:
                raise ValueError("组合框文本色不能为无填充")
            buf[off] = (rgb >> 16) & 0xFF
            buf[off + 1] = (rgb >> 8) & 0xFF
            buf[off + 2] = rgb & 0xFF
            continue
        if name == "row_height":
            # 行高也以 E 为准（anchors 的 base+0x5A+(图名长度-4) 公式会漂移）
            area = combo_image_area(content)
            off = area["font_end"] + 5 if area is not None else anchors.get("row_height")
            if off is None:
                raise ValueError("组合框未找到行高锚点")
            if type(raw) is not int or not 0 <= raw <= 500:
                raise ValueError("row_height 需为 0..500 的整数")
            struct.pack_into("<I", buf, off, raw)
            continue
        # ---------- 安全属性（组合框原生记录实测） ----------
        # 尾部固定结构：...[使能表达式宽cstring]...[when u8][style u8][00 00 00 00][行高 u32][00 00 00]
        # when=content[-10]（0 表达式为0失效 / 1 非0失效）；style=content[-9]（0 不可见/1 变灰/2 禁用图标）。
        # 样本 #8/#14/#15/#16/#17 覆盖 (when,style) 全部组合；#11 带真实表达式「整数 > 0」→
        # 表达式槽 = 紧邻 when 之前、`fffeff<n>`+n*2 字节 恰好结束于 len-10 的宽 cstring。
        if name == "disabled_when_nonzero":
            v = int(raw)
            if v not in (0, 1):
                raise ValueError("组合框条件只能是 0/1")
            if len(buf) < 10:
                raise ValueError("组合框 content 过短")
            buf[-10] = v
            continue
        if name == "disabled_style":
            v = int(raw)
            if v not in (0, 1, 2):
                raise ValueError("组合框失效样式只能是 0不可见/1变灰/2禁用图标")
            if len(buf) < 9:
                raise ValueError("组合框 content 过短")
            buf[-9] = v
            continue
        if name == "enabled_expression":
            end = len(buf) - 10          # 表达式 cstring 的结束位置（紧邻 when）
            start = None
            for i in range(end - 4, max(0, end - 600), -1):
                if buf[i:i + 3] == b"\xff\xfe\xff":
                    n = buf[i + 3]
                    if i + 4 + n * 2 == end:
                        start = i
                        break
            if start is None:
                raise ValueError("组合框未定位到使能表达式槽（尾部结构不匹配，拒绝写入）")
            txt = "" if raw is None else str(raw)
            buf[start:end] = write_cstring(txt, wide=True)
            continue
        if name == "font":
            # 2026-11-24：组合框字号走 appearance.font（CMcgsFont：lfHeight + faceName 宽 cstring），
            # 与百分比填充同构。此前未属性映射，导致「组合框暂不支持字段: font」整批失败。
            if not isinstance(raw, dict) or not raw or set(raw) - {"height", "family"}:
                raise ValueError("组合框 font 只接受 {height, family}")
            hit = _find_face_raw(content)
            if hit is None:
                raise ValueError("组合框未定位到字体名（结构不匹配，拒绝写入）")
            if "height" in raw and raw["height"] is not None:
                h = int(raw["height"])
                if not -200 <= h <= -6:
                    raise ValueError("组合框字号（lfHeight）需为 -200..-6")
                struct.pack_into("<i", buf, hit[0] - 28, h)
            if "family" in raw:
                fam = str(raw["family"] or "宋体")
                if fam not in _FONT_FACES:
                    raise ValueError("字体族仅支持等长 2 字字体：%s" % "/".join(_FONT_FACES))
                start, ln, curf = hit
                new = b"\xff\xfe\xff" + bytes([len(fam)]) + fam.encode("utf-16-le")
                if len(new) != ln:
                    raise ValueError("字体族替换长度不一致，拒绝写入")
                buf[start:start + ln] = new
            continue
        raise ValueError(f"组合框暂不支持字段: {name}")
    return bytes(buf)


# ---------- 配方：基于 RecipeCore 的结构解析 ----------
# 按字段顺序解析（SPEC 来自 DrawRecipe::SerializeNew），不依赖 payload 绝对偏移，
# 因此控件名多长、payload 是 452/454/768 都能读写，还能改字体。
RECIPE_FIELDS = {
    "title_bg": ("m40", "m44"),
    "title_fg": ("m48", None),
    "data_fg": ("m50", None),
    "odd": ("m60", "m64"),
    "even": ("m68", "m6c"),
    "grid": ("m58", "m5c"),
}
RECIPE_FONTS = {"title_font": "m4c_font", "data_font": "m54_font"}


def _rgb_to_cref(rgb):
    """逻辑色 0xRRGGBB -> COLORREF 0x00BBGGRR"""
    return ((rgb & 0xFF) << 16) | (rgb & 0xFF00) | ((rgb >> 16) & 0xFF)


def _cref_to_rgb(v):
    """COLORREF 0x00BBGGRR -> 逻辑色 0xRRGGBB"""
    return ((v & 0xFF) << 16) | (v & 0xFF00) | ((v >> 16) & 0xFF)


def recipe_core(payload):
    """0x503d 且 schema=22 时返回 (PluginControl, RecipeCore)，否则 None。"""
    try:
        from mcs_window_archive import ControlRecord, write_count
        from mcs_plugin_controls import PluginControl, RecipeCore
        rec = ControlRecord(0x503D, payload, write_count(len(payload)), 0)
        pc = PluginControl.parse(rec)
        return pc, pc.checked_core("recipe")
    except Exception:
        return None


def _recipe_fields(rc):
    out = {}
    for name, (ck, sk) in RECIPE_FIELDS.items():
        sw = rc.fields[sk] if sk else None
        out[name] = None if (sk and sw == 0) else _cref_to_rgb(rc.fields[ck])
        if sk:
            out[name + "_switch"] = sw
    out["row_height"] = rc.fields["m70"]
    return out


def _recipe_patch(pc, rc, changes):
    from 原生界面样式 import fonts, set_font
    for name, raw in changes.items():
        if name == "row_height":
            if type(raw) is not int or not 0 <= raw <= 500:
                raise ValueError("row_height 需为 0..500 的整数")
            rc.fields["m70"] = raw
            continue
        if name in RECIPE_FONTS:
            key = RECIPE_FONTS[name]
            if not isinstance(raw, dict):
                raise ValueError(f"{name} 需为 {{height, weight, family}} 对象")
            rc.fields[key] = set_font(rc.fields[key], height=raw.get("height"),
                                      family=raw.get("family"), weight=raw.get("weight"))
            continue
        if name not in RECIPE_FIELDS:
            raise ValueError(f"配方不支持字段: {name}")
        ck, sk = RECIPE_FIELDS[name]
        rgb = _norm(raw)
        if rgb is None:
            if sk:
                rc.fields[sk] = 0
        else:
            rc.fields[ck] = _rgb_to_cref(rgb)
            if sk:
                rc.fields[sk] = 1
    return pc.replace_core(rc.to_bytes()).payload


# ---------- 读 ----------
def fields(type_id, payload):
    """读取当前字段值（用于 before 指纹 / 展示）"""
    found = recipe_core(payload) if type_id == 0x503D else None
    if found is not None:
        return _recipe_fields(found[1])
    view = core_view(payload) if type_id == 0x503D else None
    if view is not None:
        core_kind = _core_kind(view[0].path)
        if core_kind:
            return _core_fields(core_kind, view[1])
    ckind = _content_kind(type_id)
    if ckind:
        ce = content_view(payload, type_id)
        if ce is not None:
            table = _content_table(ckind, ce.content)
            if table:
                return _content_fields(table, ce.content)
    if type_id in (0x502D, 0x502E):
        ce = content_view(payload, type_id)
        if ce is not None and len(ce.content) > 0x70:
            return _curve_fields(ce, type_id)
    if type_id == 0x503C:
        ce = content_view(payload, type_id)
        if ce is not None:
            anc = combo_anchors(ce.content)
            if anc:
                return _combo_fields(ce.content, anc)
    raise ValueError(
        f"不支持的外观构件: type={type_id:#x} len={len(payload)} "
        f"（无结构解析器命中，拒绝读写以防改错字节）"
    )


# ---------- 写 ----------
# ---------- 百分比填充 CDrawSliderFill（0x5031） ----------
# 2026-11-27：原绝对payload偏移已撤销。参考MCP含9个0x5031，
# 名称/可见度/两个变量数组均可变长；字段由slider_layout解析。
# 字体仍只支持已验证的等长字体名替换；界面统一宋体。
_FONT_FACES = {
    "宋体": "宋体", "黑体": "黑体", "楷体": "楷体", "仿宋": "仿宋",
    "幼圆": "幼圆", "隶书": "隶书", "新宋体": "新宋体",
}


def _font_face_variants(name):
    """返回 faceName cstring 的候选字节（含全拼别名）。"""
    aliases = {"宋体": ["宋体", "SimSun"], "黑体": ["黑体", "SimHei"],
               "楷体": ["楷体", "KaiTi"], "仿宋": ["仿宋", "FangSong"],
               "幼圆": ["幼圆", "YouYuan"], "隶书": ["隶书", "LiSu"]}
    return aliases.get(name, [name])


def _find_face_raw(payload):
    """在 payload 中定位当前 faceName cstring（返回 (起点, 总长, 当前字体名)）。"""
    known = []
    for cn in _FONT_FACES:
        for al in _font_face_variants(cn):
            raw = al.encode("utf-16-le")
            known.append((b"\xff\xfe\xff" + bytes([len(al)]) + raw, cn, al))
    for tag, cn, al in known:
        idx = payload.find(tag)
        if idx >= 0:
            return idx, len(tag), cn
    return None


def _slider_patch(payload, changes):
    """百分比填充：按公共封套和两个变长数组定位；禁止绝对偏移。"""
    return slider_patch_structured(payload, changes)


def slider_layout(payload):
    """Locate the slider body after the common envelope and two byte arrays.

    Verified against all nine supplied sample controls: the arrays contain
    variable references and can be empty or different lengths. All offsets
    below are relative to the body, never the payload or the control name.
    """
    from mcs_window_archive import ControlRecord, Reader, write_count
    from mcs_button_control import _font
    from 原生界面样式 import CommonEnvelope
    env = CommonEnvelope.parse(ControlRecord(0x5031, payload, write_count(len(payload)), 0))
    r = Reader(env.content)
    r.byte_array()
    r.byte_array()
    base = r.pos
    if len(env.content) < base + 68:
        raise ValueError('百分比填充属性体不完整')
    body = env.content
    if _u32(body, base + 12) not in (0, 1, 2) or _u32(body, base + 16) not in (0, 1):
        raise ValueError('百分比填充边框/显示开关结构不符，拒绝改写')
    if body[base + 7] not in (0, 1) or body[base + 11] not in (0, 1):
        raise ValueError('百分比填充颜色标志结构不符，拒绝改写')
    r.pos = base + 68
    font_start = r.pos
    font_raw = _font(r)
    if _u32(font_raw, 1) != 1:
        raise ValueError('百分比填充目前仅实证单语言字体')
    return env, base, font_start, r.pos


def slider_fields(payload):
    """Read actual serialized properties; no absolute-payload fallback."""
    from mcs_window_archive import Reader
    env, b, fs, fe = slider_layout(payload)
    def rgb(off):
        return int.from_bytes(env.content[off:off + 3], 'big')
    face = Reader(env.content, fs + 37).cstring()[0]
    fill = None if not env.prefix[env.brush_offset + 9] else int.from_bytes(env.prefix[env.brush_offset+6:env.brush_offset+9], 'big')
    return dict(fill=fill, color=rgb(b + 4) if env.content[b + 7] else None,
                bg=rgb(b + 8) if env.content[b + 11] else None,
                border=_u32(env.content, b + 12),
                show_percent=not bool(_u32(env.content, b + 16)),
                font=dict(height=struct.unpack_from('<i', env.content, fs + 9)[0], family=face))


def slider_patch_structured(payload, changes):
    allowed = {"fill", "bg", "color", "show_percent", "border", "font"}
    extra = set(changes) - allowed
    if extra:
        raise ValueError("百分比填充 appearance 支持 fill/bg/color/show_percent/border/font，收到: %s"
                         % ",".join(sorted(extra)))
    env, base, font_start, font_end = slider_layout(payload)
    buf = bytearray(env.content)

    import struct as _st

    # 填充使用公共brush的样式开关和COLORREF，不覆盖画笔/几何。
    if "fill" in changes:
        rgb = _norm(changes["fill"])
        if rgb is None:
            prefix = bytearray(env.prefix)
            prefix[env.brush_offset+9] = 0
            env.prefix = bytes(prefix)
        else:
            prefix = bytearray(env.prefix)
            _st.pack_into('<H', prefix, env.brush_offset, 1)
            prefix[env.brush_offset+6:env.brush_offset+9] = rgb.to_bytes(3, 'big')
            prefix[env.brush_offset+9] = 1
            env.prefix = bytes(prefix)

    for name, rel in (("color", 4), ("bg", 8)):
        if name in changes:
            rgb = _norm(changes[name])
            off = base + rel
            if rgb is None:
                buf[off + 3] = 0
            else:
                buf[off:off + 3] = rgb.to_bytes(3, 'big')
                buf[off + 3] = 1

    # 属性体+16的u32：0显示，1隐藏。
    if "show_percent" in changes:
        v = changes["show_percent"]
        shown = 0 if (v is True or v == 1) else 1
        _st.pack_into('<I', buf, base + 16, shown)

    # 属性体+12的u32：0无、1普通、2三维。
    if "border" in changes:
        v = changes["border"]
        v = 0 if v is None else int(v)
        if v not in (0, 1, 2):
            raise ValueError("百分比填充边框类型只能是 0无/1普通/2三维")
        _st.pack_into('<I', buf, base + 12, v)

    # 字体从属性体+68解析；lfHeight和faceName相对该字体结构定位。
    if "font" in changes:
        font = changes["font"]
        if not isinstance(font, dict) or not font or set(font) - {"height", "family"}:
            raise ValueError("font 只接受 {height, family}")
        from mcs_window_archive import Reader
        face_start = font_start + 37
        face_reader = Reader(bytes(buf), face_start)
        current_face, face_raw, wide = face_reader.cstring()
        if "height" in font and font["height"] is not None:
            h = int(font["height"])
            if not -200 <= h <= -6:
                raise ValueError("字体高度超范围（-200..-6，像素高请转负 lfHeight）")
            _st.pack_into("<i", buf, font_start + 9, h)
        if "family" in font and font["family"]:
            fam = str(font["family"])
            if fam not in _FONT_FACES:
                raise ValueError("字体族仅支持等长 2 字字体：%s" % "/".join(_FONT_FACES))
            start, ln = face_start, len(face_raw)
            new = b"\xff\xfe\xff" + bytes([len(fam)]) + fam.encode("utf-16-le")
            if len(new) != ln:
                raise ValueError("字体族替换长度不一致，拒绝写入")
            buf[start:start + ln] = new

    if len(buf) != len(env.content):
        raise ValueError("appearance 编辑改变了 payload 长度")
    env.content = bytes(buf)
    result = env.to_record().payload
    slider_fields(result)
    if len(result) != len(payload):
        raise ValueError('百分比填充改写改变记录长度')
    return result


def patch(type_id, payload, changes):
    """返回新的 payload；changes 只允许出现该构件支持的字段"""
    if not changes:
        raise ValueError("空的 appearance 变更")
    if type_id == 0x5031:
        return _slider_patch(payload, changes)
    found = recipe_core(payload) if type_id == 0x503D else None
    if found is not None:
        return _recipe_patch(found[0], found[1], changes)
    view = core_view(payload) if type_id == 0x503D else None
    if view is not None:
        core_kind = _core_kind(view[0].path)
        if core_kind:
            plugin, core = view
            if core_kind == "alarm_bar":
                plugin.checked_core("alarm_bar")
                return plugin.replace_core(_core_patch(core_kind, core, changes)).payload
            plugin.core = _core_patch(core_kind, core, changes)
            result = plugin.to_record()
            if type(plugin).parse(result).prefix != plugin.prefix:
                raise ValueError("外挂构件外观更新改变了封套")
            return result.payload
    ckind = _content_kind(type_id)
    if ckind:
        ce = content_view(payload, type_id)
        if ce is not None:
            table = _content_table(ckind, ce.content)
            if table:
                ce.content = _content_patch(ckind, table, ce.content, changes)
                return ce.to_record().payload
    if type_id in (0x502D, 0x502E):
        ce = content_view(payload, type_id)
        if ce is not None and len(ce.content) > 0x70:
            return _curve_patch(ce, type_id, changes)
    if type_id == 0x503C:
        ce = content_view(payload, type_id)
        if ce is not None:
            # 结构化遍历只作补充：text/bg/image 已改为「E 反推」，只要最后一个宋体串
            # 能定位（对绑定变量数/选项数/控件名长度免疫）就允许写，避免多绑变量后被拒
            anc = combo_anchors(ce.content) or {}
            if anc or combo_image_area(ce.content) is not None:
                ce.content = _combo_patch(ce.content, anc, changes)
                return ce.to_record().payload
    raise ValueError(
        f"不支持的外观构件: type={type_id:#x} len={len(payload)} "
        f"（无结构解析器命中，拒绝写入以防改错字节）"
    )


_FIELD_NAMES = {
    0x503D: ["title_bg", "title_fg", "data_fg", "odd", "even", "grid",
             "row_height", "title_font", "data_font", "fill", "text", "border"],
    0x5033: ["title_bg", "title_fg", "odd", "data_fg", "grid", "even"],
    0x502D: ["pen_color", "pen_width", "bg", "bg_mode", "no_grid", "transparent", "pen_widths"],
    0x502E: ["pen_color", "pen_width", "bg", "no_grid", "pen_widths"],
    0x503C: ["text", "row_height", "bg", "even", "image"],
}


def supported_fields(type_id, payload):
    names = _FIELD_NAMES.get(type_id)
    return {"kind": f"0x{type_id:x}", "fields": list(names)} if names else None
