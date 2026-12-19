"""Compare only capabilities with an explicit MCP reader and writer."""
from __future__ import annotations

import copy
import json
import os
import shutil
import struct
import sys
import tempfile
from collections import Counter
from pathlib import Path

import convert as C
from incremental_windows import names_by_id, rename_baseline, rename_targets, window_targets
sys.path.insert(0, str(C.NATIVE_TOOL.parent))
sys.path.insert(0, str(C.NATIVE_TOOL.parent / "native"))
from label_output_format import FORMAT_KEYS, decode_numeric_format, numeric_format, output_fields
from mcp_backup import backup_mcp
from native_tool import pro_format
from variable_properties import GROUP_SPACE_DEFAULT, SETTINGS, group_save_values, normalize
import sync_properties as SP

BUTTON_FIELDS = {"actions", "openWindow", "closeWindow", "windowAction", "dataAction",
                 "systemAction", "pressScript", "releaseScript"}
LABEL_FIELDS = {"showOutput", "expression", "outputType", "displayVar", "offText", "onText"} | FORMAT_KEYS
NATIVE_CONTROL_COLORS = {"输入框": {"fill", "color", "borderType"},
                         "组合框": {"textColor", "oddBg", "evenBg"}}
ALIGNMENT_FIELDS = set(SP.COMPOUND_FIELDS["alignment"])
MANAGED = {**NATIVE_CONTROL_COLORS, "标准按钮": BUTTON_FIELDS, "动画按钮": {"mouseDownScript"},
           "标签": LABEL_FIELDS | ALIGNMENT_FIELDS,
           "输入框": NATIVE_CONTROL_COLORS["输入框"] | ALIGNMENT_FIELDS}
OPS = ["set1", "set0", "invert", "press_release_1_0", "press_release_0_1"]
VAR_TYPES = {1: "整数", 2: "浮点数", 3: "字符串", C.GROUP_KIND: "组对象"}
SAVE_OFFSETS = pro_format().GROUP_SAVE_OFFSETS
NAMES = {"openWindow": "打开窗口", "closeWindow": "关闭窗口", "data": "变量操作及位号",
         "print": "打印", "exit": "退出运行环境", "pressScript": "按下脚本", "releaseScript": "抬起脚本",
         "output": "显示输出", "variable": "变量", "type": "变量类型", "note": "注释",
         "unit": "单位", "init": "初值", "power_hold": "掉电保持", "members": "组成员",
         "pointer": "指针", "alarms": "报警规则", "name": "窗口名称",
         "startWindow": "启动窗口", "size": "窗口尺寸", "bg": "窗口背景",
         "child": "子窗口设置", "refWindow": "公共窗口引用", "rect": "位置与尺寸",
         "text": "静态文字", "fill": "填充", "border": "边线", "color": "文字颜色",
         "borderType": "边框类型", "textColor": "文字颜色", "oddBg": "奇行背景", "evenBg": "偶行背景",
         "visibility": "可见度", "inputVar": "输入变量", "inputRange": "输入范围", "unitSettings": "显示单位",
         "alignment": "水平与垂直对齐",
         "alarmObject": "报警对象",
         "security": "安全条件", "buttonAppearance": "按钮两态外观", "displayBinding": "显示变量与方式",
         "mouseDownScript": "鼠标按下脚本", "outputBinding": "设置变量与操作",
         "direction": "方向", "tipPercent": "顶点位置",
         "windowObject": "窗口", "controlObject": "构件", "controlOrder": "构件层级",
         "nativeGroup": "原生组合",
         **{k: "存盘/" + n for k, n in zip(SAVE_OFFSETS, ("空间", "方式", "空间勾选", "周期"))}}
UNKNOWN = object()
EMPTY_VARIABLE_SETTINGS = {"pointer": None, "alarms": []}


def row_key(path):
    return json.dumps(path, ensure_ascii=False, separators=(",", ":"))


def order_summary(before, after):
    """Describe a detectable single move without listing the shifted neighbours."""
    first = next((i for i, (left, right) in enumerate(zip(before, after)) if left != right), None)
    if first is None:
        return "调整构件层级"
    moves = []
    for name in (before[first], after[first]):
        old, new = before.index(name), after.index(name)
        candidate = before.copy()
        candidate.insert(new, candidate.pop(old))
        if candidate == after:
            moves.append((name, new))
    if len(moves) != 1:
        if len(moves) == 2:
            if first == 0:
                return f"底层改为 {after[0]}"
            if first == len(after) - 2:
                return f"顶层改为 {after[-1]}"
        return "调整构件层级"
    name, new = moves[0]
    if new == 0:
        return f"{name} 置底"
    if new == len(after) - 1:
        return f"{name} 置顶"
    return f"调整 {name} 的层级"


def same_value(field, before, after):
    if field == "alarms" and isinstance(before, list) and isinstance(after, list):
        def effective(rules):
            return [{"enabled": False} if rule.get("enabled") is False else rule for rule in rules]
        return effective(before) == effective(after)
    return before == after


def button_action_kind(item):
    action = item.get("action")
    action = {"open_window": "openWindow", "close_window": "closeWindow"}.get(action, action)
    return "data" if action in OPS else action


