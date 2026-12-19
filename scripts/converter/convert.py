# -*- coding: utf-8 -*-
"""convert.py — 工程JSON spec.json → MCP（Studio 转换器，薄编排）。

设计原则（见 SKILL.md 三铁律）：
- 不重写底层写入逻辑：工程JSON → native_tool 的 controls/variables/create spec → native_tool 编译 manifest → run.ps1 apply。
- 整窗重打包、变长重算、roundtrip 自校验、逆操作校验，全部由本 skill 内置 native_tool 内部完成。
- 本脚本只做「翻译 + 编排 + 校验」，失败即停（fail-closed）。

用法：
  python convert.py --spec <工程.json> --export <离线导出目录> --mcp <基线.mcp>
                    --out <工作目录> [--deliver <交付.mcp>] [--dry-run]

--dry-run 只生成 native spec + manifest，不写入文件 MCP（用于检查翻译是否正确）。
"""
from __future__ import annotations
import argparse, hashlib, json, os, shutil, struct, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 2026-11-24 发布修正：skill 自包含，SKILL=本 skill 根（scripts/ 的上一级），
# 不再回退到外部安装副本（发布机没有它也能跑）。
SKILL = Path(os.environ.get("MCGS_STUDIO", str(HERE.parent.parent)))
NATIVE_TOOL = SKILL / "scripts" / "native_tool.py"
RUN_PS1 = SKILL / "run.ps1"
PY = sys.executable

# 工程JSON kind → 是否类专属写入（control_patch 的 parsers 仅这 3 种走类专属）
CLASS_KINDS = {"标签", "输入框", "标准按钮"}
CURVE_KINDS = ("实时曲线", "历史曲线")
# 工程JSON kind → native type_id（用于日志/校验，写入本身按 path 定位，不依赖此映射）
KIND_TYPE = {
    "直线": 0x5002, "矩形": 0x5004, "圆角矩形": 0x5005, "椭圆": 0x5006,
    "三角形": 0x5013, "箭头": 0x501b,
    "标签": 0x5008, "位图": 0x5009, "输入框": 0x5025, "标准按钮": 0x5027,
    "动画按钮": 0x5028, "动画显示": 0x502a, "百分比填充": 0x5031,
    "组合框": 0x503c,
}
# 工程JSON字段 → native edits 键 + 翻译器。只翻译真正变化的字段。
ASSETS_DIR = None   # 素材根目录（兼容单目录）
ASSET_DIRS = []     # 素材多目录优先级：_user > _ai > 根（由调用方设置）


def resolve_asset(name: str):
    """按优先级找素材文件；找不到返回 None。支持 @sys: 前缀（系统图库，随 skill 分发）。"""
    from pathlib import Path as _P
    n = str(name or "").replace(chr(92), "/").split("/")[-1]
    sys_hint = n.startswith("@sys:")
    if sys_hint:
        n = n[5:]
        sys_lib = _P(__file__).resolve().parents[2] / "assets" / "system-library"
        for sub in ("buttons", "icons", "frames", ""):
            p = (sys_lib / sub / n) if sub else (sys_lib / n)
            if p.is_file():
                return p
        # 程序默认图隐藏槽（2026-11-22）：@sys: 默认图必须能被导出解析到
        p = sys_lib / "_default" / n
        if p.is_file():
            return p
    for d in ASSET_DIRS:
        p = _P(d) / n
        if p.is_file():
            return p
    if ASSETS_DIR:
        p = _P(ASSETS_DIR) / n
        if p.is_file():
            return p
    return None
VARIABLE_KINDS = {}
COLOR_FIELDS = {"fill", "border", "color"}          # color=文字色→native text_color
DIRECT_FIELDS = {
    "nativeCommon": "native_common","text": "text", "radius": "radius", "states": "states",
                 "inputVar": "binding",
                 "levels": "levels", "binding": "binding",
                 "bit_display": "bit_display", "bit": "bit",
                 "up": "up", "down": "down",  # 标准按钮两状态独立设置
                 # 动画按钮变量显示/设置（v2 键名与 native 一致；越界字段由 _NK 白名单剔除）
                 "display_mode": "display_mode", "display_bit": "display_bit",
                 "output_binding": "output_binding", "output_category": "output_category",
                 "output_bit": "output_bit", "same_variable": "same_variable",
                 "op": "op", "operand": "operand", "upper": "upper", "lower": "lower",
                 "delay": "delay", "interval": "interval"}
ALIGN_MAP = {"左对齐": 0, "居中": 1, "右对齐": 2,
             "上对齐": 0, "垂直居中": 1, "下对齐": 2,
             "左": 0, "中": 1, "右": 2, "上": 0, "下": 2,
             "(无)": None, "": None}


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def rgb_to_cref(v) -> int | None:
    """'(R,G,B)' → 0xRRGGBB（native control_patch._to_cref 会再做 R/B 交换成存储序）。"""
    if v is None or v == "" or str(v) in (
            "(无)", "(默认)", "(无填充)", "(无边线)", "(无边框)",
            "(空)", "(无图片)"):
        return None
    s = str(v).strip().strip("()")
    # 剥掉 "(R,G,B) 宽N" 里的宽度后缀
    s = s.split(")")[0].strip() if ")" in s else s
    parts = [p.strip() for p in s.replace("，", ",").split(",")]
    if len(parts) < 3:
        raise ValueError(f"无法解析颜色: {v!r}")
    r, g, b = (int(x) for x in parts[:3])
    return (r << 16) | (g << 8) | b   # 0xRRGGBB，交给 _to_cref 交换


def hex_to_cref(v) -> int | None:
    """'#RRGGBB' 或 0xRRGGBB → 0xRRGGBB（native 再交换）。"""
    if v is None or v == "":
        return None
    s = str(v).replace("#", "").replace("0x", "")
    if len(s) != 6:
        raise ValueError(f"无法解析颜色: {v!r}")
    return int(s, 16)


def parse_color(v) -> int | None:
    """统一入口：v2 [R,G,B] 数组 / v1 '(R,G,B)' 字符串 → 0xRRGGBB（native 再交换）。"""
    if v is None or v == "":
        return None
    if isinstance(v, list):  # v2 数值化
        if len(v) < 3:
            raise ValueError(f"颜色数组需 3 个元素: {v!r}")
        r, g, b = (int(x) for x in v[:3])
        return (r << 16) | (g << 8) | b
    if isinstance(v, int):
        return v
    s = str(v).strip()
    if s.startswith("#") or s.lower().startswith("0x"):
        return hex_to_cref(s)
    return rgb_to_cref(s)


def load_json(p):
    sys.path.insert(0,str(SKILL/'scripts'))
    from source_contract import loads,normalize
    value=loads(Path(p).read_text(encoding="utf-8-sig"))
    if isinstance(value,dict) and (str(value.get('schema','')).startswith('mcgs-studio/') or ('project' in value and 'windows' in value and 'schema' not in value)):
        value=normalize(value)
    return value


def load_project(path):
    """Public conversion inputs must be Studio v2 projects, not native snapshots."""
    value = load_json(path)
    from source_contract import require_project
    return require_project(value)


def index_meta(export_dir: Path):
    """读导出目录，返回 (input_sha256, 窗口名→id, 每个窗口控件 payload sha 列表)。"""
    idx = load_json(export_dir / "index.json")
    sha_base = idx["sha256"]
    win_ids = {}
    for row in idx["rows"]:
        if row.get("table") == "WndUser" and "strName" in row:
            win_ids[str(row["strName"])] = int(row["row_key"])
    return sha_base, win_ids, idx


def window_control_records(export_dir: Path, idx: dict, win_id: int):
    """从导出 BLOB 解析窗口，返回每个控件的 payload sha（与 native spec 一致）。"""
    sys.path.insert(0, str(NATIVE_TOOL.parent / "native"))
    from mcs_window_archive import WindowArchive
    from mcgs_native_zip import unpack, MARKER
    row = next(r for (t, k), r in
               [((r["table"], str(r["row_key"])), r) for r in idx["rows"]]
               if t == "WndUser" and k == str(win_id))
    info = row["lbObjects"]
    raw = (export_dir / info["file"]).read_bytes()
    if raw.startswith(MARKER):
        raw = unpack(raw)
    w = WindowArchive.parse(raw)
    return w.controls


def verify_control_names(spec, export_dir):
    """Check physical records before either export path publishes the staged file."""
    _, ids, idx = index_meta(export_dir)
    for window in spec["windows"]:
        owner = window["name"]
        records = window_control_records(export_dir, idx, ids[owner])
        from label_create import verify_control_name
        from 原生界面样式 import CommonEnvelope
        expected = [c["name"] for c in window["controls"]]
        actual = []
        for rec in records:
            cm = CommonEnvelope.parse(rec)
            verify_control_name(cm)
            actual.append(cm.name.value)
        if len(set(expected)) != len(expected) or actual != expected:
            raise ValueError(f"窗口 {owner} 构件名称、顺序与 JSON 不一致或重名，停止导出")
        import sync_properties as SP
        for ctl, rec in zip(window["controls"], records):
            kind = ctl["kind"]
            if kind in KIND_TYPE or kind in SP.PANEL_TYPES or kind in SP.PLUGIN_KINDS:
                if not SP.matches_control(kind, rec, KIND_TYPE):
                    raise ValueError(f"窗口 {owner} 构件 {ctl['name']} 的类型与 JSON 不一致")


def window_control_shas(export_dir: Path, idx: dict, win_id: int) -> list[str]:
    return [sha(c.payload) for c in window_control_records(export_dir, idx, win_id)]


def _align_val(v):
    """中文对齐(v1) 或数值(v2) → native 整数 0/1/2。"""
    if v is None or v == "" or v == "(无)":
        return None
    if isinstance(v, int):
        return v
    return ALIGN_MAP.get(str(v).strip())


def _font_height(v):
    """工程JSON fontSize（属性页字号 pt）→ native font.height(lfHeight)。

    2026-11-20 设计要求：工程JSON存属性页所见字号（如 14），MCGS 内部 lfHeight=round(pt×4/3)=19、
    运行渲染 19px。v1 负编码是历史格式兼容（|n| 已是 lfHeight，直接用）。
    """
    n = int(str(v).strip())
    return max(7, min(128, round(abs(n) * 4 / 3))) if n > 0 else abs(n)


