# -*- coding: utf-8 -*-
"""CAniClick 动作读写（图形类控件的按钮动作）。

槽位 = 动作类型（2026-11-19 实测确认）：
    0 执行运行策略块 · 1 打开用户窗口 · 2 关闭用户窗口 · 3 打印用户窗口
    4 退出运行系统 · 7 数据对象值操作（5/6 保留）

flags = 勾选状态：窗口/策略类写 1；数据对象类写 0x80000000|op；0 = 未勾选（残留）。

用法（库）：
    from click_actions import read_click_actions, build_click_record
    acts = read_click_actions(rec)                 # [{'slot':1,'type':'openWindow','text':'窗口1','id':2}]
    new  = build_click_record(rec, [               # 替换整张动作表
        {'type':'openWindow',  'window':'窗口1', 'window_id':2},
        {'type':'closeWindow', 'window':'窗口2', 'window_id':3},
        {'type':'data', 'op':'set0', 'var':'浮点数', 'var_id':5},
    ])
"""
from __future__ import annotations

import copy
import importlib
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import path_resolve as PR  # noqa: E402

SLOT_OF = {"strategy": 0, "openWindow": 1, "closeWindow": 2,
           "printWindow": 3, "exit": 4, "data": 7}
TYPE_OF_SLOT = {v: k for k, v in SLOT_OF.items()}
DATA_OPS = {"set1": 0, "set0": 1, "invert": 2, "press1_release0": 3, "press0_release1": 4,
            "置1": 0, "置0": 1, "清0": 1, "取反": 2, "按1松0": 3, "按0松1": 4}
OP_OF = {v: k for k, v in DATA_OPS.items() if k in ("set1", "set0", "invert",
                                                     "press1_release0", "press0_release1")}
DATA_BIT = 0x80000000
CLICK_SLOTS = 8

_M = {}


def _mods():
    if _M:
        return _M
    sk = PR.find_offline_skill()
    sys.path.insert(0, str(sk / "scripts" / "native"))
    _M["style"] = importlib.import_module("原生界面样式")
    _M["lc"] = importlib.import_module("label_create")
    _M["mwa"] = importlib.import_module("mcs_window_archive")
    return _M


def read_click_actions(rec) -> list:
    """读控件的 CAniClick 动作（只返回已勾选的：flag != 0）。"""
    M = _mods()
    env = M["style"].CommonEnvelope.parse(rec)
    out = []
    for a in (env.animations or []):
        if not (isinstance(a, dict) and a.get("class_name") == "CAniClick"):
            continue
        texts = a.get("action_texts") or []
        flags = a.get("action_flags") or []
        ids = a.get("action_ids") or []
        for k in range(CLICK_SLOTS):
            f = flags[k] if k < len(flags) else 0
            if not f:
                continue                       # 0 = 未勾选（含残留配置）
            t = texts[k] if k < len(texts) else ""
            i = ids[k] if k < len(ids) else 0xFFFFFFFF
            typ = TYPE_OF_SLOT.get(k, "unknown%d" % k)
            # 配置不完整的动作（勾了但没选窗口/变量）不返回：MCGS 里点下去也不执行
            if typ in ("openWindow", "closeWindow", "printWindow", "strategy", "data") and not t:
                continue
            if typ.startswith("unknown"):
                continue                     # 未解的槽位类型先不返回（避免写坏）
            item = {"slot": k, "type": typ, "text": t, "id": i,
                    "flag": "0x%08x" % f, "checked": True}
            if typ == "data":
                op = f & 0xFFFF
                item["op"] = OP_OF.get(op, op)
                item["var"] = t
                item["var_id"] = i
            elif typ in ("openWindow", "closeWindow", "printWindow"):
                item["window"] = t
                item["window_id"] = i
            elif typ == "strategy":
                item["strategy"] = t
            out.append(item)
    return out


def _cstr(s: str) -> bytes:
    """CString（宽/窄由内容决定，统一用 write_cstring 的宽字符形式：fffeff 前缀 + UTF-16）。"""
    M = _mods()
    text = M["lc"].text
    return text(s or "")