def button_source(control):
    actions = dict.fromkeys(("openWindow", "closeWindow", "data", "print", "exit"))
    for item in control.get("actions") or []:
        kind, action, target = button_action_kind(item), item.get("action"), item.get("target")
        if kind in ("openWindow", "closeWindow") and target:
            actions[kind] = {"action": kind, "target": target}
        elif action in OPS and target and actions["data"] is None:
            actions["data"] = dict(action=action, target=target)
            if item.get("bit") is not None:
                actions["data"]["bit"] = int(item["bit"])
        elif action in ("print", "exit"):
            actions[action] = {"action": action}
    legacy = control.get("windowAction") or {}
    for name in ("openWindow", "closeWindow"):
        item = control.get(name) or (legacy if (legacy.get("action") == "close") == (name == "closeWindow") else {})
        if actions[name] is None and item.get("window"):
            actions[name] = dict(action=name, target=item["window"])
    item = control.get("dataAction") or {}
    if actions["data"] is None and item.get("target", item.get("var")):
        actions["data"] = dict(action=item.get("action", item.get("op", "set1")),
                               target=item.get("target", item.get("var")))
        if item.get("bit") is not None:
            actions["data"]["bit"] = int(item["bit"])
    system = control.get("systemAction")
    if system in ("print", "exit"):
        actions[system] = {"action": system}
    return {**actions, **{key: str(control.get(key) or "") for key in ("pressScript", "releaseScript")}}


def button_native(record, wins, variables):
    from label_create import SYSTEM_ACTIONS
    from mcs_button_control import ButtonArchive
    from 原生界面样式 import CommonEnvelope

    ctl = ButtonArchive.parse(CommonEnvelope.parse(record).project_without_animations())
    props = ctl.metadata.properties
    result = {"pressScript": props.press_script.value, "releaseScript": ctl.release_script.value}
    slots = {"openWindow": 1, "closeWindow": 2, "print": 4, "exit": 6, "data": 7}
    for key, slot in slots.items():
        name = ctl.action_texts.items[slot].value
        ident = ctl.action_ids.items[slot]
        mode = ctl.action_modes.items[slot]
        if not mode:
            result[key] = None
        elif key in ("openWindow", "closeWindow") and mode == 1 and wins.get(name) == ident:
            result[key] = dict(action=key, target=name)
        elif key in SYSTEM_ACTIONS and (slot, name, ident) == SYSTEM_ACTIONS[key] and mode == 1:
            result[key] = dict(action=key)
        elif key == "data" and 0x80000000 <= mode < 0x80000000 + len(OPS) and variables.get(name) == ident:
            action = dict(action=OPS[mode - 0x80000000], target=name)
            if props.action_words[1]:
                bit = props.action_parameters[4] - 1
                if props.action_words[1] != 1 or props.action_parameters[2] != 0xffffffff or not 0 <= bit <= 31:
                    result[key] = UNKNOWN
                    continue
                action["bit"] = bit
            result[key] = action
        else:
            result[key] = UNKNOWN
    return result


def label_source(control):
    expression = control.get("expression", control.get("displayVar")) or ""
    # An enabled CAniOutput can have a blank expression and a configured format.
    if not control.get("showOutput"):
        return None
    fields = output_fields(control)
    value = dict(showOutput=True, expression=expression, outputType=("switch", "number", "string")[fields[0]])
    if fields[0] == 0:
        value.update(offText=control.get("offText", "关"), onText=control.get("onText", "开"))
    if fields[0] == 1:
        fmt = (numeric_format(control) or numeric_format({"numberFormat": 3}))["numeric_format"]
        value.update(decode_numeric_format(fmt["format"], fields[1], fields[2], fmt["round_half"]))
    return value


def label_native(record):
    from mcs_input_text import LabelRecord
    from 原生界面样式 import CommonEnvelope

    envelope = CommonEnvelope.parse(record)
    if record.type_id != 0x5008:
        return UNKNOWN
    items = [a for a in envelope.animations if a["class_name"] == "CAniOutput"]
    if not items:
        return None
    if len(items) != 1:
        return UNKNOWN
    item = items[0]
    mode, decimals, digits, _ = item["fields"]
    if mode not in (0, 1, 2):
        return UNKNOWN
    value = dict(showOutput=True, expression=item["expression"], outputType=("switch", "number", "string")[mode])
    if mode == 0:
        value.update(offText=item["off_text"], onText=item["on_text"])
    if mode == 1:
        raw = LabelRecord.parse(envelope.project_without_animations()).appearance_prefix
        # Integer labels retain inactive decimal and rounding settings in native files.
        # Compare the active radix and width without rewriting those saved settings.
        if raw[5] in (0, 1, 2):
            decimals = 0
        value.update(decode_numeric_format(raw[5], decimals, digits,
                                           raw[4] if decimals != 0xffffffff and raw[5] == 0xffffffff else 0))
    try:
        return value if label_source(value) == value else UNKNOWN
    except (ValueError, KeyError):
        return UNKNOWN


def variable_native(rows):
    pf = pro_format()
    ids = {r["id"]: r["name"] for r in rows}
    result = {}
    for r in rows:
        kind, name = r["kind"], r["name"]
        if kind not in VAR_TYPES or name.startswith("$"):
            continue
        prefix = r["prefix"]
        value = dict(name=name, type=VAR_TYPES[kind], note=r["note"], unit=r["unit"],
                     power_hold=bool(struct.unpack_from("<I", prefix, 12)[0]))
        if kind == C.GROUP_KIND:
            members, by_name, *_ = pf.variable_extension(r)
            value["members"] = (members if by_name else
                                [ids[i] for i in members] if all(i in ids for i in members) else UNKNOWN)
            value["save"] = {k: struct.unpack_from("<I", prefix, off)[0] for k, off in SAVE_OFFSETS.items()}
        else:
            value["init"] = str(r["initial"])
            properties = pf.variable_properties(r)
            value["pointer"] = properties.get("pointer", UNKNOWN)
            if kind in (1, 2):
                value["alarms"] = properties.get("alarms", UNKNOWN)
        result[name] = value
    return result


def variable_source(value):
    kind = C._TYPE_KIND.get(value.get("type", "整数"))
    normalized = dict(value, type=VAR_TYPES.get(kind, value.get("type")))
    normalized.update(normalize(value, numeric=kind in (1, 2), scalar=kind in (1, 2, 3)))
    for key in ("unit", "note", "init"):
        if key in value:
            normalized[key] = str(value[key] if value[key] is not None else "")
    if "save" in value:
        normalized["save"] = group_save_values(value["save"])
    return normalized


