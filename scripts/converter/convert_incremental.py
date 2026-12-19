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


def update_master(current, active, name, out, spec, plan):
    from wndcontrol_startup import set_children, set_startup

    digest, windows, index = C.index_meta(active)
    if name and name not in windows:
        raise ValueError(f"启动窗口不存在：{name}")
    row = next((entry for entry in index["rows"]
                if entry["table"] == "WndControl" and entry.get("iID") == 1), None)
    if row is None:
        raise ValueError("MCP 缺少 WndControl/1，无法核对启动项和子窗口名单")
    raw = (active / row["lbObjects"]["file"]).read_bytes()
    # After adding windows use the actual allocated IDs. Do not overwrite a
    # native property change that is still pending synchronization.
    paired = {w["name"]: bool(w["child"]) for w in spec["windows"] if "child" in w}
    flags = {}
    for entry in index["rows"]:
        if entry["table"] != "WndUser" or entry["strName"] not in paired:
            continue
        native = S.SP.window_properties(active, entry)
        if native["child"] == paired[entry["strName"]]:
            flags[entry["iID"]] = native["child"]
    changed = set_children(raw, flags)
    if name:
        changed = set_startup(changed, name, windows[name])
    if changed == raw:
        return current, active, changed
    blob = "startup.bin"
    (out / blob).write_bytes(changed)
    manifest = out / "startup.json"
    write_json(manifest, {"format": "mcgs-native-bounded-update-v1", "input_sha256": digest,
                          "operations": [{"action": "update", "table": "WndControl", "key_column": "iID", "key": 1,
                                          "before": {"lbObjects": f"binary:{len(raw)}:{C.sha(raw)}"},
                                          "values": {"lbObjects": {"blob": blob, "sha256": C.sha(changed)}}}]})
    if plan is not None:
        plan.virtual_apply(manifest)
        return current, plan.root, changed
    target = out / "startup.mcp"
    C.run_apply(current, manifest, target)
    inspected = S.inspect(target, out)
    _, observed_windows, observed_index = C.index_meta(inspected)
    if name and S.SP.startup_window(inspected, observed_index, observed_windows) != name:
        raise ValueError(f"启动窗口反读不一致：{name}")
    return target, inspected, changed


def align_names(window, archive, previous):
    from label_create import rename_control, self_name_slot
    from 原生界面样式 import CommonEnvelope
    from sync_properties import matches_control

    envelopes = [CommonEnvelope.parse(rec) for rec in archive.controls]
    by_name = {cm.name.value: cm for cm in envelopes}
    if len(by_name) != len(envelopes):
        raise ValueError(f"窗口 {window['name']} 存在重复构件名")
    wanted = {c["name"]: c for c in window["controls"]}
    old = {c["name"]: c for c in previous}
    mapping = {}
    removed = old.keys() - wanted.keys()
    for name, c in wanted.items():
        source = c.get("_nativeControlName")
        if not source and name not in by_name:
            # 手工编辑 JSON 时只接受基线中唯一、除名称外完全一致的记录。
            candidates = [key for key in removed
                          if key in by_name and dict(old[key], name=name) == c]
            if len(candidates) == 1:
                source = candidates[0]
        if not source or source == name:
            continue
        if source not in by_name:
            if source in old and name not in by_name:
                raise ValueError(f"原构件已不存在，无法核对改名：{source}")
            continue
        if source in mapping or not matches_control(c["kind"], by_name[source].record, C.KIND_TYPE):
            raise ValueError(f"原构件类型或改名映射不一致：{source}")
        mapping[source] = name
    if len({mapping.get(key, key) for key in by_name}) != len(by_name):
        raise ValueError(f"窗口 {window['name']} 改名后重名")
    for i, cm in enumerate(envelopes):
        name = mapping.get(cm.name.value, cm.name.value)
        if name not in wanted:
            continue
        slot = self_name_slot(cm)
        if name != cm.name.value or (slot and slot[2] != name):
            archive.controls[i] = rename_control(cm, name).to_record()
    for c in previous:
        c["name"] = mapping.get(c["name"], c["name"])


