"""Apply an explicitly confirmed split to the original MCP container records."""
import json

import convert as C
from mcs_window_archive import WindowArchive
from native_tool import unwrapped, wrapped_like
from 原生界面样式 import CommonEnvelope, GroupArchive, split_static_group


def member_edits(spec, baseline, active, skipped):
    from control_patch import at_path

    _, win_ids, index = C.index_meta(active)
    snapshots = {w["name"]: {c["name"]: c for c in w["controls"]} for w in baseline["windows"]}
    edits, changed_groups = [], []
    for window in spec["windows"]:
        name = window["name"]
        old = snapshots.get(name, {})
        groups = [c for c in window["controls"] if c.get("nativeChildren") and c["nativeChildren"] !=
                  c.get("_nativeMemberBaseline", old.get(c["name"], {}).get("nativeChildren", c["nativeChildren"]))]
        if not groups:
            continue
        _, _, archive = load_window(active, index, name)
        for group in groups:
            previous = {**group, "nativeChildren": group.get("_nativeMemberBaseline") or old[group["name"]]["nativeChildren"]}
            matches = [i for i, record in enumerate(archive.controls) if named(record) == group["name"]]
            if len(matches) != 1:
                raise ValueError(f"{name}/{group['name']} 无法定位原生组合")
            root, = matches
            if group.get("_nativeGroupDigest") not in (None, C.sha(archive.controls[root].payload)):
                raise ValueError(f"{name}/{group['name']} 的原生组合已变化，请先核对 MCP")

            def visit(current, before, path):
                if current == before:
                    return
                record = at_path(archive.controls, path)
                if current["name"] != before["name"] or named(record) != current["name"]:
                    raise ValueError(f"{name}/{group['name']} 的子件清单已变化，请先核对 MCP")
                if (children := current.get("nativeChildren")) is not None:
                    if len(children) != len(before.get("nativeChildren", [])) or len(children) != len(
                            GroupArchive.read_container(record).children):
                        raise ValueError(f"{name}/{group['name']} 的子件数量已变化，请先核对 MCP")
                    for i, (child, prior) in enumerate(zip(children, before["nativeChildren"])):
                        visit(child, prior, [*path, i])
                    return
                changes = C.build_edits(current, before, skipped, name, current["kind"], win_ids, partial=True)
                if changes:
                    edits.append(dict(window=str(win_ids[name]), path=path, sha256=C.sha(record.payload), edits=changes))

            count = len(edits)
            visit(group, previous, [root])
            if len(edits) > count:
                changed_groups.append([name, group["name"]])
    return edits, changed_groups


def remember_group_digests(spec, export, changed_groups):
    _, _, index = C.index_meta(export)
    for window in spec["windows"]:
        names = {control for name, control in changed_groups if name == window["name"]}
        if not names:
            continue
        _, _, archive = load_window(export, index, window["name"])
        records = {named(record): record for record in archive.controls}

        def remember(control, record):
            if control.get("nativeChildren") is not None:
                control["_nativeGroupDigest"] = C.sha(record.payload)
                for child, raw in zip(control["nativeChildren"], GroupArchive.read_container(record).children):
                    remember(child, raw)

        for control in window["controls"]:
            if control["name"] in names:
                remember(control, records[control["name"]])


def load_window(export, index, window):
    row = next((r for r in index["rows"] if r["table"] == "WndUser" and r["strName"] == window), None)
    if row is None:
        raise ValueError(f"原生窗口不存在：{window}")
    raw = (export / row["lbObjects"]["file"]).read_bytes()
    plain = unwrapped(raw)
    archive = WindowArchive.parse(plain)
    if archive.to_bytes() != plain:
        raise ValueError(f"窗口原生回环不一致：{window}")
    return row, raw, archive


def named(record):
    return CommonEnvelope.parse(record).name.value


def reference_chunks(record):
    try:
        envelope = CommonEnvelope.parse(record)
        if envelope.to_record().payload != record.payload:
            raise ValueError("构件回环不一致")
        group = GroupArchive.read_container(record) if record.type_id in (0x5039, 0x503a) else None
    except ValueError:
        yield record.payload
        return
    # 构件自己的名称字段是声明，构件动画、事件及内容仍须检查。
    yield envelope.prefix
    yield envelope.metadata.value
    if group is None:
        yield envelope.content
    else:
        yield group.tail
        for child in group.children:
            yield from reference_chunks(child)