NK = {
    "位图":      {"bounds", "image", "click_actions", "visibility"},
    "组合框":    {"bounds", "image", "combo_bg", "appearance", "visibility",
                  "enabled_expression", "disabled_when_nonzero", "disabled_style",
                  "textColor", "rowHeight", "oddBg", "evenBg", "comboImages", "fontSize"},
    "矩形":      {"bounds", "fill", "border", "line_width", "click_actions", "visibility"},
    "圆角矩形":  {"bounds", "fill", "border", "line_width", "radius", "click_actions", "visibility"},
    "三角形": {"bounds", "fill", "border", "line_width", "direction", "tipPercent"},
    "箭头": {"bounds", "fill", "border", "line_width", "direction"},
    "椭圆":      {"bounds", "fill", "border", "line_width", "click_actions", "visibility"},
    "直线":      {"bounds", "border", "line_width", "visibility"},   # 直线无按钮动作
    "标签":      {"bounds", "fill", "border", "line_width", "text", "text_color",
                  "align", "valign", "font", "states", "image", "radius", "visibility", "click_actions", "label_output",
                  "click_actions", "label_output", "unit_settings"},   # 标签也可挂按钮动作（CAniClick）+ 显示输出（CAniOutput，2026-11-23 打通）
    "输入框":    {"bounds", "fill", "border", "line_width", "text_color",
                  "align", "valign", "font", "unit", "unit_settings", "binding",
                  "minimum", "maximum", "format", "password", "natural_decimal",
                  "decimals", "input_digits", "round_half", "enabled_expression", "disabled_style", "disabled_when_nonzero",
                  "image"},   # 2026-11-27：输入框背景图通道打通（0x5025 双镜像）
    "标准按钮":  {"bounds", "fill", "border", "text", "text_color", "align", "valign",
                  "font", "image", "up", "down", "sameProps", "same_attr", "same_image",
                  "window_action", "data_action",
                  "system_action", "strategy_action", "bit_op", "clear_actions",
                  "openWindow", "closeWindow",
                  "press_source", "release_source",
                  "enabled_expression", "enabled_invert", "disabled_appearance"},
    # 2026-11-27 修复（验证要求逐字段核对）：以下 5 个键原先被误裁，导致导出的 MCP
    # 与浏览器画布不一致。native control_patch 0x5028/0x502a 分支实证支持：
    #   align=[水平,垂直]（0x502a 写文本子项 header[2:4]，0x5028 写 tail[-46]）
    #   text_color（统一设置所有文本子项字符色）/ fill / border / line_width（None=关 brush/pen 开关）
    # 注意 native 没有独立的 valign 键，顶层 align/valign 必须合并成 align=[h,v]（见 build_edits）。
    "动画按钮":  {"bounds", "font", "text", "image", "states", "state_groups", "state_images", "state_aligns", "state_fills", "state_fonts", "levels", "binding",
                  "display_mode", "display_bit", "output_binding", "output_category",
                  "output_bit", "same_variable", "op", "operand", "upper", "lower",
                  "delay", "interval", "state_texts", "state_text_colors", "enabled_expression",
                  "enabled_invert", "disabled_appearance", "mouse_down_source",
                  "align", "text_color", "fill", "border", "line_width"},
    "动画显示":  {"bounds", "font", "text", "image", "states", "state_groups", "state_images", "state_aligns", "state_fills", "state_fonts", "levels", "binding",
                  "bit_display", "bit", "state_texts", "state_text_colors", "visibility", "enabled_expression",
                      "enabled_invert", "disabled_appearance",
                      "align", "text_color", "fill", "border", "line_width"},
    "百分比填充":{"bounds", "fill", "bg", "color", "fontSize", "font", "borderType", "hidePercent", "appearance", "visibility"},
    # 外挂构件（0x503D 各变体）只支持外观类字段，基础填充/边线/图片一律不接受
    "报警条":    {"bounds", "fill", "border", "color", "fontSize", "colors", "font_height", "visibility", "alarm_object"},
    "报警浏览":  {"bounds", "appearance"},
    "存盘浏览":  {"bounds", "appearance"},
    "配方":      {"bounds", "appearance"},
    "XY曲线":    {"bounds", "appearance"},
    "动图":      {"bounds", "image"},
    "实时曲线":  {"bounds"},
    "历史曲线":  {"bounds"},
}


for _native_allowed in NK.values():
    _native_allowed.add('native_common')


def match_animation_states(states, previous):
    """Match unchanged thresholds, then states whose other fields uniquely agree."""
    from struct import pack
    by_value = {pack("<f", state.get("value", i)): i for i, state in enumerate(previous)}
    positions = [by_value.get(pack("<f", state.get("value", i))) for i, state in enumerate(states)]
    still_available = set(range(len(previous))) - set(positions)
    for index, position in enumerate(positions):
        if position is not None:
            continue
        fields = {k: v for k, v in states[index].items() if k != "value"}
        matches = [i for i in still_available
                   if fields == {k: v for k, v in previous[i].items() if k != "value"}]
        if len(matches) == 1:
            positions[index] = matches[0]
            still_available.remove(matches[0])
    # An otherwise ambiguous change could reassign opaque children silently.
    if still_available and None in positions:
        if len(still_available) == positions.count(None) == 1:
            positions[positions.index(None)] = still_available.pop()
        else:
            raise ValueError("无法唯一对应原分段，请分次修改分段点和图文")
    return positions