def scan(spec, mcp, export_dir, base=None, *, variables=True, bulk=False, structure_base=None, pending_names=False):
    """Return read-only differences and fields proven equal in the actual file."""
    from 原生界面样式 import CommonEnvelope, GroupArchive, simple_brush_preview, split_static_group

    sha, wins, idx = C.index_meta(export_dir)
    renames = names_by_id(spec, wins, allow_missing=True)
    actual_name = {name: old for old, name in renames.items()}
    native_rows = C.read_mcp_variables(mcp)
    variable_ids = {r["name"]: r["id"] for r in native_rows}
    source_kinds = {v["name"]: C._TYPE_KIND.get(v.get("type")) for v in spec.get("variables", [])}
    agreed, diffs, deletions, replacements = {}, [], [], []
    base = base or {}
    base_objects = None if structure_base is None else set(structure_base)

    def read_group(record, position):
        from common_properties import read_common
        from pipeline.ctrl_fields import parse_controls
        from spec2_to_source import project_control_appearance

        def project(node, z):
            fields, = parse_controls([node])
            if fields.get("image"):
                raise ValueError("组合内嵌图片须从 MCP 导入提取")
            control = project_control_appearance(fields)
            control["z"] = z
            control["nativeCommon"] = read_common(node)
            if control["kind"] in ("矩形", "圆角矩形", "椭圆", "标签"):
                control.setdefault("fill", None)
            if control["kind"] in ("矩形", "圆角矩形", "椭圆", "直线", "标签"):
                control.setdefault("border", None)
            if node.type_id in (0x5039, 0x503a):
                group = GroupArchive.read_container(node)
                control["nativeChildren"] = [project(child, i) for i, child in enumerate(group.children)]
                control["_nativeGroupDigest"] = C.sha(node.payload)
                control["canSplitNativeGroup"] = True
            elif (brush := simple_brush_preview(CommonEnvelope.parse(node))) is not None:
                control["nativeBrush"] = brush
            return control

        split_static_group(record)  # Verify that every child is a supported relocatable record.
        return project(record, position)

    def read_control(record, position):
        plain = SP.importable_control(record, position)
        if plain is not None or not bulk:
            return plain
        try:
            if record.type_id in (0x5039, 0x503a):
                return read_group(record, position)
            kind = next((kind for kind in C.KIND_TYPE | SP.PANEL_TYPES | SP.PLUGIN_KINDS
                         if SP.matches_control(kind, record, C.KIND_TYPE)), None)
            if kind is None:
                return None
            env = CommonEnvelope.parse(record)
            fields = SP.control_properties(kind, env)
            if not env.name.value or "rect" not in fields:
                return None
            control = dict(kind=kind, name=env.name.value, z=position)
            if kind in SP.PANEL_TYPES or kind in SP.PLUGIN_KINDS or kind == "组合框":
                control["template"] = True
            for key, value in fields.items():
                SP.apply_control_value(control, key, value)
            if kind in ("矩形", "圆角矩形", "椭圆") and (brush := simple_brush_preview(env)) is not None:
                control["nativeBrush"] = brush
            if kind == "标签":
                output = label_native(record)
                if output is not UNKNOWN:
                    control.update(output or {"showOutput": False})
            elif kind == "标准按钮":
                try:
                    funcs = button_native(record, wins, variable_ids)
                except (ValueError, KeyError, IndexError, UnicodeError, struct.error):
                    pass  # Only the verified common properties can be imported for this button.
                else:
                    control["actions"] = [value for key, value in funcs.items() if isinstance(value, dict)]
                    control.update({key: funcs[key] for key in ("pressScript", "releaseScript")})
            return control
        except (ValueError, KeyError, IndexError, UnicodeError, struct.error):
            return None
    if renames:
        mapped = {}
        for key, value in base.items():
            path = json.loads(key)
            if path[0] in ("window", "control"):
                path[1] = renames.get(path[1], path[1])
                if isinstance(value, dict) and value.get("action") in ("openWindow", "closeWindow"):
                    control = {"actions": [copy.deepcopy(value)]}
                    rename_targets(control, renames)
                    value = control["actions"][0]
            mapped[row_key(path)] = value
        base = mapped

    def compare(path, desired, actual, *, missing_variable=False, add_setting=False, preserve=False,
                import_only=False, compact=False, json_authority=False, kind=None):
        field = path[-1]
        key = row_key(path)
        if actual is not UNKNOWN and same_value(field, desired, actual):
            agreed[key] = actual
            return
        if actual is UNKNOWN and not desired and field not in (*SETTINGS, "mouseDownScript"):
            return
        if actual is UNKNOWN or path[-1] == "type":
            state = "blocked"
        elif preserve:
            state = "mcp"
            if bulk:
                if key not in base:
                    state = "review"
                elif same_value(field, actual, base[key]):
                    state = "json"
        elif missing_variable:
            state = "json"
        elif key not in base:
            state = "json" if add_setting else "review"
        elif same_value(field, actual, base[key]):
            state = "json"
        elif same_value(field, desired, base[key]):
            state = "mcp"
        else:
            state = "conflict"
        row = dict(id=key, path=path, title=NAMES[field], state=state,
                   json=desired, mcp=None if actual is UNKNOWN else actual,
                   can_import=state != "blocked" and not missing_variable,
                   can_export=state != "blocked" and not preserve and not import_only)
        if path[0] == "variable" and field == "alarms" and actual is UNKNOWN:
            row["reason"] = "原生报警规则超出当前可同步范围"
        if compact:
            row["compact"] = True
        if kind:
            row["kind"] = kind
        if json_authority and row["can_export"]:
            row["auto_export"] = True
        diffs.append(row)
        return row

    def compare_save(path, configured, observed):
        desired = {**observed, **configured}
        def field_row(key):
            if key in configured:
                return compare([*path, key], configured[key], observed[key])

        mode = field_row("save_flag")
        if not desired["save_flag"] or not observed["save_flag"]:
            if mode is not None:
                for side, values, settings in (("json", configured, desired), ("mcp", observed, observed)):
                    if settings["save_flag"]:
                        keys = ["save_period", "save_space_on"]
                        if settings["save_space_on"]:
                            keys.append("save_space")
                        mode[f"{side}_save"] = {key: values[key] for key in keys if key in values}
            return

        field_row("save_period")
        checkbox = field_row("save_space_on")
        if desired["save_space_on"] and observed["save_space_on"]:
            field_row("save_space")
        elif checkbox is not None:
            if desired["save_space_on"] and "save_space" in configured:
                checkbox["json_save"] = {"save_space": configured["save_space"]}
            if observed["save_space_on"]:
                checkbox["mcp_save"] = {"save_space": observed["save_space"]}

    def structural(path, desired, actual, action):
        row = compare(path, desired, actual, import_only=True, preserve=True)
        row["structure"] = action
        classify_structure(row)
        if path[0] == "control" and action == "add":
            row["kind"] = actual["kind"]

    def classify_structure(row):
        if not bulk:
            return
        path = row["path"]
        key = row["id"]
        in_mcp = row["mcp"] is not None
        if in_mcp == (row["json"] is not None):
            return
        previous_key = key
        if path[0] == "control":
            previous_key = row_key([path[0], actual_name.get(path[1], path[1]), *path[2:]])
        if base_objects is not None:
            present_before = key in base_objects or previous_key in base_objects
        elif base.get(key) is True:
            present_before = True
        else:
            row["state"] = "review"
            return
        row["state"] = "json" if in_mcp == present_before else "mcp"

    window_names = {window["name"] for window in spec.get("windows", [])}
    windows_by_id = {ident: renames.get(name, name) for name, ident in wins.items()}
    window_rows = {row["strName"]: row for row in idx["rows"] if row["table"] == "WndUser"}
    try:
        startup = SP.startup_window(export_dir, idx, wins)
    except (ValueError, UnicodeError, struct.error):
        startup = None
    startup = renames.get(startup, startup)
    child_repairs = []
    registered = None
    if not bulk:
        from wndcontrol_startup import child_ids
        master = next((r for r in idx["rows"] if r["table"] == "WndControl" and r.get("iID") == 1), None)
        if master:
            registered = set(child_ids((export_dir / master["lbObjects"]["file"]).read_bytes()))
    extra_windows = set(wins) - {actual_name.get(name, name) for name in window_names}
    importable_names = set()
    if extra_windows:
        from window_add import default_record
        template = default_record(first=True)
        for name in sorted(extra_windows):
            if (value := SP.importable_window(export_dir, window_rows[name], template, read_control)) is not None:
                structural(["window", name, "windowObject"], None, value, "add")
                importable_names.add(name)

    if startup in window_names or startup in importable_names:
        compare(["project", "工程", "startWindow"], spec["project"].get("startWindow", ""), startup, import_only=True)

    for window in spec.get("windows", []):
        name = window["name"]
        old = actual_name.get(name, name)
        path = ["window", name]
        if old not in wins:
            if bulk or window.get("wid") is not None or base.get(row_key([*path, "windowObject"])) is True:
                structural([*path, "windowObject"], True, None, "remove")
            continue
        agreed[row_key([*path, "windowObject"])] = True
        compare([*path, "name"], name, old, import_only=True)
        try:
            props = SP.window_properties(export_dir, window_rows[old])
        except (ValueError, UnicodeError, struct.error):
            props = None
        if props is not None:
            if (bulk or "size" in window) and all(type(size) is int and size > 0 for size in props["size"]):
                compare([*path, "size"], window.get("size"), props["size"], import_only=True, compact=True)
            if (bulk or "bg" in window) and 0 <= props["bg"] <= 0xffffff:
                background = window.get("bg")
                compare([*path, "bg"], background, SP.rgb(props["bg"]), import_only=background is None,
                        json_authority=background is not None, compact=True)
            if not props["child"] or props["childMode"] in (0, 1, 2):
                desired_child = {"child": bool(window.get("child"))}
                if desired_child["child"]:
                    desired_child["childMode"] = window.get("childMode", 1)
                native_child = {"child": props["child"]}
                if native_child["child"]:
                    native_child["childMode"] = props["childMode"]
                compare([*path, "child"], desired_child, native_child, import_only=True)
                if (registered is not None and "child" in window and desired_child["child"] == props["child"]
                        and (wins[old] in registered) != props["child"]):
                    child_repairs.append(dict(window=name, child=props["child"]))
            ref_id = props["refPublicId"]
            ref = "" if ref_id is None else windows_by_id.get(ref_id)
            if ref == "" or ref in window_names or bulk and ref in importable_names:
                compare([*path, "refWindow"], window.get("refWindow", ""), ref, import_only=True)

        controls = window.get("controls", [])
        try:
            records = C.window_control_records(export_dir, idx, wins[old])
        except (ValueError, UnicodeError, struct.error):
            continue
        by_name = {}
        uncertain = False
        for position, rec in enumerate(records):
            try:
                env = CommonEnvelope.parse(rec)
            except (ValueError, UnicodeError):
                uncertain = True
                continue
            by_name.setdefault(env.name.value, []).append((rec, env, position))
        if pending_names:
            # 仅导出前按原身份匹配。最终回读必须检查文件中真实的名称。
            aliases = {}
            for ctl in controls:
                source = ctl.get("_nativeControlName")
                if source and source in by_name:
                    if source in aliases:
                        raise ValueError(f"重复使用原构件名：{name}/{source}")
                    aliases[source] = ctl["name"]
            mapped = {aliases.get(key, key): value for key, value in by_name.items()}
            if len(mapped) != len(by_name):
                raise ValueError(f"窗口 {name} 改名后重名")
            by_name = mapped
        source_names = Counter(ctl["name"] for ctl in controls)
        if not uncertain and all(value == 1 for value in source_names.values()) and all(
            len(value) == 1 for value in by_name.values()
        ) and source_names.keys() == by_name.keys():
            order = compare([*path, "controlOrder"], list(source_names), list(by_name), json_authority=True)
            if order is not None:
                before, after = (order["json"], order["mcp"]) if bulk else (order["mcp"], order["json"])
                order["order_summary"] = order_summary(before, after)
        deletions.extend([name, control_name] for control_name in sorted(by_name.keys() - source_names.keys()))
        unreadable_group = False
        for control_name in sorted(by_name.keys() - source_names.keys()):
            matches = by_name[control_name]
            if len(matches) == 1 and (value := read_control(matches[0][0], matches[0][2])) is not None:
                structural(["control", name, control_name, "controlObject"], None, value, "add")
            elif bulk and any(record.type_id in (0x5039, 0x503a) for record, _, _ in matches):
                unreadable_group = True
                row = compare(["control", name, control_name, "nativeGroup"], True, UNKNOWN, kind="原生组合")
                row["reason"] = "组合含当前无法完整同步的原生属性，窗口中的删除暂不应用"
        for ctl in controls:
            kind = ctl["kind"]
            matches = by_name.get(ctl["name"], [])
            cpath = ["control", name, ctl["name"]]
            if not matches:
                matched_before = base.get(row_key([*cpath, "controlObject"])) is True or row_key([*cpath, "rect"]) in base
                if not (uncertain or unreadable_group) and source_names[ctl["name"]] == 1 and (bulk or matched_before):
                    structural([*cpath, "controlObject"], True, None, "remove")
                    diffs[-1]["kind"] = kind
                continue
            if len(matches) == 1 and not bulk:
                record = matches[0][0]
                kinds = C.KIND_TYPE | SP.PANEL_TYPES | SP.PLUGIN_KINDS
                if kind in kinds and not SP.matches_control(kind, record, C.KIND_TYPE):
                    old_kind = next((k for k in kinds if SP.matches_control(k, record, C.KIND_TYPE)), None)
                    if not old_kind:
                        raise ValueError(f"{name}/{ctl['name']} 的原生类型无法安全替换，请先核对原工程")
                    replacements.append(dict(window=name, control=ctl["name"], before=old_kind, after=kind))
                    continue
            if bulk and len(matches) == 1:
                record, envelope, position = matches[0]
                source_group = kind in ("type_5039", "type_503a")
                native_group = record.type_id in (0x5039, 0x503a)
                if source_group or native_group:
                    same_type = kind == f"type_{record.type_id:04x}" and native_group
                    digest = ctl.get("_nativeGroupDigest")
                    changed = not same_type or (digest is not None and digest != C.sha(record.payload))
                    if not changed and (digest is not None or ctl.get("nativeChildren")):
                        continue
                    value = read_control(record, position)
                    if not changed and value is None:
                        # Old imports omitted the digest when the native children could not be projected.
                        x, y, right, bottom = envelope.rect
                        if ctl.get("rect") == [x, y, right - x, bottom - y]:
                            continue
                    current = {key: ctl[key] for key in ("kind", "rect", "nativeChildren", "_nativeGroupDigest") if key in ctl}
                    compare([*cpath, "nativeGroup"], current, value if value is not None else UNKNOWN,
                            import_only=True, preserve=True, compact=True, kind="原生组合")
                    continue
            if len(matches) == 1 and source_names[ctl["name"]] == 1 and SP.matches_control(kind, matches[0][0], C.KIND_TYPE):
                agreed[row_key([*cpath, "controlObject"])] = True
                properties = SP.control_properties(kind, matches[0][1])
                if kind == "动画按钮" and "mouseDownScript" in ctl and "mouseDownScript" not in properties:
                    compare([*cpath, "mouseDownScript"], ctl["mouseDownScript"], UNKNOWN, kind=kind)
                for field, value in properties.items():
                    if field == "inputRange" and not bulk and source_kinds.get(ctl.get("inputVar")) not in (1, 2):
                        continue
                    current = SP.source_value(ctl, field, value)
                    if field == "buttonAppearance" and not bulk:
                        value = {key: val if key == "sameProps" else {k: v for k, v in val.items() if k in current.get(key, {})}
                                 for key, val in value.items() if key in current}
                    if field in ("visibility", "inputVar", "alarmObject"):
                        compare([*cpath, field], current or (None if field == "visibility" else ""), value,
                                json_authority=True, kind=kind)
                    elif field == "mouseDownScript" and (bulk or field in ctl):
                        compare([*cpath, field], current, value, preserve=field not in ctl, json_authority=True, kind=kind)
                    elif field == "outputBinding":
                        if bulk:
                            compare([*cpath, field], current, value, import_only=True, kind=kind)
                    elif field in SP.COMPOUND_FIELDS:
                        compare([*cpath, field], current, value, json_authority=True, kind=kind)
                    elif field == "buttonAppearance" or field in ctl or bulk or field in NATIVE_CONTROL_COLORS.get(kind, ()):
                        # Old imports may lack these fields or contain defaults.
                        auto_export = field not in NATIVE_CONTROL_COLORS.get(kind, ())
                        compare([*cpath, field], current, value, compact=True, json_authority=auto_export, kind=kind)
            if kind not in ("标准按钮", "标签"):
                continue
            button = kind == "标准按钮"
            desired = button_source(ctl) if button else {"output": label_source(ctl)}
            actual = {}
            if len(matches) == 1 and matches[0][0].type_id == (0x5027 if button else 0x5008):
                try:
                    actual = (button_native(matches[0][0], wins, variable_ids) if button
                              else {"output": label_native(matches[0][0])})
                    if button and renames:
                        for field in ("openWindow", "closeWindow"):
                            if isinstance(action := actual.get(field), dict):
                                rename_targets({"actions": [action]}, renames)
                except (ValueError, KeyError, IndexError, struct.error, UnicodeError):
                    pass
            for field, value in desired.items():
                compare([*cpath, field], value, actual.get(field, UNKNOWN), json_authority=True, kind=kind)

    if variables:
        native = variable_native(native_rows)
        requested = {v["name"]: variable_source(v) for v in spec.get("variables", [])
                     if v.get("name") and v.get("auto_create", True) and not v["name"].startswith("$")
                     and v.get("role") in (None, "menu_state")}
        variable_renames = {} if bulk else spec.get("_var_renames") or {}
        declared = {v.get("name") for v in spec.get("variables", [])}
        for name, desired in requested.items():
            old_name = None if bulk else variable_renames.get(name) or desired.get("_native_name")
            actual = native.get(name) if name in variable_ids else native.get(old_name)
            path = ["variable", name]
            exists = True if actual else UNKNOWN if name in variable_ids or desired["type"] not in VAR_TYPES.values() else None
            if bulk and exists is None:
                row = compare([*path, "variable"], True, None, import_only=True, preserve=True)
                row["operation"] = "remove"
                classify_structure(row)
                continue
            compare([*path, "variable"], True, exists, missing_variable=exists is None)
            if not actual:
                continue
            if bulk and desired["type"] != actual["type"] and all(value is not UNKNOWN for value in actual.values()):
                row = compare([*path, "variable"], desired["type"], actual, import_only=True, preserve=True)
                row["operation"] = "replace_type"
                continue
            compare([*path, "type"], desired["type"], actual["type"])
            if desired["type"] != actual["type"]:
                continue
            # With no native pointer or alarm to replace, an explicit setting can be added.
            no_native_settings = all(actual.get(k, empty) == empty for k, empty in EMPTY_VARIABLE_SETTINGS.items())
            if actual.get("save") and (bulk or desired.get("save")):
                configured = desired.get("save", {})
                if bulk:
                    configured = {"save_flag": 0, "save_space_on": 0, "save_period": 0,
                                  "save_space": GROUP_SPACE_DEFAULT, **configured}
                compare_save(path, configured, actual["save"])
            for field in ("note", "unit", "init", "power_hold", "members", *SETTINGS):
                if field in desired and field in actual:
                    compare([*path, field], desired[field], actual[field],
                            add_setting=field in SETTINGS and no_native_settings)
                elif field in SETTINGS and field in actual and actual[field] is not UNKNOWN:
                    compare([*path, field], EMPTY_VARIABLE_SETTINGS[field], actual[field], preserve=True)
                elif bulk and field in actual:
                    defaults = {"note": "", "unit": "", "init": "" if actual["type"] == "字符串" else "0",
                                "power_hold": False, "members": []}
                    compare([*path, field], defaults.get(field), actual[field], import_only=True)
        for name, actual in native.items():
            if name not in (declared if bulk else requested) and name not in variable_renames.values():
                row = compare(["variable", name, "variable"], None,
                              {k: v for k, v in actual.items() if v is not UNKNOWN}, preserve=True)
                classify_structure(row)
    json_only = [row["id"] for row in diffs if row["state"] == "json"]
    if bulk:
        # A verified JSON-only edit stays pending for export. Structural MCP
        # changes use their own rows and remain available for full sync.
        diffs = [row for row in diffs if row["state"] != "json"]
    return {"sha256": sha, "agreed": agreed, "rows": diffs, "renames": renames, "deletions": deletions, "replacements": replacements, "child_repairs": child_repairs,
            "json_changed": bool(json_only), "json_only": json_only}


