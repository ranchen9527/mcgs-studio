# -*- coding: utf-8 -*-
"""ctrl_fields.py — 从 MCP 工程导出解析每窗口每控件的全字段（mcgs-spec/2）。

字段语义来自 render_from_mcp.py 的实测解析逻辑，覆盖：
  名称 / rect / 类型 / 文本 / 字号字重字体 / 文字色 / 填充 / 边框 / 对齐 /
  图片有无 / 多态状态数与首态文本 / 层序 / 公共窗口引用

输出 spec.json 可直接被浏览器与双输出消费。
"""
from __future__ import annotations
import argparse, importlib, json, os, struct, sys
# --- 路径自包含（发布版：不依赖固定安装位置，可用环境变量覆盖）---
def _skill_root(start=None):
    import os as _o
    p = _o.path.abspath(start or __file__)
    for _ in range(10):
        p = _o.path.dirname(p)
        if _o.path.isfile(_o.path.join(p, "SKILL.md")):
            return p
    return _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))

OFF_SKILL = os.environ.get("MCGS_OFFLINE_SKILL") or _skill_root()   # 发布版自包含：本 skill 已内置 converter/native
NATIVE = os.path.join(OFF_SKILL, "scripts", "native")
sys.path.insert(0, NATIVE)

mwa = importlib.import_module("mcs_window_archive")
style = importlib.import_module("原生界面样式")
mit = importlib.import_module("mcs_input_text")
mb = importlib.import_module("mcs_button_control")
CE = style.CommonEnvelope
MS = style.MultiState

KIND = {0x5002: "line", 0x5004: "rect", 0x5005: "rrect", 0x5006: "ellipse",
        0x5013: "triangle", 0x501B: "arrow",
        0x5008: "label", 0x5009: "bitmap", 0x5025: "input", 0x5027: "button",
        0x5028: "anim_btn", 0x502A: "anim_dis", 0x5031: "slider_fill",
        0x502D: "curve_real", 0x502E: "curve_hist", 0x5033: "datalog_view",
        0x503C: "combo", 0x503D: "panel"}   # panel：报警条/报警浏览/配方同属此类，靠记录内子类型区分


def col(v: int):
    """COLORREF → [R,G,B]。"""
    return [(v >> 0) & 255, (v >> 8) & 255, (v >> 16) & 255]


def find_pngs(data) -> list[bytes]:
    """从原生记录里抠出全部 PNG 字节（容器 = len+PNG）。"""
    out, i = [], 0
    data = bytes(data or b"")
    while True:
        i = data.find(b"\x89PNG", i)
        if i < 0:
            break
        ln = struct.unpack_from("<I", data, i - 4)[0] if i >= 16 else 0
        if 0 < ln <= len(data) - i:
            out.append(data[i:i + ln])
            i += ln
        else:
            i += 4
    return out


def parse_window(raw: bytes) -> dict:
    ar = mwa.WindowArchive.parse(raw)
    st = ar.settings()
    props = [p.value for p in st.properties]
    pub = struct.unpack_from("<I", st.event_tail, len(st.event_tail) - 8)[0]

    win = {
        "id": int(props[0]), "name": str(props[1]),
        "size": [int(props[6]), int(props[7])],
        "bg": col(int(props[15])),
        "child": bool(props[11] and props[12]),
        "childMode": int(props[14]),
        "public": pub == 0xFFFFFFFF,
        "refPublic": None if pub == 0xFFFFFFFF else pub,
        "nativeWindow": {"retainedProperties": {str(i): props[i] for i in (19,20)}},
        "controls": [],
    }

    win["controls"] = parse_controls(ar.controls)
    return win


def parse_controls(records):
    controls = []
    for z, rec in enumerate(records):
        try:
            env = CE.parse(rec)
        except (ValueError, UnicodeError):
            if rec.type_id != 0x503d:
                raise
            # The original record stays in MCP even if its common metadata cannot be read.
            continue
        x1, y1, x2, y2 = env.rect
        tid = rec.type_id
        f = {
            "name": env.name.value, "kind": KIND.get(tid, "type_%04x" % tid),
            "rect": [x1, y1, x2 - x1, y2 - y1], "z": z, "type_id": "0x%04x" % tid,
        }
        if tid==0x503D:
            from mcs_plugin_controls import PluginControl
            try:
                plugin = PluginControl.parse(rec)
                if plugin.kind == 'alarm_bar':
                    plugin.checked_core()
            except (ValueError, UnicodeError):
                plugin = None
            if plugin and plugin.kind in ('alarm_bar', 'alarm_browser', 'recipe'):
                f['kind'] = plugin.kind
            if f['kind'] == 'panel':
                controls.append(f)
                continue
        try:
            appearance = read_appearance(rec, env, dict(f), tid)
        except (ValueError, UnicodeError, struct.error):
            f["kind"] = "panel"
            f["unreadableAppearance"] = True
        else:
            f = appearance
        controls.append(f)
    return controls