def build_edits(cur: dict, base: dict | None, skipped: list, wname: str, kind: str = "",
                win_ids: dict | None = None, *, partial=False) -> dict:
    """只把相对 base 真正变化的字段翻译成 native edits。

    兼容 v1(中文占位符) 与 v2(数值/null)。工程JSON字段语义见 references/06。
    """
    edits = {}
    b = base or {}

    def changed(k):
        if k not in cur:
            return False
        if base is None:
            # 全档重建（create 后补属性）：所有存在的字段都要写。
            # 关键：border/fill/color 的 null 是「明确无边线/无填充」的有效值，
            # 若按「!= 空」判定会把清空边线的操作漏掉（create 默认 vt=1，必须写 null 才能关）。
            # 值等于当前的项由后续 self_filter（cp.edit 试算）剔除。
            return True
        return cur.get(k) != b.get(k)

    # Studio stores [x,y,w,h], including signed widths and heights for lines.
    if changed("rect") and cur["rect"]:
        x, y, w, h = cur["rect"][:4]
        edits["bounds"] = [x, y, x + w, y + h]
    if kind in CURVE_KINDS:
        return edits

    is_input = kind == "输入框"
    if kind in ("标签", "输入框") and (changed("showUnit") or "showUnit" in cur and changed("unit")):
        edits["unit_settings"] = {"unit": cur.get("unit") or "", "showUnit": cur["showUnit"]}
    if kind == "标签" and changed("nativeCaption"):
        edits["text"] = cur["nativeCaption"]
    for key in ("direction", "tipPercent"):
        if changed(key):
            edits[key] = cur[key]

    # 颜色字段。注意输入框的 border 语义是「边框类型」不是颜色，颜色走 borderType 之外的处理。
    native_key = {"fill": "fill", "border": "border", "color": "text_color"}
    for key in COLOR_FIELDS:
        if key in cur and changed(key):
            val = cur[key]
            # 输入框 border 一律跳过（它的 border 语义是 int 边框类型，走下面的 borderType）
            if key == "border" and is_input:
                continue
            # 报警条三色走 colors 数组通道（native 0x503D 只收 colors/font_height/bounds）
            if kind == "报警条":
                continue
            try:
                _c = parse_color(val)
                # 2026-11-27 修：None（无填充/无边线）必须转成 False 传给 native，
                # 直接把 None 塞进 edits 会让 native 报 "'NoneType' object is not iterable"。
                edits[native_key[key]] = _c
            except ValueError as e:
                skipped.append({"window": wname, "name": cur.get("name"), "reason": str(e)})

    # 输入框边框类型 3 选 1（0无/1普通/2三维）→ native border(int)
    if is_input and "borderType" in cur and changed("borderType"):
        edits["border"] = int(cur["borderType"])

    # 标准按钮动作（2026-11-21 设计要求：参考 ButtonArchive 解析；按下/释放脚本走
    # ButtonProperties.press_script / preserved_text，native control_patch 已有通道）
    if kind == "标准按钮":
        if changed("pressScript") and cur.get("pressScript") is not None:
            edits["press_source"] = str(cur["pressScript"])
        if changed("releaseScript") and cur.get("releaseScript") is not None:
            edits["release_source"] = str(cur["releaseScript"])
        # 按钮动作（多选：打开窗口/关闭窗口/数值操作，槽位表 1/2/7）；旧 windowAction 兼容
        if changed("openWindow") or changed("closeWindow") or changed("windowAction"):
            acts = []
            ow = cur.get("openWindow")
            if isinstance(ow, dict) and ow.get("window"):
                acts.append({"action": "open", "window": ow.get("window"), "wid": ow.get("wid")})
            cw = cur.get("closeWindow")
            if isinstance(cw, dict) and cw.get("window"):
                acts.append({"action": "close", "window": cw.get("window"), "wid": cw.get("wid")})
            legacy = cur.get("windowAction")
            if not acts and isinstance(legacy, dict) and legacy.get("window"):
                acts.append({"action": legacy.get("action") or "open",
                             "window": legacy.get("window"), "wid": legacy.get("wid")})
            edits["window_action"] = acts
        if changed("dataAction") and cur.get("dataAction") is not None:
            edits["data_action"] = cur.get("dataAction")
        if changed("systemAction") and cur.get("systemAction") is not None:
            edits["system_action"] = cur.get("systemAction")
        # 安全属性（ButtonArchive 原生字段）
        if changed("enabledExpression") and cur.get("enabledExpression") is not None:
            edits["enabled_expression"] = str(cur["enabledExpression"])
        if changed("enabledInvert"):
            edits["enabled_invert"] = 1 if cur.get("enabledInvert") else 0
        if changed("disabledAppearance") and cur.get("disabledAppearance") is not None:
            edits["disabled_appearance"] = int(cur["disabledAppearance"])

    # 输入框操作/安全属性（2026-11-20 设计要求截图补齐，参数与 MCGS 属性页一一对应）：
    # 单位=unit、输入范围=minimum/maximum、数据格式=format（3浮点→0xFFFFFFFF自然）、
    # 固定小数位数=decimals、自然小数=natural_decimal、密码格式=password、
    # 使能表达式=enabled_expression、条件=disabled_when_nonzero、失效样式=disabled_style
    if is_input:
        def bound_type(control):
            value = VARIABLE_KINDS.get(control.get("inputVar"))
            return _TYPE_KIND.get(value, value)
        input_kind = bound_type(cur)
        previous_kind = bound_type(b)
        initialize_range = not partial and ((base is None) or (
            changed("inputVar") and input_kind in (1, 2) and previous_kind not in (1, 2)))
        if changed("unit") and "showUnit" not in cur and cur.get("unit") is not None:
            edits["unit"] = str(cur["unit"])
        # 2026-11-27：输入范围缺省必须是 MCGS 属性页默认 -10000000 ~ 10000000。
        # 以前「工程JSON没这个键就不写」，骨架模板的 ±1e10 会原样留在 MCP 里
        # （实测 A03 三个查询输入框写入文件 -1e10~1e10）。全档重建一律写；
        # 增量时按变化写，工程JSON删掉范围时恢复默认。
        if initialize_range or changed("minValue"):
            _v = cur.get("minValue")
            edits["minimum"] = float(_v if _v is not None else -10000000)
        if initialize_range or changed("maxValue"):
            _v = cur.get("maxValue")
            edits["maximum"] = float(_v if _v is not None else 10000000)
        if changed("numberFormat") and cur.get("numberFormat") is not None:
            nf = int(cur["numberFormat"])
            edits["format"] = 0xFFFFFFFF if nf == 3 else nf
        if input_kind == 2 and (any(changed(k) for k in
                ("naturalDecimal","decimals","maxSignificantDigits","minIntegerDigits"))
                or (not partial and (base is None or changed("inputVar")))):
            natural = cur.get("naturalDecimal",True)
            edits["natural_decimal"] = int(natural)
            edits["input_digits"] = cur.get("maxSignificantDigits",0) if natural else cur.get("minIntegerDigits",1)
            edits["decimals"] = cur.get("decimals",2)
        if changed("password"):
            edits["password"] = 1 if cur.get("password") else 0
        # 更新样本控件22/25已证实round_half在appearance固定头+8，独立于自然小数。
        if input_kind == 2 and changed("roundHalf"):
            edits["round_half"] = 1 if cur.get("roundHalf") else 0
        if changed("enabledExpression") and cur.get("enabledExpression") is not None:
            edits["enabled_expression"] = str(cur["enabledExpression"])
        if changed("enabledWhen") and cur.get("enabledWhen") is not None:
            edits["disabled_when_nonzero"] = int(cur["enabledWhen"])
        if changed("disabledStyle") and cur.get("disabledStyle") is not None:
            edits["disabled_style"] = int(cur["disabledStyle"])

    # 组合框安全属性（2026-11-22 样本实证）：条件 + 失效样式在 content 末尾倒数第10/9字节。
    # 样本无使能表达式 CString 槽，暂只映射 when/style；enabledExpression 等带值样本再开。
    if kind == "组合框":
        if changed("enabledExpression") and cur.get("enabledExpression") is not None:
            edits["enabled_expression"] = str(cur["enabledExpression"])
        if changed("enabledWhen") and cur.get("enabledWhen") is not None:
            edits["disabled_when_nonzero"] = int(cur["enabledWhen"])
        if changed("disabledStyle") and cur.get("disabledStyle") is not None:
            edits["disabled_style"] = int(cur["disabledStyle"])

    # 组合框外观（2026-11-23 打通，设计要求字段）：文本色/行高/奇行背景/偶行背景 → appearance edit
    # （native appearance_patch._combo_patch 实证支持；颜色格式 = 0xRRGGBB int / None=无填充）。
    # 字体/字号与「标题背景图」缺样本（样本三图未同时出现），暂不导出——明示待办。
    if kind == "组合框":
        def _cref(v):
            return None if v is None else ((int(v[0]) << 16) | (int(v[1]) << 8) | int(v[2]))
        _ap = {}
        if changed("fontSize") and cur.get("fontSize") is not None:
            # 2026-11-24：组合框 appearance.font 的 lfHeight 为**负值**（与百分比填充同构，
            # 样本 0xFFFFFFED=-19）；_font_height 返回正值，这里取负后再下发。
            _ap["font"] = {"height": -abs(_font_height(cur["fontSize"]))}
        if changed("textColor") and cur.get("textColor") is not None:
            _ap["text"] = _cref(cur["textColor"])
        if changed("rowHeight") and cur.get("rowHeight") is not None:
            _ap["row_height"] = int(cur["rowHeight"])
        if changed("oddBg"):
            _ap["bg"] = _cref(cur.get("oddBg"))
        if changed("evenBg"):
            _ap["even"] = _cref(cur.get("evenBg"))
        if _ap:
            edits["appearance"] = _ap
        # 显示栏/下拉框背景图 → combo_bg {show,drop,show_image,drop_image}（样本实证 show/drop 两栏）
        if (base is None and "comboImages" in cur) or (changed("comboImages") and isinstance(cur.get("comboImages"), dict)):
            ci = cur.get("comboImages") or {}
            cb = {"show": 1 if ci.get("show") else 0, "drop": 1 if ci.get("drop") else 0}
            for side, key in (("show", "show_image"), ("drop", "drop_image")):
                nm = ci.get(side)
                if nm:
                    ap = resolve_asset(nm)
                    if ap:
                        cb[key] = str(ap)
            edits["combo_bg"] = cb
    if kind=='报警条' and changed('alarmObject'):
        edits['alarm_object']={'name':str(cur.get('alarmObject') or '')}
    # 百分比填充：外观统一交给结构化native通道。2026-11-27参考样本9例；
    # 字符色/背景色RGB3+标志；填充走公共brush；边框/显示开关为body相对u32。
    if kind == "百分比填充":
        _ap = {}
        for _field in ("fill", "bg", "color"):
            if _field in cur and changed(_field):
                _ap[_field] = parse_color(cur[_field])
        if changed("hidePercent"):
            _ap["show_percent"] = not cur.get("hidePercent")   # 隐藏取反=显示开关
        if changed("borderType") and cur.get("borderType") is not None:
            _ap["border"] = int(cur["borderType"])
        if changed("fontSize") and cur.get("fontSize") is not None:
            _ap["font"] = {"height": -abs(_font_height(cur["fontSize"]))}   # lfHeight 负值
        if changed("fontFamily") and cur.get("fontFamily") is not None:
            _ap.setdefault("font", {})["family"] = str(cur["fontFamily"] or "宋体")
        if _ap:
            edits["appearance"] = _ap

    # 报警条（2026-11-24 设计要求）：填充色/边线色/字符色 → colors{fill,border,text}（[r,g,b] 数组）；
    # 文本字号 → font_height（负 lfHeight）。native AlarmScrollBarStyle.set_color/set_font_height 实证。
    if kind == "报警条":
        _cols = {}
        for src, role in (("fill", "fill"), ("border", "border"), ("color", "text")):
            v = cur.get(src)
            if not changed(src):
                continue
            if isinstance(v, (list, tuple)) and len(v) >= 3:
                _cols[role] = [int(x) for x in v[:3]]
            elif role in ("border", "fill"):
                # 边线色被清空 → 传 None，native 关掉 border_alpha（0=无 / 255=有），
                # 否则 MCGS 侧会保留上次的边线开关状态，看起来"清空了还在"。
                _cols[role] = None
        if _cols:
            edits["colors"] = _cols
        if changed("fontSize") and cur.get("fontSize") is not None:
            edits["font_height"] = -_font_height(cur["fontSize"])

    # 动画类安全属性/可见度（2026-11-22 实证）：
    #   0x5028 安全属性表达式 → MultiButtonTail.rest 的 CString（native 走 anim_vissec）
    #   0x502a 可见度表达式   → MultiState.tail 里第二个 CString（走通用 visibility 逻辑）
    # 2026-11-23 打通（缺口 A3）：0x5028 的取反/失效样式也在 rest 固定尾（10B = u32取反 +
    #   u32样式 + u16保留），动画按钮原生记录实测（取反1/样式2=加禁用图标）。
    if kind in ("动画按钮", "动画显示"):
        if changed("enabledExpression"):
            edits["enabled_expression"] = str(cur.get("enabledExpression") or "")
        if changed("enabledInvert"):
            edits["enabled_invert"] = 1 if cur.get("enabledInvert") else 0
        if changed("disabledAppearance") and cur.get("disabledAppearance") is not None:
            edits["disabled_appearance"] = int(cur["disabledAppearance"])
    if kind == "动画按钮" and changed("mouseDownScript"):
        edits["mouse_down_source"] = cur.get("mouseDownScript") or ""

    # 直接透传字段（按构件类型约束：native 只接受对应构件的字段，越界会整批拒收）
    # 动画「变量设置」类字段为 None 时不写（工程JSON里常见 null，native 会拒绝空值）
    _anim_opt = {"output_category", "op", "operand", "upper", "lower",
                 "delay", "interval", "same_variable", "output_bit"}
    for src_key, nat_key in DIRECT_FIELDS.items():
        if not changed(src_key):
            continue
        if src_key in _anim_opt and cur.get(src_key) is None:
            continue
        if src_key == "text":
            if kind == "标签" and "nativeCaption" in cur:
                continue
            # 2026-11-24：text 在工程JSON里常见 null↔"" 边界（新建即空），直接透传会让
            # 输入框/图形类触发 native 的「Caption requires label or button」整批拒收。
            # 只有真正承载标题的构件才写，且空值归一为 ""。
            if kind not in ("标签", "标准按钮", "动画按钮", "动画显示", "组合框", "报警条"):
                continue
            edits["text"] = str(cur.get("text") or "")
            continue
        if src_key == "states":
            if kind not in ("动画按钮", "动画显示"):
                continue          # states 只属于 0x5028/0x502a
            v = cur[src_key]
            if isinstance(v, (list, tuple)):
                edits["states"] = len(v)
                previous = b.get("states")
                positions = match_animation_states(v, previous) if isinstance(previous, list) and previous else None
                if positions is not None:
                    edits["state_groups"] = positions
                # null in state_texts preserves that state's existing caption.
                edits["state_texts"] = [
                    None if positions is not None and positions[i] is not None
                    and previous[positions[i]].get("text") == state.get("text") else state.get("text")
                    for i, state in enumerate(v)
                ]
                # 逐态文本颜色（2026-11-26）：states[i].color = [r,g,b]，None=不改该态。
                # 官方 m.texts[态] 支持每态独立字符色（运行绿/停机灰/故障红）。
                _scols = []
                _anycol = False
                for s in v:
                    col = s.get("color")
                    i = len(_scols)
                    if positions is not None and positions[i] is not None and previous[positions[i]].get("color") == col:
                        col = None
                    _scols.append(col if isinstance(col, list) and len(col) == 3 else None)
                    _anycol = _anycol or bool(_scols[-1])
                if _anycol:
                    edits["state_text_colors"] = _scols
                # 多状态图片（2026-11-22）：states[i].image → state_images[i]（绝对路径或 None）
                # 承载 v1 xlsx 的多状态图片能力；native 用 MultiState.set_state_images 逐状态写。
                _simgs = []
                _any = False
                for i, s in enumerate(v):
                    nm = s.get("image")
                    if positions is not None and positions[i] is not None and previous[positions[i]].get("image") == nm:
                        _simgs.append(True)
                        continue
                    if nm:
                        ap = resolve_asset(nm)
                        _simgs.append(str(ap) if ap else None)
                        _any = _any or bool(ap)
                    else:
                        _simgs.append(None)
                images_explicitly_cleared = all("image" in state and not state["image"] for state in v)
                if _any or images_explicitly_cleared or positions is not None and any("image" in state for state in v):
                    edits["state_images"] = _simgs
                # 多状态对齐（2026-11-23 打通）：states[i].align/valign → state_aligns[i]=[h,v]|None。
                # 25 样本实证：对齐存在每个状态的文本子项 header（水平@0 u16、垂直@2 u16，0/1/2），
                # 不同状态可不同对齐（样本 btn#8 两态 (0,1)/(2,1)）。None=保留该状态原值。
                _sal = []
                _sa_any = False
                for s in v:
                    if not isinstance(s, dict):
                        _sal.append(None)
                        continue
                    hh = _align_val(s.get("align"))
                    vv = _align_val(s.get("valign"))
                    if hh is None and vv is None:
                        _sal.append(None)
                    else:
                        _sal.append([hh if hh is not None else 1,
                                     vv if vv is not None else 1])
                        _sa_any = True
                if _sa_any:
                    edits["state_aligns"] = _sal
            else:
                edits["states"] = v     # int：显式设状态数
            continue
        if src_key in ("up", "down") and kind != "标准按钮":
            continue          # 两状态子对象只属于标准按钮
        edits[nat_key] = cur[src_key]

    # 标准按钮「相同属性」勾选：v2 sameProps(bool) → native same_attr(1/0)。
    # 全档重建(base=None)时所有按钮都写（缺字段按默认不勾=0）；增量时只在值变化时写。
    # 定长写入，不改 blob 长度。sameImage 无独立标志位：两态同图由 up/down.image 同值体现。
    if kind == "标准按钮" and changed("sameProps"):
        edits["same_attr"] = 1 if cur.get("sameProps") else 0

    # 对齐：v2 用 align(int)+valign(int)；v1 用 align=[水平,垂直]
    h = v = None
    if "align" in cur and changed("align"):
        if isinstance(cur["align"], (list, tuple)) and len(cur["align"]) >= 2:  # v1
            h, v = _align_val(cur["align"][0]), _align_val(cur["align"][1])
        else:  # v2
            h = _align_val(cur["align"])
    if "valign" in cur and changed("valign"):
        v = _align_val(cur["valign"])
    if h is not None:
        edits["align"] = h
    if v is not None:
        edits["valign"] = v

    # 2026-11-27 修复：动画显示(0x502a)/动画按钮(0x5028) 的 native 只收一个 align
    # （int 或 [水平,垂直]），allowed 表里**没有独立的 valign 键**。以前这里产出的
    # align + valign 被构件级白名单整批剔除，而声称"走 state_aligns 通道"—— 但工程JSON
    # states 里根本没有 align/valign，于是对齐彻底丢失：浏览器按顶层 align/valign
    # 渲染，导出的 MCP 却是默认对齐。这里把顶层两者合并成 align=[h,v] 走实证通道；
    # 若工程JSON states 自带逐态对齐，则逐态优先（state_aligns 更精确，不覆盖）。
    if kind in ("动画显示", "动画按钮") and "state_aligns" not in edits:
        if "align" in edits or "valign" in edits:
            _h = edits.pop("align", None)
            _v = edits.pop("valign", None)
            if isinstance(_h, (list, tuple)):
                _h, _v = _h[0], (_h[1] if len(_h) > 1 else _v)
            if _h is not None or _v is not None:
                edits["align"] = [_h if _h is not None else 1,
                                 _v if _v is not None else 1]

    # Native scalar align sets both axes. A JSON horizontal delta must
    # carry the unchanged vertical axis too, including top alignment (0).
    if kind in ("输入框", "标签", "标准按钮") and "align" in edits:
        vertical = edits.pop("valign", None)
        if vertical is None:
            vertical = _align_val(cur.get("valign", b.get("valign")))
        if vertical is not None:
            edits["align"] = [edits["align"], vertical]

    # 字号：v2 正数直接用，v1 负编码反解。字号通道 POC 未验，默认不主动改除非显式变化。
    # 2026-11-24：组合框的字号走 appearance.font（CMcgsFont 结构），顶层 font 通道
    # 用的是标签/按钮解析器，对组合框会报「组合框暂不支持字段: font」，故此处跳过。
    if changed("fontSize") and cur["fontSize"] not in (None, "", "(无)"):
        if kind == "组合框":
            pass
        else:
            try:
                native_h = _font_height(cur["fontSize"])
                if 8 <= native_h <= 128:
                    edits["font"] = {"height": native_h, "family": "宋体", "weight": 700}
                else:
                    skipped.append({"window": wname, "name": cur.get("name"),
                                    "reason": f"字号 {cur['fontSize']} → {native_h} 超出 8..128"})
            except (ValueError, TypeError):
                skipped.append({"window": wname, "name": cur.get("name"),
                            "reason": f"无法解析字号 {cur['fontSize']!r}"})

    # 线宽（2026-11-27 修）：native 只接受 1..30；borderWidth=0 表示"无边框"，
    # 此时不该传 line_width（传 0 会被 native 拒绝："line_width 需为 1..30 的整数"）。
    # 导出前大量控件 borderWidth=0 导致整批导出失败。
    if changed("borderWidth"):
        _lw = cur.get("borderWidth")
        if isinstance(_lw, int) and 1 <= _lw <= 30:
            edits["line_width"] = _lw

    # 图片：v2 null/空 → False(取消图)；数组 → 取第一张(edit 阶段只写单图)；文件名 → 原值
    # 2026-11-27 修正：输入框(0x5025) 原生**确实有**背景图属性，两份镜像
    # （metadata.properties.value 与 appearance）必须同写，native 的
    # InputRecord.set_images/disable_images 就是这条通道。此前误判「MCGS 输入框
    # 没有图片属性」而在转换层跳过，导致 A02/A03 共 16 个输入框背景图全部丢失：
    # 浏览器画布有素材边框，导出的 MCP 里图片槽是空壳。
    if changed("image"):
        iv = cur["image"]
        if isinstance(iv, list):
            iv = iv[0] if iv else None   # 多状态图是 create 阶段的事；edit 只能写一张
        if iv is None or (isinstance(iv, str) and iv.strip() in ("", "(无图片)", "(无)", "(空)")):
            edits["image"] = False
        else:
            # native 的 png_container 收文件路径：按 _user > _ai > 根 优先级解析成绝对路径
            ap = Path(str(iv))
            if not ap.is_absolute():
                found = resolve_asset(str(iv))
                if found is not None:
                    ap = found
            edits["image"] = str(ap)

    # 标准按钮两态子对象（up/down）的 image：值常为 @sys: 系统图库名，native 需要绝对路径（2026-11-21）
    for _side in ("up", "down"):
        _sv = edits.get(_side)
        if isinstance(_sv, dict) and _sv.get("image"):
            _ap = resolve_asset(str(_sv["image"]))
            if _ap is not None:
                _nv = dict(_sv)
                _nv["image"] = str(_ap)
                edits[_side] = _nv

    state_fields = ("text", "color", "fill", "border", "fontSize", "align", "valign", "image")
    if kind == "标准按钮" and ((base is None and not partial) or
                            any(changed(key) for key in (*state_fields, "up", "down", "sameImage"))):
        defaults={k:cur[k] for k in state_fields if k in cur}
        for side in ("up","down"):
            st=dict(defaults)
            st.update(cur.get(side) or {})
            if not partial or "align" in st or "valign" in st:
                h=st.get('align',1);v=st.pop('valign',cur.get('valign',1))
                st['align']=list(h) if isinstance(h,(list,tuple)) else [h,v]
            if not partial:
                st.setdefault('fontSize',14)
            if st.get('image'):
                ap=resolve_asset(str(st['image']))
                if ap:st['image']=str(ap)
            if st:
                edits[side]=st
        if not partial or "sameImage" in cur:
            edits['same_image']=bool(cur.get('sameImage',False))
    if kind in ("动画按钮","动画显示"):
        states=cur.get('states') or cur.get('_export_states') or []
        if states:
            prior = b.get('states')
            positions = edits.get('state_groups', list(range(len(states))) if prior == states else [None] * len(states))
            pairs = [(state, prior[position] if position is not None else None)
                     for state, position in zip(states, positions)]
            if base is None or changed('states'):
                edits['levels'] = [st.get('value', i) for i, st in enumerate(states)]
            fills = [True if old is not None and old.get('fill', b.get('fill')) == st.get('fill', cur.get('fill'))
                     else parse_color(st.get('fill', cur.get('fill'))) for st, old in pairs]
            fonts = []
            aligns = []
            for st, old in pairs:
                size = st.get('fontSize', cur.get('fontSize', 14))
                align = [st.get(key, cur.get(key, 1)) for key in ('align', 'valign')]
                fonts.append(None if old is not None and old.get('fontSize', b.get('fontSize', 14)) == size
                             else dict(height=_font_height(size), weight=700, family='宋体'))
                aligns.append(None if old is not None and [old.get(key, b.get(key, 1)) for key in ('align', 'valign')] == align
                              else [int(v) for v in align])
            if any(fill is not True for fill in fills):
                edits['state_fills'] = fills
            if any(font is not None for font in fonts):
                edits['state_fonts'] = fonts
            if any(align is not None for align in aligns):
                edits['state_aligns'] = aligns
            else:
                edits.pop('state_aligns', None)
    # 显示输出（2026-11-23 打通，缺口 A4）：标签 CAniOutput edit 通道（变长动画块）。
    # showOutput=true → label_output={expression,fields,off/on}；留空仍保留 enabled，取消勾选才剥除。
    if kind == "标签" and any(changed(k) for k in ('showOutput','expression','outputType','displayVar','offText','onText','numberFormat','naturalDecimal','decimals','minIntegerDigits','maxSignificantDigits','roundHalf')):
        if cur.get("showOutput"):
            expr = cur.get("expression",cur.get("displayVar", ""))
            ot = cur.get("outputType") or "number"
            sys.path.insert(0,str(SKILL/'scripts'))
            from label_output_format import output_fields,numeric_format
            lo = {"expression": expr, "fields": output_fields(cur), "enabled": True}
            if ot == "number":
                # Reset the appearance mirror too when switching back from an integer radix.
                lo["numeric_format"] = (numeric_format(cur) or numeric_format({"numberFormat": 3}))["numeric_format"]
            if ot == "switch":
                lo["off_text"] = cur.get("offText", "关")
                lo["on_text"] = cur.get("onText", "开")
            edits["label_output"] = lo
        else:
            edits["label_output"] = {"expression": ""}   # 取消显示输出 → 剥除 CAniOutput 块

    # 多状态逐态字段（调用方把 states[i] 拆成 state_texts / state_text_colors /
    # state_images；native 逐状态写 caption / 字符色 / 图片）。
    # 2026-11-27 修复：以前这里只透传 state_texts，把逐态颜色与逐态图片静默丢掉，
    # 结果导出 MCP 里所有态的文字都变成顶层 text_color 的白色、图片槽为空 ——
    # 这正是「浏览器状态色/状态图与导出不一致」的原因。三个字段必须一起透传。
    if kind in ("动画按钮", "动画显示"):
        for _k in ("state_texts", "state_text_colors", "state_images"):
            if _k in cur:
                edits[_k] = cur[_k]
        # native 的 0x5028/0x502a 分支里 text_color 会**统一刷**所有文本子项字符色，
        # 与逐态色同时下发会把 state_text_colors 覆盖成单色。逐态优先：撤掉统一色。
        # 动画按钮 states 没有 color 时仍保留顶层 color → text_color 照常生效。
        if any(x is not None for x in (edits.get("state_text_colors") or [])):
            edits.pop("text_color", None)
    # 图形类按钮动作（CAniClick）与可见度（CAniVisible）——走 control_patch 的专用编辑键
    # 按钮/图形动作（2026-11-21 v2）：标准按钮(0x5027)走 window_action/data_action/system_action；
    # 标签/图形(0x5008 等)走 click_actions（CAniClick）。
    if changed("actions"):
        acts = cur.get("actions") or []
        if kind == "标准按钮":
            wa, sysact, da = [], None, None
            for a in acts:
                if not isinstance(a, dict):
                    continue
                t = str(a.get("action") or "")
                nm = a.get("target")
                if t in ("openWindow", "open_window", "closeWindow", "close_window"):
                    wid = (win_ids or {}).get(nm) if win_ids is not None else a.get("target_id")
                    if nm and win_ids is not None and wid is None:
                        raise ValueError('按钮动作目标窗口不存在：'+str(nm))
                    if nm and wid:
                        wa.append({"action": "close" if "close" in t else "open",
                                   "window": nm, "wid": int(wid)})
                elif t in ("print", "exit"):
                    sysact = t
                elif t in ("set1", "set0", "invert", "press_release_1_0", "press_release_0_1"):
                    # 2026-11-23 补齐（缺口 A1）：UI 的"数据对象值操作"写 actions，此前只导出
                    # 开关窗/系统动作，置1系被静默丢弃。native 槽7 单变量动作（槽清空后重写，
                    # 与 window_action 共存安全），取第一个变量动作（UI 单选语义一致）。
                    if da is None and nm:
                        da = {"var": str(nm), "op": t}
                        if a.get("bit") is not None:
                            if VARIABLE_KINDS.get(str(nm)) not in ('整数','开关',1):raise ValueError('接位动作要求整数变量')
                            edits['bit_op']={'bit':int(a['bit'])}
            if wa:
                edits["window_action"] = wa
            if sysact:
                edits["system_action"] = sysact
            if da:
                edits["data_action"] = da
        elif kind in ("标签", "矩形", "圆角矩形", "椭圆", "位图"):
            # 2026-11-23 打通（缺口 A2）：图形类/位图/标签的按钮动作走 CAniClick edit 通道
            # （common 动画数组变长块，control_patch._apply_anim 应用）。actions=[] 或 null
            # （UI 取消按钮动作）→ 产空列表 = 剥除 MCP 内已有 CAniClick 块。
            sys.path.insert(0,str(SKILL/'scripts'))
            from click_actions import normalize_source_actions
            ca=normalize_source_actions(acts,win_ids)
            edits["click_actions"] = ca if cur.get("actions") is not None else None  # []启用未配置，null关闭
        else:
            # 动画类等无按钮动作属性：actions 是历史遗留脏数据，明示不导出
            skipped.append({"window": wname, "name": cur.get("name"),
                            "reason": f"{kind} 无按钮动作属性，actions 不导出"})
    if changed("visibility"):
        vis = cur.get("visibility") if 'visibility' in cur else cur.get("visible")
        # 可见度写入文件通道（2026-11-22）：
        #  · 通用 common-prefix 构件 → CAniVisible edit
        #  · 百分比填充/组合框 → 实证同构后纳入
        #  · **动画显示 0x502a → MultiState.tail 里第二个 CString**（anim_vissec 类专属通道，已实证）
        #  · 动画按钮 0x5028 没有可见度字段（只有安全属性，走 enabled_expression）
        _vis_kinds = {"矩形", "圆角矩形", "椭圆", "直线", "标签", "位图",
                      "百分比填充", "动画显示", "报警条"}
        if kind in _vis_kinds:
            if isinstance(vis, dict):
                edits["visibility"] = {"expression": str(vis.get("expression") or ""),
                                       "mode": int(vis.get("mode") or 0)}
            elif isinstance(vis, str):
                edits["visibility"] = {"expression": vis, "mode": 0}
            else:
                edits["visibility"] = None    # 取消可见度 → 剥除 CAniVisible
        elif vis:
            skipped.append({"window": wname, "name": cur.get("name"),
                            "reason": "可见度在 create 阶段写入 CAniVisible（动画类增量编辑通道待接入）"})
    # Already routed through dedicated native channels; do not report redundant generic edits as unsupported.
    if kind=='百分比填充' and 'color' in edits.get('appearance',{}):
        edits.pop('text_color',None)
    if kind=='报警条' and 'font_height' in edits:
        edits.pop('font',None)
    # 构件级白名单裁剪：native 对每个构件都有严格 allowed（越界整批拒收），
    # 权威来源 native control_patch 的 allowed + 构件级 extra 校验。
    if is_input and input_kind == 2 and (
        (base is None and not partial) or changed("inputVar") or changed("numberFormat")
    ):
        edits['format']=0xffffffff
    if is_input and input_kind == 3:
        for key in ('minimum','maximum','format','decimals','natural_decimal'):
            edits.pop(key,None)
    if kind in ('动画按钮','动画显示'):
        edits.pop('text',None)  # 内容在state_texts，不存在统一caption通道。
    _NK = NK
    _allow = _NK.get(kind)
    if _allow is not None:
        dropped = sorted(k for k in edits if k not in _allow)
        for k in dropped:
            edits.pop(k, None)
        if dropped:
            skipped.append({"window": wname, "name": cur.get("name"),
                            "reason": f"{kind} 不支持已剔除: {dropped}"})

    return edits


