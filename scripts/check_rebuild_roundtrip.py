"""Regression for JSON-native common preservation and explicit-empty merge semantics."""
from pathlib import Path
import json,sys,copy
S=Path(__file__).resolve().parent.parent
sys.path[:0]=[str(S/'scripts/native'),str(S/'scripts'),str(S/'scripts/converter')]
from label_create import build_control,build_label
from common_properties import read_common,apply_common
from control_patch import edit
from click_actions import click_dispatch_enabled
from convert_create import merge_src_with_baseline

samples = [
    build_label("Example", caption="Label"),
    build_control("0x5004", "Rectangle"),
    build_control("0x5027", "Button"),
]
for record in samples:
    common = read_common(record)
    assert apply_common(record,common).payload == record.payload
    assert edit(record,{"native_common":common}).payload == record.payload
    if record.type_id != 0x5027:
        try:
            apply_common(record,{"penColor":[1,2,3]})
        except ValueError:
            pass
        else:
            raise AssertionError("非标准按钮不得写公共颜色副本")
for record in samples[:2]:
    saved = read_common(record)
    saved["flags"] |= 2
    off = edit(record,{"click_actions":None,"native_common":saved})
    assert not click_dispatch_enabled(off)
    saved["flags"] &= ~2
    empty = edit(off,{"click_actions":[],"native_common":saved})
    assert click_dispatch_enabled(empty)
source={'kind':'动画显示','fill':None,'border':None,'text':'','states':[{'text':''},{'text':None}]}
baseline={'color':{'fill':[255,0,0],'border':[0,0,0]},'text':'旧内容','multistate':{'texts':['旧态0','旧态1']}}
original=copy.deepcopy(source);merged=merge_src_with_baseline(source,baseline)
assert merged['fill'] is None and 'border' not in merged and merged['text']==''
assert 'borderWidth' not in merge_src_with_baseline({'kind':'动画按钮'},dict(baseline,border_width=3))
assert merged['states']==source['states'] and source==original
inherited=merge_src_with_baseline({'kind':'矩形'},baseline)
assert inherited['fill']==[255,0,0]
print(json.dumps(dict(ok=True,common_samples=len(samples),stale_flags_cases=len(samples[:2]),explicit_empty_preserved=True,source_not_mutated=True),ensure_ascii=False))
