"""Read directly mappable window and control fields for MCP-to-JSON sync."""
import math
import struct

from mcs_button_control import ButtonArchive, CString
from mcs_input_text import InputRecord, LabelRecord
from mcs_window_archive import Reader, WindowArchive
from native_tool import unwrapped
from 原生界面样式 import MultiButtonTail, MultiState, mouse_down_script, symbol_fields
from window_props_patch import read_props
from wndcontrol_startup import read_startup


SHAPES = {"矩形", "圆角矩形", "椭圆", "直线", "标签"}
VISIBLE = SHAPES | {"位图"}
SYMBOL_KINDS = {"三角形", "箭头"}
SIMPLE_TYPES = {0x5002: "直线", 0x5004: "矩形", 0x5006: "椭圆", 0x5013: "三角形", 0x501b: "箭头"}
PANEL_TYPES = {"实时曲线": 0x502D, "历史曲线": 0x502E, "存盘浏览": 0x5033}
PLUGIN_KINDS = {"报警条": "alarm_bar", "报警浏览": "alarm_browser", "配方": "recipe", "XY曲线": "xy"}
COMPOUND_FIELDS = {
    "alignment": ("align", "valign"),
    "unitSettings": ("unit", "showUnit"),
    "inputRange": ("minValue", "maxValue"),
    "security": ("enabledExpression", "enabledWhen", "disabledStyle", "enabledInvert", "disabledAppearance"),
    "displayBinding": ("binding", "display_mode", "display_bit", "bit_display", "bit"),
    "outputBinding": ("output_binding", "output_category", "same_variable", "op", "output_bit",
                      "operand", "upper", "lower", "delay", "interval"),
}


def rgb(value):
    return [(value >> shift) & 255 for shift in (0, 8, 16)]


def matches_control(kind, record, standard_types):
    if kind in PLUGIN_KINDS and record.type_id == 0x503D:
        from mcs_plugin_controls import PluginControl
        try:
            return PluginControl.parse(record).kind == PLUGIN_KINDS[kind]
        except (ValueError, UnicodeError):
            return False
    return record.type_id == standard_types.get(kind, PANEL_TYPES.get(kind))


def window_properties(export, row):
    native = read_props(unwrapped((export / row["lbObjects"]["file"]).read_bytes()))
    if (native["id"], native["name"]) != (row["iID"], row["strName"]):
        raise ValueError("Window archive identity differs from its MCP row")
    return native


def startup_window(export, index, windows, *, notes=None):
    for row in index["rows"]:
        if row["table"] == "WndControl" and row.get("iID") == 1:
            try:
                item = read_startup((export / row["lbObjects"]["file"]).read_bytes())
            except (ValueError, UnicodeError) as error:
                if notes is None:
                    raise
                notes.append(f"主控窗口的启动列表无法识别，保留原 MCP 设置。{error}")
                return None
            if len(item["startup_windows"]) > 1:
                if notes is not None:
                    notes.append("原 MCP 配置了多个启动窗口，启动列表保留在原 MCP 中。")
                return None
            if item["name"] and windows.get(item["name"]) == item["wid"]:
                return item["name"]
            if item["name"] and notes is not None:
                notes.append("启动窗口的名称和编号与用户窗口表未能匹配，保留原 MCP 设置。")
    return None


def button_appearance(item):
    props = item.metadata.properties
    words = props.words
    if props.same_attr not in (0, 1) or words[0] not in (0, 1):
        return None
    result = {"sameProps": bool(props.same_attr)}
    states = (("up", props.caption.value, words[5], words[6:8], words[8:10], words[12:14], props.font),
              ("down", item.caption.value, item.caption_words[1], words[1:3], words[10:12], item.alignment, item.font))
    for key, caption, color, colors, gates, align, font in states:
        if key == "down" and props.same_attr:
            continue
        state = {"text": caption}
        if 0 <= color <= 0xffffff:
            state["color"] = rgb(color)
        for field, value, gate in zip(("fill", "border"), colors, gates):
            if not words[0] and gate in (0, 1) and (not gate or value <= 0xffffff):
                state[field] = rgb(value) if gate else None
        if all(mode in (0, 1, 2) for mode in align):
            state.update(align=align[0], valign=align[1])
        if len(font) >= 13:
            height = abs(struct.unpack_from("<i", font, 9)[0])
            points = round(height * 3 / 4)
            if 7 <= height <= 128 and round(points * 4 / 3) == height:
                state["fontSize"] = points
        result[key] = state
    return result


