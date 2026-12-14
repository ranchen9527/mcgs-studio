"""Regression for single-axis Studio edits and legacy scalar native patches."""
from pathlib import Path
import sys

SKILL = Path(__file__).resolve().parents[2]
for directory in ("scripts", "scripts/native", "scripts/converter"):
    sys.path.insert(0, str(SKILL / directory))

from convert import build_edits
from control_patch import edit
from mcs_input_text import InputMetadata, InputRecord, LabelRecord
from mcs_window_archive import ControlRecord, write_count
from sync_properties import control_properties, source_value
from 原生界面样式 import CommonEnvelope


def check(kind, record):
    def read(rec):
        env = CommonEnvelope.parse(rec)
        props = control_properties(kind, env)
        if kind == "标准按钮":
            return [props["buttonAppearance"][side] for side in ("up", "down")]
        if kind == "标签":
            label = LabelRecord.parse(env.project_without_animations())
            assert label.style == label.appearance_prefix[1]
        if kind == "输入框":
            item = InputRecord.parse(env.project_without_animations())
            md = InputMetadata.parse(item.common.metadata, item.appearance)
            assert md.properties.value[:4] == item.appearance[:4]
        return [props["alignment"]]

    def axes(rec):
        return [[state["align"], state["valign"]] for state in read(rec)]

    button = kind == "标准按钮"
    if button:
        record = edit(record, {"same_attr": 0})
    else:
        assert axes(edit(record, {"align": 2})) == [[2, 2]]
        assert source_value({"kind": kind, "align": 2}, "alignment",
                            {"align": 1, "valign": 0}) == {"align": 2, "valign": 0}
    cases = 0
    for h in range(3):
        for v in range(3):
            before = dict(align=h, valign=v)
            pair = {"align": [h, v]}
            initial = edit(record, {"up": pair, "down": pair} if button else pair)
            for x, y in (((h+1)%3, v), (h, (v+1)%3), ((h+1)%3, (v+1)%3)):
                after = dict(align=x, valign=y)
                delta = build_edits(after, before, [], "test", kind)
                actual = axes(edit(initial, delta))
                assert actual == [[x, y]] * (2 if button else 1), (kind, before, delta, actual)
                if button:
                    for side in ("up", "down"):
                        delta = build_edits({"up":before, "down":before, side:after},
                                            {"up":before, "down":before}, [], "test", kind)
                        expected = [[h,v], [h,v]]
                        expected[int(side == "down")] = [x,y]
                        assert axes(edit(initial, delta)) == expected
                cases += 3 if button else 1
    return cases


if __name__ == "__main__":
    for name, code in (("标签",0x5008), ("输入框",0x5025), ("标准按钮",0x5027)):
        payload = (SKILL / "assets/defaults/templates336" / f"{name}.bin").read_bytes()
        print(name, check(name, ControlRecord(code, payload, write_count(len(payload)), 0)))
