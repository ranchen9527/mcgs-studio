"""空白骨架字段模块（2026-11-21 设计要求：骨架字段一次提取、用时不重新解析）。

模板取自 McgsPro 3.3.6 空工程的原生字段。

尺寸通过窗口属性结构读写，数据库提交由转换器负责。"""
from window_props_patch import patch_props, read_props
from window_add import unwrap, wrap

SKELETON_WIN_IDS = {"窗口0": 1}          # 工程JSON窗口名 → 骨架 WndUser iID
SKELETON_DEFAULT_W = 800
SKELETON_DEFAULT_H = 480

# ---- TPCInfo 文本模板（8 字节签名 + UTF-16LE 文本，文本含机型描述与宽高）----
TPCINFO_SIGN = bytes.fromhex("765 1d64e8b57f753".replace(" ", ""))  # 76 51 d6 4e 8b 57 f7 53
TPCINFO_TEXT_TMPL = "({w}x{h}):{w}:{h}:0:20:20:::简体中文:linux:1:0:0:0:10:16777471:255:1:0\x00"


def build_tpcinfo(w: int, h: int) -> bytes:
    """按分辨率生成 TPCInfo lbContext（8 字节签名 + UTF-16LE 文本）。"""
    txt = TPCINFO_TEXT_TMPL.format(w=w, h=h)
    return TPCINFO_SIGN + txt.encode("utf-16-le")


def parse_tpcinfo(data: bytes):
    """解析 TPCInfo → (签名, 文本, 宽, 高)。"""
    sign = data[:8]
    txt = data[8:].decode("utf-16-le", errors="replace").rstrip("\x00")
    w = h = None
    try:
        head = txt.split(":", 2)          # '(800x480)', '800', '480:0:...'
        w = int(head[1]); h = int(head[2].split(":")[0])
    except Exception:
        pass
    return sign, txt, w, h


def resize_tpcinfo(raw, width, height):
    parts = raw.decode("utf-16-le").rstrip("\0").split(":")
    if len(parts) < 4 or not parts[0].startswith("其他型号(") or min(width, height) <= 0:
        raise ValueError("只可适配其他型号的空白工程")
    parts[:3] = [f"其他型号({width}x{height})", str(width), str(height)]
    return (":".join(parts) + "\0").encode("utf-16-le")


def apply_resolution(tpcinfo, wndobj, w, h):
    raw = patch_props(unwrap(wndobj), size=[w, h])
    return resize_tpcinfo(tpcinfo, w, h), wrap(raw, wndobj)


def read_current_resolution(tpcinfo: bytes, wndobj: bytes):
    """读骨架当前分辨率 → (w, h)（TPCInfo 文本优先，窗口 blob 兜底）。"""
    _, _, w, h = parse_tpcinfo(tpcinfo)
    if w and h:
        return w, h
    return tuple(read_props(unwrap(wndobj))["size"])