def rewrite_windows(current, active, spec, out, stage, transform, plan=None):
    from mcs_window_archive import WindowArchive
    from native_tool import unwrapped, wrapped_like

    digest, ids, index = C.index_meta(active)
    rows = {r["strName"]: r for r in index["rows"] if r["table"] == "WndUser"}
    changes = []
    for window in spec["windows"]:
        name = window["name"]
        if name not in rows:  # 新增窗口在构件身份对齐之后才写入
            continue
        raw = (active / rows[name]["lbObjects"]["file"]).read_bytes()
        plain = unwrapped(raw)
        archive = WindowArchive.parse(plain)
        if archive.to_bytes() != plain:
            raise ValueError(f"窗口构件原始回环校验失败：{name}")
        transform(window, archive)
        changed = archive.to_bytes()
        if changed == plain:
            continue
        updated = wrapped_like(raw, changed)
        ident = ids[name]
        filename = f"{stage}-{ident}.bin"
        (out / filename).write_bytes(updated)
        changes.append(dict(action="update", table="WndUser", key_column="iID", key=ident,
                            before={"lbObjects": f"binary:{len(raw)}:{C.sha(raw)}"},
                            values={"lbObjects": {"blob": filename, "sha256": C.sha(updated)}}))
    if not changes:
        return current, active
    manifest = out / f"{stage}.json"
    write_json(manifest, dict(format="mcgs-native-bounded-update-v1", input_sha256=digest, operations=changes))
    if plan is not None:
        plan.virtual_apply(manifest)
        return current, plan.root
    target = out / f"{stage}.mcp"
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
    report = S.scan(spec, mcp, active, options.get("agreed"), variables=not args.no_variables,
                    pending_names=True)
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
        if plan is not None:
            plan.virtual_apply(Path(prepared["manifest"]))
            stages.append(name)
            return current, plan.root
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
    baseline = copy.deepcopy(baseline)
    previous = {w["name"]: w.get("controls", []) for w in baseline["windows"]}
    renamed, active = rewrite_windows(current, active, spec, out, "control-names",
        lambda w, archive: align_names(w, archive, previous.get(w["name"], [])))
    if renamed != current:
        current = renamed
        stages.append("control_names")
        _, _, idx = C.index_meta(active)
    records = existing_controls(active, idx, source_windows)
    original = set(records)
    expected = {(w["name"], c["name"]) for w in spec.get("windows", []) for c in w.get("controls", [])}
    # 换型后新构件沿用名称，不继承旧类型的属性或基线。
    replaced = {(r["window"], r["control"]) for r in report["replacements"]}
    removed = (original - expected) | replaced
    original -= replaced
    # Only combine control operations when no intermediate step needs a new
    # physical database. Variable lookup during planning still reads current.
    plan = None
    base_windows = {w["name"]: w for w in baseline.get("windows", [])}
    startup = spec.get("project", {}).get("startWindow")
    previous_startup = baseline.get("project", {}).get("startWindow")
    if (expected - original and source_windows <= C.index_meta(active)[1].keys()
            and not spec.get("_var_renames")
            and not any(row["path"][0] == "variable" for row in chosen)
            and (not startup or startup == renames.get(previous_startup, previous_startup))
            and all("refWindow" not in w or w["refWindow"] == base_windows.get(w["name"], {}).get("refWindow")
                    for w in spec["windows"])):
        from planned_create import ExportPlan
        plan = ExportPlan(active, out)
    if removed:
        current, active = apply("delete_controls", "delete_extra_controls", [records[key] for key in sorted(removed)], current, active)
    if not args.no_variables:
        current, active = update_variables(spec, chosen, current, active, out, apply)
    current, active, added_windows = C.add_missing_windows(spec, active, current, out, S.inspect)
    if added_windows:
        stages.append("add_windows")
    set_start = startup and (startup in added_windows or startup != renames.get(previous_startup, previous_startup))
    before_master = C.index_meta(active)[0]
    current, active, expected_master = update_master(current, active, startup if set_start else None, out, spec, plan)
    if C.index_meta(active)[0] != before_master:
        stages.append("window_startup" if set_start else "child_window_list")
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
    def reorder(window, archive):
        from 原生界面样式 import CommonEnvelope
        objects = {CommonEnvelope.parse(c).name.value: c for c in archive.controls}
        archive.controls = [objects[c["name"]] for c in window["controls"]]

    previous_stage = plan.sequence if plan else None
    ordered, active = rewrite_windows(current, active, spec, out, "control-order", reorder, plan)
    reordered = ordered != current
    if plan is not None:
        reordered = plan.sequence != previous_stage
        current, active, _ = plan.commit(current, out)
    else:
        current = ordered
    if reordered:
        stages.append("control_order")
        actual_order = list(existing_controls(active, C.index_meta(active)[2], source_windows))
        for window in spec["windows"]:
            if [name for owner, name in actual_order if owner == window["name"]] != [c["name"] for c in window["controls"]]:
                raise ValueError(f"构件层级反读不一致：{window['name']}")
    master = next(r for r in C.index_meta(active)[2]["rows"]
                  if r["table"] == "WndControl" and r.get("iID") == 1)
    if (active / master["lbObjects"]["file"]).read_bytes() != expected_master:
        raise ValueError("主控窗口启动项或子窗口名单反读不一致")
    C.verify_control_names(spec, active)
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
                  verify=dict(ok=True, selected=len(chosen), deleted_controls=len(removed), replaced_controls=len(replaced)),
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
