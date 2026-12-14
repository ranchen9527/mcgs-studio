# -*- coding: utf-8 -*-
"""从工程导出读控件「变量绑定」→ 工程JSON字段（B 线入口的变量部分）。

覆盖（实测结构，全部走 native 解析器，不猜偏移）：
- 通用动画块 `CommonEnvelope.animations`：
    CAniOutput  → 显示输出（expression / off_text / on_text / fields）—— 标签、按钮、输入框等
    CAniVisible → 可见度变量（mode）
    CAniInput   → 输入框的取值范围/表达式（部分）
- 动画显示 0x502a：MultiState tail = u32 显示模式 + CString 显示变量 + u32 位号
- 动画按钮 0x5028：MultiState 中的 MultiButtonTail
    input_expression  → 显示变量（input_words: [id, 显示模式, 类型, 位号]）
- 输入框 0x5025：InputRecord 的表达式

输出字段（工程JSON v2）：
    displayVar / displayMode(value|bit) / displayBit
    visibleVar / inputVar / offText / onText

用法（作为库）：
    from binding_reader import read_window_bindings
    bind = read_window_bindings(export_dir)     # {(窗口名, 控件名): {...}}
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import math
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import path_resolve as PR  # noqa: E402


_MOD = {}


def _native():
    if _MOD:
        return _MOD
    sk = PR.find_offline_skill()
    sys.path.insert(0, str(sk / "scripts" / "native"))
    _MOD["mwa"] = importlib.import_module("mcs_window_archive")
    _MOD["zip"] = importlib.import_module("mcgs_native_zip")
    _MOD["style"] = importlib.import_module("原生界面样式")
    _MOD["mit"] = importlib.import_module("mcs_input_text")
    return _MOD


def _from_animations(env) -> dict:
    """通用动画块：CAniOutput（显示输出）/ CAniVisible（可见度）。"""
    out = {}
    anims = getattr(env, "animations", None) or []
    for a in anims:
        if not isinstance(a, dict):
            # 兼容对象形式
            a = getattr(a, "__dict__", {}) or {}
        cls = a.get("class_name")
        expr = a.get("expression") or ""
        if cls == "CAniOutput" and expr:
            out["displayVar"] = expr
            f = a.get("fields") or []
            # fields[0]: 1=数值 2=字符 0=开关（与 create 的 output feature 同源）
            if f:
                out["displayMode"] = "value" if f[0] in (1, 0) else "string"
            if a.get("off_text") or a.get("on_text"):
                out["offText"] = a.get("off_text") or ""
                out["onText"] = a.get("on_text") or ""
        elif cls == "CAniVisible" and expr:
            out["visibleVar"] = expr
            mode = a.get("mode")
            if mode is not None:
                out["visibleMode"] = int(mode)
    return out


def _from_multidis(rec, style) -> dict:
    """动画显示 0x502a：tail = u32 mode + CString var + u32 bit。"""
    out = {}
    try:
        env = style.CommonEnvelope.parse(rec)
        raw = env.content if hasattr(env, "content") else b""
        from mcs_window_archive import Reader
        from mcs_button_control import CString
        r = Reader(raw)
        # content 前段是状态数据，tail 需从 MultiState 的 tail 取
        ms = style.MultiState.parse(env.project_without_animations())
        tail = getattr(ms, "tail", b"") or b""
        if tail:
            rt = Reader(tail)
            mode = rt.u32()
            name = CString.parse(rt)
            bit = rt.u32()
            if name.value:
                out["displayVar"] = name.value
                out["displayMode"] = "bit" if mode == 1 else "value"
                out["displayBit"] = int(bit)
    except Exception:
        pass
    return out


def _from_button_tail(rec, style) -> dict:
    """Read the animation button display binding and its bit number."""
    if rec.type_id != 0x5028:
        return {}
    try:
        multi = style.MultiState.parse(rec)
        tail = style.MultiButtonTail.parse(multi.tail)
        if tail.input_expression.value:
            return {
                "displayVar": tail.input_expression.value,
                "displayMode": "bit" if tail.input_words[1] == 1 else "value",
                "displayBit": int(tail.input_words[3]),
            }
    except (ValueError, UnicodeError):
        pass
    return {}


def animation_button_output(tail):
    """Read the animation button's independent setting action using the writer's codes."""
    from control_patch import ABTN_BOOL_OPS, ABTN_CATEGORY, ABTN_VALUE_OPS

    if not tail.output_expression.value:
        return {}
    same, _, op, operand, upper, lower, delay, interval = struct.unpack_from("<IIIfffII", tail.rest)
    category = next((key for key, code in ABTN_CATEGORY.items() if code == tail.output_words[1]), None)
    table = ABTN_VALUE_OPS if category == "value" else ABTN_BOOL_OPS
    operation = next((key for key, code in table.items() if code == op), None)
    bit = tail.output_words[3]
    if category is None or operation is None or same not in (0, 1) or (category == "bit" and bit > 31):
        raise ValueError("动画按钮设置变量包含未识别的类别、操作或位号")
    result = {"output_binding": tail.output_expression.value, "output_category": category,
              "same_variable": bool(same), "op": operation}
    if category == "bit":
        result["output_bit"] = bit
    if category == "value":
        if not all(map(math.isfinite, (operand, upper, lower))):
            raise ValueError("动画按钮设置变量包含非有限数值")
        values = dict(operand=operand, upper=upper, lower=lower, delay=delay, interval=interval)
        fields = {
            "set_const": ("operand",), "add": ("operand", "upper"), "sub": ("operand", "lower"),
            "inc": ("operand", "upper", "delay", "interval"),
            "dec": ("operand", "lower", "delay", "interval"),
        }
        active = () if operation == "switch_segment" else fields.get(operation, values)
        result.update({key: values[key] for key in active})
    return result


def _from_input(rec, style, mit) -> dict:
    """输入框 0x5025：输入变量（InputRecord.variable）。"""
    out = {}
    try:
        env = style.CommonEnvelope.parse(rec)
        q = mit.InputRecord.parse(env.project_without_animations())
        v = getattr(q, "variable", None)
        if v is not None:
            val = getattr(v, "value", v)
            if val:
                out["inputVar"] = val
        ee = getattr(q, "enabled_expression", None)
        if ee is not None and getattr(ee, "value", ""):
            out["enabledExpression"] = ee.value
    except Exception:
        pass
    return out


def read_control_binding(rec, tid: int) -> dict:
    M = _native()
    style, mit = M["style"], M["mit"]
    env = style.CommonEnvelope.parse(rec)
    out = _from_animations(env)
    if tid == 0x502A:
        out.update(_from_multidis(rec, style))
    elif tid in (0x5027, 0x5028):
        out.update(_from_button_tail(rec, style))
    elif tid == 0x5025:
        out.update(_from_input(rec, style, mit))
    return {k: v for k, v in out.items() if v not in (None, "")}


def read_window_bindings(export_dir: Path) -> dict:
    """{(窗口名, 控件名): 绑定字段}"""
    M = _native()
    mwa, zipmod, style = M["mwa"], M["zip"], M["style"]
    export_dir = Path(export_dir)
    idx = json.loads((export_dir / "index.json").read_text(encoding="utf-8-sig"))
    out = {}
    for row in idx.get("rows", []):
        if row.get("table") != "WndUser":
            continue
        wname = row.get("strName")
        f = row.get("lbObjects", {}).get("file")
        if not f:
            continue
        raw = (export_dir / f).read_bytes()
        if raw.startswith(getattr(zipmod, "MARKER", b"")):
            raw = zipmod.unpack(raw)
        w = mwa.WindowArchive.parse(raw)
        for c in w.controls:
            try:
                nm = style.CommonEnvelope.parse(c).name.value
                b = read_control_binding(c, c.type_id)
            except Exception:
                continue
            if b:
                out[(wname, nm)] = b
    return out



def read_variables(export_dir: Path) -> list:
    """读工程变量表（System 表 ObjData），返回工程JSON variables 结构。"""
    M = _native()
    from native_tool import pro_format
    export_dir = Path(export_dir)
    idx = json.loads((export_dir / "index.json").read_text(encoding="utf-8-sig"))
    row = next((r for r in idx.get("rows", [])
                if r.get("table") == "System"
                and (r.get("row_key") or r.get("key")) == "ObjData"), None)
    if not row:
        return []
    blob = row.get("lbContext", {}).get("file")
    if not blob:
        return []
    raw = (export_dir / blob).read_bytes()
    if raw.startswith(getattr(M["zip"], "MARKER", b"")):
        raw = M["zip"].unpack(raw)
    pf = pro_format()
    try:
        vars_ = pf.variables(raw)
    except Exception:
        return []
    kind_name = {1: "整数", 2: "浮点", 3: "字符", 0: "开关", 0xFFFFFFFF: "组对象"}
    out = []
    names = {v['id']: v['name'] for v in vars_}
    for v in vars_:
        nm = v.get("name") or ""
        if not nm:
            continue
        item = {
            "name": nm,
            "id": v.get("id"),                  # 变量 id（CAniClick/动作写入需要）
            "type": kind_name.get(v.get("kind"), "整数"),
            "init": v.get("initial", 0),
            "origin": "system" if nm.startswith("$") else "ui",
            "note": v.get("note", ""),
            "unit": v.get("unit", ""),
            "power_hold": bool(pf.u32(v['prefix'], 12)),
        }
        if v['kind'] == 0xFFFFFFFF:
            item.pop('init')
            members, by_name, *_ = pf.variable_extension(v)
            if by_name or all(ident in names for ident in members):
                item['members'] = members if by_name else [names[ident] for ident in members]
            item['save'] = {name: pf.u32(v['prefix'], offset) for name, offset in pf.GROUP_SAVE_OFFSETS.items()}
        else:
            item.update({k: val for k, val in pf.variable_properties(v).items() if val})
        out.append(item)
    return out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="读工程里的变量绑定与变量表")
    ap.add_argument("--export", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    bind = read_window_bindings(Path(a.export))
    vars_ = read_variables(Path(a.export))
    res = {"bindings": {"%s/%s" % k: v for k, v in bind.items()},
           "variables": vars_,
           "counts": {"bindings": len(bind), "variables": len(vars_)}}
    text = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print("bindings=%d variables=%d -> %s" % (len(bind), len(vars_), a.out))
    else:
        print(text[:2000])