def diff_controls(cur: dict, base: dict | None) -> bool:
    """当前控件相对 baseline 是否有可写字段变化。"""
    if base is None:
        return True
    # 注意：这里必须是工程JSON键名（camelCase），不是 edits 侧键名（snake_case）。
    # 必须与 build_edits 里所有 changed(...) 用到的键保持同步，否则「只改某一字段」
    # 时 diff_controls 判定为无变化，整个控件跳过翻译，导出静默丢失该改动。
    keys = (COLOR_FIELDS | set(DIRECT_FIELDS) |
            {"align", "valign", "fontSize", "rect", "borderWidth", "borderType", "image", "showOutput",
             "actions", "visibility", "sameProps", "sameImage", "alarmObject", "nativeCommon",
             "comboImages", "oddBg", "evenBg", "textColor", "rowHeight", "hidePercent", "enabledExpression", "enabledInvert",
             "disabledAppearance", "enabledWhen", "disabledStyle",
             "unit", "showUnit", "nativeCaption", "minValue", "maxValue", "numberFormat", "decimals", "naturalDecimal", "password",
             "roundHalf", "minIntegerDigits", "maxSignificantDigits", "alarmObject", "expression", "outputType", "displayVar", "offText", "onText",
             # 注意：fontFamily 不进比对键——字体族已统一宋体且界面不开放，若参与比对会让
             # 非百分比填充构件产生"空 edits"（native 报 Unknown or empty control edit）。
             "windowAction", "openWindow", "closeWindow", "dataAction", "systemAction",
             "pressScript", "releaseScript", "mouseDownScript", "direction", "tipPercent"})
    return any(cur.get(k) != base.get(k) for k in keys)


