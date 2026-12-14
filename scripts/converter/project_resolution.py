"""Read project dimensions and window blobs from a native export."""
import json
from pathlib import Path


def _rows(export_dir):
    idx = Path(export_dir) / "index.json"
    return json.loads(idx.read_text(encoding="utf-8"))["rows"]


def read_resolution(export_dir):
    """从 inspect 导出目录读分辨率 → (w, h, tpc_text, [(窗口名, blob)...])。

    必须读 ACE 导出的 blob（真值），不能扫 MCP 明文：ACE 变长写回后页内会残留
    旧 blob 片段，明文搜索可能命中已释放的脏数据。
    """
    export_dir = Path(export_dir)
    tpc_text = None
    wnds = []
    for r in _rows(export_dir):
        if r.get("table") == "System" and r.get("strName") == "TPCInfo":
            f = (r.get("lbContext") or {}).get("file")
            if f:
                raw = (export_dir / f).read_bytes()
                tpc_text = raw[8:].decode("utf-16-le", errors="replace").rstrip("\x00")
        if r.get("table") == "WndUser":
            f = (r.get("lbObjects") or {}).get("file")
            if f:
                wnds.append((r.get("strName"), (export_dir / f).read_bytes()))
    if tpc_text is None:
        raise RuntimeError("导出目录缺少 System/TPCInfo 行：%s" % export_dir)
    parts = tpc_text.split(":")
    try:
        w, h = int(parts[1]), int(parts[2])
    except (IndexError, ValueError) as e:
        raise RuntimeError("TPCInfo 文本无法解析宽高：%r" % tpc_text) from e
    return w, h, tpc_text, wnds