def incremental_review(spec, baseline, diff, renames, variable_renames, agreed, *, verified_only=False):
    """List JSON-side candidates handled outside the selectable MCP field adapters."""
    previous = rename_baseline(baseline, renames)
    old_windows = {w["name"]: w for w in previous["windows"]}
    old_by_id = {w["wid"]: w for w in previous["windows"] if w.get("wid") is not None}
    missing_wins = {renames.get(name, name) for name in diff["windows"]["only_json"]}
    missing_controls = {(renames.get(r["window"], r["window"]), r["control"]) for r in diff["controls"]["only_json"]}
    names = {v["name"] for v in spec["variables"]}
    review = [dict(path=[name, "窗口名称"], before=old, after=name) for old, name in renames.items()]
    startup = spec.get("project", {}).get("startWindow")
    old_startup = baseline.get("project", {}).get("startWindow")
    if startup and startup != renames.get(old_startup, old_startup) and row_key(["project", "工程", "startWindow"]) not in agreed:
        review.append(dict(path=["工程", "启动窗口"], before=old_startup, after=startup))
    review.extend(dict(path=[name, "变量名称"], before=old, after=name)
                  for name, old in variable_renames.items() if name in names and old in diff["variables"]["only_mcp"])
    fields = {**NAMES, "childMode": "子窗口模式", "up": "抬起外观", "down": "按下外观", "image": "图片",
              "borderWidth": "边线宽度", "actions": "构件动作", "minValue": "输入下限", "maxValue": "输入上限",
              "enabledExpression": "使能表达式", "enabledWhen": "失效条件", "enabledInvert": "失效条件",
              "disabledStyle": "失效样式", "disabledAppearance": "失效样式", "states": "动画状态",
              "comboImages": "组合框图片", "binding": "显示绑定", "output_binding": "设置变量",
              "radius": "圆角", "fontSize": "字号", "align": "水平对齐", "valign": "垂直对齐"}
    security_fields = set(SP.COMPOUND_FIELDS["security"])

    def review_members(controls, old_controls, prefix):
        for member, prior in zip(controls, old_controls):
            if member.get("nativeChildren"):
                review_members(member["nativeChildren"], prior.get("nativeChildren", []), [*prefix, member["name"]])
                continue
            for field in sorted(member.keys() | prior.keys()):
                if member["kind"] == "输入框" and field == "text":
                    continue
                before, after = prior.get(field), member.get(field)
                if C.diff_controls({field: after}, {field: before}):
                    review.append(dict(path=[*prefix, member["kind"], member["name"], fields.get(field, field)],
                                       before=before, after=after))

    for window in spec["windows"]:
        name = window["name"]
        if name in missing_wins:
            continue
        ident = window.get("wid")
        old = old_windows.get(name, {})
        if ident is not None:
            if old.get("wid") not in (None, ident):
                raise ValueError(f"窗口 {name} 的 ID 与基线不一致，请先核对")
            old = old_by_id.get(ident, old)
        for field in ("child", "childMode", "size", "refWindow"):
            if field in ("childMode", "size") and not window.get("child"):
                continue
            if field in window and window[field] != old.get(field) and row_key(["window", name, field]) not in agreed:
                review.append(dict(path=[name, fields[field]], before=old.get(field), after=window[field]))
        old_controls = {c["name"]: c for c in old.get("controls", [])}
        for control in window.get("controls", []):
            ctl = control["name"]
            if (name, ctl) in missing_controls or control["kind"] == "外挂构件":
                continue
            before = old_controls.get(ctl, {})
            if control.get("nativeChildren"):
                member_baseline = control.get("_nativeMemberBaseline", before.get("nativeChildren", []))
                review_members(control["nativeChildren"], member_baseline, [name, ctl])
            managed = MANAGED.get(control["kind"], set())
            if control["kind"] == "输入框":
                managed = managed | {"text"}
            if not C.diff_controls({k: v for k, v in control.items() if k not in managed},
                                   {k: v for k, v in before.items() if k not in managed}):
                continue
            if verified_only:
                # A fresh bulk scan can prove changes against an older export snapshot equal.
                prefix = ["control", name, ctl]
                if not before and row_key([*prefix, "controlObject"]) in agreed:
                    continue
                managed = managed | {k for k in before.keys() | control.keys()
                                     if row_key([*prefix, k]) in agreed}
                for group, keys in SP.COMPOUND_FIELDS.items():
                    if row_key([*prefix, group]) in agreed:
                        managed.update(keys)
            for field in sorted((before.keys() | control.keys()) - managed - {"kind", "name", "z"}):
                if row_key(["control", name, ctl, field]) in agreed:
                    continue
                if field in security_fields and not (before.get("enabledExpression") or control.get("enabledExpression")):
                    continue
                if C.diff_controls({field: control.get(field)}, {field: before.get(field)}):
                    review.append(dict(path=[name, control["kind"], ctl, fields.get(field, field)], before=before.get(field), after=control.get(field)))
    return review


