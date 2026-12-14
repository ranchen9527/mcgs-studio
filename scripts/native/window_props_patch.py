# -*- coding: utf-8 -*-
"""窗口页属性补丁（native 写入通道 · 2026-11-21）。

工程JSON窗口字段 → MCGS 页面属性 21 项 VARIANT（索引见 native 层字段字典 §6.2-6.5）：
    name    → props[1]  (BSTR)
    size    → props[6]/[7]  (i32 宽/高)
    child   → props[11]=1 + props[12]=1（子窗口 = 打开显示框 + 标题栏）
    childMode → props[14]（0 非模态 / 1 模态 / 2 菜单）
    bg      → props[15]（COLORREF i32）
    refPublic → event_tail[-8:-4] u32（0xFFFFFFFF = 不引用，N = 引用窗口 ID）

用法（Python）：
    from window_props_patch import read_props, patch_props
    p = read_props(blob_bytes)                       # {'name':..., 'size':[...], ...}
    new = patch_props(blob_bytes, size=[800,480], bg=12632256, child=True, child_mode=1)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mcs_window_archive as WA  # noqa: E402

IDX_NAME = 1
IDX_W = 6
IDX_H = 7
IDX_FRAME = 11      # 打开显示框
IDX_TITLE = 12      # 标题栏
IDX_MODE = 14       # 弹出方式 0 非模态 / 1 模态 / 2 菜单
IDX_BG = 15         # 背景色 COLORREF
NO_PUBLIC = 0xFFFFFFFF


def encode_bg(value):
    """Studio RGB to native COLORREF (0x00BBGGRR); native integers pass through."""
    if isinstance(value, str):
        if value.startswith('#') and len(value)==7:
            value=[int(value[i:i+2],16) for i in (1,3,5)]
        elif value.strip().startswith('('):
            value=[int(v.strip()) for v in value.strip().strip('()').split(',')]
    if isinstance(value,(list,tuple)):
        if len(value)!=3 or not all(type(v)is int and 0<=v<=255 for v in value):
            raise ValueError('Window background requires RGB integer channels')
        r,g,b=value
        return r | (g<<8) | (b<<16)
    if type(value)is int and 0<=value<=0xffffff:return value
    raise ValueError('Invalid window background color')


def read_props(blob: bytes) -> dict:
    """读窗口页属性 → 工程JSON风格 dict。"""
    ar = WA.WindowArchive.parse(blob)
    st = ar.settings()
    p = st.properties
    if len(p) != 21:
        raise WA.FormatError("窗口属性不是 21 项（%d），拒绝解析" % len(p))
    ref = int.from_bytes(st.event_tail[-8:-4], "little")
    return {
        "id": p[0].value,
        "name": p[IDX_NAME].value,
        "size": [p[IDX_W].value, p[IDX_H].value],
        "child": bool(p[IDX_FRAME].value and p[IDX_TITLE].value),
        "childMode": p[IDX_MODE].value,
        "bg": p[IDX_BG].value,
        "refPublicId": None if ref == NO_PUBLIC else ref,
        "controls": len(ar.controls),
    }


def patch_props(blob: bytes, *, name=None, size=None, child=None, child_mode=None,
                bg=None, ref_public_id="keep") -> bytes:
    """改窗口页属性，返回新 blob（长度可变，写入文件必须走 ACE SQL UPDATE）。

    ref_public_id:  "keep" = 不改；None = 清除引用；int = 引用该窗口 ID
    """
    ar = WA.WindowArchive.parse(blob)
    st = ar.settings()
    p = st.properties
    if len(p) != 21:
        raise WA.FormatError("窗口属性不是 21 项（%d），拒绝改写" % len(p))

    if name is not None:
        p[IDX_NAME].value = str(name)
    if size is not None:
        w, h = int(size[0]), int(size[1])
        if w <= 0 or h <= 0:
            raise ValueError("窗口尺寸必须为正：%r" % (size,))
        p[IDX_W].value = w
        p[IDX_H].value = h
    if child is not None:
        p[IDX_FRAME].value = 1 if child else 0
        p[IDX_TITLE].value = 1 if child else 0
        if not child:
            # 标准窗口：弹出方式归位（MCGS 标准窗口该槽填 1）
            p[IDX_MODE].value = 1
    if child_mode is not None:
        m = int(child_mode)
        if m not in (0, 1, 2):
            raise ValueError("子窗口模式只能是 0 非模态 / 1 模态 / 2 菜单：%r" % (child_mode,))
        p[IDX_MODE].value = m
    if bg is not None:
        p[IDX_BG].value = int(bg) & 0xFFFFFF

    if ref_public_id != "keep":
        tail = bytearray(st.event_tail)
        if len(tail) < 8:
            raise WA.FormatError("event_tail 长度不足，无法写公共窗口引用")
        val = NO_PUBLIC if ref_public_id is None else int(ref_public_id)
        tail[-8:-4] = val.to_bytes(4, "little")
        st.event_tail = bytes(tail)

    ar.trailer = st.to_bytes()
    return ar.to_bytes()


def main(argv=None) -> int:
    """CLI：python window_props_patch.py <in.bin> <out.bin> [--name X] [--size 800x480]
    [--child 1|0] [--mode 0|1|2] [--bg <COLORREF int>] [--refpublic <id|none>]"""
    import argparse
    import json
    ap = argparse.ArgumentParser(description="读/改 MCGS 窗口页属性")
    ap.add_argument("src")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--name")
    ap.add_argument("--size")
    ap.add_argument("--child", type=int)
    ap.add_argument("--mode", type=int)
    ap.add_argument("--bg", type=int)
    ap.add_argument("--refpublic")
    ap.add_argument("--print", action="store_true", help="只读并打印属性")
    a = ap.parse_args(argv)
    blob = Path(a.src).read_bytes()
    if a.print or not a.out:
        print(json.dumps(read_props(blob), ensure_ascii=False, indent=1))
        return 0
    kw = {}
    if a.name is not None:
        kw["name"] = a.name
    if a.size:
        w, h = a.size.lower().replace("×", "x").split("x")
        kw["size"] = [int(w), int(h)]
    if a.child is not None:
        kw["child"] = bool(a.child)
    if a.mode is not None:
        kw["child_mode"] = a.mode
    if a.bg is not None:
        kw["bg"] = a.bg
    if a.refpublic is not None:
        kw["ref_public_id"] = None if a.refpublic.lower() in ("none", "-1", "clear") else int(a.refpublic)
    out = patch_props(blob, **kw)
    Path(a.out).write_bytes(out)
    print(json.dumps(read_props(out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