def display_binding(envelope, kind):
    states = MultiState.parse(envelope.to_record())
    if kind == "动画按钮":
        tail = MultiButtonTail.parse(states.tail)
        mode, name, bit = tail.input_words[1], tail.input_expression.value, tail.input_words[3]
        mode_key, bit_key = "display_mode", "display_bit"
    else:
        reader = Reader(states.tail)
        mode, name, bit = reader.u32(), CString.parse(reader).value, reader.u32()
        mode_key, bit_key = "bit_display", "bit"
    if not name:
        return {}
    if mode not in (0, 1) or (mode and (bit > 31 or len(states.levels) != 2)):
        return None
    return {"binding": name, mode_key: "bit" if mode else "value", **({bit_key: bit} if mode else {})}


def alignment(horizontal, vertical):
    if horizontal in (0, 1, 2) and vertical in (0, 1, 2):
        return {"align": horizontal, "valign": vertical}
    return {}


def input_alignment(item):
    return alignment(item.properties[3], struct.unpack_from("<I", item.appearance)[0])


def input_appearance(item, envelope):
    gate, = struct.unpack_from("<H", envelope.prefix, envelope.brush_offset)
    text, background, border = item.properties[:3]
    result = {}
    if 0 <= text <= 0xffffff:
        result["color"] = rgb(text)
    if gate == 0 or background == 0x77A470FC:
        result["fill"] = None
    elif gate == 1 and 0 <= background <= 0xffffff:
        result["fill"] = rgb(background)
    if border in (0, 1, 2):
        result["borderType"] = border
    return result


def combo_colors(content):
    from appearance_patch import _combo_fields, combo_anchors

    fields = _combo_fields(content, combo_anchors(content))
    return {target: list(fields[key].to_bytes(3, "big")) if fields[key] is not None else None
            for key, target in (("text", "textColor"), ("bg", "oddBg"), ("even", "evenBg")) if key in fields}


def input_range(item):
    if item.variable_type in (1, 2):
        low, high = (struct.unpack("<f", value)[0] for value in (item.min_raw, item.max_raw))
        if math.isfinite(low) and math.isfinite(high) and low <= high:
            return dict(minValue=low, maxValue=high)
    return {}


def input_security(item):
    if not item.enabled_expression:
        return {"enabledExpression": ""}
    if item.disabled_when_nonzero in (0, 1) and item.disabled_style in (0, 1, 2):
        return dict(enabledExpression=item.enabled_expression, enabledWhen=item.disabled_when_nonzero,
                    disabledStyle=item.disabled_style)
    return {}


def button_security(item):
    expression = item.enabled_expression.value
    if not expression:
        return {"enabledExpression": ""}
    if item.enabled_invert in (0, 1) and item.disabled_appearance in (0, 1, 2):
        return dict(enabledExpression=expression, enabledInvert=bool(item.enabled_invert),
                    disabledAppearance=item.disabled_appearance)
    return {}