def choose(report, choices):
    rows = {row["id"]: row for row in report["rows"]}
    if any(key not in rows or not rows[key]["can_export"] for key in choices):
        raise ValueError("差异已更新，或所选项目无法写入 MCP")
    blocked = [r for r in rows.values() if r["state"] == "blocked" and r["path"][-1] == "type"]
    if blocked:
        raise ValueError("同名变量类型不一致：" + "、".join(r["path"][1] for r in blocked))
    unknown_events = [r for r in rows.values() if r["state"] == "blocked" and r["path"][-1] == "mouseDownScript"]
    if unknown_events:
        raise ValueError("无法安全修改动画按钮的鼠标按下事件：" + "、".join("/".join(r["path"][1:3]) for r in unknown_events))
    conflicts = [r for r in rows.values() if r["state"] == "conflict" and r["can_export"] and not r.get("auto_export") and r["id"] not in choices]
    if conflicts:
        raise ValueError("请先处理 JSON 和 MCP 同时修改的项目：" +
                         "、".join("/".join(r["path"][1:-1]) + "/" + r["title"] for r in conflicts[:5]))
    return [r for r in rows.values() if r["can_export"] and (r.get("auto_export") or r["state"] == "json" or r["id"] in choices)]


def variable_dependencies(spec):
    refs = set()
    for variable in spec["variables"]:
        refs.update(variable.get("members") or [])
        pointer = variable.get("pointer") or {}
        refs.update(pointer.get("targets") or [])
        refs.add(pointer.get("index"))
    for window in spec["windows"]:
        for control in window.get("controls", []):
            action = button_source(control).get("data") if control.get("kind") == "标准按钮" else None
            if action:
                refs.add(action["target"])
    declared = {variable["name"] for variable in spec["variables"]}
    return {name for name in refs - declared if isinstance(name, str) and name and not name.startswith("$")}


