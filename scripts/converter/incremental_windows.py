"""Bounded window identity and native edits for incremental export."""
import copy
import shutil
import sys

import convert as C
from prepare_windows import capture


def names_by_id(spec, actual, *, allow_missing=False):
    by_id = {ident: name for name, ident in actual.items()}
    if len(by_id) != len(actual):
        raise ValueError("MCP 窗口 ID 重复，请先核对窗口身份")
    by_case = {name.casefold(): name for name in actual}
    claimed, destinations, renames = set(), set(), {}
    for window in spec.get("windows", []):
        name, ident = window["name"], window.get("wid")
        destination = name.casefold()
        if destination in destinations:
            raise ValueError(f"窗口目标名称重复：{name}")
        destinations.add(destination)
        if ident is None:
            old = actual.get(name)
            if old is not None:
                if old in claimed:
                    raise ValueError(f"多个 JSON 窗口指向同一 MCP 窗口：{name}")
                claimed.add(old)
            continue
        if ident not in by_id:
            if allow_missing and destination not in by_case:
                continue
            raise ValueError(f"窗口 {name} 的 MCP ID 不存在或重复：{ident}")
        old = by_id[ident]
        if old in claimed:
            raise ValueError(f"窗口 {name} 的 MCP ID 不存在或重复：{ident}")
        claimed.add(old)
        if old == name:
            continue
        if destination in by_case and by_case[destination] != old:
            raise ValueError(f"窗口 {old} 无法改名为 {name}，目标名称已被另一 MCP 窗口使用")
        renames[old] = name
    return renames


def window_targets(control):
    actions = [*(control.get("actions") or []), control.get("action")]
    for action in actions:
        if isinstance(action, dict) and (action.get("action") or action.get("type")) in (
            "openWindow", "closeWindow", "printWindow", "open_window", "close_window"
        ):
            for key in ("target", "window"):
                if action.get(key):
                    yield action, key
    for key in ("openWindow", "closeWindow", "windowAction"):
        action = control.get(key)
        if isinstance(action, dict) and action.get("window"):
            yield action, "window"


def rename_targets(control, renames):
    for action, key in window_targets(control):
        if action[key] in renames:
            action[key] = renames[action[key]]


def rename_baseline(spec, renames):
    if not renames:
        return spec
    result = copy.deepcopy(spec)
    for window in result.get("windows", []):
        window["name"] = renames.get(window["name"], window["name"])
        if window.get("refWindow") in renames:
            window["refWindow"] = renames[window["refWindow"]]
        for control in window.get("controls", []):
            rename_targets(control, renames)
    return result


