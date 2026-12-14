"""Check native input and combo color writes against the editor's reader."""

from pathlib import Path
import struct
import sys

SKILL = Path(__file__).resolve().parents[2]
for directory in ("scripts", "scripts/native", "scripts/converter"):
    sys.path.insert(0, str(SKILL / directory))

from control_patch import edit
from mcs_window_archive import ControlRecord, write_count
from sync_properties import control_properties
from 原生界面样式 import CommonEnvelope


def template(name, kind):
    payload = (SKILL / "assets/defaults/templates336" / f"{name}.bin").read_bytes()
    return ControlRecord(kind, payload, write_count(len(payload)), 0)


def input_colors():
    record = edit(template("输入框", 0x5025), {"fill": 0xffffff, "text_color": 0x123456, "border": 1})
    envelope = CommonEnvelope.parse(record)
    # Real MCPs can retain a stale COLORREF in the common brush.
    prefix = bytearray(envelope.prefix)
    struct.pack_into("<I", prefix, envelope.brush_offset + 6, 0xc0c0c0)
    envelope.prefix = bytes(prefix)
    props = control_properties("输入框", envelope)
    assert (props["fill"], props["color"], props["borderType"]) == ([255, 255, 255], [18, 52, 86], 1)
    cleared = edit(envelope.to_record(), {"fill": None, "border": 0})
    props = control_properties("输入框", CommonEnvelope.parse(cleared))
    assert props["fill"] is None and props["borderType"] == 0


def combo_colors():
    record = edit(template("组合框", 0x503c), {"appearance": {"text": 0x123456, "bg": None, "even": 0xabcdef}})
    props = control_properties("组合框", CommonEnvelope.parse(record))
    assert (props["textColor"], props["oddBg"], props["evenBg"]) == ([18, 52, 86], None, [171, 205, 239])


if __name__ == "__main__":
    input_colors()
    combo_colors()
    print("输入框和组合框原生颜色回归通过")
