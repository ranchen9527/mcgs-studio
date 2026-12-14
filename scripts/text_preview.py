"""Keep editor text independent of native display formats and variable values."""


def dynamic_label(control):
    return control.get("kind") == "标签" and bool(control.get("showOutput"))


def is_string(variable):
    return str(variable.get("type", variable.get("kind", ""))).lower() in ("字符串", "字符", "string", "3")


def string_control(control, variables):
    if control.get("kind") == "输入框":
        return is_string(variables.get(control.get("inputVar"), {}))
    return control.get("kind") == "标签" and control.get("outputType") == "string"


def unit_text(control):
    legacy_key = "nativeInputUnit" if control["kind"] == "输入框" else "nativeOutputUnit"
    return control.get("unit", control.get(legacy_key)) or ""


def update_control(control, variables):
    # The editor displays the stored text even for a bound control. No sample
    # or variable value may overwrite it on load, property changes or save.
    if dynamic_label(control):
        control.setdefault("nativeCaption", control.get("text") or "")
    elif control["kind"] == "标签":
        if (caption := control.pop("nativeCaption", None)) is not None:
            control["text"] = caption
        control.pop("previewMode", None)
        control.pop("previewSample", None)
    elif control["kind"] == "输入框" and control.get("password"):
        for key in ("text", "previewSample"):
            if isinstance(control.get(key), str):
                control[key] = "•" * len(control[key])


def split_unit(window, control, variables=None):
    if control.get("kind") not in ("标签", "输入框") or control.get("locked"):
        raise ValueError("请选择可编辑的标签或输入框")
    unit = unit_text(control)
    if control["kind"] == "输入框" and control.get("inputVar") and variables is None:
        raise ValueError("拆分已绑定输入框的单位需要变量表，请先核对变量类型")
    if string_control(control, variables or {}):
        raise ValueError("字符串标签和字符串输入框不能拆分单位")
    visible = control.get("showUnit", bool(unit))
    linked = control.get("unitLabel")
    if not visible and not (linked and unit):
        return
    if unit and (control.get("unitSplitUnsafe") or control.get("enabledExpression") or control.get("password")
                 or any(control["name"] in group for group in window.get("editorGroups", []))):
        raise ValueError(f"{window.get('name', '')}/{control['name']} 的组合、动画、密码或安全条件无法随单位标签保留，请保留内置单位")
    if not unit.strip():
        control.update(unit="", showUnit=False)
        return
    x, y, width, height = control["rect"]
    window_width, window_height = window.get("size") or [800, 480]
    if not (0 <= x < window_width and 0 <= y < window_height):
        raise ValueError("原构件位于窗口外，请保留内置单位")
    left = x + width
    controls = window["controls"]
    used = {item.get("unitLabel") for item in controls if item is not control}
    candidates = [item for item in controls
                  if item is not control and item["name"] not in used and item.get("kind") == "标签"
                  and not dynamic_label(item) and item.get("text") == unit
                  and item.get("visibility") == control.get("visibility")
                  and not (item.get("actions") or item.get("enabledExpression") or item.get("unitSplitUnsafe"))
                  and (not linked or item["name"] == linked)
                  and 0 <= item["rect"][0] - left <= 12
                  and abs(item["rect"][1] + item["rect"][3] / 2 - y - height / 2) <= 4]
    if len(candidates) > 1:
        raise ValueError("附近有多个匹配的单位标签，请先确认要保留的标签")
    if candidates:
        name = candidates[0]["name"]
    elif linked:
        raise ValueError(f"{control['name']} 的关联标签 {linked} 与单位、位置或条件不匹配，请先核对")
    else:
        font_size = control.get("fontSize") or 14
        label_width = max(16, int(font_size * sum(1 if ord(char) > 127 else .65 for char in unit) * 1.4) + 6)
        def blocks_label(item):
            if item is control or item.get("kind") in ("矩形", "圆角矩形", "直线"):
                return False
            ix, iy, iw, ih = item["rect"]
            return ix < left + 4 + label_width and ix + iw > left + 4 and iy < y + height and iy + ih > y

        if left + 4 + label_width > window_width or any(blocks_label(item) for item in controls):
            if left > window_width or width - label_width - 4 < 32:
                raise ValueError("构件右侧空间不足，请调整位置后再拆分单位")
            width -= label_width + 4
            left = x + width
            if any(blocks_label(item) for item in controls):
                raise ValueError("单位位置与现有构件重叠，请调整后再拆分")
        stem = control["name"] + "_单位"
        names = {item["name"] for item in controls}
        name, index = stem, 1
        while name in names:
            name = f"{stem}{index}"
            index += 1
        label = dict(name=name, kind="标签", rect=[left + 4, y, label_width, height], text=unit,
                     fontSize=font_size, color=control.get("color") or [31,45,61], fill=None,
                     border=None, align=0, valign=1)
        if control.get("visibility"):
            label["visibility"] = control["visibility"].copy()
        controls.insert(controls.index(control) + 1, label)
        control["rect"] = [x, y, width, height]
    # Older projects may already include the visible unit in the saved text.
    for key in ("text", "previewSample"):
        text = control.get(key) or ""
        if text.endswith(unit) and text[:-len(unit)].strip().lstrip("+-").replace(".", "", 1).isdigit():
            control[key] = text[:-len(unit)].rstrip()
    control.update(unit="", showUnit=False, unitLabel=name)
    control.pop("nativeInputUnit", None)
    control.pop("nativeOutputUnit", None)
