"""Check native first, ordinary and variable-length window records."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native"))
from window_add import default_record, make_window_blob, verify_window
from mcgs_skeleton_336 import apply_resolution, build_tpcinfo, parse_tpcinfo
from mcs_window_archive import WindowArchive

for first, tail in [(True, 101), (False, 62)]:
    for size in [(480, 272), (800, 480), (1024, 600), (1024, 768), (1920, 1080)]:
        for name in ["窗口1", "窗口10", "A00_中文主界面"]:
            raw = make_window_blob(default_record(first), name=name, new_id=7, size=size)
            props = verify_window(raw, 7, name)
            assert props["size"] == list(size) and props["refPublicId"] is None
            assert len(WindowArchive.parse(raw).settings().event_tail) == tail
            tpc, changed = apply_resolution(build_tpcinfo(*size), raw, 1024, 768)
            assert parse_tpcinfo(tpc)[2:] == (1024, 768)
            assert verify_window(changed, 7, name)["size"] == [1024, 768]
            assert apply_resolution(tpc, changed, *size)[1] == raw
print("30 window record round trips passed")