def translate_controls(spec: dict, export_dir: Path, baseline: dict | None = None,
                       *, repair_graphic_dispatch: bool = True) -> dict:
    global VARIABLE_KINDS
    VARIABLE_KINDS={v['name']:v.get('type') for v in spec.get('variables',[])}
    """工程JSON spec → native controls spec。

    baseline 提供时，只翻译与 baseline 有差异的控件（对应架构里的 spec_baseline）。
    """
    sha_base, win_ids, idx = index_meta(export_dir)
    base_windows = {w["name"]: w for w in (baseline or {}).get("windows", [])}
    controls = []
    skipped = []
    for win in spec.get("windows", []):
        wname = win["name"]
        if wname not in win_ids:
            skipped.append({"window": wname, "reason": "工程中无此窗口"})
            continue
        wid = win_ids[wname]
        try:
            native_controls = window_control_records(export_dir, idx, wid)
        except (OSError, ValueError, StopIteration) as error:
            skipped.append({"window": wname, "reason": f"解析窗口失败: {error}"})
            continue
        from click_actions import click_dispatch_enabled
        from mcs_plugin_controls import PluginControl
        from 原生界面样式 import CommonEnvelope
        native_by_name = {}
        for i, record in enumerate(native_controls):
            try:
                name = CommonEnvelope.parse(record).name.value
            except (ValueError, UnicodeError):
                continue
            native_by_name.setdefault(name, []).append(i)
        src_controls = win.get("controls", [])
        base_ctrl = base_windows.get(wname, {}).get("controls", [])
        # 2026-11-24 修（设计要求报障：位图_2 导出后 MCP 里没图）：
        # baseline 原先按**索引**对齐（b = base_ctrl[i]），一旦中间插入/删除控件，索引整体错位，
        # 新控件被拿去和别的控件比较 → diff_controls 判"无变化" → 整个控件**不翻译**，
        # 图片/位置/颜色等字段全部静默丢失。改为**按控件名对齐**；名字不在 baseline 里 = 新控件，
        # b=None → diff_controls 返回 True → 全字段写入（含 image）。
        base_by_name = {}
        for _b in base_ctrl:
            if isinstance(_b, dict) and _b.get("name"):
                base_by_name[str(_b.get("name"))] = _b
        for ctl in src_controls:
            name = ctl.get("name")
            b = base_by_name.get(str(name))
            if ctl.get("kind") == "外挂构件":
                if b is not None and diff_controls(ctl, b):
                    raise ValueError(f"{wname}/{ctl.get('name')} 是未知外挂构件，仅允许保留原记录")
                continue
            matches = native_by_name.get(name, [])
            if len(matches) != 1:
                skipped.append({"window": wname, "name": name, "reason": "无法唯一定位原生构件"})
                continue
            i = matches[0]
            native = native_controls[i]
            if native.type_id == 0x503d and diff_controls(ctl, b):
                try:
                    plugin = PluginControl.parse(native)
                except (ValueError, UnicodeError):
                    plugin = None
                if plugin is None or plugin.kind is None:
                    raise ValueError(f"{wname}/{ctl.get('name')} 对应的原生记录是未知外挂构件，拒绝写入")
            if repair_graphic_dispatch and ctl.get('kind') in ('矩形','圆角矩形','椭圆','位图','标签') and 'actions' in ctl:
                wanted=isinstance(ctl.get('actions'),list)
                if click_dispatch_enabled(native_controls[i]) != wanted and b is not None:
                    b={**b,'actions':None if wanted else []}
            if not diff_controls(ctl, b):
                continue
            edits = build_edits(ctl, b, skipped, wname, ctl.get("kind", ""), win_ids=win_ids)
            if not edits:
                continue
            controls.append({
                "window": str(wid), "path": [i],
                "sha256": sha(native.payload), "edits": edits,
            })
    return {"input_sha256": sha_base, "controls": controls}, skipped


def translate_variables(spec: dict, export_dir: Path) -> dict | None:
    """工程JSON variables (role=menu_state) → native variables spec（clone 整数模板）。"""
    sha_base, _, _ = index_meta(export_dir)
    ops = []
    for v in spec.get("variables", []):
        if v.get("role") not in ("menu_state", None):
            continue  # system/placeholder 不创建
        if not v.get("auto_create", True):
            continue
        name = v.get("name")
        if not name:
            continue
        kind = str(v.get("type", "整数"))
        kind_alias = "整数" if kind in ("整数", "int", "integer") else "数值"
        ops.append({"op": "add_variable", "name": name, "kind": kind_alias,
                    "initial": str(v.get("init", 0)), "note": v.get("note", "")})
    if not ops:
        return None
    return {"input_sha256": sha_base, "operations": ops}


# 工程JSON type → native kind（与 native T.KIND_ALIASES 一致）
_TYPE_KIND = {
    "整数": 1, "int": 1, "integer": 1, "开关": 1, "bool": 1, "位": 1,
    "数值": 2, "float": 2, "number": 2, "浮点": 2, "浮点数": 2,
    "字符": 3, "string": 3, "字符串": 3,
    "组对象": 0xffffffff, "group": 0xffffffff,
}
GROUP_KIND = 0xffffffff


def read_mcp_variables(mcp: Path) -> list:
    """从基线 MCP 读变量表（含 id/kind/prefix/extension/note/unit/initial）。"""
    sys.path.insert(0, str(NATIVE_TOOL.parent / "native"))
    sys.path.insert(0, str(NATIVE_TOOL.parent))
    import native_tool as NT
    import pyodbc
    cn = pyodbc.connect("DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=%s;"
                        % str(mcp), autocommit=True)
    try:
        cur = cn.cursor()
        cur.execute("SELECT lbContext FROM System WHERE strName='ObjData'")
        raw = bytes(cur.fetchone()[0])
    finally:
        cn.close()
    return list(NT.pro_format().variables(NT.unwrapped(raw)))