def read_appearance(rec, env, f, tid):
    # 公共封套：填充 / 边框（样式 + 颜色 + 线宽）
    fs = struct.unpack_from("<H", env.prefix, env.brush_offset)[0]
    fc = struct.unpack_from("<I", env.prefix, env.brush_offset + 6)[0]
    ps = struct.unpack_from("<H", env.prefix, env.pen_offset)[0]
    pc = struct.unpack_from("<I", env.prefix, env.pen_offset + 14)[0]
    pw = struct.unpack_from("<I", env.prefix, env.pen_offset + 6)[0]
    if fs:
        f["color"] = {"fill": col(fc)}
    if ps:
        f["color"] = f.get("color", {})
        f["color"]["border"] = col(pc)
        f.setdefault("border_width", min(6, max(1, pw)))

    pngs = find_pngs(rec.payload)

    if tid == 0x5005 and len(env.content) == 8:
        f["radius"] = list(struct.unpack("<II", env.content))
    if tid in style.SYMBOL_DIRECTIONS:
        try:
            f.update(style.symbol_fields(env))
        except (ValueError, struct.error):
            f["kind"] = "type_%04x" % tid
    if tid == 0x5008:  # 标签
        q = mit.LabelRecord.parse(env.project_without_animations())
        f["text"] = q.caption or ""
        fh = abs(struct.unpack_from("<i", q.font, 9)[0])
        bold = struct.unpack_from("<i", q.font, 9 + 16)[0] >= 600
        f["font"] = {"family": "宋体", "height": fh, "weight": 700 if bold else 400}   # 2026-11-20：直存 lfHeight 原值（旧 0.82 系数废弃，spec2_to_source 按 ×3/4 反算属性页字号）
        f["align"] = {"h": q.style, "v": q.appearance_prefix[2]}
        f["color"] = f.get("color", {})
        f["color"]["text"] = col(q.colour)
        if find_pngs(q.background_picture):
            f["image"] = {"states": 1, "embedded": True}
    elif tid == 0x5027:  # 标准按钮
        b = mb.ButtonArchive.parse(env.project_without_animations())
        words = b.metadata.properties.words
        f["text"] = b.caption.value or ""
        f["color"] = f.get("color", {})
        if words[8]:
            f["color"]["fill"] = col(words[1])
        if words[9]:
            f["color"]["border"] = col(words[2])
        f["color"].setdefault("text", col(words[5]))
        f["image"] = {"states": 1, "embedded": bool(find_pngs(rec.payload))}
    elif tid in (0x5028, 0x502A):  # 动画按钮 / 动画显示
        ms = MS.parse(rec)
        f.setdefault("image", {"states": len(ms.images)})
        if ms.texts and ms.texts[0]:
            ch = ms.texts[0][0]
            if ch.caption is not None:
                f["text"] = ch.caption.value or ""
        states = []
        for gi, grp in enumerate(ms.texts):
            t = None
            if grp:
                t = getattr(grp[0], "caption", None)
                t = t.value if t is not None else None
            states.append(t)
        f["multistate"] = {"states": len(ms.images), "texts": states, "levels": list(ms.levels)}
    elif tid == 0x5031:  # 百分比填充：公共pen不是边框类型
        from appearance_patch import slider_fields
        sp = slider_fields(rec.payload)
        rgb = lambda value: None if value is None else [(value >> 16) & 255, (value >> 8) & 255, value & 255]
        f['slider'] = dict(fill=rgb(sp['fill']), bg=rgb(sp['bg']), color=rgb(sp['color']),
                           borderType=sp['border'], hidePercent=not sp['show_percent'],
                           fontSize=round(abs(sp['font']['height']) * 3 / 4),
                           fontFamily=sp['font']['family'])
        f.pop('color', None)
        f.pop('border_width', None)
    elif tid == 0x5009:  # 位图
        f["image"] = {"embedded": bool(pngs)}
    return {key: value for key, value in f.items() if value is not None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", required=True, help="run.ps1 inspect 导出目录")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    idx = json.load(open(os.path.join(a.export, "index.json"), encoding="utf-8"))
    wins = []
    for r in idx["rows"]:
        if r["table"] != "WndUser":
            continue
        raw = open(os.path.join(a.export, r["lbObjects"]["file"]), "rb").read()
        w = parse_window(raw)
        wins.append(w)
    spec = {"schema": "mcgs-spec/2", "source": a.export, "windows": wins}
    json.dump(spec, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    total = sum(len(w["controls"]) for w in wins)
    print("windows=%d controls=%d → %s" % (len(wins), total, a.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