def references(chunk, tokens, *, target_window=None, windows=(), other_window_owns_name=False,
               other_window_metadata=False):
    for encoding, token in tokens:
        offset = chunk.find(token)
        if offset < 0:
            continue
        if (other_window_metadata and encoding == "utf-16-le" and offset == 4
                and chunk.startswith(b"\0\0\xff") and chunk[3] in (len(token)//2, len(token)//2 + 1)
                and chunk[offset+len(token):] == b"\0\0"):
            # The zero-event metadata of some copied controls carries only an
            # unqualified local name. A parent in a different window cannot own it.
            continue
        qualifiers = {}
        for window in sorted(windows, key=len, reverse=True):
            try:
                qualifiers[window] = (window + ".").encode(encoding)
            except UnicodeEncodeError:
                continue
        while offset >= 0:
            # 区分原生默认名“控件42”和“控件420”等更长的标识符。
            end = offset + len(token)
            width = 2 if encoding == "utf-16-le" else 1
            suffix = chunk[end:end+width].decode(encoding, errors="ignore")
            if not (suffix.isascii() and (suffix.isalnum() or suffix == "_")):
                scope = next((window for window, marker in qualifiers.items()
                              if chunk.endswith(marker, 0, offset)), None)
                if (scope is None and not other_window_owns_name) or (scope is not None and scope == target_window):
                    return True
            offset = chunk.find(token, offset + 1)
    return False


def check_references(export, index, row, archive, source, name):
    tokens = [("utf-16-le", name.encode("utf-16-le"))]
    try:
        tokens.append(("gbk", name.encode("gbk")))
    except UnicodeEncodeError:
        pass
    windows = [entry["strName"] for entry in index["rows"] if entry["table"] == "WndUser"]
    scope = {"target_window": row["strName"], "windows": windows}
    if references(archive.settings().event_tail, tokens, **scope) or any(
            references(chunk, tokens, **scope) for record in archive.controls if record is not source
            for chunk in reference_chunks(record)):
        raise ValueError(f"{name} 可能被同窗构件或脚本引用，无法安全拆散")
    for entry in index["rows"]:
        if entry is row or entry["table"] not in ("WndUser", "WndControl", "Stgy", "Trigger"):
            continue
        for key, field in entry.items():
            if not isinstance(field, dict) or not field.get("file"):
                continue
            blob = unwrapped((export / field["file"]).read_bytes())
            other_window_owns_name = False
            other_window_metadata = False
            if entry["table"] == "WndUser" and key == "lbObjects":
                try:
                    other = WindowArchive.parse(blob)
                    if other.to_bytes() != blob:
                        raise ValueError("窗口回环不一致")
                    chunks = [other.settings().event_tail]
                    chunks.extend(chunk for record in other.controls for chunk in reference_chunks(record))
                    other_window_owns_name = any(named(record) == name for record in other.controls)
                    other_window_metadata = True
                except ValueError:
                    chunks = [blob]
            else:
                chunks = [blob]
            if any(references(chunk, tokens, other_window_owns_name=other_window_owns_name,
                              other_window_metadata=other_window_metadata, **scope) for chunk in chunks):
                raise ValueError(f"{name} 可能被窗口或策略引用，无法安全拆散")


def prepare(export, index, row, archive, name, *, occupied_extra=(), child_names=None):
    records = {named(record): record for record in archive.controls}
    source = records.get(name)
    if source is None or len(records) != len(archive.controls):
        raise ValueError(f"无法唯一定位原生组合：{name}")
    leaves = split_static_group(source)
    check_references(export, index, row, archive, source, name)
    occupied = set(records).union(occupied_extra)
    if child_names is not None and len(child_names) != len(leaves):
        raise ValueError(f"{name} 的 MCP 子件数量已变化，请重新核对")
    reserved = occupied | {named(leaf) for leaf in leaves}
    result = []
    for index, leaf in enumerate(leaves):
        envelope = CommonEnvelope.parse(leaf)
        original = envelope.name.value
        candidate = original if child_names is None else child_names[index]
        if not candidate or candidate in occupied:
            if child_names is not None:
                raise ValueError(f"{name} 拆解后的构件 {candidate} 已存在，请重新核对")
            prefix = f"{original or '构件'}_拆解"
            suffix = 1
            while f"{prefix}{suffix}" in reserved:
                suffix += 1
            candidate = f"{prefix}{suffix}"
        from label_create import rename_control
        envelope = rename_control(envelope, candidate)
        occupied.add(candidate)
        reserved.add(candidate)
        result.append(envelope.to_record())
    return source, result


def apply(current, active, spec, baseline, out, inspect):
    digest, _, index = C.index_meta(active)
    snapshots = {window["name"]: window for window in baseline["windows"]}
    operations = []
    for window in spec["windows"]:
        splits = window.get("_nativeGroupSplits") or []
        if not splits:
            continue
        row, raw, archive = load_window(active, index, window["name"])
        for split in splits:
            source, leaves = prepare(active, index, row, archive, split["group"],
                                     child_names=[child["name"] for child in split["children"]])
            if C.sha(source.payload) != split["sha256"]:
                raise ValueError(f"{split['group']} 的 MCP 记录已变化，请撤销拆散后重新核对")
            pos = archive.controls.index(source)
            archive.controls[pos:pos+1] = leaves
            snapshot = snapshots[window["name"]]
            snapshot["controls"] = [c for c in snapshot["controls"] if c["name"] != split["group"]] + split["children"]
        identifier = row["iID"]
        filename = f"split-{identifier}.bin"
        changed = wrapped_like(raw, archive.to_bytes())
        (out / filename).write_bytes(changed)
        operations.append(dict(action="update", table="WndUser", key_column="iID", key=identifier,
            before={"lbObjects": f"binary:{len(raw)}:{C.sha(raw)}"},
            values={"lbObjects": {"blob": filename, "sha256": C.sha(changed)}}))
    if not operations:
        return current, active
    manifest = out / "split-groups.json"
    manifest.write_text(json.dumps(dict(format="mcgs-native-bounded-update-v1", input_sha256=digest,
                                        operations=operations)), encoding="utf-8")
    target = out / "split-groups.mcp"
    C.run_apply(current, manifest, target)
    return target, inspect(target, out)
