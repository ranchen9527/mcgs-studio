# -*- coding: utf-8 -*-
"""convert_create.py — 工程JSON v2 spec → 完整 MCP（新建路线：从骨架 create 全部控件）。

默认链路：按目标分辨率首次创建工程库和窗口行 → 在独立导出快照中创建变量/构件并编译属性 → 合并窗口属性和工程保真行 → 一次受保护属性事务 → 完整物理反读 → 原子发布。
创建与属性编辑复用原生编译器，阶段之间使用虚拟指纹，不重复写库。

详见 references/maintenance.md。

用法：
  python convert_create.py --spec <工程JSONv2.json>
                           --out <工作目录> [--deliver <交付.mcp>] [--dry-run]
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path

import convert as C  # 复用翻译函数（同目录）

HERE = Path(__file__).resolve().parent

# 工程JSON kind → create 的 op 与 kind 别名（标签用 add_label，其余 add_control+kind=原名）
LABEL_KINDS = {"标签"}


def build_create_spec(spec: dict, win_ids: dict) -> dict:
    """工程JSON → native create spec。只放 name/rect/动画功能/变量，基础属性留给 edit 阶段。"""
    ops = []
    _btn_actions = []      # 标准按钮动作（待脚本通道），仅记录
    name_to_window_index = {}  # (win_name, ctl_name) → 顺序（create 后按此定位）
    for win in spec.get("windows", []):
        wname = win["name"]
        if wname not in win_ids:
            continue
        wid = str(win_ids[wname])
        for i, ctl in enumerate(win.get("controls", [])):
            kind = ctl.get("kind", "标签")
            name = ctl.get("name")
            if kind == "外挂构件":
                raise ValueError(f"{wname}/{name} 是未知外挂构件，须从原 MCP 增量导出以保留原记录")
            if not name:
                continue
            if kind in C.CURVE_KINDS:
                ops.append({"op":"add_control", "window":wid, "name":name, "kind":kind,
                            "rect":ctl.get("rect", [0, 0, 100, 60])})
                name_to_window_index[(wname, name)] = i
                continue
            features = {}
            # 动画 feature（output/states/visible 等）
            # 显示输出：v2 用 output{enabled,var,type,bit,offText,onText}；兼容旧扁平字段
            _o = ctl.get("output") if isinstance(ctl.get("output"), dict) else None
            # 2026-11-22：只有标签有「显示输出」能力；动画显示是「变量显示(binding)」，
            # 工程JSON里若残留 showOutput/displayVar 不能当成 output 传给 native（0x502a 不接受）。
            _out_on = (kind == "标签") and (
                bool(_o.get("enabled")) if _o else bool(ctl.get("showOutput") or ctl.get("displayVar")))
            if _out_on:
                ot = (_o.get("type") if _o else ctl.get("outputType")) or "number"
                expr = ((_o.get("expression") or _o.get("var")) if _o else
                        (ctl.get("expression") or ctl.get("displayVar"))) or ""
                # 显示类型（2026-11-22：UI 用 整数/浮点数/字符串 = int/float/string；
                # 原生显示输出类型：0 开关、1 数值、2 字符串。
                sys.path.insert(0,str(C.SKILL/'scripts'))
                from label_output_format import output_fields
                fields=output_fields(ctl)
                # 2026-11-27 修复：fields 必须由 output.type 决定，绝不能被工程JSON里残留的
                # `fields:[1,4294967295,0,0]`（数值模板）覆盖 —— 否则日期/时间标签明明
                # 标了 type="string"，导出的 CAniOutput 仍是数值，浏览器显示字符串、
                # MCP 显示数值（已验证反馈过的老问题）。两者一致时字段值本来就相同。
                of = {"expression": expr, "fields": fields}
                if ot == "switch":
                    of["off_text"] = (_o.get("offText") if _o else ctl.get("offText")) or "关"
                    of["on_text"] = (_o.get("onText") if _o else ctl.get("onText")) or "开"
                features["output"] = of
            # 可见度（CAniVisible）：工程JSON visibility={expression:"..."} 或字符串表达式
            _vis = ctl.get("visible") or ctl.get("visibility")
            # create 的 CAniVisible 入口仅实证支持标签/位图；其余可见度
            # 由后续 build_edits -> visibility 的通用/动画类专属通道写入。
            # 不扩大模板白名单，避免矩形等在 create 阶段被拒收。
            if _vis and kind in ("标签", "位图"):
                _expr = _vis.get("expression", "") if isinstance(_vis, dict) else str(_vis)
                if _expr:
                    features["visible"] = {"expression": _expr}
            # 按钮动作（CAniClick）：工程JSON actions=[{type/action, target, target_id}]
            # 变量动作需 target_id（native 变量 id）——由调用方在变量创建后回填；无 id 时跳过并记录
            _acts = ctl.get("actions")
            if isinstance(_acts, list) and _acts:
                _mapped = []
                for a in _acts:
                    if not isinstance(a, dict):
                        continue
                    nm = a.get("action") or a.get("type") or ""
                    if nm in ("openWindow", "open_window"):
                        tgt = a.get("target")
                        # 2026-11-24 修严重 bug：这里原先复用外层循环变量 `wid`，
                        # 把"跳转目标窗口 ID"写进了 op["window"]，且污染同窗后续所有控件
                        # （表现为整窗控件被建到另一个窗口）。必须用独立局部名。
                        _wid_target = win_ids.get(tgt)
                        if isinstance(_wid_target, int) and tgt:
                            _mapped.append({"action": "open_window", "target": tgt,
                                            "target_id": _wid_target})
                        continue
                    tid = a.get("target_id")
                    tgt = a.get("target")
                    if isinstance(tid, int) and isinstance(tgt, str) and tgt:
                        _mapped.append({"action": nm, "target": tgt, "target_id": tid})
                if _mapped:
                    if kind in LABEL_KINDS:
                        features["click"] = {"actions": _mapped}   # 标签/图形：CAniClick
                    else:
                        # 标准按钮(0x5027)不接受 click feature：MCGS 里按钮动作走
                        # press_source/release_source 脚本，待接入脚本通道后写入
                        _btn_actions.append({"window": wname, "name": name, "actions": _mapped})
            if ctl.get("states") and kind in ("动画按钮", "动画显示"):
                # native create 的 states 收的是状态数量(int)，状态内容在 edit/multistate 阶段补
                features["states"] = len(ctl["states"])
            # 功能：窗口跳转 / 变量操作 / 系统动作
            action = ctl.get("action")
            if isinstance(action, dict):
                typ = action.get("type")
                if typ in ("openWindow", "closeWindow"):
                    j = {"target": action.get("target")}
                    if typ == "closeWindow": j["action"] = "close"
                    features["window_jump"] = j
                elif typ in ("dataAction", "data_action"):
                    features["data_action"] = {"action": action.get("op", "set1"),
                                               "target": action.get("target")}
                elif typ in ("print", "exit"):
                    features["system_action"] = typ
            # 按钮两状态文本/图（create 阶段 ButtonArchive 支持 text/image 两状态？先透传 up/down）
            if kind == "标准按钮" and ("up" in ctl or "down" in ctl):
                pass  # 两状态属性在 edit 阶段补（control_patch 已支持 up/down）
            # 标签文本：caption 走 create（build_label 支持）；其他控件文本走 edit
            op = {"op": "add_label" if kind in LABEL_KINDS else "add_control",
                  "window": wid, "name": name,
                  "rect": ctl.get("rect", [0, 0, 100, 60])}
            if kind in LABEL_KINDS:
                op["caption"] = ctl.get("nativeCaption", ctl.get("text", ""))
            else:
                op["kind"] = kind  # 中文别名原生支持
            if features:
                op["features"] = features
            ops.append(op)
            name_to_window_index[(wname, name)] = i
    if _btn_actions:
        import sys as _sys
        print("标准按钮动作由后续edit阶段写入: " +
              ", ".join("%s/%s" % (b["window"], b["name"]) for b in _btn_actions), file=_sys.stderr)
    return {"operations": ops}, name_to_window_index


def build_variables_spec(spec: dict, with_groups: bool = True, *, update_existing=False) -> dict | None:
    """建变量 create spec。2026-11-24：标量走 add_variable，组对象走 add_group。"""
    ops = []
    for v in spec.get("variables", []):
        if v.get("role") not in ("menu_state", None) or not v.get("auto_create", True):
            continue
        if not v.get("name"):
            continue
        kind = str(v.get("type", "整数"))
        if kind in ("组对象", "group") or v.get("kind") == 0xffffffff:
            if with_groups:
                # 组对象成员名→id：create 阶段按顺序分配 id，工程JSON若有显式 id 用之，否则稍后补
                ops.append({"op": "add_group", "name": v["name"],
                            "note": v.get("note", ""), "unit": v.get("unit", ""),
                            "save": {k: v.get("save", {}).get(k) for k in
                                     ("save_space", "save_flag", "save_space_on", "save_period")
                                     if v.get("save", {}).get(k) is not None},
                            "_members": v.get("members") or [],  # 成员名，二遍补 ID
                            **({"power_hold": True} if v.get("power_hold") else {})})
            continue
        ka = "整数" if kind in ("整数", "int", "integer", "开关") else (
            "数值" if kind in ("数值", "number", "float", "浮点", "浮点数") else "字符")
        details = {"initial": str(v.get("init", 0)), "note": v.get("note", ""), "unit": v.get("unit", "")}
        if update_existing:
            details = {native: str(v[field] if v[field] is not None else "") for field, native in
                       (("init", "initial"), ("note", "note"), ("unit", "unit")) if field in v}
        ops.append({"op": "add_variable", "name": v["name"], "kind": ka,
                    **details, **{k: v[k] for k in ("power_hold", "pointer", "alarms") if k in v},
                    **({"update_existing": True} if update_existing else {})})
    return {"operations": ops} if ops else None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--deliver")
    ap.add_argument("--no-variables", action="store_true")
    ap.add_argument("--assets", default="", help="素材目录（写 image 需要）")
    ap.add_argument("--resolution", default="", help="目标分辨率 WxH（如 1024x768），缺省用工程分辨率")
    ap.add_argument("--baseline-spec", default="", dest="baseline_spec",
                    help="原工程全字段 spec（ctrl_fields 产物，mcgs-spec/2）。"
                         "全档重建时工程JSON缺失的参数从它搬回，防止被骨架模板默认覆盖。")

    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    export_started=time.perf_counter()
    C.STAGE_TIMINGS.clear()

    spec_path = Path(args.spec).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    C.TIMING_FILE=out/"stage-timings.json"
    if args.assets:
        _base = Path(args.assets).resolve()
        C.ASSETS_DIR = _base
        # Resolve project assets before the shared library.
        C.ASSET_DIRS = [d for d in (_base / "user", _base / "ai",
                                    _base / "_user", _base / "_ai", _base) if d.exists()]
    baseline_spec = None
    if args.baseline_spec:
        try:
            baseline_spec = C.load_json(Path(args.baseline_spec).resolve())
            print("baseline-spec 控件数:",
                  sum(len(w.get("controls", [])) for w in baseline_spec.get("windows", [])),
                  file=sys.stderr)
        except Exception as e:
            print("baseline-spec 加载失败，按模板默认重建:", e, file=sys.stderr)
    spec = C.load_project(spec_path)

    # --resolution > project.resolution > legacy window size.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    # Access export files are short-lived and must be released between write and readback.
    try:
        import pyodbc
    except ImportError:
        pass
    else:
        pyodbc.pooling = False
    _target = None
    if getattr(args, "resolution", ""):
        _target = tuple(int(x) for x in args.resolution.lower().replace("×", "x").split("x"))
    else:
        _sizes = [w["size"] for w in spec.get("windows", []) if w.get("size") and not (w.get("child") or w.get("public"))]
        _pr = (spec.get("project") or {}).get("resolution")
        if _pr and len(_pr) == 2:
            _target = tuple(map(int, _pr))
        elif _sizes:
            _target = tuple(map(int, _sizes[0]))
        else:
            _target = (800, 480)
    if _target:
        if len(_target) != 2 or min(_target) <= 0:
            raise ValueError("Invalid project resolution")
        for window in spec.get("windows", []):
            if not window.get("size"):
                window["size"] = list(_target)
    sys.path.insert(0, str(C.SKILL / "assets/native-cli/scripts"))
    from mcgs_file import create_verified, studio_seed

    skel = out / "generated_base.mcp"
    seed = studio_seed(_target, spec.get("windows", []), (spec.get("project") or {}).get("startWindow"))
    C._timed_external(create_verified)(skel, seed)
    skel_export = C.run_inspect(skel, out / "generated_base_export")
    report = {"spec": str(spec_path), "skeleton": str(skel),
              "stages": [{"stage": "generate_project_database", "windows": len(seed["WndUser"]["rows"]),
                          "all_table_values_equal": True}],
              "resolution": {"to": list(_target), "set_on_create": True},
              "field_coverage": C.field_coverage(spec)}

    _, win_ids, _ = C.index_meta(skel_export)

    # ① create spec（含变量 + 控件）
    var_spec = None if args.no_variables else build_variables_spec(spec, with_groups=False, update_existing=True)
    ctrl_create, name_index = build_create_spec(spec, win_ids)
    (out / "create-controls.json").write_text(
        json.dumps(ctrl_create, ensure_ascii=False, indent=2), encoding="utf-8")
    report["stages"].append({"stage": "build_create", "controls": len(ctrl_create["operations"]),
                             "variables": len(var_spec["operations"]) if var_spec else 0})
    if args.dry_run:
        json.dump(report, open(out / "convert-report.json", "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print(json.dumps(report, ensure_ascii=False, indent=2)); return

    import planned_create
    planned_create.run(spec, skel, skel_export, out, args, report, baseline_spec, export_started)


def plan_window_properties(spec, export_dir) -> dict:
    """根据工程 JSON 生成窗口属性写入计划。

    字段映射（见 native 层字段字典 §6.2-6.5）：
      name→props[1]；size→props[6]/[7]；child→props[11]+[12]；
      childMode→props[14]；bg→props[15]；refWindow→event_tail[-8:-4]（窗口 ID）。
    写入文件走 ACE SQL UPDATE（blob 变长，禁止字节 patch）。
    """
    import importlib
    from pathlib import Path as _P
    sys.path.insert(0, str(C.NATIVE_TOOL.parent / "native"))
    WP = importlib.import_module("window_props_patch")

    wins = spec.get("windows") or []
    if not wins:
        return {"stage": "window_props", "skipped": "no windows"}
    idx = C.load_json(_P(export_dir) / "index.json")
    rows = {}
    for r in idx["rows"]:
        if r.get("table") == "WndUser" and (r.get("lbObjects") or {}).get("file"):
            rows[str(r.get("strName"))] = (int(r.get("iID")), _P(export_dir) / r["lbObjects"]["file"])
    if not rows:
        return {"stage": "window_props", "skipped": "no WndUser rows"}

    # Resolve public references against prepared IDs.
    name2id = {n: v[0] for n, v in rows.items()}
    pending = []
    changed = 0
    startup = str((spec.get("project") or {}).get("startWindow") or "")
    startup_report = None
    if startup:
        if startup not in rows:
            raise ValueError("启动窗口不存在：%s" % startup)
        _wc = [r for r in idx["rows"] if r.get("table") == "WndControl"
               and int(r.get("iID") or -1) == 1]
        if not _wc:
            raise ValueError("MCP 缺少 WndControl/1，无法设置启动窗口")
        _wf = _wc[0].get("lbObjects") or {}
        _wc_blob = (_P(export_dir) / _wf["file"]).read_bytes()
        import wndcontrol_startup as WS
        _cur = WS.parse(_wc_blob)
        if _cur["name"] != startup or _cur["wid"] != rows[startup][0]:
            _raw=WS.set_startup(_wc_blob,startup,rows[startup][0])
            pending.append({"table":"WndControl","iID":1,"raw":_raw})
            changed += 1
        startup_report = {"name": startup, "wid": rows[startup][0], "was": _cur["name"]}
    for w in wins:
        wname = w.get("name")
        if wname not in rows:
            continue
        iid, blobfile = rows[wname]
        blob = blobfile.read_bytes()
        try:
            cur = WP.read_props(blob)
        except Exception as e:
            print("窗口属性解析失败，跳过 %s: %s" % (wname, e), file=sys.stderr)
            continue
        kw = {}
        size = w.get("size")
        if size and list(size) != list(cur["size"]):
            kw["size"] = [int(size[0]), int(size[1])]
        if bool(w.get("child", False)) != bool(cur["child"]):
            kw["child"] = bool(w.get("child", False))
        if w.get("childMode") is not None and int(w["childMode"]) != int(cur["childMode"]):
            kw["child_mode"] = int(w["childMode"])
        if w.get("bg") is not None:
            # Window props[15] is a COLORREF, matching the native UI and reader.
            bgv = WP.encode_bg(w['bg'])
            if bgv != int(cur["bg"]):
                kw["bg"] = bgv
        refname = w.get("refWindow", "")
        if refname and refname not in name2id:
            raise ValueError(f"公共窗口不存在：{wname} → {refname}")
        want_ref = name2id.get(refname)
        if cur["refPublicId"] != want_ref:
            kw["ref_public_id"] = want_ref
        new_blob = WP.patch_props(blob, **kw) if kw else blob
        native_window=w.get('nativeWindow')
        if native_window is not None:
            if not isinstance(native_window,dict) or set(native_window)!={'retainedProperties'}:
                raise ValueError('nativeWindow保真结构错误')
            retained=native_window['retainedProperties']
            if not isinstance(retained,dict) or set(retained)-{'19','20'}:
                raise ValueError('nativeWindow仅保留原厂属性19/20，不推断语义')
            from mcs_window_archive import WindowArchive
            archive=WindowArchive.parse(new_blob);settings=archive.settings()
            for key,value in retained.items():
                if type(value) is not int or not -2147483648<=value<=2147483647:
                    raise ValueError('原生窗口保留属性需要i32')
                settings.properties[int(key)].value=value
            archive.trailer=settings.to_bytes();new_blob=archive.to_bytes()
        if new_blob==blob:
            continue
        pending.append({"iID": iid, "raw": new_blob})
        changed += 1
    return dict(stage="window_props", changed=changed, pending=pending, startup=startup_report)


def merge_src_with_baseline(src, base_ctl):
    """工程JSON缺失的参数从原工程全字段 spec 补齐（防止全档重建被骨架模板默认覆盖）。

    规则：工程JSON键存在就用工程JSON值（含 null 的明确语义，如 border=None=无边线）；
    只补「工程JSON连键都没有」的参数。多状态文本同理；空字符串及null均不继承。
    """
    if not base_ctl:
        return dict(src)
    from copy import deepcopy
    m = deepcopy(src)
    col = base_ctl.get("color") or {}
    al = base_ctl.get("align") or {}
    pairs = {
        "text": base_ctl.get("text"),
        "color": col.get("text"),
        "fill": col.get("fill"),
        "border": col.get("border"),
        "align": al.get("h"),
        "valign": al.get("v"),
        "borderWidth": base_ctl.get("border_width"),
        "radius": base_ctl.get("radius"),
    }
    for k, v in pairs.items():
        if k not in m and v is not None:
            m[k] = v
    if m.get("kind") in ("动画按钮", "动画显示"):
        for forbidden in ("border", "borderWidth", "line_width"):
            m.pop(forbidden,None)
        ms = base_ctl.get("multistate") or {}
        bt = ms.get("texts") or []
        st = m.get("states") or []
        if isinstance(st, list) and bt and len(st) == len(bt):
            for i, sv in enumerate(st):
                if isinstance(sv, dict) and "text" not in sv:
                    sv["text"] = bt[i]
    return m


def build_edit_spec(spec, export_dir, idx, name_index, baseline_spec=None):
    """create 后按 name→实际 index 定位，对每个控件生成基础属性 edits（base=None 全量）。"""
    C.VARIABLE_KINDS={v['name']:v.get('type') for v in spec.get('variables',[])}
    sha_base = idx["sha256"]
    # 读每个窗口的实际控件 name→index 与 payload sha
    ctrl = []
    skipped = []
    for win in spec.get("windows", []):
        wname = win["name"]
        if wname not in name_index:  # 用 name_index 的 key 判断窗口是否在工程JSON
            pass
        # 找窗口 id
        wid = None
        for row in idx["rows"]:
            if row["table"] == "WndUser" and row.get("strName") == wname:
                wid = str(row["row_key"]); break
        if wid is None:
            continue
        shas = C.window_control_shas(export_dir, idx, int(wid))
        # 从 BLOB 读 name→index
        import sys
        sys.path.insert(0, str(C.NATIVE_TOOL.parent / "native"))
        from mcs_window_archive import WindowArchive
        from mcgs_native_zip import unpack, MARKER
        from 原生界面样式 import CommonEnvelope
        row = next(r for r in idx["rows"] if r["table"] == "WndUser" and str(r["row_key"]) == wid)
        raw = (export_dir / row["lbObjects"]["file"]).read_bytes()
        if raw.startswith(MARKER): raw = unpack(raw)
        w = WindowArchive.parse(raw)
        actual = {}
        for i, c in enumerate(w.controls):
            try:
                actual[CommonEnvelope.parse(c).name.value] = i
            except Exception:
                pass
        for src in win.get("controls", []):
            nm = src.get("name")
            if nm not in actual:
                skipped.append({"window": wname, "name": nm, "reason": "create 后未找到"})
                continue
            real_i = actual[nm]
            kind = src.get("kind", "")
            # baseline 搬回：工程JSON缺失的参数用原工程值（不覆盖工程JSON明确设置，含 null 语义）
            base_ctl = None
            if baseline_spec:
                bw = next((bw for bw in baseline_spec.get("windows", [])
                           if bw.get("name") == wname), None)
                if bw:
                    base_ctl = next((bc for bc in bw.get("controls", [])
                                     if bc.get("name") == nm), None)
            merged = merge_src_with_baseline(src, base_ctl) if base_ctl else dict(src)
            # create 阶段已设状态数，edit 不能再写 states（数量相同会被拒）；
            # 但状态文本内容必须写——转成 native 的 state_texts（null=保留该状态原文本）
            src_edit = dict(merged)
            if kind in ("动画按钮", "动画显示") and isinstance(src_edit.get("states"), list):
                _sts = src_edit["states"]
                src_edit["state_texts"] = [
                    (s.get("text") if isinstance(s, dict) else None)
                    for s in _sts
                ]
                # 逐态文本颜色（2026-11-26）：states[i].color=[r,g,b]，None=不改
                _scols=[]; _anycol=False
                for s in _sts:
                    col=s.get("color") if isinstance(s,dict) else None
                    _scols.append(col if isinstance(col,list) and len(col)==3 else None)
                    _anycol=_anycol or bool(_scols[-1])
                if _anycol:
                    src_edit["state_text_colors"]=_scols
                # 多状态图片（2026-11-22）：states[i].image → state_images（绝对路径或 None）
                # 原先把 states 整条删掉，导致两态图永不导出；这里先转成逐状态图片路径。
                # 2026-11-27 修正：必须**无条件**下发 state_images。纯文本动画显示的所有态
                # 都没图时，若不下发，MCGS 新建模板自带的默认图片会原样留在 MCP 里
                # （实测 10 个无图动画显示每态仍有 1 张图）。None 在 native 里是
                # 「清空该态图片子项」的显式语义，不是「不修改」。
                _simgs = []
                for s in _sts:
                    _nm = s.get("image") if isinstance(s, dict) else None
                    if _nm:
                        _ap = C.resolve_asset(_nm)
                        _simgs.append(str(_ap) if _ap else None)
                    else:
                        _simgs.append(None)
                src_edit["state_images"] = _simgs
                src_edit["_export_states"] = _sts
                del src_edit["states"]
            _winids = {}
            for _r in idx['rows']:
                if _r.get('table') == 'WndUser':
                    _winids[_r.get('strName')] = int(_r.get('iID'))
            edits = C.build_edits(src_edit, None, skipped, wname, kind, win_ids=_winids)
            # text 只有 label/标准按钮能改（control_patch 限制），矩形/输入框等的 text 剔除
            if kind not in ("标签", "标准按钮"):
                edits.pop("text", None)
            # 2026-11-24：全档的 create 阶段已按 features.output 写入显示输出（CAniOutput），
            # edit 阶段不再重复下发 label_output（control_patch 无该编辑通道，会整批拒收）。
            # label_output现在走通用动画结构化替换，可更新格式。
            # 图形/标签点击动作由edit统一写CAniClick和公共事件位；nativeCommon最后恢复其它公共字段。
            if not edits:
                continue
            ctrl.append({"window": wid, "path": [real_i],
                         "sha256": shas[real_i], "edits": edits})
    return {"input_sha256": sha_base, "controls": ctrl}, skipped


if __name__ == "__main__":
    main()