def build_variables_patch(spec: dict, mcp: Path, sha_base: str) -> dict | None:
    """2026-11-24 设计要求：变量导出走 native_tool 的 variables_patch，保住 prefix/extension。

    原 add_variable 从零模板新建，已有变量（note/unit/init/改名）一律 skipped，
    且 A 线全档会用模板覆盖原变量的报警/存盘/范围属性 —— 违反"功能不能丢"。
    本函数按 name 对位生成保真操作：
      - 已存在（name 或工程JSON _native_name 命中 MCP 行）：
          · 若工程JSON新名 ≠ MCP 名 → rename（name=MCP旧名, new_name=工程JSON新名）
          · note/unit/initial 有差异 → set（用最终名定位）
      - 不存在 → clone（source=同类型现有变量，继承 prefix/extension，只改 name/id/note/unit/initial）
    纯新建工程（MCP 无变量）返回 None，走原 add_variable 兜底。
    """
    try:
        rows = read_mcp_variables(mcp)
    except Exception:
        return None
    by_name = {r["name"]: r for r in rows}
    from native_tool import pro_format
    from variable_properties import group_save_values, normalize
    pf = pro_format()
    used = set()
    ops = []
    # 变量改名映射（new_name → 最初 MCP 名），由 server 导出时附带；改名前无法从 MCP 推断，靠它精确对位
    renames = spec.get("_var_renames") or {}

    # 2026-11-24：本批新增变量预分配 native id —— 让"新建组对象引用本批新成员"也能写入文件
    # （此前 member_ids 只查基线 MCP，本批新增成员被静默跳过并出 _warn）。
    _next_id = max((int(r["id"]) for r in rows), default=-1) + 1
    pending_id = {}
    for v in spec.get("variables", []):
        nm = v.get("name")
        if not nm:
            continue
        src_name = renames.get(nm) or v.get("_native_name") or nm
        if src_name not in by_name and nm not in by_name and nm not in pending_id:
            pending_id[nm] = _next_id
            _next_id += 1

    def kind_of(v):
        return _TYPE_KIND.get(str(v.get("type", "整数")).strip(), 1)

    def same_text(a, b):
        return str(a if a is not None else "") == str(b if b is not None else "")

    def member_ids(names):
        """工程JSON组成员名 → MCP native id；基线查不到时查本批预分配（新成员），都没有才告警跳过。"""
        ids, missing = [], []
        for n in (names or []):
            r = by_name.get(str(n))
            if r is not None:
                ids.append(int(r["id"]))
            elif str(n) in pending_id:
                ids.append(pending_id[str(n)])
            else:
                missing.append(str(n))
        return ids, missing

    def group_save(v):
        """工程JSON save（原厂语义键）→ native 偏移键，缺省保持模板。
        2026-11-24 对齐 MCGS 存盘属性页：save_flag(0不存盘/1磁盘/2内存)、save_period(×0.1秒)、
        save_space(存储空间MB)、save_space_on(空间勾选)；旧键 count_limit/save_companion 兼容。"""
        return group_save_values(v.get("save"))

    for v in spec.get("variables", []):
        nm = v.get("name")
        if not nm:
            continue
        # 对位：优先改名映射里的 MCP 原名，否则按 name
        src_name = renames.get(nm) or v.get("_native_name") or nm
        row = by_name.get(src_name)
        final_initial = str(v.get("init", 0))
        want_kind = kind_of(v)
        is_grp = want_kind == GROUP_KIND
        properties = normalize(v, numeric=want_kind in (1, 2), scalar=not is_grp)
        if row is not None:
            used.add(src_name)
            renamed = final_initial and row["name"] != nm
            if renamed:
                ops.append({"op": "rename", "name": row["name"], "new_name": nm})
            grp_row = row["kind"] == GROUP_KIND
            if grp_row and ("members" in v or "save" in v):
                # 已有组对象：成员/存盘参数走 set_group（普通 set 不承载这些字段）
                gop = {"op": "set_group", "name": nm}
                if "members" in v:
                    ids, missing = member_ids(v.get("members"))
                    gop["members"] = ids
                    if missing:
                        ops.append({"op": "_warn", "message":
                                    "组对象 %s 成员尚未在 MCP 中建立，已跳过：%s" % (nm, "、".join(missing))})
                if "save" in v:
                    gop["save"] = group_save(v)
                if "power_hold" in v:
                    gop["power_hold"] = bool(v.get("power_hold"))
                if any(k in gop for k in ("members", "save", "power_hold")):
                    ops.append(gop)
            observed = pf.variable_properties(row) if properties else {}
            fields = {key: val for key, val in properties.items() if key not in observed or observed[key] != val}
            # 关键保真：工程**缺失**的字段表示"JSON 未承载"，保持 MCP 原值，绝不覆盖。
            if "note" in v and not same_text(row.get("note", ""), v.get("note", "")):
                fields["note"] = str(v.get("note") or "")
            if "unit" in v and not same_text(row.get("unit", ""), v.get("unit", "")):
                fields["unit"] = str(v.get("unit") or "")
            if not grp_row and "init" in v and not same_text(row.get("initial", "0"), final_initial):
                fields["initial"] = final_initial
            # 2026-11-24 实证：prefix@12(u32 0/1)=MCGS'变化时自动保存初值'(掉电保持)。
            # 模板缺省0；工程JSON显式给 power_hold 且与当前不同才写，避免抹掉未承载该键的变量。
            if "power_hold" in v:
                want_ph = 1 if v.get("power_hold") else 0
                cur_ph = int.from_bytes(row.get("prefix", b"")[12:16], "little") if len(row.get("prefix", b"")) >= 16 else 0
                if want_ph != cur_ph:
                    fields["power_hold"] = bool(want_ph)
            if fields:
                ops.append({"op": "set", "name": nm, **fields})
        elif is_grp:
            # 新增组对象：native 禁止 clone 组，走 add_group（模板 prefix + 成员 ID 向量）
            ids, missing = member_ids(v.get("members"))
            gop = {"op": "add_group", "name": nm, "members": ids,
                   "note": str(v.get("note") or ""), "unit": str(v.get("unit") or ""),
                   "save": group_save(v) or {}}
            if v.get("power_hold"):
                gop["power_hold"] = True   # 模板缺省 @12=0
            if nm in pending_id:
                gop["id"] = pending_id[nm]     # 本批预分配 id（成员引用需要）
            elif v.get("id") is not None:
                gop["id"] = int(v["id"])
            ops.append(gop)
            if missing:
                ops.append({"op": "_warn", "message":
                            "组对象 %s 成员尚未在 MCP 中建立，已跳过：%s" % (nm, "、".join(missing))})
        else:
            # 新增标量：找同类型现有变量克隆（继承 prefix/extension 全部属性）
            source = next((r for r in rows if r["kind"] == want_kind and r["extension"] == bytes(12) + pf.text("")), None)
            if source is None:
                raise ValueError(f"缺少用于创建标量变量 {nm} 的干净同类型模板")
            cop = {"op": "clone", "source": source["name"], "name": nm,
                   "initial": final_initial,
                   "note": str(v.get("note") or ""), "unit": str(v.get("unit") or ""), **properties}
            if v.get("power_hold"):
                cop["power_hold"] = True   # 模板缺省 @12=0，仅勾选时写 1
            if nm in pending_id:
                cop["id"] = pending_id[nm]     # 本批预分配 id（组成员引用需要）
            elif v.get("id") is not None:
                cop["id"] = int(v["id"])
            ops.append(cop)
    real_ops = [o for o in ops if o.get("op") != "_warn"]
    if not real_ops:
        # MCP 有变量但工程JSON无改动（或只有提示）：noop，调用方跳过变量阶段
        return {"input_sha256": sha_base, "operations": [], "noop": True,
                "warnings": [o.get("message") for o in ops if o.get("op") == "_warn"]}
    return {"input_sha256": sha_base, "operations": ops}


def add_missing_windows(src, active, mcp, out, inspect):
    """Insert new windows in a guarded copy and return its verified snapshot."""
    digest, have, idx = index_meta(active)
    want = [w for w in src["windows"] if w["name"] not in have]
    if not want:
        return mcp, active, []
    if not have and not any(t["table"] == "WndUser" and t["rows"] == 0 for t in idx["tables"]):
        raise ValueError("无法确认空窗口表")
    sys.path.insert(0, str(NATIVE_TOOL.parent / "native"))
    import window_add as WA

    wdir = out / "addwin"
    wdir.mkdir()
    resolution = src.get("project", {}).get("resolution") or WA.DEFAULT_SIZE
    entries = []
    for ident, name, note, raw in WA.window_records(want, resolution, have):
        path = wdir / f"wnd_{ident}.bin"
        path.write_bytes(raw)
        entries.append(dict(key=ident, strName=name, strNote=note, blob_file=path.name, blob_sha256=sha(raw)))

    manifest = wdir / "addwin-manifest.json"
    manifest.write_text(json.dumps(WA.build_insert_manifest(digest, entries), ensure_ascii=False), encoding="utf-8")
    target = out / "applied_addwin.mcp"
    report = wdir / "addwin-report.json"
    ps1 = NATIVE_TOOL.parent / "window_transaction.ps1"
    proc = _run_export_process(
        ["pwsh", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File", str(ps1),
         "-输入快照", str(mcp), "-事务清单", str(manifest), "-预期清单哈希", sha(manifest.read_bytes()),
         "-输出工程", str(target), "-报告路径", str(report), "-Commit"], report=report)
    if proc.returncode != 0 and not proc.exit_stalled:
        raise RuntimeError("建窗口失败：\n" + (proc.stderr or proc.stdout)[-1500:])
    receipt = load_json(report)
    if not all(receipt.get(flag) is True for flag in ("preflight_passed", "committed",
               "all_unlisted_rows_and_fields_exact", "all_written_values_reread_equal")):
        raise ValueError("新增窗口事务回读报告不符")
    verify_receipt_hashes(receipt, mcp, manifest, target)
    readback = inspect(target, out)
    actual = {r["strName"]: r for r in index_meta(readback)[2]["rows"] if r["table"] == "WndUser"}
    for item in entries:
        name = item["strName"]
        row = actual[name]
        raw = (readback / row["lbObjects"]["file"]).read_bytes()
        if row["iID"] != item["key"] or sha(raw) != item["blob_sha256"]:
            raise ValueError(f"新增窗口回读不符：{name}")
        WA.verify_window(raw, row["iID"], name)
    return target, readback, [item["strName"] for item in entries]


def delete_variables_by_name(mcp: Path, names, out: Path, report: dict):
    """删除指定名字的变量（2026-11-23 设计要求：变量也要跟 JSON 对齐）。

    实测 `native_format.pack_variables` 只要求 **ID 唯一**、不要求连续，所以删变量
    **不需要全工程重编号**——直接过滤变量表再打包，其余记录的 prefix/extension 原样保留。
    调用方必须先二次确认；被控件引用的变量删除后绑定会失效（这里如实报告引用数）。
    """
    names = [str(n) for n in (names or []) if str(n)]
    if not names:
        return None
    sys.path.insert(0, str(NATIVE_TOOL.parent / "native"))
    sys.path.insert(0, str(NATIVE_TOOL.parent))
    import native_tool as NT
    import pyodbc

    target = out / "applied_delvar.mcp"
    if target.exists():
        target.unlink()
    shutil.copy2(mcp, target)

    pf = NT.pro_format()
    drv = "DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=%s;"
    cn = pyodbc.connect(drv % str(target), autocommit=True)
    cur = cn.cursor()
    cur.execute("SELECT lbContext FROM System WHERE strName='ObjData'")
    raw = bytes(cur.fetchone()[0])
    plain = NT.unwrapped(raw)
    rows = pf.variables(plain)
    by_name = {r["name"]: r for r in rows}
    drop = [n for n in names if n in by_name]
    if not drop:
        cn.close()
        return None
    drop_ids = {by_name[n]["id"] for n in drop}

    # 引用统计：控件 payload 里出现该变量 ID（u32 LE）的次数
    refs = {}
    try:
        from mcs_window_archive import WindowArchive
        import mcgs_native_zip as NZ
        cur.execute("SELECT strName,lbObjects FROM WndUser")
        for wname, blob in cur.fetchall():
            b = bytes(blob or b"")
            try:
                u = NZ.unpack(b)
                p = u[0] if isinstance(u, tuple) else u
            except Exception:
                p = b
            try:
                wa = WindowArchive.parse(p)
            except Exception:
                continue
            for c in wa.controls:
                for vid in drop_ids:
                    if struct.pack("<I", vid) in c.payload:
                        refs[wname] = refs.get(wname, 0) + 1
    except Exception:
        pass

    before = len(rows)
    kept = [r for r in rows if r["name"] not in drop]
    # document_header 是变量文档的前 4 字节（见 native_format._variables 的 VariableRecords(rows, blob[:4])）
    new_plain = pf.pack_variables(pf.VariableRecords(kept, plain[:4]))
    if len(pf.variables(new_plain)) != len(kept):
        cn.close()
        raise RuntimeError("删变量失败：打包后数量不符")
    new_raw = NT.wrapped_like(raw, new_plain)
    cur.execute("UPDATE System SET lbContext=? WHERE strName='ObjData'", pyodbc.Binary(new_raw))
    cn.commit()
    cur.execute("SELECT lbContext FROM System WHERE strName='ObjData'")
    back = pf.variables(NT.unwrapped(bytes(cur.fetchone()[0])))
    cn.close()
    if len(back) != before - len(drop):
        raise RuntimeError("删变量失败：回读数量 %d，预期 %d" % (len(back), before - len(drop)))
    report.setdefault("stages", []).append({
        "stage": "delete_variables", "removed": drop,
        "count_before": before, "count_after": len(back),
        "referenced_windows": refs,
        "note": "被引用的变量删除后，相关控件的绑定会失效（已按设计要求对齐 JSON）",
    })
    return target


# ---------- 阶段 D：字段覆盖审计（2026-11-22）----------
# 判定规则：工程JSON字段里减去「结构性字段」和「该构件本身没有的属性」后，其余都必须能导出；
# 不能导出的必须在 KNOWN_NOT_EXPORTED 里显式登记（含原因），否则视为缺陷（unexpected）。
STRUCT_FIELDS = {"name", "kind", "rect", "z", "locked", "note", "func", "window", "bold", "id",
                 "states", "levels", "text", "radius"}      # 这些有专门通道，不在差集里判