def control_properties(kind, envelope):
    x, y, right, bottom = envelope.rect
    result = {"rect": [x, y, right - x, bottom - y]}
    if kind != "直线" and (right <= x or bottom <= y):
        result.pop("rect")

    if kind in SHAPES | SYMBOL_KINDS:
        for key, offset, color_offset in (("fill", envelope.brush_offset, 6),
                                          ("border", envelope.pen_offset, 14)):
            if kind == "直线" and key == "fill":
                continue
            style, = struct.unpack_from("<H", envelope.prefix, offset)
            value, = struct.unpack_from("<I", envelope.prefix, offset + color_offset)
            if style == 0:
                result[key] = None
            elif style == 1 and value <= 0xffffff:
                result[key] = rgb(value)
        if kind in SYMBOL_KINDS:
            try:
                result.update(symbol_fields(envelope))
            except (ValueError, struct.error):
                pass

    if kind in VISIBLE:
        parts = [a for a in envelope.animations if a["class_name"] == "CAniVisible"]
        if not parts:
            result["visibility"] = None
        elif len(parts) == 1 and parts[0].get("mode") in (0, 1):
            result["visibility"] = {key: parts[0][key] for key in ("expression", "mode")}

    if kind == "标签":
        try:
            label = LabelRecord.parse(envelope.project_without_animations())
            result["text"] = label.caption
            if axes := alignment(label.style, label.appearance_prefix[2]):
                result["alignment"] = axes
            if label.appearance_suffix[0] in (0, 1):
                result["unitSettings"] = dict(unit=label.unit, showUnit=bool(label.appearance_suffix[0]))
            if 0 <= label.colour <= 0xffffff:
                result["color"] = rgb(label.colour)
        except (ValueError, UnicodeError, struct.error):
            pass
    elif kind == "输入框":
        try:
            item = InputRecord.parse(envelope.project_without_animations())
            result["inputVar"] = item.variable
            if axes := input_alignment(item):
                result["alignment"] = axes
            result["unitSettings"] = dict(unit=item.unit, showUnit=item.unit_visible)
            result.update(input_appearance(item, envelope))
            if limits := input_range(item):
                result["inputRange"] = limits
            if security := input_security(item):
                result["security"] = security
        except (ValueError, UnicodeError, struct.error):
            pass
    elif kind == "组合框":
        try:
            result.update(combo_colors(envelope.content))
        except (ValueError, UnicodeError, struct.error):
            pass
    elif kind == "标准按钮":
        try:
            item = ButtonArchive.parse(envelope.project_without_animations())
            if (appearance := button_appearance(item)) is not None:
                result["buttonAppearance"] = appearance
            if security := button_security(item):
                result["security"] = security
        except (ValueError, UnicodeError, struct.error):
            pass
    elif kind in ("动画按钮", "动画显示"):
        try:
            if (binding := display_binding(envelope, kind)) is not None:
                result["displayBinding"] = binding
        except (ValueError, UnicodeError, struct.error):
            pass
        if kind == "动画按钮":
            from binding_reader import animation_button_output
            try:
                tail = MultiButtonTail.parse(MultiState.parse(envelope.to_record()).tail)
                result["outputBinding"] = animation_button_output(tail)
            except (ValueError, UnicodeError, struct.error):
                pass
            try:
                result["mouseDownScript"] = mouse_down_script(envelope)
            except (ValueError, UnicodeError, struct.error):
                pass
    elif kind == "报警条":
        from intrinsic_properties import alarm_properties
        try:
            result["alarmObject"] = alarm_properties(envelope.to_record())["binding"]
        except (ValueError, UnicodeError, struct.error):
            pass
    return result


def source_value(control, field, native):
    if field == "text" and "nativeCaption" in control:
        return control["nativeCaption"]
    if field == "alignment":
        # Older JSON can omit either axis. Preserve the corresponding native value.
        return {key: control[key] if control.get(key) is not None else value for key, value in native.items()}
    if field == "unitSettings":
        if "showUnit" not in control:
            return native if "unit" not in control else dict(unit=control["unit"], showUnit=bool(control["unit"]))
        return dict(unit=control.get("unit", ""), showUnit=control["showUnit"])
    if control["kind"] == "输入框":
        if field == "borderType":
            return control.get(field, 2)
        if field == "color":
            return control.get(field) or [31, 45, 61]
    if control["kind"] == "组合框" and field == "textColor":
        return control.get(field) or [0, 0, 0]
    if field in ("alarmObject", "mouseDownScript"):
        return control.get(field) or ""
    if field == "outputBinding":
        if not control.get("output_binding"):
            return {}
        keys = native.keys() | {"output_binding", "output_category", "same_variable", "op"}
        defaults = {"output_category": "bool", "same_variable": False, "op": "set1", "output_bit": 0}
        return {key: control.get(key, defaults.get(key, native.get(key))) for key in keys}
    if field == "inputRange":
        result = {}
        for key, default in (("minValue", -10000000), ("maxValue", 10000000)):
            value = control.get(key)
            try:
                result[key] = struct.unpack("<f", struct.pack("<f", default if value is None else float(value)))[0]
            except (OverflowError, TypeError, ValueError):
                result[key] = value
        return result
    if field == "security":
        expression = control.get("enabledExpression") or ""
        if not expression:
            return {"enabledExpression": ""}
        if control["kind"] == "输入框":
            return dict(enabledExpression=expression, enabledWhen=control.get("enabledWhen", 0),
                        disabledStyle=control.get("disabledStyle", 0))
        return dict(enabledExpression=expression, enabledInvert=bool(control.get("enabledInvert")),
                    disabledAppearance=control.get("disabledAppearance", 0))
    if field == "displayBinding":
        if not (name := control.get("binding")):
            return {}
        animation_button = control["kind"] == "动画按钮"
        mode_key, bit_key = ("display_mode", "display_bit") if animation_button else ("bit_display", "bit")
        mode = "bit" if control.get(mode_key) in ("bit", "位", "位显示", "1", 1) else "value"
        return {"binding": name, mode_key: mode, **({bit_key: control.get(bit_key) or 0} if mode == "bit" else {})}
    if field == "buttonAppearance":
        same = bool(control.get("sameProps"))
        result = {"sameProps": same}
        for side in ("up", "down"):
            if side == "down" and same:
                continue
            # Turning off shared properties exposes the previously hidden pressed state.
            fields = native.get(side, native.get("up", {}))
            state = control.get(side) or {}
            result[side] = {key: state.get(key, control.get(key)) for key in fields
                            if key in state or key in control}
        return result
    return control.get(field)