def apply(current, export, spec, baseline, out, renames):
    """Write explicit child properties and checked name/ID pairs on a copy."""
    import pyodbc
    sys.path.insert(0, str(C.NATIVE_TOOL.parent / "native"))
    from mcs_window_archive import WindowArchive
    from native_tool import unwrapped, wrapped_like
    from window_props_patch import encode_bg, patch_props, read_props
    from wndcontrol_startup import rename_references

    digest, windows, index = C.index_meta(export)
    source_by_name = {w["name"]: w for w in spec["windows"]}
    base_by_name = {w["name"]: w for w in baseline.get("windows", [])}
    update = {}
    for row in index["rows"]:
        table = row["table"]
        ident = row.get("iID")
        if table == "WndUser":
            old = row["strName"]
            name = renames.get(old, old)
            wanted = source_by_name.get(name, {})
            previous = base_by_name.get(old, base_by_name.get(name, {}))
            edits = {}
            if old != name:
                edits["name"] = name
            if "child" in wanted and wanted["child"] != previous.get("child"):
                edits["child"] = wanted["child"]
            if wanted.get("child") and (wanted.get("childMode") is not None and (
                    "child" in edits or wanted["childMode"] != previous.get("childMode"))):
                edits["child_mode"] = wanted["childMode"]
            if wanted.get("child") and wanted.get("size") and wanted["size"] != previous.get("size"):
                edits["size"] = wanted["size"]
            background = wanted.get("bg")
            if not (edits or renames or background is not None):
                continue
            raw = (export / row["lbObjects"]["file"]).read_bytes()
            plain = unwrapped(raw)
            props = read_props(plain)
            if props["name"] != old or props["id"] != ident:
                raise ValueError(f"窗口行与原生档案身份不一致：{old}/{ident}")
            if background is not None and 0 <= props["bg"] <= 0xffffff and (encoded := encode_bg(background)) != props["bg"]:
                edits["bg"] = encoded
            changed = patch_props(plain, **edits) if edits else plain
            if renames:
                archive = WindowArchive.parse(changed)
                archive.controls = [_retarget(control, windows, renames) for control in archive.controls]
                changed = archive.to_bytes()
            if changed != plain:
                if WindowArchive.parse(changed).to_bytes() != changed:
                    raise ValueError(f"窗口改写回环失败：{old}")
                update[table, ident] = (raw, wrapped_like(raw, changed), name if old != name else None)
        elif renames and table == "WndControl" and ident == 1:
            raw = (export / row["lbObjects"]["file"]).read_bytes()
            changed = rename_references(raw, windows, renames)
            if changed != raw:
                update[table, ident] = (raw, changed, None)
    if not update:
        return current

    target = out / "window_identity.mcp"
    if target.exists() or C.sha(current.read_bytes()) != digest:
        raise ValueError("窗口改写的基准或输出路径已变化")
    shutil.copy2(current, target)
    if C.sha(target.read_bytes()) != digest:
        raise ValueError("窗口改写副本指纹不一致")
    connection = "DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=" + str(target)
    cn = pyodbc.connect(connection, autocommit=False)
    try:
        expected = capture(cn)
        cur = cn.cursor()
        for (table, ident), (raw, changed, name) in update.items():
            columns, rows = expected[table]
            values = list(rows[ident])
            pos = columns.index("lbObjects")
            if values[pos] != raw:
                raise ValueError(f"窗口档案前像不一致：{table}/{ident}")
            values[pos] = changed
            if name is not None:
                values[columns.index("strName")] = name
                cur.execute("UPDATE [WndUser] SET [strName]=?, [lbObjects]=? WHERE [iID]=?",
                            name, pyodbc.Binary(changed), ident)
            else:
                cur.execute(f"UPDATE [{table}] SET [lbObjects]=? WHERE [iID]=?",
                            pyodbc.Binary(changed), ident)
            if cur.rowcount != 1:
                raise ValueError(f"窗口事务更新行数不一致：{table}/{ident}")
            rows[ident] = tuple(values)
        if capture(cn) != expected:
            raise ValueError("窗口事务改动了未计划的表项")
        cn.commit()
    except Exception:
        cn.rollback()
        raise
    finally:
        cn.close()
    cn = pyodbc.connect(connection, autocommit=True, attrs_before={101: 1})
    try:
        if capture(cn) != expected:
            raise ValueError("窗口事务回读不一致")
    finally:
        cn.close()
    return target


def _retarget(record, windows, renames):
    from mcs_button_control import Array, ButtonArchive, CString
    from mcs_window_archive import Reader
    from 原生界面样式 import CommonEnvelope, GroupArchive, animation

    def replace(texts, ids, modes, slots):
        touched = False
        for slot in slots:
            if slot >= min(len(texts.items), len(ids.items), len(modes.items)):
                continue
            text = texts.items[slot]
            if (modes.items[slot] == 1 and text.value in renames and
                    windows[text.value] == ids.items[slot]):
                text.value = renames[text.value]
                touched = True
        return touched

    try:
        envelope = CommonEnvelope.parse(record)
    except (ValueError, UnicodeError):
        # Opaque records are copied as-is unless a renamed window is named in them.
        if any(name.encode("utf-16le") in record.payload for name in renames):
            raise ValueError("无法安全更新包含旧窗口名称的未知构件档案")
        return record
    if record.type_id == 0x5027:
        projected = envelope.project_without_animations()
        button = ButtonArchive.parse(projected)
        if replace(button.action_texts, button.action_ids, button.action_modes, (1, 2)):
            projected.payload = button.to_bytes()
            record = envelope.restore_projected(projected)
            envelope = CommonEnvelope.parse(record)
    if record.type_id == 0x503a:
        group = GroupArchive.parse(record)
        updated = [_retarget(child, windows, renames) for child in group.children]
        if updated != group.children:
            group.children = updated
            record = group.to_record()
            envelope = CommonEnvelope.parse(record)
    if not any(a["class_name"] == "CAniClick" for a in envelope.animations):
        return record
    start, end = envelope.animation_start, envelope.animation_end
    reader = Reader(envelope.prefix[start:end])
    count = reader.count()
    blocks = [reader.data[:reader.pos]]
    for _ in range(count):
        detail, raw = animation(reader)
        if detail["class_name"] == "CAniClick":
            part = Reader(raw)
            part.take(4)
            part.take(part.u16())
            part.take(4)
            CString.parse(part)
            left = part.pos
            texts = Array.parse(part, True)
            right = part.pos
            modes, ids = Array.parse(part), Array.parse(part)
            if replace(texts, ids, modes, (1, 2, 3)):
                raw = raw[:left] + texts.to_bytes() + raw[right:]
        blocks.append(raw)
    result = copy.deepcopy(record)
    result.payload = record.payload[:start] + b"".join(blocks) + record.payload[end:]
    if CommonEnvelope.parse(result).to_record().payload != result.payload:
        raise ValueError("窗口动作重命名回环失败")
    return result
