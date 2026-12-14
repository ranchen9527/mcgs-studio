"""Patch a current MCP, verify the staged result, then publish it."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import convert as C
import convert_create as CC
import incremental_windows as IW
import mcp_sync as S
import group_split


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def existing_controls(export, idx, windows):
    from mcs_window_archive import WindowArchive
    from mcgs_native_zip import MARKER, unpack
    from 原生界面样式 import CommonEnvelope

    found = {}
    for row in idx["rows"]:
        if row["table"] != "WndUser" or row["strName"] not in windows:
            continue
        raw = (export / row["lbObjects"]["file"]).read_bytes()
        for control in WindowArchive.parse(unpack(raw) if raw.startswith(MARKER) else raw).controls:
            try:
                envelope = CommonEnvelope.parse(control)
            except (ValueError, UnicodeError) as error:
                raise ValueError(f"无法识别窗口 {row['strName']} 内的构件，无法按 JSON 对齐") from error
            key = (row["strName"], envelope.name.value)
            if key in found:
                raise ValueError(f"MCP 中构件重名，无法对齐：{' / '.join(key)}")
            found[key] = dict(window=str(row["iID"]), sha256=C.sha(control.payload))
    return found


def update_startup(current, active, name, out):
    from wndcontrol_startup import read_startup, set_startup

    digest, windows, index = C.index_meta(active)
    if name not in windows:
        raise ValueError(f"启动窗口不存在：{name}")
    row = next((entry for entry in index["rows"]
                if entry["table"] == "WndControl" and entry.get("iID") == 1), None)
    if row is None:
        raise ValueError("MCP 缺少 WndControl/1，无法设置启动窗口")
    raw = (active / row["lbObjects"]["file"]).read_bytes()
    native = read_startup(raw)
    if (native["name"], native["wid"]) == (name, windows[name]):
        return current, active
    changed = set_startup(raw, name, windows[name])
    blob = "startup.bin"
    (out / blob).write_bytes(changed)
    manifest = out / "startup.json"
    write_json(manifest, {"format": "mcgs-native-bounded-update-v1", "input_sha256": digest,
                          "operations": [{"action": "update", "table": "WndControl", "key_column": "iID", "key": 1,
                                          "before": {"lbObjects": f"binary:{len(raw)}:{C.sha(raw)}"},
                                          "values": {"lbObjects": {"blob": blob, "sha256": C.sha(changed)}}}]})
    target = out / "startup.mcp"
    C.run_apply(current, manifest, target)
    inspected = S.inspect(target, out)
    _, observed_windows, observed_index = C.index_meta(inspected)
    if S.SP.startup_window(inspected, observed_index, observed_windows) != name:
        raise ValueError(f"启动窗口反读不一致：{name}")
    return target, inspected


def reorder_controls(current, active, spec, out, records):
    from mcs_window_archive import WindowArchive
    from native_tool import unwrapped, wrapped_like
    from 原生界面样式 import CommonEnvelope

    digest, ids, index = C.index_meta(active)
    rows = {r["strName"]: r for r in index["rows"] if r["table"] == "WndUser"}
    native_order = {w["name"]: [] for w in spec["windows"]}
    for window, name in records:
        native_order[window].append(name)
    changes = []
    for window in spec["windows"]:
        name = window["name"]
        order = [c["name"] for c in window["controls"]]
        if order == native_order[name]:
            continue
        raw = (active / rows[name]["lbObjects"]["file"]).read_bytes()
        plain = unwrapped(raw)
        archive = WindowArchive.parse(plain)
        objects = {CommonEnvelope.parse(c).name.value: c for c in archive.controls}
        if len(objects) != len(order) or set(objects) != set(order):
            raise ValueError(f"无法按 JSON 顺序重排窗口：{name}")
        archive.controls = [objects[key] for key in native_order[name]]
        if archive.to_bytes() != plain:
            raise ValueError(f"窗口构件层级原始回环校验失败：{name}")
        archive.controls = [objects[key] for key in order]
        reordered = wrapped_like(raw, archive.to_bytes())
        ident = ids[name]
        filename = f"order-{ident}.bin"
        (out / filename).write_bytes(reordered)
        changes.append(dict(action="update", table="WndUser", key_column="iID", key=ident,
                            before={"lbObjects": f"binary:{len(raw)}:{C.sha(raw)}"},
                            values={"lbObjects": {"blob": filename, "sha256": C.sha(reordered)}}))
    if not changes:
        return current, active
    manifest = out / "control-order.json"
    write_json(manifest, dict(format="mcgs-native-bounded-update-v1", input_sha256=digest, operations=changes))
    target = out / "control-order.mcp"
    C.run_apply(current, manifest, target)
    return target, S.inspect(target, out)


def update_variables(spec, rows, current, active, out, apply):
    selected = {row["path"][1] for row in rows
                if row["path"][0] == "variable" and row["path"][-1] == "variable"}
    source = {v["name"]: v for v in spec.get("variables", []) if v.get("name")}
    renames = spec.get("_var_renames") or {}
    native = {v["name"]: v for v in C.read_mcp_variables(current)}
    updates = {}
    for name, v in source.items():
        old = renames.get(name)
        if old and old in native and name != old:
            if name in native or C._TYPE_KIND.get(v.get("type", "整数")) != native[old]["kind"]:
                raise ValueError(f"变量 {old} → {name} 的改名目标或类型冲突")
            updates[name] = dict(name=name, type=v.get("type", "整数"))
    for row in rows:
        if row["path"][0] != "variable":
            continue
        _, name, field = row["path"]
        v = updates.setdefault(name, dict(name=name, type=source[name].get("type", "整数")))
        if field == "variable":
            updates[name] = copy.deepcopy(source[name])
        elif field in S.SAVE_OFFSETS:
            save = v.setdefault("save", {})
            save[field] = row["json"]
            save.update(row.get("json_save", {}))
        else:
            v[field] = row["json"]

    # Use clean native templates rather than cloning alarms or storage from a live variable.
    scalars = [source[name] for name in source if name in selected
               and C._TYPE_KIND.get(source[name].get("type", "整数")) != C.GROUP_KIND]
    if scalars:
        scalars = [S.variable_source(s) for s in scalars]
        create = CC.build_variables_spec({"variables": scalars}, with_groups=False)
        current, active = apply("create", "add_scalar_variables", create["operations"], current, active)
        for v in scalars:
            updates.pop(v["name"], None)
    if updates:
        change = C.build_variables_patch({"variables": list(updates.values()), "_var_renames": renames},
                                         current, C.index_meta(active)[0])
        if change is None or change.get("warnings") or any(op["op"] == "_warn" for op in change["operations"]):
            raise ValueError("无法按选定差异写入变量，请检查组成员和类型")
        if change["operations"]:
            current, active = apply("variables", "update_variables", change["operations"], current, active)
    return current, active


def main():
    ap = argparse.ArgumentParser(description="按已确认的差异更新当前 MCP")
    for name in ("spec", "mcp", "out", "deliver"):
        ap.add_argument("--" + name, required=True, type=Path)
    for name in ("export", "baseline", "assets", "plan"):
        ap.add_argument("--" + name, type=Path)
    ap.add_argument("--no-variables", action="store_true")
    args = ap.parse_args()

    spec = C.load_project(args.spec)
    C.VARIABLE_KINDS = {variable['name']: variable.get('type') for variable in spec.get('variables', [])}
    baseline = C.load_json(args.baseline) if args.baseline else spec
    options = C.load_json(args.plan) if args.plan else {}
    mcp, out, deliver = (p.resolve() for p in (args.mcp, args.out, args.deliver))
    out.mkdir(parents=True, exist_ok=True)
    source_sha = S.fingerprint(mcp)
    deliver_sha = S.fingerprint(deliver)
    if options and (source_sha != options["sha256"] or deliver_sha != options["target_sha256"]):
        raise ValueError("MCP 已变化，请重新核对差异")
    if args.assets:
        C.ASSETS_DIR = args.assets.resolve()
        C.ASSET_DIRS = [p for p in (C.ASSETS_DIR / "user", C.ASSETS_DIR / "ai",
                                    C.ASSETS_DIR / "_user", C.ASSETS_DIR / "_ai", C.ASSETS_DIR) if p.exists()]
    active = args.export
    if not active or not (active / "index.json").is_file() or C.index_meta(active)[0] != source_sha:
        active = S.inspect(mcp, out)
    stages = []
    report = S.scan(spec, mcp, active, options.get("agreed"), variables=not args.no_variables)
    if S.fingerprint(mcp) != source_sha:
        raise ValueError("MCP 已变化，请重新核对差异")
    chosen = S.choose(report, set(options.get("choices", [])))

    def apply(cmd, name, payload, current, active):
        data = {"input_sha256": C.index_meta(active)[0]}
        if cmd == "delete_controls":
            data.update(deletions=payload, align_objects=True)
        else:
            data["controls" if cmd == "controls" else "operations"] = payload
        path = out / (name + ".json")
        write_json(path, data)
        prepared = C.run_native(cmd, path, out / ("patch_" + name), active)
        manifest = C.load_json(Path(prepared["manifest"]))
        if not manifest.get("operations"):
            return current, active
        staged = out / (name + ".mcp")
        C.run_apply(current, Path(prepared["manifest"]), staged)
        stages.append(name)
        return staged, S.inspect(staged, out)

    current = mcp
    renames = IW.names_by_id(spec, C.index_meta(active)[1])
    current = IW.apply(current, active, spec, baseline, out, renames)
    if current != mcp:
        stages.append("window_identity_and_child_properties")
        active = S.inspect(current, out)
    baseline = IW.rename_baseline(baseline, renames)
    split, active = group_split.apply(current, active, spec, baseline, out, S.inspect)
    if split != current:
        stages.append("split_native_groups")
        current = split
    _, _, idx = C.index_meta(active)
    source_windows = {w["name"] for w in spec.get("windows", [])}
    records = existing_controls(active, idx, source_windows)
    original = set(records)
    expected = {(w["name"], c["name"]) for w in spec.get("windows", []) for c in w.get("controls", [])}
    removed = original - expected
    if removed:
        current, active = apply("delete_controls", "delete_extra_controls", [records[key] for key in sorted(removed)], current, active)
    if not args.no_variables:
        current, active = update_variables(spec, chosen, current, active, out, apply)
    _, _, idx = C.index_meta(active)
    added_mcp, added_windows = C.add_missing_windows(spec, active, idx, current, out, {"stages": []})
    if added_mcp is not None:
        current, active = added_mcp, S.inspect(added_mcp, out)
        stages.append("add_windows")
    startup = spec.get("project", {}).get("startWindow")
    previous_startup = baseline.get("project", {}).get("startWindow")
    if startup and (startup in added_windows or startup != renames.get(previous_startup, previous_startup)):
        patched, active = update_startup(current, active, startup, out)
        if patched != current:
            current = patched
            stages.append("window_startup")
    if expected - original:
        missing = expected - original
        subset = {"schema": spec.get("schema"), "windows": [
            dict(w, controls=[c for c in w.get("controls", []) if (w["name"], c["name"]) in missing])
            for w in spec.get("windows", [])]}
        operations = CC.build_create_spec(subset, C.index_meta(active)[1])[0]["operations"]
        if operations:
            current, active = apply("create", "add_controls", operations, current, active)

    split_members = {(w["name"], c["name"]) for w in spec["windows"]
                     for split in w.get("_nativeGroupSplits", []) for c in split["children"]}

    def unmanaged(obj):
        return dict(obj, windows=[
            dict(w, controls=[{key: value for key, value in c.items()
                               if (w["name"], c["name"]) in split_members or key not in S.MANAGED.get(c.get("kind"), set())}
                              for c in w.get("controls", [])])
            for w in obj.get("windows", [])])

    # Existing fields outside the comparison adapters retain legacy JSON-delta editing.
    fallback = unmanaged(spec)
    before = unmanaged(baseline)
    for window in before["windows"]:
        window["controls"] = [c for c in window["controls"] if (window["name"], c["name"]) in original]
    _, wins, idx = C.index_meta(active)
    legacy, skipped = C.translate_controls(fallback, active, before, repair_graphic_dispatch=False)
    nested, changed_groups = group_split.member_edits(spec, baseline, active, skipped)
    tracked = {tuple(row["path"][1:3]) for row in chosen if row["path"][0] == "control"}
    newly_added = expected - original
    if newly_added:
        after_creation = S.scan(spec, current, active, variables=False)
        for row in after_creation["rows"]:
            if tuple(row["path"][1:3]) in newly_added and row["can_export"]:
                chosen.append(row)
        tracked |= newly_added
    managed = S.control_edits(chosen)
    edits = {(item["window"], tuple(item["path"])): item for item in legacy["controls"]}
    from 原生界面样式 import CommonEnvelope
    for window in {name for name, _ in tracked}:
        wid = wins[window]
        for index, rec in enumerate(C.window_control_records(active, idx, wid)):
            try:
                name = CommonEnvelope.parse(rec).name.value
            except (ValueError, UnicodeError):
                continue
            if (update := managed.get((window, name))) is not None:
                item = edits.setdefault((str(wid), (index,)), {
                    "window": str(wid), "path": [index], "sha256": C.sha(rec.payload), "edits": {}})
                # The comparison adapter supplies a subset of each button state.
                # Keep image edits and other fields supplied by the JSON delta.
                for field, value in update.items():
                    if field in ("up", "down"):
                        item["edits"].setdefault(field, {}).update(value)
                    else:
                        item["edits"][field] = value
    if edits or nested:
        # The legacy graphics writer replaces the entire CAniClick block. Refuse
        # that operation when it would also replace a native-only action.
        from control_patch import at_path
        for item in [*edits.values(), *nested]:
            if "click_actions" not in item["edits"]:
                continue
            rec = at_path(C.window_control_records(active, idx, int(item["window"])), item["path"])
            envelope = CommonEnvelope.parse(rec)
            blocks = [a for a in envelope.animations if a["class_name"] == "CAniClick"]
            if len(blocks) > 1 or any(
                flag and not (slot in (1, 2) and flag == 1 or slot == 7 and 0x80000000 <= flag <= 0x80000004)
                for block in blocks for slot, flag in enumerate(block["action_flags"])
            ):
                raise ValueError(f"{envelope.name.value} 包含仅 MCP 支持的图形按钮动作，无法安全改写其动作块")
        if edits:
            current, active = apply("controls", "edit_controls", list(edits.values()), current, active)
        if nested:
            current, active = apply("controls", "edit_group_members", nested, current, active)
    # Public window references also follow the legacy JSON delta.
    base_windows = {w["name"]: w for w in baseline.get("windows", [])}
    refs = [w for w in spec.get("windows", []) if "refWindow" in w and (
        w["name"] in added_windows or w["refWindow"] != base_windows.get(w["name"], {}).get("refWindow"))]
    if refs:
        ref_stages = []
        current = C.apply_public_references(dict(spec, windows=refs), current, active, out, ref_stages)
        if ref_stages:
            stages.extend(stage["stage"] for stage in ref_stages)
            active = S.inspect(current, out)
    final = existing_controls(active, C.index_meta(active)[2], source_windows)
    if expected != final.keys():
        raise ValueError("增量反读构件名单和 JSON 不一致")
    ordered, active = reorder_controls(current, active, spec, out, final)
    if ordered != current:
        stages.append("control_order")
        current = ordered
        actual_order = list(existing_controls(active, C.index_meta(active)[2], source_windows))
        for window in spec["windows"]:
            if [name for owner, name in actual_order if owner == window["name"]] != [c["name"] for c in window["controls"]]:
                raise ValueError(f"构件层级反读不一致：{window['name']}")
    verified = S.scan(spec, current, active, options.get("agreed"), variables=not args.no_variables)
    def verified_row(row):
        if row["path"][-1] == "buttonAppearance":
            # Picture mode and shared properties change which fields exist.
            # scan only agrees when the final native states match the source.
            return S.row_key(row["path"]) in verified["agreed"]
        expected = {row["path"][-1]: row["json"], **row.get("json_save", {})}
        return all(S.same_value(field, value, verified["agreed"].get(S.row_key([*row["path"][:-1], field]), S.UNKNOWN))
                   for field, value in expected.items())

    wrong = [row for row in chosen if not verified_row(row)]
    if wrong:
        raise ValueError("增量反读不一致：" + "、".join("/".join(r["path"][1:]) for r in wrong[:8]))
    if S.fingerprint(mcp) != source_sha:
        raise ValueError("基础 MCP 已变化，请重新核对")
    S.promote(current, deliver, deliver_sha)
    result = dict(result="ok", mode="增量更新", deliver=str(deliver), stages=stages,
                  final_export=str(active), agreed=verified["agreed"],
                  verify=dict(ok=True, selected=len(chosen), deleted_controls=len(removed)),
                  pending=[row for row in verified["rows"] if row["state"] != "json"], skipped=skipped)
    result["edited_native_groups"] = changed_groups
    if renames:
        result["renamed_windows"] = renames
        result["warnings"] = ["窗口已按 ID 改名，请复核脚本和策略中的窗口名称引用。"]
    write_json(out / "convert-report.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