def apply_control_value(control, field, value):
    if field == "text" and "nativeCaption" in control:
        control["nativeCaption"] = value
    elif field == "buttonAppearance":
        control["sameProps"] = value["sameProps"]
        for side in ("up", "down"):
            if side in value:
                control[side] = {**(control.get(side) or {}), **value[side]}
    elif field in COMPOUND_FIELDS:
        if field == "displayBinding":
            states = control.get("states") or control.get("levels")
            if (value.get("display_mode") == "bit" or value.get("bit_display") == "bit") and states and len(states) != 2:
                raise ValueError(f"{control['name']} 的位显示需要恰好两个状态。")
            for key in COMPOUND_FIELDS[field]:
                control.pop(key, None)
        control.update(value)
    else:
        control[field] = value


def importable_control(record, position):
    """Offer a complete control only when its JSON can reproduce the native payload."""
    from control_patch import edit
    from label_create import build_control
    from 原生界面样式 import CommonEnvelope

    kind = SIMPLE_TYPES.get(record.type_id)
    if kind is None:
        return None
    try:
        env = CommonEnvelope.parse(record)
        if env.animations or not env.name.value:
            return None
        values = control_properties(kind, env)
        values.pop("visibility", None)
        required = {"rect", "border"} if kind == "直线" else {"rect", "fill", "border"}
        if kind in SYMBOL_KINDS:
            required.add("direction")
            if kind == "三角形":
                required.add("tipPercent")
        if set(values) != required:
            return None
        control = dict(kind=kind, name=env.name.value, z=position, **values)
        width, height = struct.unpack_from("<II", env.prefix, env.pen_offset + 6)
        if width == height and 1 <= width <= 30:
            control["borderWidth"] = width
        from convert import build_edits
        new = build_control(kind, name=control["name"], rect=control["rect"])
        changes = build_edits(control, None, [], "", kind)
        if edit(new, changes).payload == record.payload:
            return control
    except (ValueError, KeyError, UnicodeError, struct.error):
        pass
    return None


def importable_window(export, row, template, read_control=importable_control):
    from window_add import make_window_blob, default_record, DEFAULT_NOTE

    try:
        raw = unwrapped((export / row["lbObjects"]["file"]).read_bytes())
        archive = WindowArchive.parse(raw)
        props = window_properties(export, row)
        if props["refPublicId"] is not None or not 0 <= props["bg"] <= 0xffffff or row.get("strNote") not in (None, "", DEFAULT_NOTE):
            return None
        controls = [read_control(record, index) for index, record in enumerate(archive.controls)]
        if any(control is None for control in controls) or len({c["name"] for c in controls}) != len(controls):
            return None
        archive.controls = []
        def expected(record):
            return make_window_blob(record, name=props["name"], size=props["size"], bg=props["bg"],
                                    new_id=props["id"], child=props["child"], child_mode=props["childMode"])
        if any(archive.to_bytes() == expected(t) for t in (default_record(), default_record(True), template)):
            return dict(name=props["name"], wid=props["id"], type="标准窗口", size=props["size"],
                        bg=rgb(props["bg"]), child=props["child"], childMode=props["childMode"], controls=controls)
    except (ValueError, KeyError, UnicodeError, struct.error):
        pass
    return None