# 工程JSON键 → 导出通道键（两者命名体系不同，必须映射后再比对，否则误判为「未导出」）
FIELD_ALIASES = {
    "borderWidth": "line_width",
    "color": "text_color",
    "fontFamily": "font",
    "fontSize": "font",
    "showOutput": "output",
    "expression": "output",
    "displayVar": "output",
    "outputType": "output",
    "actions": "data_action",          # 标准按钮会拆成 window_action/data_action
    "dataAction": "data_action",
    "systemAction": "system_action",
    "enabledExpression": "enabled_expression",
    "enabledInvert": "enabled_invert",
    "disabledAppearance": "disabled_appearance",
    "sameProps": "same_attr",
    "borderType": "border",
    "minValue": "minimum",
    "maxValue": "maximum",
    "numberFormat": "format",
    "naturalDecimal": "natural_decimal",
    "roundHalf": "round_half",
    "alarmObject": "alarm_object",
    "enabledWhen": "disabled_when_nonzero",
    "disabledStyle": "disabled_style",
    "inputVar": "binding",
    "pressScript": "press_source",
    "releaseScript": "release_source",
    "visible": "visibility",
}

# 构件本身没有该属性（UI 也不渲染），只是工程JSON里残留的默认值 —— 明确「不导出」
# 2026-11-23（缺口 A2/A4）：图形类/位图 actions → click_actions 通道、标签显示输出 →
# label_output 通道均已打通，从本表移除。
KNOWN_NOT_EXPORTED = {
    "*": set(),
    "位图":     {"fill", "border", "borderWidth", "color", "fontFamily", "fontSize", "align", "valign", "click_actions"},
    "矩形":     {"color", "fontFamily", "fontSize", "align", "valign", "image", "borderWidth", "click_actions"},
    "圆角矩形": {"color", "fontFamily", "fontSize", "align", "valign", "image", "borderWidth", "click_actions"},
    "椭圆":     {"color", "fontFamily", "fontSize", "align", "valign", "image", "borderWidth", "click_actions"},
    "直线":     {"fill", "color", "fontFamily", "fontSize", "align", "valign", "image", "border", "borderWidth"},
    "输入框":   {"visibility", "comboImages", "evenBg", "oddBg", "rowHeight"},
    # 2026-11-27 修正：image 已从本表移除 —— 输入框原生有背景图属性，
    # 转换层跳过 image 导致导出 MCP 里 16 个输入框全无图。comboImages/
    # evenBg/oddBg/rowHeight 是由下拉框改成输入框后残留的组合框字段，本来就不该导出。
    "报警条":   {"borderWidth", "fontFamily", "align", "valign", "image"},   # 2026-11-24：fill/border/color/fontSize 已走 colors/font_height 通道
    "百分比填充": {"align", "valign", "image", "borderWidth", "border"},
    "标签":     {"fields"},   # fields 是 CAniOutput 的内部模板数组，create 阶段由 output.type 推导
    # 2026-11-27：工程JSON output.type 决定显示输出类型，不再被残留 fields 覆盖（见 convert_create）
    "标准按钮": {"borderWidth", "sameImage"},
    # 动画按钮：取反/失效样式已打通（2026-11-23，rest 固定尾 u32取反+u32样式）；actions 为历史遗留脏数据
    # 2026-11-27 修复：align/valign/color/fill/border/borderWidth/fontSize/fontFamily 全部已打通
    #   （align=[h,v] / text_color / fill·border=None / font），从"不导出"清单移除，
    #    否则 field_coverage 会把这些真实属性当作"本来就没有"，掩盖浏览器与 MCP 的不一致。
    # 2026-11-27：display_bit 从本表移除 —— 它是 0x5028 位显示的真实导出字段
    # （native _abtn_edit 写 input_words[3]，NK 白名单也有）。误登记为"不导出"会
    # 让 field_coverage 把菜单位显示当成"本来就没有"，掩盖浏览器与 MCP 的差异。
    # bit / bit_display 是旧字段名，转换层未接，仍登记为不导出。
    "动画按钮": {"actions", "image", "note", "output", "bit", "bit_display"},
    "动画显示": {"actions", "image", "note", "output",
                 "output_binding", "output_category", "output_bit", "display_mode", "display_bit"},
    # 图表/浏览/配方类：该类型在 MCGS 无这些属性（工程JSON残留默认值），导出正确忽略
    "实时曲线": {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "image", "note"},
    "历史曲线": {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "image", "note"},
    "报警浏览": {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "image", "note"},
    "存盘浏览": {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "image", "note"},
    "配方":     {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "image", "note"},
    "XY曲线":   {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "image", "note"},
    "动图":     {"border", "borderWidth", "fill", "color", "fontFamily", "fontSize", "template",
                 "align", "valign", "note"},
    "组合框":   {"border", "borderWidth", "fill", "fontFamily", "template", "align", "valign", "note"},
    "报警条":   {"borderWidth", "fontFamily", "align", "valign", "image", "template"},
}

# 同一工程JSON键在不同类型走不同 native 通道（单表别名表达不了）：(类型, 工程JSON键) → 通道键
MULTI_ALIASES = {
    ("输入框", "maxSignificantDigits"): "input_digits",
    ("输入框", "minIntegerDigits"): "input_digits",
    ("标签", "numberFormat"): "label_output",
    ("标签", "naturalDecimal"): "label_output",
    ("标签", "decimals"): "label_output",
    ("标签", "maxSignificantDigits"): "label_output",
    ("标签", "minIntegerDigits"): "label_output",
    ("标签", "roundHalf"): "label_output",
    ("矩形", "actions"): "click_actions",
    ("圆角矩形", "actions"): "click_actions",
    ("椭圆", "actions"): "click_actions",
    ("直线", "actions"): "click_actions",
    ("位图", "actions"): "click_actions",
    ("标签", "actions"): "click_actions",
    ("标签", "offText"): "label_output",
    ("标签", "onText"): "label_output",
    ("标签", "output"): "label_output",   # 2026-11-27：v2 工程JSON键名就是 output，走 CAniOutput 通道
    ("标签", "showOutput"): "label_output",
    ("标签", "expression"): "label_output",
    ("标签", "displayVar"): "label_output",
    ("标签", "outputType"): "label_output",
    # 2026-11-27：动画类顶层 align/valign 合并进 align=[水平,垂直] 通道（native 0x5028/0x502a
    # 实证），不再声称走 state_aligns —— 工程JSON states 里没有 align/valign，那条通道永远不触发。
    # align 本身走默认同名映射；valign 需显式指向合并后的 align，否则审计误判未导出。
    ("动画按钮", "valign"): "align",
    ("动画显示", "valign"): "align",
    # 2026-11-27：输入框两键同时变化时合并进 align=[h,v]（native 会把 int align
    # 同时写水平+垂直），单独变化时仍走原生 valign 键；两者都落在 NK["输入框"] 里。
    ("输入框", "valign"): "align",
    ("百分比填充", "borderType"): "borderType",
    ("输入框", "borderType"): "border",
}


def field_coverage(spec: dict) -> dict:
    """逐控件对比「工程JSON字段 / 导出白名单」，返回结构化审计结果。

    unexpected = 既不在白名单、也不在已知不导出清单里的字段 —— 这类必须修
    （说明 UI 加了字段但忘了接导出，或白名单漏了）。
    """
    _NK = NK
    rows, summary = [], {"controls": 0, "fields": 0, "exported": 0,
                         "not_exported_known": 0, "unexpected": 0}
    for w in spec.get("windows", []):
        for c in w.get("controls", []):
            kind = c.get("kind") or "标签"
            fs = {k for k in c.keys() if k not in STRUCT_FIELDS and not k.startswith("_")}
            wl = _NK.get(kind, set())
            known = KNOWN_NOT_EXPORTED.get(kind, set()) | KNOWN_NOT_EXPORTED["*"]
            # 工程JSON用 camelCase，白名单用 native 键名：先按别名映射，再归一化比较
            norm = lambda s: s.replace("_", "").lower()
            wl_n = {norm(x) for x in wl}
            def _exported(f):
                cands = {norm(FIELD_ALIASES.get(f, f)), norm(f)}
                ma = MULTI_ALIASES.get((kind, f))
                if ma:
                    cands.add(norm(ma))
                    cands.add(norm(FIELD_ALIASES.get(ma, ma)))
                return bool(cands & wl_n)
            exported = sorted(f for f in fs if _exported(f))
            not_exp = sorted(f for f in fs if not _exported(f))
            unexpected = sorted(f for f in not_exp if f not in known)
            summary["controls"] += 1
            summary["fields"] += len(fs)
            summary["exported"] += len(exported)
            summary["not_exported_known"] += len(not_exp) - len(unexpected)
            summary["unexpected"] += len(unexpected)
            if unexpected:
                rows.append({"window": w.get("name"), "control": c.get("name"), "kind": kind,
                             "unexpected": unexpected, "not_exported": not_exp})
    return {"summary": summary, "unexpected_controls": rows}