def apply_to_json(spec, rows, *, bulk=False):
    """Apply an explicitly selected set in one JSON revision."""
    result = copy.deepcopy(spec)
    windows = {w["name"]: w for w in result["windows"]}
    controls = {(w["name"], c["name"]): c for w in result["windows"] for c in w.get("controls", [])}
    variables = {v["name"]: v for v in result["variables"]}
    button_changes = {}
    renames = {}
    removed_windows = set()
    structural_changes = []
    for row in rows:
        group, name, *rest, field = row["path"]
        value = copy.deepcopy(row["mcp"])
        if row.get("structure"):
            structural_changes.append((group, name, rest, value))
            continue
        if group == "variable":
            if field == "variable":
                if value is None:
                    variables.pop(name, None)
                elif isinstance(value, dict):
                    variables[name] = dict(value, origin="ui")
            elif field in SAVE_OFFSETS:
                save = variables[name].setdefault("save", {})
                save[field] = value
                save.update(row.get("mcp_save", {}))
            else:
                variables[name][field] = value
        elif group == "project":
            result["project"][field] = value
        elif group == "window":
            if field == "name":
                renames[name] = value
            elif field == "controlOrder":
                windows[name]["controls"] = [controls[name, control] for control in value]
                for z, control in enumerate(windows[name]["controls"]):
                    control["z"] = z
            elif field == "child":
                windows[name].update(value)
            else:
                windows[name][field] = value
        elif field == "nativeGroup":
            control = controls[name, rest[0]]
            preserved = {key: control[key] for key in ("z", "locked") if key in control}
            control.clear()
            control.update(value, **preserved)
        elif row.get("compact") or field in SP.COMPOUND_FIELDS or field in ("visibility", "inputVar", "alarmObject", "mouseDownScript"):
            SP.apply_control_value(controls[name, rest[0]], field, value)
        elif field == "output":
            ctl = controls[name, rest[0]]
            for key in LABEL_FIELDS:
                ctl.pop(key, None)
            ctl.update(value or {"showOutput": False})
        else:
            target = (name, rest[0])
            ctl = controls[target]
            if field in ("pressScript", "releaseScript"):
                ctl[field] = value
            else:
                actions = button_changes.setdefault(target, button_source(ctl))
                actions[field] = value
    for target, fields in button_changes.items():
        ctl = controls[target]
        for key in BUTTON_FIELDS - {"actions", "pressScript", "releaseScript"}:
            ctl.pop(key, None)
        known = ("openWindow", "closeWindow", "data", "print", "exit")
        other = [a for a in ctl.get("actions") or [] if button_action_kind(a) not in known]
        ctl["actions"] = [fields[key] for key in known if fields[key] is not None] + other
    result["variables"] = list(variables.values())
    # Remove selected controls before using the MCP's positions for insertions.
    for group, name, rest, value in sorted(structural_changes, key=lambda change: (change[3] or {}).get("z", -1)):
        if group == "window":
            if value is None:
                removed_windows.add(name)
            else:
                result["windows"].append(value)
        elif value is None:
            windows[name]["controls"].remove(controls[name, rest[0]])
        else:
            windows[name].setdefault("controls", []).insert(value["z"], value)
    if removed_windows:
        result["windows"] = [w for w in result["windows"] if w["name"] not in removed_windows]
        if result["project"].get("startWindow") in removed_windows:
            if not bulk:
                raise ValueError("要同步删除当前启动窗口，请同时选择新的启动窗口。")
            result["project"].pop("startWindow")
        for window in result["windows"]:
            for control in window.get("controls", []):
                if any(action[key] in removed_windows for action, key in window_targets(control)):
                    raise ValueError(f"{window['name']}/{control['name']} 仍引用要删除的窗口。")
    if any(row["path"][-1] == "startWindow" for row in rows):
        startup = result["project"]["startWindow"]
        if not any(window["name"] == startup for window in result["windows"]):
            raise ValueError(f"请同时勾选添加新的启动窗口：{startup}。")
    if renames:
        result = rename_baseline(result, renames)
        project = result["project"]
        if project.get("startWindow") in renames:
            project["startWindow"] = renames[project["startWindow"]]
    from source_contract import check_public_windows
    check_public_windows(result["windows"])
    return result


