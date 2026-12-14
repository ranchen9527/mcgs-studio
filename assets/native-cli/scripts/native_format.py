"""McgsPro 原生数据结构编解码。

设计取舍：
- 布局判定只看记录自身的结构特征，不读软件版本号去猜能力；
- 任何解析入口在返回前都做一次往返自检，读得通但写不回的结果不算通过；
- 每行变量记录保留其原生 prefix/extension 字节段，新增与修改都在原段上替换，
  不从零拼装未知类型，避免产出组态软件不认的记录。
"""

import base64
import math
import struct
import sys
from pathlib import Path

_NATIVE_DIR = Path(__file__).resolve().parents[3] / "scripts" / "native"
if str(_NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(_NATIVE_DIR))

from mcs_window_archive import ControlRecord, WindowSettings, write_count
from 原生界面样式 import CommonEnvelope
from mcs_input_text import InputRecord


# ---------------------------------------------------------------- 基础读写

def binary(value):
    """base64 文本字段还原成字节。"""
    return base64.b64decode(value["binary"], validate=True)


def wrap(value):
    """字节打包成 base64 文本字段。"""
    return {"binary": base64.b64encode(value).decode("ascii")}


def u32(buf, offset):
    """按小端读取 32 位无符号整数，越界即报错而不是返回垃圾值。"""
    if offset < 0 or offset + 4 > len(buf):
        raise ValueError("32 位读取越界")
    return struct.unpack_from("<I", buf, offset)[0]


class _Cursor:
    """顺序读取游标：把"取多少字节"和"当前位置"收在一处。"""

    __slots__ = ("buf", "pos")

    def __init__(self, buf, pos=0):
        self.buf = buf
        self.pos = pos

    def take(self, n):
        end = self.pos + n
        if n < 0 or self.pos < 0 or end > len(self.buf):
            raise ValueError("字节流提前结束：需 %d 字节，仅余 %d" % (n, len(self.buf) - self.pos))
        chunk = self.buf[self.pos:end]
        self.pos = end
        return chunk

    def u8(self):
        return self.take(1)[0]

    def u16(self):
        return int.from_bytes(self.take(2), "little")

    def u32(self):
        return int.from_bytes(self.take(4), "little")


def _read_text(cursor):
    """读取变长文本：前缀长度分 1 字节 / 16 位 / 32 位三档，双字节档按 UTF-16LE 解码。"""
    width = 1
    n = cursor.u8()
    if n == 0xFF:
        n = cursor.u16()
        if n == 0xFFFE:
            width = 2
            n = cursor.u8()
            if n == 0xFF:
                n = cursor.u16()
        if n == 0xFFFF:
            n = cursor.u32()
    raw = cursor.take(n * width)
    codec = "utf-16le" if width == 2 else "gbk"
    try:
        return raw.decode(codec)
    except UnicodeDecodeError as exc:
        raise ValueError("文本段解码失败（%s）：%s" % (codec, exc)) from exc


def string(buf, offset):
    """读取变长文本，返回 (字符串, 新位置)。"""
    cursor = _Cursor(buf, offset)
    value = _read_text(cursor)
    return value, cursor.pos


def text(value):
    """把 Python 文本编码成该格式的变长文本段（UTF-16LE，双字节宽度）。"""
    if not isinstance(value, str):
        raise ValueError("文本字段只接受字符串")
    if "\x00" in value:
        raise ValueError("文本内不允许出现 NUL")
    units = len(value.encode("utf-16le")) // 2
    if units >= 0xFFFF:
        raise ValueError("文本长度超出编码上限")
    payload = value.encode("utf-16le")
    prefix = b"\xff\xfe\xff"
    if units < 0xFF:
        prefix += bytes([units])
    else:
        prefix += b"\xff" + struct.pack("<H", units)
    return prefix + payload


# ---------------------------------------------------------------- 窗口记录

_DOC_TAG = "MCGS-SET DOCUMENT;VERSION 01.00"


