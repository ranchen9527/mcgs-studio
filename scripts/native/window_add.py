"""Native 3.3.6 first and ordinary window records, independent of business windows."""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mcs_window_archive as WA  # noqa: E402
import mcgs_native_zip as NZ  # noqa: E402
from window_props_patch import patch_props  # noqa: E402

NO_PUBLIC = 0xFFFFFFFF
DEFAULT_BG = 0xC0C0C0          # MCGS 新建页面默认背景（0x00C0C0C0 → COLORREF）
DEFAULT_SIZE = (800, 480)


def unwrap(raw: bytes) -> bytes:
    """去掉 MCGSZIPE 封装（没有封装就原样返回）。"""
    try:
        u = NZ.unpack(raw)
        return u[0] if isinstance(u, tuple) else u
    except Exception:
        return raw


def wrap(plain: bytes, like_raw: bytes) -> bytes:
    """按母版是否带 MCGSZIPE 封装决定是否回封装。"""
    return NZ.pack(plain) if bytes(like_raw[:8]) == NZ.MARKER else plain


def make_window_blob(template_plain: bytes, *, name: str, size=DEFAULT_SIZE,
                     bg: int = DEFAULT_BG, new_id: int,
                     child: bool = False, child_mode: int = 1,
                     ref_public=None) -> bytes:
    """按 MCGS 契约构造一个空窗口的 lbObjects（plain，未封 MCGSZIPE）。

    template_plain: 任一现有窗口的 lbObjects 原文（解封装后）
    new_id:        新窗口的 WndUser.iID
    ref_public:    None = 不引用公共窗口（写 0xFFFFFFFF）；int = 引用该窗口 ID
                   （2026-11-23 设计要求：AI 规划成「引用 XX 窗口」时，XX 即公共窗口）
    """
    ar = WA.WindowArchive.parse(template_plain)
    ar.controls = []                      # 空窗口：不带任何控件
    st = ar.settings()
    if len(st.properties) != 21:
        raise WA.FormatError("母版窗口页属性不是 21 项（%d），拒绝作为模板" % len(st.properties))
    st.properties[0].value = int(new_id)   # properties[0] = 窗口 ID
    st.properties[1].value = str(name)     # properties[1] = 窗口名称
    ar.trailer = st.to_bytes()
    blob = ar.to_bytes()
    # 尺寸/背景/子窗口标志/公共引用（ref_public=None → 0xFFFFFFFF 不引用）
    blob = patch_props(blob, name=str(name), size=list(size), bg=int(bg),
                       child=bool(child), child_mode=int(child_mode),
                       ref_public_id=(None if ref_public is None else int(ref_public)))
    return blob


def window_records(windows, resolution, existing=None):
    """Allocate the whole batch before resolving forward public-window references."""
    from window_props_patch import encode_bg

    ids = dict(existing or {})
    start = max(ids.values(), default=0) + 1
    for ident, win in enumerate(windows, start):
        name = win["name"]
        if not name or name in ids:
            raise ValueError(f"窗口名称为空或重复：{name}")
        ids[name] = ident

    templates = {}
    for win in windows:
        name = win["name"]
        ident = ids[name]
        ref = win.get("refWindow", win.get("refPublic"))
        if isinstance(ref, dict):
            ref = ref.get("name")
        if ref and ref not in ids:
            raise ValueError(f"公共窗口不存在：{name} → {ref}")
        first = ident == 1
        if first not in templates:
            templates[first] = default_record(first=first)
        bg, mode = win.get("bg"), win.get("childMode")
        raw = make_window_blob(templates[first], name=name, new_id=ident,
                               size=win.get("size") or resolution,
                               bg=DEFAULT_BG if bg is None else encode_bg(bg),
                               child=bool(win.get("child")), child_mode=1 if mode is None else mode,
                               ref_public=ids.get(ref))
        verify_window(raw, ident, name)
        yield ident, name, str(win.get("note", DEFAULT_NOTE) or ""), raw


def build_insert_manifest(input_sha256: str, entries) -> dict:
    """entries: [{key, strName, strNote, blob_file, blob_sha256}]
    生成 `window_transaction.ps1` 需要的清单结构。"""
    ops = []
    for e in entries:
        ops.append({
            "action": "insert",
            "table": "WndUser",
            "key_column": "iID",
            "key": int(e["key"]),
            "values": {
                "iID": int(e["key"]),
                "strName": str(e["strName"]),
                "strNote": str(e.get("strNote") or ""),
                "lbObjects": {"blob": e["blob_file"], "sha256": e["blob_sha256"]},
                "iDeleteFlag": 0,
                "iCompileFlag": 0,
            },
        })
    return {"input_sha256": input_sha256, "operations": ops}


DEFAULT_NOTE = "自定义窗口，运行时可见"


def default_record(first=False):
    """Native blank records, checked against independent numbered windows."""
    import hashlib
    path = Path(__file__).resolve().parents[2] / "assets/defaults/window_records_336.json"
    record = json.loads(path.read_text(encoding="utf8"))["first" if first else "ordinary"]
    raw = bytes.fromhex(record["hex"])
    if hashlib.sha256(raw).hexdigest() != record["sha256"]:
        raise ValueError("Invalid blank window record")
    return raw


def verify_window(raw, ident, name):
    from window_props_patch import read_props
    plain = unwrap(raw)
    props = read_props(plain)
    if (props["id"] != ident or props["name"] != name or props["controls"]
            or ident < 1 or min(props["size"]) < 1):
        raise ValueError(f"新增窗口身份、内容或尺寸不符：{ident}/{name}")
    if WA.WindowArchive.parse(plain).to_bytes() != plain:
        raise ValueError("Window round-trip mismatch")
    return props


if __name__ == "__main__":
    # Validate all insert payloads in one process before opening the transaction.
    import hashlib
    manifest = Path(sys.argv[1]).resolve()
    data = manifest.read_bytes()
    if hashlib.sha256(data).hexdigest() != sys.argv[2].lower():
        raise ValueError("Window manifest changed")
    names = set()
    for op in json.loads(data.decode("utf-8-sig"))["operations"]:
        v = op["values"]
        path = (manifest.parent / v["lbObjects"]["blob"]).resolve()
        if not path.is_relative_to(manifest.parent):
            raise ValueError("Window path escaped")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != v["lbObjects"]["sha256"].lower():
            raise ValueError("Window payload changed")
        verify_window(raw, v["iID"], v["strName"])
        name = v["strName"].casefold()
        if name in names:
            raise ValueError("Duplicate window name")
        names.add(name)
