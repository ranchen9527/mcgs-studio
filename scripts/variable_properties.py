"""Validation and canonical values for editable realtime database settings."""
import math
import re
import struct


SETTINGS = ("pointer", "alarms")
GROUP_SPACE_DEFAULT = 2000
GROUP_SAVE_FIELDS = {"save_flag", "save_period", "save_space", "save_space_on"}


def group_save_values(save):
    aliases = {"count_limit": "save_space", "save_companion": "save_space_on"}
    values = {aliases.get(key, key): value for key, value in (save or {}).items()}
    return {key: int(value) for key, value in values.items() if key in GROUP_SAVE_FIELDS and value is not None}


def check_group_save(save):
    if not isinstance(save, dict) or save.keys() - GROUP_SAVE_FIELDS:
        raise ValueError("存盘参数无效")
    mode = _bounded(save.get("save_flag", 0), 2)
    limit = _bounded(save.get("save_space_on", 0), 1)
    period = _bounded(save.get("save_period", 0), 0xffffffff)
    space = _bounded(save.get("save_space", GROUP_SPACE_DEFAULT), 0xffffffff)
    if mode == 1 and limit and space > 2000:
        raise ValueError("磁盘存储空间最多 2000 MB")
    if mode == 2 and limit and not 256 <= space <= 1024:
        raise ValueError("内存存储空间须为 256–1024 KB")
    return dict(save_flag=mode, save_space_on=limit, save_period=period, save_space=space)


def check_initial(kind, value):
    if kind == 3:
        text = _text(value if isinstance(value, str) else str(value))
        if len(text.encode("utf-16le")) > 32768:
            raise ValueError("字符串初值最长为 32 KB")
        return text
    text = str(value).strip()
    if kind == 1:
        digits = text.lstrip("+-").lstrip("0") or "0"
        if (not re.fullmatch(r"[+-]?[0-9]+", text) or len(digits) > 10 or
                not -2147483648 <= int(("-" if text.startswith("-") else "") + digits) <= 2147483647):
            raise ValueError("整数初值须为 −2147483648 至 2147483647 的整数")
    if kind == 2:
        if not re.fullmatch(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text) or not math.isfinite(float(text)):
            raise ValueError("浮点数初值须为有限数")
    return text


def check_alarm_duplicates(alarms):
    seen = set()
    for rule in alarms:
        kind = rule["type"]
        if kind <= 8 and kind in seen:
            raise ValueError("限值、偏差、开关量和跳变报警的同一类型只能设置一条")
        seen.add(kind)


def _text(value):
    if not isinstance(value, str) or "\x00" in value or len(value.encode("utf-16le")) // 2 >= 65535:
        raise ValueError("文字必须为有效的 MCP 字符串")
    return value


def _bounded(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"必须为 0–{maximum} 的整数")
    return value


def _single(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("报警数值必须为有限数")
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except (OverflowError, struct.error) as error:
        raise ValueError("报警数值超出单精度范围") from error


def normalize(settings, *, numeric, scalar):
    result = {}
    if "pointer" in settings:
        pointer = settings["pointer"]
        if pointer is not None:
            if not scalar or not isinstance(pointer, dict) or set(pointer) != {"index", "targets"}:
                raise ValueError("指针必须包含索引变量和有序引用表")
            if not _text(pointer["index"]) or not isinstance(pointer["targets"], list):
                raise ValueError("请选择指针索引变量")
            if not all(_text(target) for target in pointer["targets"]):
                raise ValueError("指针引用名不能为空")
        result["pointer"] = pointer
    if "alarms" in settings:
        alarms = settings["alarms"]
        if not numeric or not isinstance(alarms, list):
            raise ValueError("报警规则仅适用于整数和浮点数")
        result["alarms"] = []
        defaults = dict(group=0, enabled=True, level=1, value=0, trigger=0, release=0, text="")
        for rule in alarms:
            if not isinstance(rule, dict) or "type" not in rule or set(rule) - (defaults.keys() | {"type"}):
                raise ValueError("报警规则字段无效")
            rule = defaults | rule
            kind = _bounded(rule["type"], 17)
            _bounded(rule["group"], 255)
            _bounded(rule["level"], 100)
            _text(rule["text"])
            if type(rule["enabled"]) is not bool:
                raise ValueError("报警启用状态必须为布尔值")
            for key in ("value", "trigger", "release"):
                rule[key] = _single(rule[key])
            if kind in (9, 10, 11) and (not rule["value"].is_integer() or not 0 <= rule["value"] <= 31):
                raise ValueError("位号必须为 0–31 的整数")
            if kind == 9 and (rule["trigger"] not in (0, 1) or rule["release"] not in (0, 1)):
                raise ValueError("位报警极性必须为 0 或 1")
            result["alarms"].append(rule)
    if result.get("pointer") and result.get("alarms"):
        raise ValueError("指针和报警不能同时启用")
    return result


def check_pointer(name, kind, pointer, kinds):
    index = pointer["index"]
    index_kind = kinds.get(index)
    if index == name or index_kind not in (1, 2, 3):
        raise ValueError(f"{name} 的指针索引不是另一个标量变量：{index}")
    targets = pointer["targets"]
    if index_kind == 3 and targets:
        raise ValueError(f"{name} 的名字索引使用字符串变量，引用表须为空")
    if index_kind in (1, 2) and not targets:
        raise ValueError(f"{name} 的数值索引至少需要一个引用对象")
    for target in targets:
        if target == name or kinds.get(target) != kind:
            raise ValueError(f"{name} 的指针目标必须为同类型变量：{target}")