def window(buf):
    """拆开窗口文档：返回 (记录区之前的头, [(类型, 载荷)], 窗口属性区)。"""
    title, offset = string(buf, 12)
    if title != _DOC_TAG:
        raise ValueError("不是受支持的窗口文档版本")
    count_at = offset
    total = u32(buf, offset)
    offset += 4
    # 每条记录最少的固定头是 6 字节，据此给出上界，防止伪造计数导致越界循环
    if total > (len(buf) - offset) // 6:
        raise ValueError("记录数量与实际字节量不符")
    items = []
    for _ in range(total):
        kind, size = struct.unpack_from("<IH", buf, offset)
        offset += 6
        if size == 0xFFFF:
            size = u32(buf, offset)
            offset += 4
        if not 0x5000 <= kind < 0x6000:
            raise ValueError("控件类型号不在预期区间：0x%04x" % kind)
        if offset + size > len(buf):
            raise ValueError("控件载荷越界")
        items.append((kind, buf[offset:offset + size]))
        offset += size
    tail = buf[offset:]
    settings = WindowSettings.parse(tail)
    if settings.to_bytes() != tail:
        raise ValueError("窗口属性区往返不一致")
    return buf[:count_at], items, tail


def pack_window(head, items, tail):
    """按同一种框架把记录区重新拼回窗口文档，拼完立即自检一次。"""
    out = bytearray(head)
    out += struct.pack("<I", len(items))
    for kind, payload in items:
        if len(payload) < 0xFFFF:
            out += struct.pack("<IH", kind, len(payload))
        else:
            out += struct.pack("<IHI", kind, 0xFFFF, len(payload))
        out += payload
    out += tail
    result = bytes(out)
    window(result)
    return result


# ---------------------------------------------------------------- 控件公共层

def bounds(value):
    """校验并打包控件矩形（左上右下四点）。"""
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError("矩形需要四个整数")
    if any(type(v) is not int or abs(v) > 32768 for v in value):
        raise ValueError("矩形坐标超出范围")
    if value[0] >= value[2] or value[1] >= value[3]:
        raise ValueError("控件宽高必须为正")
    return struct.pack("<4i", *value)


def common(payload):
    """解析控件公共封套，给出名字与矩形在原字节中的位置。"""
    if len(payload) < 70:
        raise ValueError("控件载荷过短，无法解析公共头")
    envelope = CommonEnvelope.parse(ControlRecord(0, payload, write_count(len(payload)), 0))
    name_at = len(envelope.prefix)
    name = envelope.name.value
    if not name or len(name) > 256:
        raise ValueError("控件名缺失或过长")
    name_end = name_at + len(envelope.name.to_bytes())
    return {
        "bounds": list(envelope.rect),
        "bounds_pos": envelope.rect_offset,
        "name": name,
        "name_pos": name_at,
        "name_end": name_end,
    }


def _replace_spans(payload, spans):
    """从后往前替换若干字节区间，避免前面的替换挪动后面的偏移。"""
    out = payload
    for start, end, replacement in sorted(spans, reverse=True):
        out = out[:start] + replacement + out[end:]
    return out


def _apply_numeric_edits(kind, payload, edits):
    """数值输入框的绑定与量程改写；返回 (新载荷, 是否有改动)。"""
    touched = any(k in edits for k in ("binding", "minimum", "maximum"))
    if not touched:
        return payload, False
    if kind != 0x5025:
        raise ValueError("绑定与量程只适用于数值输入框")
    envelope = CommonEnvelope.parse(ControlRecord(kind, payload, b"", 0))
    projected = envelope.project_without_animations()
    record = InputRecord.parse(projected)
    acceptable = (0, 1, 2) if "binding" in edits else (1, 2)
    if record.variable_type not in acceptable:
        raise ValueError("数值输入框需要数值型变量")
    if "binding" in edits:
        ident = edits.get("binding_id")
        var_kind = edits.get("binding_type")
        if type(ident) is not int or ident < 0 or type(var_kind) is not int or var_kind not in (1, 2):
            raise ValueError("绑定需要同时给出变量 ID 与类型")
        current = (record.variable, record.variable_id, record.variable_type)
        wanted = (edits["binding"], ident, var_kind)
        if current != wanted:
            record.variable = edits["binding"]
            record.properties[5] = ident
            record.properties[6] = var_kind
            record.expression_cache = b""
    if any(k in edits for k in ("minimum", "maximum")):
        low = edits.get("minimum", struct.unpack("<f", record.min_raw)[0])
        high = edits.get("maximum", struct.unpack("<f", record.max_raw)[0])
        finite_max = struct.unpack("<f", bytes.fromhex("ffff7f7f"))[0]
        ok = all(type(v) in (int, float) and math.isfinite(v) and abs(v) <= finite_max
                 for v in (low, high))
        if not ok or low > high:
            raise ValueError("量程必须是有限单精度浮点且下限不大于上限")
        if "minimum" in edits:
            record.min_raw = struct.pack("<f", low)
        if "maximum" in edits:
            record.max_raw = struct.pack("<f", high)
    projected.payload = record.to_bytes()
    if InputRecord.parse(projected).to_bytes() != projected.payload:
        raise ValueError("输入框改写后往返不一致")
    return envelope.restore_projected(projected).payload, True


