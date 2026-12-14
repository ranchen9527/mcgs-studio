"""Verify COLORREF window backgrounds against independent RGB expectations."""
from pathlib import Path
import json,sys,importlib.util
S=Path(__file__).resolve().parents[1];sys.path.insert(0,str(S/'scripts/native'))
from window_props_patch import encode_bg,patch_props,read_props
from window_add import default_record
raw=default_record(first=True)
spec=importlib.util.spec_from_file_location('background_field_reader',S/'scripts/pipeline/ctrl_fields.py');reader=importlib.util.module_from_spec(spec);spec.loader.exec_module(reader)
colors=[([255,0,0],0x0000ff),([0,255,0],0x00ff00),([0,0,255],0xff0000),([18,52,86],0x563412),([192,192,192],0xc0c0c0)]
for rgb,native in colors:
    assert encode_bg(rgb)==native
    changed=patch_props(raw,bg=native)
    assert read_props(changed)['bg']==native
    assert reader.parse_window(changed)['bg']==rgb
assert encode_bg('#ff0000')==0xff and encode_bg('(0,0,255)')==0xff0000
print(json.dumps(dict(ok=True,colors=len(colors),native_colorref_and_import_match=True)))
