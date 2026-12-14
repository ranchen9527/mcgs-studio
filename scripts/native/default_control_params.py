# -*- coding: utf-8 -*-
"""原生参考字段参数（来源assets/defaults/control_defaults.json；编辑器创建策略另见editor_defaults.json）。

一次解析、随包固化：运行时不再读取任何参考工程，也不在工程里找控件再分析。
调用方拿到的都是字典副本；「增删改」用 with_changes() 在副本上做，基准文件不变。

    from default_control_params import get, with_changes, flatten, summary

    p = get('0x5008')                       # 或 get('标签')
    q = with_changes('0x5025', {'brush.color': '#00FF00',
                                'appearance.input.props[2]': 1})
    row = summary('0x5027')                 # 原生参考摘要
    fields = flatten('0x503c')              # 全部叶子字段 -> 便于与文档对照

二进制 payload 仍由 mcgs_templates_336.CONTROL_MODULES 提供；本模块负责「字段参数层」。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "assets" / "defaults" / "control_defaults.json"
_CACHE = None


def load() -> dict:
    """读取并缓存参数数据；调用方请用 get()/with_changes() 拿副本。"""
    global _CACHE
    if _CACHE is None:
        with open(DATA, encoding="utf-8") as fh:
            _CACHE = json.load(fh)
        if _CACHE.get("schema") != 1:
            raise ValueError("Unsupported control_defaults schema: %r" % _CACHE.get("schema"))
    return _CACHE


def controls() -> list[dict]:
    return load()["controls"]


def keys() -> list[str]:
    return [c["key"] for c in controls()]


def _resolve(query: str) -> dict:
    q = str(query).strip()
    for c in controls():
        if q == c["key"] or q == c["name"] or q == c["sample_name"]:
            return c
    # 允许省略 0x / 大小写不敏感 / 只给 kind（kind 唯一时）
    low = q.lower().lstrip("0x")
    hits = [c for c in controls() if c["key"].lower().lstrip("0x") == low]
    if len(hits) == 1:
        return hits[0]
    by_kind = [c for c in controls() if c["kind"].lower() == q.lower()]
    if len(by_kind) == 1:
        return by_kind[0]
    if len(by_kind) > 1:
        raise KeyError("kind %s 有多个变体，请用完整 key：%s" % (q, [c["key"] for c in by_kind]))
    raise KeyError("未找到控件参数：%s（可用 %s）" % (q, ", ".join(keys())))


def get(query: str) -> dict:
    """返回该控件的完整字段参数副本。"""
    return copy.deepcopy(_resolve(query))


def doc_overrides() -> list[dict]:
    """文档口径覆盖源工程实测的项（当前为空：2026-11-10 版文档已与工程一致）。"""
    return copy.deepcopy(load()["doc_overrides"])


def button_state_map() -> dict:
    """标准按钮「属性 → 抬起/按下 字段落点」映射（两状态属性字段的权威说明）。"""
    return copy.deepcopy(load()["button_state_map"])


def states(query: str = "0x5027") -> dict:
    """标准按钮两状态视图：{'up': {...}, 'down': {...}, 'same_attr': 0/1, 'same_image': False}。

    每个状态含：text / text_color / fill_color(None=无填充) / fill_color_raw /
    border_color / border_color_raw / fill_switch / border_switch /
    align_h(0左1中2右) / align_v(0上1中2下) / image_on / image_mode / image_bytes。
    """
    c = _resolve(query)
    btn = c.get("appearance", {}).get("button")
    if not btn or "states" not in btn:
        raise KeyError("%s 不是标准按钮，没有两状态视图" % c["key"])
    return copy.deepcopy(btn["states"])


def _assign(obj, path: str, value):
    """按点路径赋值，支持 list 下标，如 appearance.input.props[2]。"""
    import re
    parts = path.split(".")
    cur = obj
    for i, part in enumerate(parts[:-1]):
        m = re.fullmatch(r"([^\[\]]+)((?:\[\d+\])*)", part)
        if not m:
            raise KeyError("非法路径段：%s" % part)
        name, idxs = m.group(1), [int(x) for x in re.findall(r"\[(\d+)\]", m.group(2))]
        if name not in cur:
            raise KeyError("字段不存在：%s（路径 %s）" % (name, path))
        cur = cur[name]
        for j in idxs:
            cur = cur[j]
    last = parts[-1]
    m = re.fullmatch(r"([^\[\]]+)(?:\[(\d+)\])?", last)
    if not m:
        raise KeyError("非法路径末端：%s" % last)
    name, idx = m.group(1), m.group(2)
    if name not in cur:
        raise KeyError("字段不存在：%s（路径 %s）" % (name, path))
    if idx is None:
        cur[name] = value
    else:
        cur[name][int(idx)] = value


def with_changes(query: str, changes: dict) -> dict:
    """在参数副本上增删改后返回新字典；不写回文件、不改动基准。

    changes 的键是点路径；值任意（通常是颜色串 / 数值 / 数组 / 开关）。
    例：with_changes('0x503c', {'appearance.combo.row_height': 24,
                             'geometry.size[0]': 200})
    """
    out = get(query)
    for path, value in changes.items():
        _assign(out, path, value)
    return out


def flatten(query: str, prefix: str = "") -> dict:
    """把控件全部叶子字段摊平成 {点路径: 值}，用于逐字段与文档对照。"""
    out = {}

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, "%s.%s" % (path, k) if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, "%s[%d]" % (path, i))
        else:
            out[path] = node

    walk(get(query), prefix)
    return out


def summary(query: str) -> dict:
    """默认参数摘要（控件/kind/尺寸/边线/填充/字号/备注）。

    注意：§5.1 的「边线/填充」列写的是**生效的颜色槽**，不一定是公共封套 pen/brush
    （后者在无该参数的构件里只是残留值）。本函数按构件分流。
    """
    c = get(query)
    a = c["appearance"]
    key = c["key"]
    pen, brush = c["pen"], c["brush"]
    border = "(无)" if pen["vt"] == 0 else "%s 宽%s" % (pen["color"], pen["width_x"])
    if key in ("0x5025", "0x5031"):
        border = "三维边框"
    elif key == "0x5027":
        border = "(无边线)/(无边线)"
    elif key in ("0x5028", "0x502a", "0x503c"):
        border = "(无)"
    elif key == "0x503d:AlarmScrollBar":
        border = "(无边线)"          # border_switch=0；公共 pen 为模板残留
    elif key in ("0x503d:AlarmTableView", "0x5033", "0x503d:DrawRecipe"):
        border = "(无)"              # 构件没有边线参数；公共 pen 为残留

    fill = "(无填充)" if brush["vt"] == 0 else brush["color"]
    if key == "0x5002":              # 直线没有填充参数
        fill = "(无填充)"
    if key == "0x5025":
        fill = "白 #FFFFFF"
    elif key in ("0x503d:AlarmTableView", "0x5033", "0x503d:DrawRecipe"):
        fill = "标题 #E0E0E0 / 奇偶白 #FFFFFF(公共 brush 为残留)"
    elif key == "0x503c":
        fill = "奇偶白 #FFFFFF(公共 brush 为残留)"
    elif key == "0x5027":
        fill = "(无填充)/(无填充)(words[8..11]=0)"
    elif key in ("0x5028", "0x502a"):
        fill = "(无填充)/(无填充)(fills style=2)"
    elif key == "0x503d:AlarmScrollBar":
        fill = "(无填充)"            # fill_switch=0

    font = c.get("font") or {}
    size_text = "—" if not font else "%s/%s" % (font.get("face", "?"), font.get("lfHeight", "?"))
    return {"控件": c["name"], "kind": c["kind"], "默认尺寸": "%d×%d" % tuple(c["geometry"]["size"]),
            "边线": border, "填充": fill, "字号": size_text,
            "备注": "模块固化的默认参数；字段结构由解析器内置"}


def _cli(argv):
    import argparse
    ap = argparse.ArgumentParser(description="查询默认控件字段参数")
    ap.add_argument("query", nargs="?", help="kind / 完整 key / 中文名 / 样本控件名")
    ap.add_argument("--list", action="store_true", help="列出全部控件")
    ap.add_argument("--flat", action="store_true", help="摊平全部字段")
    ap.add_argument("--summary", action="store_true", help="输出 §5.1 摘要")
    ap.add_argument("--states", action="store_true", help="标准按钮两状态视图")
    ap.add_argument("--state-map", action="store_true", help="标准按钮属性→字段落点映射")
    ap.add_argument("--set", nargs="*", default=[], metavar="PATH=JSON",
                    help="在副本上改字段（不写回），如 brush.color=\"#FF0000\"")
    args = ap.parse_args(argv)
    if args.list:
        print(json.dumps([{"key": c["key"], "name": c["name"], "size": c["geometry"]["size"]}
                          for c in controls()], ensure_ascii=False, indent=2))
        return
    if not args.query and not args.state_map:
        ap.error("需要 query、--list 或 --state-map")
    changes = {}
    for item in args.set:
        if "=" not in item:
            ap.error("--set 需要 PATH=JSON：%s" % item)
        path, raw = item.split("=", 1)
        try:
            changes[path] = json.loads(raw)
        except json.JSONDecodeError:
            changes[path] = raw
    if args.state_map:
        result = button_state_map()
    elif args.states:
        result = states(args.query)
    elif changes:
        result = with_changes(args.query, changes)
    elif args.flat:
        result = flatten(args.query)
    elif args.summary:
        result = summary(args.query)
    else:
        result = get(args.query)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    import sys
    _cli(sys.argv[1:])