def edit_control(kind, payload, edits):
    """按字段白名单改写控件，返回新载荷。"""
    if kind not in (0x5008, 0x5002, 0x5004, 0x5025):
        raise ValueError("该控件类型不支持字段改写")
    payload, numeric_touched = _apply_numeric_edits(kind, payload, edits)
    info = common(payload)
    spans = []
    if "bounds" in edits:
        spans.append((info["bounds_pos"], info["bounds_pos"] + 16, bounds(edits["bounds"])))
    if "name" in edits:
        spans.append((info["name_pos"], info["name_end"], text(edits["name"])))
    if "text" in edits:
        if kind != 0x5008:
            raise ValueError("只有静态标签可以直接改文字")
        if u32(payload, info["name_end"]) != 12 or payload[info["name_end"] + 12:info["name_end"] + 14] != b"\x00\x00":
            raise ValueError("该标签不是静态文本形态，无法直接改文字")
        start = info["name_end"] + 14
        _, stop = string(payload, start)
        spans.append((start, stop, text(edits["text"])))
    allowed = {"bounds", "name", "text", "binding", "binding_id", "binding_type",
               "minimum", "maximum"}
    if set(edits) - allowed:
        raise ValueError("存在未定义的控件字段：%s" % sorted(set(edits) - allowed))
    if not spans and not numeric_touched:
        raise ValueError("没有任何可执行的控件改动")
    result = _replace_spans(payload, spans)
    common(result)
    return result


def page_properties(tail, *, ident=None, name=None, width=None, height=None):
    """改写窗口属性区的编号、名称与尺寸，其余属性原样保留。"""
    settings = WindowSettings.parse(tail)
    if settings.to_bytes() != tail or len(settings.properties) != 21:
        raise ValueError("窗口属性区形态不受支持")
    plan = ((0, ident, 3), (1, name, 8), (6, width, 3), (7, height, 3))
    for index, value, want_type in plan:
        if value is None:
            continue
        if settings.properties[index].vt != want_type:
            raise ValueError("窗口属性第 %d 项类型不符" % index)
        if index in (6, 7) and (type(value) is not int or not 1 <= value <= 16384):
            raise ValueError("窗口尺寸超出允许范围")
        settings.properties[index].value = value
    return settings.to_bytes()


# ---------------------------------------------------------------- 变量表

class VariableRecords(list):
    """变量行列表，附带原文档头，用于整体回写时保持头部不变。"""

    def __init__(self, values=(), document_header=struct.pack("<f", 12.0)):
        super().__init__(values)
        self.document_header = document_header


GROUP_SAVE_OFFSETS = {"save_space": 52, "save_flag": 20, "save_space_on": 48, "save_period": 8}
POINTER_FLAG_OFFSET = 24
ALARM_RECORD = struct.Struct("<IIII f I f I f I")


def _alarm_group_level(packed, trailer):
    if trailer == 1:
        return packed >> 16, packed & 0xffff
    if packed <= 255 and trailer <= 100:
        # Read records written by earlier Studio versions.
        return packed, trailer
    raise ValueError("报警分组与级别布局不支持")