def normalize_source_actions(actions, window_ids=None):
    """Browser/source/import action forms -> one explicit source representation."""
    if not isinstance(actions,list):raise ValueError('按钮动作需要数组，关闭时使用null')
    result=[];seen=set()
    for a in actions:
        if not isinstance(a,dict):raise ValueError('按钮动作项必须是对象')
        typ=a.get('type') or a.get('action')
        if typ=='data':
            op=a.get('op') or a.get('action') or 'set1'
            if op=='data':op='set1'
            target=a.get('var') or a.get('target')
            action=op
        else:
            action=a.get('action') or typ
            target=a.get('target') or a.get('window') or a.get('var')
        if action in ('press1_release0','press0_release1'):
            action={'press1_release0':'press_release_1_0','press0_release1':'press_release_0_1'}[action]
        slot={'openWindow':1,'closeWindow':2,'printWindow':3,'exit':4,
              'set1':7,'set0':7,'invert':7,'press_release_1_0':7,'press_release_0_1':7}.get(action)
        if slot is None:raise ValueError('不支持的按钮动作：'+str(action))
        if slot in seen:raise ValueError('同一按钮动作槽只能配置一次：'+str(action))
        seen.add(slot)
        if action!='exit' and not str(target or '').strip():raise ValueError('按钮动作未选择目标：'+str(action))
        item={'action':action,'target':str(target or '')}
        if action in ('openWindow','closeWindow','printWindow'):
            wid=(window_ids or {}).get(target,a.get('target_id',a.get('window_id')))
            if wid is None:raise ValueError('按钮动作目标窗口不存在：'+str(target))
            item['target_id']=int(wid)
        result.append(item)
    return result


# 原厂重新确认前后仅此公共位变化；五类参考控件一致。其它位含义不在本通道修改。
CLICK_DISPATCH_BIT = 0x2
GRAPHIC_BUTTON_TYPES = {0x5004, 0x5005, 0x5006, 0x5008, 0x5009}


def click_dispatch_enabled(rec):
    env = _mods()["style"].CommonEnvelope.parse(rec)
    return bool(struct.unpack_from("<I", rec.payload, env.animation_end)[0] & CLICK_DISPATCH_BIT)


def set_click_dispatch(rec, enabled):
    if rec.type_id not in GRAPHIC_BUTTON_TYPES:
        raise ValueError("按钮事件开关只支持矩形、圆角矩形、椭圆、标签、位图")
    env = _mods()["style"].CommonEnvelope.parse(rec)
    before = struct.unpack_from("<I", rec.payload, env.animation_end)[0]
    after = (before | CLICK_DISPATCH_BIT) if enabled else (before & ~CLICK_DISPATCH_BIT)
    result = copy.deepcopy(rec)
    raw = bytearray(result.payload)
    struct.pack_into("<I", raw, env.animation_end, after)
    result.payload = bytes(raw)
    return result