def control_edits(rows):
    result = {}
    properties = {}
    for row in rows:
        if row["path"][0] != "control":
            continue
        _, window, control, field = row["path"]
        edits = result.setdefault((window, control), {})
        value = row["json"]
        if field == "output":
            edits.update(C.build_edits(value or {"showOutput": False}, None, [], window, "标签"))
        elif field in ("pressScript", "releaseScript"):
            edits["press_source" if field == "pressScript" else "release_source"] = value
        elif field in ("openWindow", "closeWindow", "data", "print", "exit"):
            edits.setdefault("button_slots", {})[field] = value
        else:
            ctl = properties.setdefault((window, control), {"kind": row["kind"], "name": control})
            SP.apply_control_value(ctl, field, value)
            if field == "displayBinding" and not value:
                ctl["binding"] = ""
    for (window, control), ctl in properties.items():
        result[window, control].update(C.build_edits(ctl, None, [], window, ctl["kind"], partial=True))
    return result


def fingerprint(path):
    return C.sha(path.read_bytes()) if path.exists() else None


def inspect_path(directory, digest):
    # Keep nested export paths short on Windows. Verify the full digest on every read.
    return directory / ("inspect_" + digest[:24])


def inspect(mcp, directory):
    expected = fingerprint(mcp)
    if expected is None:
        raise ValueError("MCP 文件不存在")
    path = inspect_path(directory, expected)
    try:
        ready = C.index_meta(path)[0] == expected
    except (ValueError, OSError, KeyError):
        ready = False
    if not ready:
        C.run_inspect(mcp, path)
    if C.index_meta(path)[0] != expected or fingerprint(mcp) != expected:
        raise ValueError("MCP 已变化，请重新核对")
    return path


def promote(source, target, expected, *, backup_project=None):
    """Keep the delivery file intact until the checked result is ready."""
    if fingerprint(target) != expected:
        raise ValueError("交付目标 MCP 已变化，请重新核对")
    result = fingerprint(source)
    if result == expected:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".mcgs_", suffix=".tmp")
    os.close(fd)
    temporary = Path(temporary)
    try:
        shutil.copyfile(source, temporary)
        if fingerprint(temporary) != result:
            raise ValueError("交付副本校验失败")
        archived = None
        if backup_project is not None and expected is not None:
            archived = backup_mcp(target, backup_project, expected)
        if fingerprint(target) != expected:
            raise ValueError("交付目标 MCP 已变化，请重新核对")
        os.replace(temporary, target)
        return archived
    finally:
        temporary.unlink(missing_ok=True)