def _variable_extension(cursor, kind, prefix, group_strings, alarm_size, alarm_tail, count):
    member_count = cursor.u32()
    if member_count > count:
        raise ValueError("组向量长度非法")
    by_name = kind == 0xFFFFFFFF and group_strings and member_count > 0
    members = ([_read_text(cursor) for _ in range(member_count)] if by_name else
               [cursor.u32() for _ in range(member_count)])
    members_end = cursor.pos
    alarm_on = cursor.u32()
    if alarm_on not in (0, 1):
        raise ValueError("报警开关取值非法")
    alarms = []
    if alarm_on:
        length = cursor.u32()
        if length > (len(cursor.buf) - cursor.pos) // (alarm_size + 1):
            raise ValueError("报警条数超出字节量")
        for _ in range(length):
            fixed = cursor.take(alarm_size)
            label = _read_text(cursor)
            cursor.take(alarm_tail)
            alarms.append((fixed, label))
    alarms_end = cursor.pos
    target_count = cursor.u32()
    if target_count > len(cursor.buf) // 4:
        raise ValueError("指针向量长度非法")
    pointer = kind != 0xFFFFFFFF and u32(prefix, POINTER_FLAG_OFFSET) == 1
    if pointer:
        targets = [_read_text(cursor) for _ in range(target_count)]
    else:
        targets = [cursor.u32() for _ in range(target_count)]
    index = _read_text(cursor)
    return members, by_name, members_end, alarms, alarms_end, pointer, index, targets