def build_click_block(actions: list) -> bytes:
    """按槽位生成 CAniClick 块（8 槽：texts / flags / ids）。"""
    if not isinstance(actions, list):
        raise ValueError("actions 需要数组")
    texts = [""] * CLICK_SLOTS
    flags = [0] * CLICK_SLOTS
    ids = [0xFFFFFFFF] * CLICK_SLOTS
    for it in actions:
        typ = it.get("type")
        if typ not in SLOT_OF:
            raise ValueError("未知动作类型 %r（可选 %s）" % (typ, sorted(SLOT_OF)))
        slot = SLOT_OF[typ]
        if typ == "data":
            op = it.get("op", "set1")
            if op not in DATA_OPS:
                raise ValueError("未知数据操作 %r（可选 %s）" % (op, sorted(DATA_OPS)))
            texts[slot] = it.get("var") or ""
            flags[slot] = DATA_BIT | DATA_OPS[op]
            ids[slot] = int(it.get("var_id", 0xFFFFFFFF))
        elif typ in ("openWindow", "closeWindow", "printWindow"):
            texts[slot] = it.get("window") or ""
            flags[slot] = 1
            ids[slot] = int(it.get("window_id", 0xFFFFFFFF))
        elif typ == "strategy":
            texts[slot] = it.get("strategy") or ""
            flags[slot] = 1
            ids[slot] = int(it.get("strategy_id", 0xFFFFFFFF))
        elif typ == "exit":
            flags[slot] = 1
    M = _mods()
    lc = M["lc"]
    out = lc.class_ref("CAniClick") + struct.pack("<f", 1.0) + lc.text("")
    out += struct.pack("<H", CLICK_SLOTS) + b"".join(lc.text(t) for t in texts)
    out += struct.pack("<H", CLICK_SLOTS) + b"".join(struct.pack("<I", v) for v in flags)
    out += struct.pack("<H", CLICK_SLOTS) + b"".join(struct.pack("<I", v) for v in ids)
    out += struct.pack("<H", 0) + struct.pack("<H", 0) + struct.pack("<I", 0)
    return out


def build_click_record(rec, actions: list):
    """替换控件里的 CAniClick 块（保留其他动画块），返回新 ControlRecord。"""
    M = _mods()
    style = M["style"]
    mwa = M["mwa"]
    env = style.CommonEnvelope.parse(rec)
    a, b = env.animation_start, env.animation_end
    anim_region = bytes(rec.payload[a:b])
    r = mwa.Reader(anim_region)
    n = r.count()
    blocks = []
    click_seen = False
    for _ in range(n):
        detail, raw = style.animation(r)
        if detail.get("class_name") == "CAniClick":
            if click_seen:
                raise ValueError("控件有多个 CAniClick 块，结构异常")
            blocks.append(build_click_block(actions))
            click_seen = True
        else:
            blocks.append(raw)
    if not click_seen:
        # 从零创建（2026-11-20）：标签等原本没有 CAniClick 的控件首次勾选按钮动作——
        # 在动画区末尾追加一个 CAniClick 块（块结构通用，变长替换后 envelope 偏移由复解析重算）。
        blocks.append(build_click_block(actions))
    new_region = mwa.write_count(len(blocks)) + b"".join(blocks)
    result = copy.deepcopy(rec)
    result.payload = bytes(rec.payload[:a]) + new_region + bytes(rec.payload[b:])
    # 校验：复解析后动作一致
    back = read_click_actions(result)
    if len(back) != len(actions):
        raise ValueError("动作数量回读不一致：%d ≠ %d" % (len(back), len(actions)))
    return set_click_dispatch(result, True)


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="读/写图形类的按钮动作（CAniClick）")
    ap.add_argument("--export", required=True)
    ap.add_argument("--window", required=True)
    ap.add_argument("--control", required=True)
    ap.add_argument("--read", action="store_true", help="只读")
    ap.add_argument("--actions", default="", help="JSON 数组（写入时）")
    a = ap.parse_args()
    M = _mods()
    exp = Path(a.export)
    idx = json.loads((exp / "index.json").read_text(encoding="utf-8-sig"))
    row = next(r for r in idx["rows"] if r.get("table") == "WndUser" and r.get("strName") == a.window)
    raw = (exp / row["lbObjects"]["file"]).read_bytes()
    zn = importlib.import_module("mcgs_native_zip")
    if raw.startswith(zn.MARKER):
        raw = zn.unpack(raw)
    w = M["mwa"].WindowArchive.parse(raw)
    rec = next(c for c in w.controls
               if M["style"].CommonEnvelope.parse(c).name.value == a.control)
    print("当前动作:", json.dumps(read_click_actions(rec), ensure_ascii=False, indent=1))
    if not a.read and a.actions:
        acts = json.loads(a.actions)
        new = build_click_record(rec, acts)
        print("写入后回读:", json.dumps(read_click_actions(new), ensure_ascii=False, indent=1))
        print("payload: %d → %d B" % (len(rec.payload), len(new.payload)))
