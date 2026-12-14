"""AlarmScrollBar（报警条 0x503D）样式编辑器 — 仅已证实字段。

实测报警条原生记录（1 窗 10 条，10 种配置，流长 160/166/197/209/219）。

已证实：
  - 属性流边界：`ui#报警条` → `]` + u32 长度 → 属性流，恰好到 payload 末尾（10/10）。
  - 固定头 27 字节：version(double 3.32) / invalid(-1.0) / row_metric(u32) /
    background(RGB@20) / reserved(1) / secondary(RGB@24)。
  - 两个颜色位置**与流长无关**（5 种流长样本一致）；
    成对样本（控件0↔2、4↔6、16↔7、17↔8、21↔3）同色验证通过。
  - 中间是变长段（可选属性），尾部 60 字节固定但字段位置随流长漂移 → 一律 opaque。
  - 100–118 一带为运行时指针，任何写入必须保持原样。

不做：变长段内的字段（行高数值/开关/尾部颜色）需要更多差分样本，暂只读不写。
"""
from __future__ import annotations
import struct

INVALID = struct.pack("<d", -1.0)


def split_stream(payload: bytes) -> tuple[int, int]:
    """返回属性流在 payload 里的 (起点, 长度)。"""
    from mcs_plugin_controls import PluginControl
    from mcs_window_archive import ControlRecord, write_count
    plugin = PluginControl.parse(ControlRecord(0x503D, payload, write_count(len(payload)), 0))
    plugin.checked_core('alarm_bar')
    return plugin.core_offset, len(plugin.core)


class AlarmScrollBarStyle:
    """读写已实证颜色、填充及边线开关、字号；未知字段原样保留。"""

    HEAD = 27
    TAIL = 60

    def __init__(self, stream: bytes):
        if len(stream) < self.HEAD + self.TAIL:
            raise ValueError("报警条属性流过短：%d" % len(stream))
        if stream[8:16] != INVALID:
            raise ValueError("未证实的报警条核心（invalid 标记不符）")
        self.data = bytearray(stream)
        from intrinsic_properties import alarm_layout
        layout=alarm_layout(stream)
        shift=layout['binding_length']
        border_at=layout['visibility_start']-4
        if struct.unpack_from('<I',stream,115+shift)[0]!=4:
            raise ValueError('报警条填充属性向量与参考样本不符')
        self.fields = {
            "version": (0, 8),
            "invalid": (8, 8),
            "row_metric": (16, 4),
            "fill_color": (20, 3),      # 填充颜色
            "fill_switch": (119+shift, 4),  # 属性向量第0项；原厂10个样本含对象名变长对照。
            "reserved": (23, 1),
            "text_color": (24, 3),      # 字符颜色
            "font_height": (59+shift, 4),     # 字号（lfHeight，负值）
            "border_color": (border_at, 3),   # 边线颜色
            "border_alpha": (border_at+3, 1),   # 边线开关（0=无 / 255=有）
        }
        # 兼容旧命名
        self._alias = {"fill": "fill_color", "text": "text_color",
                       "border": "border_color",
                       "background": "fill_color", "secondary": "text_color"}
        self.opaque_mid = (self.HEAD, len(stream) - self.TAIL)

    # ---------- 读 ----------
    def value(self, name: str) -> int:
        p, n = self.fields[name]
        return int.from_bytes(self.data[p:p + n], "little",
                              signed=(name == "font_height"))

    def color(self, name: str) -> tuple[int, int, int]:
        name = self._alias.get(name, name)
        p, n = self.fields[name]
        r, g, b = self.data[p:p + 3]
        return r, g, b

    def font_px(self) -> float | None:
        """字号换算成像素（lfHeight 负值 × 0.75）；非负值说明该版本布局不同，返回 None。"""
        lf = self.value("font_height")
        if lf >= 0 or lf < -96:
            return None
        return round(-lf * 0.75, 1)

    @property
    def has_variable_section(self) -> bool:
        """是否带可选段（流长超过基础 160）。"""
        return len(self.data) > 160

    @property
    def version(self) -> float:
        return struct.unpack("<d", self.data[0:8])[0]

    # ---------- 写 ----------
    def set_color(self, name: str, rgb) -> None:
        name = self._alias.get(name, name)
        if name not in ("fill_color", "text_color", "border_color"):
            raise ValueError("只支持 fill / text / border")
        r, g, b = [int(v) for v in rgb]
        if not all(0 <= v <= 255 for v in (r, g, b)):
            raise ValueError("颜色分量越界")
        p, _ = self.fields[name]
        self.data[p:p + 3] = bytes((r, g, b))

    def set_border_visible(self, on: bool) -> None:
        p, _ = self.fields["border_alpha"]
        self.data[p:p + 1] = b"\xff" if on else b"\x00"

    def set_fill_visible(self, on: bool) -> None:
        p,_=self.fields['fill_switch']
        struct.pack_into('<I',self.data,p,int(bool(on)))

    def set_font_height(self, lf: int) -> None:
        """写入字号（lfHeight 负值，-6..-96 对应 8..128px）。"""
        lf = int(lf)
        if not (-96 <= lf <= -6):
            raise ValueError("字号 lfHeight 需在 -96..-6（8..128px）")
        p, _ = self.fields["font_height"]
        self.data[p:p + 4] = int(lf).to_bytes(4, "little", signed=True)

    def to_bytes(self) -> bytes:
        return bytes(self.data)