def variable_extension(row):
    """Locate verified subrecords and keep unedited extension bytes in place."""
    cursor = _Cursor(row["extension"])
    alarm_size, alarm_tail = row.get("alarm_layout", (40, 0))
    parts = _variable_extension(cursor, row["kind"], row["prefix"], row.get("member_names", False),
                               alarm_size, alarm_tail, len(cursor.buf) // 4)
    if cursor.pos != len(cursor.buf):
        raise ValueError("变量扩展段边界不符")
    return parts


def variable_properties(row):
    """Project fields supported by the inspected ObjData layout."""
    _, _, _, alarm_records, _, pointer, index, targets = variable_extension(row)
    values = {}
    if row["kind"] == 0xFFFFFFFF:
        return values
    if pointer or (u32(row["prefix"], POINTER_FLAG_OFFSET) == 0 and not index and not targets):
        values["pointer"] = {"index": index, "targets": targets} if pointer else None
    if row["kind"] in (1, 2) and row.get("alarm_layout", (40, 0)) == (40, 0):
        alarms = []
        for raw, label in alarm_records:
            packed, enabled, kind, value_ref, value, trigger_ref, trigger, release_ref, release, trailer = ALARM_RECORD.unpack(raw)
            try:
                group, level = _alarm_group_level(packed, trailer)
            except ValueError:
                break
            if ((value_ref, trigger_ref, release_ref) != (0xFFFFFFFF,) * 3 or group > 255 or level > 100
                    or enabled not in (0, 1) or kind > 17
                    or not all(map(math.isfinite, (value, trigger, release)))):
                break
            alarms.append(dict(type=kind, group=group, enabled=bool(enabled), level=level,
                               value=value, trigger=trigger, release=release, text=label))
        else:
            values["alarms"] = alarms
    return values


def set_variable_properties(row, changes):
    if not changes:
        return
    known = variable_properties(row)
    if changes.keys() - known.keys():
        raise ValueError("变量 %s 的现有指针或报警布局不支持修改" % row["name"])
    _, _, members_end, old_alarms, alarms_end, _, _, _ = variable_extension(row)
    ext = row["extension"]
    alarm_bytes = ext[members_end:alarms_end]
    pointer_bytes = ext[alarms_end:]
    if changes.get("pointer", known.get("pointer")) is not None and changes.get("alarms", old_alarms):
        raise ValueError("指针和报警不能同时设置：" + row["name"])
    if "alarms" in changes:
        rules = changes["alarms"]
        alarm_bytes = struct.pack("<II", 1, len(rules)) + b"".join(
            ALARM_RECORD.pack((a["group"] << 16) | a["level"], a["enabled"], a["type"], 0xFFFFFFFF, a["value"],
                              0xFFFFFFFF, a["trigger"], 0xFFFFFFFF, a["release"], 1) + text(a["text"])
            for a in rules) if rules else bytes(4)
    if "pointer" in changes:
        pointer = changes["pointer"]
        prefix = bytearray(row["prefix"])
        struct.pack_into("<I", prefix, POINTER_FLAG_OFFSET, int(pointer is not None))
        row["prefix"] = bytes(prefix)
        targets = pointer["targets"] if pointer else []
        pointer_bytes = struct.pack("<I", len(targets)) + b"".join(map(text, targets)) + text(pointer["index"] if pointer else "")
    row["extension"] = ext[:members_end] + alarm_bytes + pointer_bytes


# 组向量成员的两种形态 × 报警体的两种实测长度
_TABLE_VARIANTS = (
    (False, 40, 0),
    (False, 52, 4),
    (True, 40, 0),
    (True, 52, 4),
)


def _parse_table(blob, group_strings, alarm_size, alarm_tail):
    """按给定布局解析整张变量表；任何不自洽都抛错，由上层换布局重试。"""
    if len(blob) < 12 or u32(blob, 4) != len(blob) - 8:
        raise ValueError("变量文档长度字段与实体不符")
    count = u32(blob, 8)
    if count > len(blob) // 100:
        raise ValueError("变量条数与字节量不符")

    cursor = _Cursor(blob, 12)
    rows = []
    for _ in range(count):
        name = _read_text(cursor)
        note = _read_text(cursor)
        unit = _read_text(cursor)
        record_start = cursor.pos
        kind = cursor.u32()
        if kind not in (1, 2, 3, 0xFFFFFFFF):
            raise ValueError("未支持的变量类型：%d" % kind)
        mid = _Cursor(blob, record_start + 36)
        _read_text(mid)
        initial_at = mid.pos + 28
        initial_cur = _Cursor(blob, initial_at)
        initial = _read_text(initial_cur)
        if initial_cur.pos + 24 > len(blob):
            raise ValueError("变量标识段被截断")
        native_id = u32(blob, initial_cur.pos + 12)
        prefix = blob[record_start:initial_cur.pos + 24]
        cursor.pos = initial_cur.pos + 24
        extension_start = cursor.pos

        _, by_name, _, alarms, _, _, _, _ = _variable_extension(
            cursor, kind, prefix, group_strings, alarm_size, alarm_tail, count)
        rows.append({
            "id": native_id,
            "name": name,
            "note": note,
            "unit": unit,
            "kind": kind,
            "initial": initial,
            "prefix": prefix,
            "extension": blob[extension_start:cursor.pos],
            **({"member_names": True} if by_name else {}),
            **({"alarm_layout": (alarm_size, alarm_tail)} if alarms and alarm_size != 40 else {}),
        })

    if cursor.pos != len(blob):
        raise ValueError("变量记录未恰好覆盖整个文档")
    if len({r["name"] for r in rows}) != count:
        raise ValueError("变量名重复")
    if len({r["id"] for r in rows}) != count:
        raise ValueError("变量原生 ID 重复")
    return VariableRecords(rows, blob[:4])


def variables(blob):
    """解析变量表：逐一尝试受支持布局，必须得到唯一且完整的结果。

    不做"挑第一个能跑的"这种宽松回退——多种布局同时成立说明判定依据不足，
    此时宁可报错，也不把可能错位的解析结果交给上层去写回。
    """
    accepted = []
    failures = []
    for group_strings, alarm_size, alarm_tail in _TABLE_VARIANTS:
        try:
            rows = _parse_table(blob, group_strings, alarm_size, alarm_tail)
        except (ValueError, UnicodeError, struct.error, IndexError) as exc:
            failures.append(str(exc))
            continue
        if not any(rows == seen for seen in accepted):
            accepted.append(rows)
    if len(accepted) == 1:
        return accepted[0]
    if not accepted:
        detail = "；".join(dict.fromkeys(failures))
        raise ValueError("变量表布局不受支持：" + detail)
    raise ValueError("变量表存在多种可用布局，无法安全判定")


def pack_variables(rows):
    """把变量行重新编码成整张变量表，并用同一解析器回读确认。"""
    body = bytearray()
    for index, row in enumerate(rows):
        prefix = row["prefix"]
        _, mid = string(prefix, 36)
        _, stop = string(prefix, mid + 28)
        rebuilt = bytearray(prefix[:mid + 28] + text(row["initial"]) + prefix[stop:])
        native_id = row.get("id", index)
        if type(native_id) is not int or not 0 <= native_id <= 0xFFFFFFFF:
            raise ValueError("变量原生 ID 超出 32 位无符号范围")
        _, id_at = string(rebuilt, mid + 28)
        struct.pack_into("<I", rebuilt, id_at + 12, native_id)
        body += text(row["name"]) + text(row["note"]) + text(row["unit"])
        body += bytes(rebuilt) + row["extension"]

    header = getattr(rows, "document_header", struct.pack("<f", 12.0))
    result = header + struct.pack("<II", len(body) + 4, len(rows)) + bytes(body)
    variables(result)
    return result