def _wait_export_worker(proc, args, timeout, report=None, exit_grace=2):
    """Only the final post-commit report permits shortening a stuck pwsh exit."""
    import time
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            proc.kill()
            proc.wait()
            raise subprocess.TimeoutExpired(args, timeout)
        try:
            proc.wait(timeout=min(.25, remaining) if report else remaining)
            return False
        except subprocess.TimeoutExpired:
            if not report or not report.is_file():
                continue
            try:
                receipt = json.loads(report.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                continue  # report writer may still be flushing
            if not isinstance(receipt, dict) or receipt.get("committed") is not True:
                continue
            try:
                proc.wait(timeout=exit_grace)
                return False
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                return True


def _run_export_process(args, *, report=None, **kwargs):
    """File-backed output prevents inherited Windows pipe handles blocking EOF."""
    import tempfile
    kwargs.pop("capture_output", None)
    kwargs.pop("text", None)
    encoding = kwargs.pop("encoding", "utf-8")
    errors = kwargs.pop("errors", "replace")
    timeout = kwargs.pop("timeout", 180)
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        with subprocess.Popen(args, stdout=stdout, stderr=stderr, **kwargs,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            stalled = _wait_export_worker(proc, args, timeout, report)
            stdout.seek(0)
            stderr.seek(0)
            result = subprocess.CompletedProcess(args, proc.returncode, stdout.read().decode(encoding, errors),
                                                 stderr.read().decode(encoding, errors))
            result.exit_stalled = stalled
            return result


def run_native(cmd: str, spec_path: Path, out_dir: Path, export_dir: Path,
               assets_dir: Path | None = None) -> dict:
    """调 native_tool.py 生成 manifest。native_tool 要求 out 目录不存在，先清理。"""
    # native_tool 内部用 mkdir(exist_ok=False) 自建 out，这里必须保证它不存在
    if out_dir.exists():
        shutil.rmtree(out_dir)
    args = [PY, "-B", "-X", "utf8", str(NATIVE_TOOL), cmd,
            "--export", str(export_dir), "--spec", str(spec_path),
            "--out", str(out_dir)]
    # image 路径由 build_edits 拼成绝对路径（native 不接受 --assets 参数）
    # Each converter is already an isolated worker. Reuse native modules inside it.
    import importlib
    sys.path.insert(0,str(NATIVE_TOOL.parent))
    nt=importlib.import_module('native_tool')
    handlers={'create':nt.create_patch,'controls':nt.controls_patch,'variables':nt.variables_patch,
              'delete_controls':nt.del_controls_patch}
    if cmd in handlers:
        return handlers[cmd](nt.Export(export_dir),nt.load(spec_path),out_dir)
    proc = _run_export_process(args,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"native_tool {cmd} 失败:\n{proc.stderr[-2000:]}")
    return json.loads(proc.stdout)


def verify_apply_receipt(report, mcp, manifest, out):
    import os
    try:
        receipt = json.loads(report.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as exc:
        raise RuntimeError("未收到完整的 apply 提交报告，停止导出") from exc
    flags = ("preflight_passed", "committed", "all_unlisted_fields_unchanged",
             "all_original_rows_preserved", "all_written_values_reread_equal")
    if (not isinstance(receipt, dict) or not all(receipt.get(flag) is True for flag in flags)
            or receipt.get("source_written") is not False or receipt.get("in_place") is not False
            or not os.path.samefile(receipt["input"], mcp) or not os.path.samefile(receipt["target"], out)):
        raise RuntimeError("apply 提交或回读核验不完整")
    verify_receipt_hashes(receipt, mcp, manifest, out)


def verify_receipt_hashes(receipt, mcp, manifest, out):
    for key, path in (("input_sha256", mcp), ("manifest_sha256", manifest), ("output_sha256", out)):
        if sha(path.read_bytes()) != str(receipt.get(key, "")).lower():
            raise RuntimeError(f"apply 摘要不匹配：{key}")


def run_apply(mcp: Path, manifest: Path, out: Path) -> dict:
    """Require the transaction's own unique receipt even when the process exits normally."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "commit.json"
        proc = _run_export_process(["pwsh", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                                    "-File", str(RUN_PS1), "apply", "-Project", str(mcp),
                                    "-Manifest", str(manifest), "-Out", str(out), "-Commit", "-Report", str(report)],
                                   report=report)
        if proc.returncode != 0 and not proc.exit_stalled:
            raise RuntimeError(f"apply 失败:\n{proc.stderr[-2000:]}\n{proc.stdout[-1000:]}")
        verify_apply_receipt(report, mcp, manifest, out)
        if proc.exit_stalled:
            print("apply 已核验提交，pwsh 未正常退出，已终止等待。", file=sys.stderr)
        return {"stdout": proc.stdout[-2000:], "stderr": proc.stderr[-1000:], "exit_stalled": proc.exit_stalled}


def run_inspect(mcp: Path, out: Path) -> Path:
    """重新导出工程，返回新 export 目录（用于链式 rebase 后拿到新 input_sha256）。"""
    if out.exists():
        shutil.rmtree(out)
    try:
        import fast_inspect
        if fast_inspect.inspect(mcp,out,SKILL/'assets/skeletons/project_schema_336.json'):
            return out
    except (ImportError,RuntimeError):
        pass  # ODBC unavailable: preserve the original ACE path.
    proc = _run_export_process(["pwsh", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File", str(RUN_PS1), "inspect",
                           "-Project", str(mcp), "-Out", str(out)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"inspect 失败:\n{proc.stderr[-2000:]}")
    return out


# Per-export process-local instrumentation; subprocess startup, ACE and inspect are included.
STAGE_TIMINGS=[]
TIMING_FILE=None
def _timed_external(fn):
    from functools import wraps
    import time
    @wraps(fn)
    def measured(*args,**kwargs):
        started=time.perf_counter();ok=False
        try:
            result=fn(*args,**kwargs);ok=True;return result
        finally:
            STAGE_TIMINGS.append(dict(stage=fn.__name__,operation=str(args[0]) if fn.__name__=='run_native' and args else '',seconds=time.perf_counter()-started,ok=ok))
            if TIMING_FILE is not None:
                TIMING_FILE.write_text(json.dumps(STAGE_TIMINGS,ensure_ascii=False,indent=2),encoding='utf-8')
    return measured
run_native=_timed_external(run_native)
run_apply=_timed_external(run_apply)
run_inspect=_timed_external(run_inspect)
add_missing_windows=_timed_external(add_missing_windows)


def apply_public_references(spec, current, export_dir, out, stages):
    """Patch only explicit public-window references in an existing database."""
    windows = [w for w in spec["windows"] if "refWindow" in w]
    if not windows:
        return current
    sys.path.insert(0, str(NATIVE_TOOL.parent / "native"))
    from window_props_patch import patch_props, read_props

    if index_meta(export_dir)[0] != sha(current.read_bytes()):
        export_dir = run_inspect(current, out / "export_before_public_refs")
    digest, _, index = index_meta(export_dir)
    # The index may store its lookup by ID, so resolve names from the actual rows.
    rows = {row["strName"]:row for row in index["rows"] if row["table"] == "WndUser"}
    if digest != sha(current.read_bytes()):
        raise ValueError("公共窗口基准指纹已变化")
    operations = []
    plan = out / "public_refs"
    plan.mkdir(exist_ok=True)
    for window in windows:
        name, target = window["name"], window["refWindow"]
        if name not in rows or target and target not in rows:
            raise ValueError(f"无法在实际 MCP 中解析公共窗口引用：{name} → {target}")
        row = rows[name]
        raw = (export_dir / row["lbObjects"]["file"]).read_bytes()
        wanted = int(rows[target]["iID"]) if target else None
        if read_props(raw)["refPublicId"] == wanted:
            continue
        changed = patch_props(raw, ref_public_id=wanted)
        if read_props(changed)["refPublicId"] != wanted:
            raise ValueError(f"公共窗口引用编码校验失败：{name}")
        filename = f'{int(row["iID"])}.bin'
        (plan / filename).write_bytes(changed)
        operations.append(dict(action="update", table="WndUser", key_column="iID",
                               key=int(row["iID"]), before={"lbObjects":f"binary:{len(raw)}:{sha(raw)}"},
                               values={"lbObjects":dict(blob=filename, sha256=sha(changed))}))
    if not operations:
        return current
    manifest = plan / "manifest.json"
    manifest.write_text(json.dumps(dict(format="mcgs-native-bounded-update-v1",
                                       input_sha256=digest, operations=operations)), encoding="utf-8")
    output = out / "applied_public_refs.mcp"
    stages.append(dict(stage="public_window_references", **run_apply(current, manifest, output)))
    return output


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec", required=True, help="Studio 工程JSON spec.json")
    ap.add_argument("--export", required=True, help="基线导出目录（含 index.json）")
    ap.add_argument("--mcp", required=True, help="基线 MCP（与 export sha 一致）")
    ap.add_argument("--out", required=True, help="工作目录（生成 manifest 与中间物）")
    ap.add_argument("--deliver", help="交付 MCP 路径（默认不覆盖基线）")
    ap.add_argument("--baseline", help="基线工程JSON spec（只有与它不同的控件才导出；缺省=导出全部有属性控件）")
    ap.add_argument("--no-variables", action="store_true", help="跳过变量创建")
    ap.add_argument("--dry-run", action="store_true", help="只生成 manifest，不写入文件")
    ap.add_argument("--assets",default="",help="素材根目录；默认从工程JSON附近项目目录解析")
    args = ap.parse_args()

    spec_path = Path(args.spec).resolve()
    export_dir = Path(args.export).resolve()
    mcp = Path(args.mcp).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    global ASSETS_DIR,ASSET_DIRS
    roots=[Path(args.assets)] if args.assets else [p/'素材' for p in [spec_path.parent,*list(spec_path.parents)[:3]]]
    ASSETS_DIR=next((p for p in roots if p.is_dir()),None)
    ASSET_DIRS=[p for base in ([ASSETS_DIR] if ASSETS_DIR else []) for p in (base/'user',base/'ai',base) if p.is_dir()]
    spec = load_project(spec_path)
    baseline = load_json(args.baseline) if args.baseline else None
    report = {"spec": str(spec_path), "export": str(export_dir),
              "field_coverage": field_coverage(spec),
              "mcp": str(mcp), "stages": []}

    # 1. 翻译 controls（带 baseline 差异过滤）
    ctrl_spec, skipped = translate_controls(spec, export_dir, baseline)
    (out / "native-controls.json").write_text(
        json.dumps(ctrl_spec, ensure_ascii=False, indent=2), encoding="utf-8")
    report["stages"].append({"stage": "translate_controls",
                             "count": len(ctrl_spec["controls"]),
                             "skipped": skipped})

    # 2. 翻译 variables（可选）
    # 2026-11-24 设计要求：有 baseline MCP 且其中已有变量 → 走 variables_patch 保真
    # （改 note/unit/init/改名 + clone 新增，prefix/extension 原样保留）；
    # 纯新建工程（MCP 无变量）→ add_variable 兜底从模板创建。
    var_spec = None
    var_cmd = "create"
    if not args.no_variables:
        _sha_for_var = index_meta(export_dir)[0]
        var_spec = build_variables_patch(spec, mcp, _sha_for_var)
        if var_spec is not None:
            var_cmd = "variables"          # 保真链路（含 noop：operations 为空）
        else:
            var_spec = translate_variables(spec, export_dir)   # 兜底：从零模板新建
            var_cmd = "create"
    if var_spec and not var_spec.get("noop"):
        (out / "native-variables.json").write_text(
            json.dumps(var_spec, ensure_ascii=False, indent=2), encoding="utf-8")
    report["stages"].append({"stage": "translate_variables", "cmd": var_cmd,
                             "count": len(var_spec["operations"]) if var_spec else 0,
                             "noop": bool(var_spec and var_spec.get("noop"))})

    if args.dry_run:
        report["dry_run"] = True
        (out / "convert-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    # 3-4. 链式编译+apply：变量先写入文件 → re-inect 拿新基线 → 控件编译+写入文件。
    # 原因：每个 manifest 的 input_sha256 绑定当时工程状态，前一步 apply 会改变文件 sha，
    # 后一步必须用新基线重新编译（native_tool 的指纹守卫很严格，不放宽）。
    current = mcp
    active_export = export_dir

    if var_spec and not var_spec.get("noop"):
        try:
            r = run_native(var_cmd, out / "native-variables.json", out / "patch_var", active_export)
        except RuntimeError as _e:
            # 变量全部已存在（重复导出）时 native 会报 "produced no change"，这不是错误
            if "produced no change" in str(_e):
                report["stages"].append({"stage": "compile_variables", "skipped": "no change"})
                r = None
            else:
                raise
        if r is not None:
            report["stages"].append({"stage": "compile_variables", **r})
            applied = out / "applied_var.mcp"
            ar = run_apply(current, Path(r["manifest"]), applied)
            current = applied
            report["stages"].append({"stage": "apply_variables", **ar})
            # rebase：重新导出，供控件编译使用新 input_sha256
            active_export = run_inspect(current, out / "export_after_var")
            report["stages"].append({"stage": "rebase_inspect", "export": str(active_export)})
            # 控件 spec 的 input_sha256 要更新为新基线（payload sha 不变，只换容器文件 sha）
            ctrl_spec["input_sha256"] = index_meta(active_export)[0]

    # 剔除没有实际 edits 的项：工程JSON与基线完全一致时（打开就保存），
    # native 会以 "Control operation has no change" 整体拒绝，这里提前过滤。
    ctrl_spec["controls"] = [c for c in ctrl_spec["controls"] if c.get("edits")]
    if ctrl_spec["controls"]:
        (out / "native-controls.json").write_text(
            json.dumps(ctrl_spec, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            r = run_native("controls", out / "native-controls.json", out / "patch_ctrl", active_export)
        except RuntimeError as _e:
            # 「无变化」不是错误：工程JSON与 MCP 已经一致（典型场景：把某字段改回原值、
            # 或上次导出已生效）。此前会让整个导出失败（2026-11-22 修）。
            if "has no change" in str(_e):
                report["stages"].append({"stage": "compile_controls", "skipped": "no change"})
                r = None
            else:
                raise
        if r is not None:
            report["stages"].append({"stage": "compile_controls", **r})
            applied = out / "applied_ctrl.mcp"
            ar = run_apply(current, Path(r["manifest"]), applied)
            current = applied
            report["stages"].append({"stage": "apply_controls", **ar})

    current = apply_public_references(spec, current, active_export, out, report["stages"])

    if len(report["stages"]) == 2:  # 只有 translate 两步，无任何编译
        report["result"] = "no_changes"
    else:
        deliver = Path(args.deliver).resolve() if args.deliver else out / "converted.mcp"
        deliver.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(current, deliver)
        report["result"] = "ok"
        report["deliver"] = str(deliver)
        report["deliver_sha256"] = sha(deliver.read_bytes())
    (out / "convert-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
