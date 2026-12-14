# -*- coding: utf-8 -*-
"""可见度（CAniVisible）读写：图形/标签/输入框/面板 类控件。

语义（MCGS「可见度」页）：
    表达式 + 当表达式非零时：⊙构件可见（mode=0） / ⊙构件不可见（mode=1）

与原生写入层的关系：`可见动画归档` 只支持"空动画数组"的控件添加；
本模块补上「已有其他动画块（如 CAniClick）时追加/替换 CAniVisible」。

用法：
    from visibility import read_visibility, set_visibility, clear_visibility
    read_visibility(rec)                      # {'expression': '整数>0', 'mode': 0} 或 None
    new = set_visibility(rec, '整数>0', 0)     # 有则替换、无则追加
    new = clear_visibility(rec)               # 移除
"""
from __future__ import annotations

import copy
import importlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import path_resolve as PR  # noqa: E402

_M = {}


def _mods():
    if _M:
        return _M
    sk = PR.find_offline_skill()
    sys.path.insert(0, str(sk / "scripts" / "native"))
    _M["style"] = importlib.import_module("原生界面样式")
    _M["mwa"] = importlib.import_module("mcs_window_archive")
    _M["vis"] = importlib.import_module("可见动画归档")
    return _M


def read_visibility(rec):
    """返回 {'expression','mode','nonzero_visible'} 或 None（没有可见度）。"""
    M = _mods()
    env = M["style"].CommonEnvelope.parse(rec)
    for a in (env.animations or []):
        if isinstance(a, dict) and a.get("class_name") == "CAniVisible":
            e = a.get("expression") or ""
            m = a.get("mode")
            return {"expression": e, "mode": m, "nonzero_visible": (m == 0)}
    return None


def _parse_blocks(rec):
    """拆分动画区为 [原始块字节]（保持顺序）。"""
    M = _mods()
    style, mwa = M["style"], M["mwa"]
    env = style.CommonEnvelope.parse(rec)
    a, b = env.animation_start, env.animation_end
    region = bytes(rec.payload[a:b])
    r = mwa.Reader(region)
    n = r.count()
    blocks = []
    for _ in range(n):
        detail, raw = style.animation(r)
        blocks.append((detail.get("class_name"), raw))
    return a, b, blocks


def set_visibility(rec, expression: str, mode: int = 0):
    """设置可见度：已有 CAniVisible 则替换，否则追加。mode 0=非零可见, 1=非零不可见。"""
    if not isinstance(expression, str) or not expression.strip() or "\0" in expression:
        raise ValueError("可见度表达式不能为空")
    if mode not in (0, 1):
        raise ValueError("mode 只能是 0（非零可见）或 1（非零不可见）")
    M = _mods()
    vis = M["vis"]
    a, b, blocks = _parse_blocks(rec)

    obj = vis.VisibleObject.new(expression)
    obj.mode = int(mode)
    new_block = obj.to_bytes()

    out, hit = [], False
    for cls, raw in blocks:
        if cls == "CAniVisible":
            if hit:
                raise ValueError("控件有多个 CAniVisible 块，结构异常")
            out.append(new_block)
            hit = True
        else:
            out.append(raw)
    if not hit:
        out.append(new_block)                    # 追加到末尾
    region = M["mwa"].write_count(len(out)) + b"".join(out)
    result = copy.deepcopy(rec)
    result.payload = bytes(rec.payload[:a]) + region + bytes(rec.payload[b:])
    got = read_visibility(result)
    if not got or got["expression"] != expression or got["mode"] != mode:
        raise ValueError("可见度回读不一致: %r" % (got,))
    return result


def clear_visibility(rec):
    """移除 CAniVisible 块（保留其他动画块）。"""
    M = _mods()
    a, b, blocks = _parse_blocks(rec)
    out = [raw for cls, raw in blocks if cls != "CAniVisible"]
    if len(out) == len(blocks):
        return copy.deepcopy(rec)                # 本来就没有
    region = M["mwa"].write_count(len(out)) + b"".join(out)
    result = copy.deepcopy(rec)
    result.payload = bytes(rec.payload[:a]) + region + bytes(rec.payload[b:])
    return result


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="读/写可见度（CAniVisible）")
    ap.add_argument("--export", required=True)
    ap.add_argument("--window", required=True)
    ap.add_argument("--control", required=True)
    ap.add_argument("--expression", default="")
    ap.add_argument("--mode", type=int, default=0)
    ap.add_argument("--clear", action="store_true")
    a = ap.parse_args()
    M = _mods()
    zn = importlib.import_module("mcgs_native_zip")
    exp = Path(a.export)
    idx = json.loads((exp / "index.json").read_text(encoding="utf-8-sig"))
    row = next(r for r in idx["rows"] if r.get("table") == "WndUser" and r.get("strName") == a.window)
    raw = (exp / row["lbObjects"]["file"]).read_bytes()
    if raw.startswith(zn.MARKER):
        raw = zn.unpack(raw)
    w = M["mwa"].WindowArchive.parse(raw)
    rec = next(c for c in w.controls if M["style"].CommonEnvelope.parse(c).name.value == a.control)
    print("当前可见度:", json.dumps(read_visibility(rec), ensure_ascii=False))
    if a.clear:
        new = clear_visibility(rec)
        print("清除后:", json.dumps(read_visibility(new), ensure_ascii=False))
    elif a.expression:
        new = set_visibility(rec, a.expression, a.mode)
        print("写入后:", json.dumps(read_visibility(new), ensure_ascii=False))
        print("payload: %d → %d B" % (len(rec.payload), len(new.payload)))
