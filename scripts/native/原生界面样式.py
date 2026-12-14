"""Fail-closed native UI codec additions for the frozen 2026-10-21 project.

CDraw common fields, original animation byte slices, CEventDispatch, and the
two-state native CDrawMulBtn/CDrawMulDis image/text children are preserved.
This module never opens a database or executes vendor code.
"""
from __future__ import annotations
from dataclasses import dataclass
import copy
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

HERE=Path(__file__).resolve().parent
from mcs_window_archive import Reader, ControlRecord, WindowArchive, FormatError, write_count, write_cstring
from mcs_button_control import CString, ByteArray, Array, _font, _picture
from mcs_input_text import LabelRecord, InputRecord

def sha(raw):return hashlib.sha256(raw).hexdigest()


SYMBOL_DIRECTIONS = {0x5013: ("down", "left", "up", "right"), 0x501b: ("up", "right", "down", "left")}


def symbol_fields(envelope):
    kind = envelope.record.type_id
    directions = SYMBOL_DIRECTIONS[kind]
    if kind == 0x5013:
        percent, direction = struct.unpack("<II", envelope.content)
        if percent > 100 or direction >= len(directions):
            raise ValueError("未识别的三角形顶点或方向")
        return {"direction": directions[direction], "tipPercent": percent}
    direction, = struct.unpack("<I", envelope.content)
    if direction >= len(directions):
        raise ValueError("未识别的箭头方向")
    return {"direction": directions[direction]}


def edit_symbol(envelope, changes):
    kind = envelope.record.type_id
    values = {**symbol_fields(envelope), **changes}
    direction = SYMBOL_DIRECTIONS[kind].index(values["direction"])
    if kind == 0x5013:
        percent = values["tipPercent"]
        if type(percent) is not int or not 0 <= percent <= 100:
            raise ValueError("三角形顶点位置须为 0 到 100 的整数")
        envelope.content = struct.pack("<II", percent, direction)
    else:
        if "tipPercent" in changes:
            raise ValueError("箭头的顶点位置由原生外形决定")
        envelope.content = struct.pack("<I", direction)

def animation(r):
    start=r.pos
    if r.u16()!=0xffff:raise FormatError('Animation class reference is not in this frozen schema')
    schema=r.u16();n=r.u16();name=r.take(n).decode('ascii')
    if schema!=0:raise FormatError('Unknown animation schema')
    value=r.take(4);expression=CString.parse(r)
    detail=dict(class_name=name,expression=expression.value,initial_float_bits=value.hex())
    if name=='CAniOutput':
        detail.update(off_text=r.cstring()[0],on_text=r.cstring()[0],fields=[r.u32() for _ in range(4)])
    elif name in ('CAniBrush','CAniTextColor','CAniPen'):
        n=r.count()
        if n>10000:raise FormatError('Animation ranges exceed bounds')
        detail['thresholds']=[r.unpack('<f') for _ in range(n)]
        n=r.count();detail['colors']=[r.u32() for _ in range(n)]
    elif name=='CAniVisible':detail['mode']=r.u32()
    elif name=='CAniHMove':
        # 水平移动：与 CAniVMove 同源（2 int + 2 float，16 字节原样保留）
        detail['hmove_bits']=r.take(16).hex()
    elif name=='CAniBlink':
        # Native Serialize 0x4883a0: members 0x40..0x50, five DWORDs.
        detail['blink_words']=[r.u32() for _ in range(5)]
    elif name=='CAniVMove':
        # Native CAniVMove Serialize 0x48c2b0: two ints and two floats.
        detail['movement_words']=[r.u32(),r.u32()]
        detail['movement_float_bits']=r.take(8).hex()
    elif name=='CAniSize':
        # Native 0x48b060: DWORD,float,DWORD,float,DWORD,DWORD.
        # All six source fields stay byte-exact; no scale semantics guessed.
        detail['size_fields_raw']=r.take(24).hex()
    elif name=='CAniInput':
        # Native Serialize old/new bodies 0x48dc40/0x48dde0. CString
        # members 0x34/0x3c/0x44; preserve all original animation bytes.
        begin=r.pos
        try:
            flags=r.u32()
            if flags&~7:raise FormatError('Unknown input-animation flags')
            kind=r.u32();expressions=[r.cstring()[0] for _ in range(3)]
            maximum=r.cstring()[0] if flags&4 else r.take(4).hex()
            minimum=r.cstring()[0] if flags&2 else r.take(4).hex()
            words=[r.u32() for _ in range(3)]
            detail.update(encoding='input-flags',flags=flags,input_kind=kind,expressions=expressions,maximum=maximum,minimum=minimum,input_words=words)
        except (ValueError,UnicodeError):
            r.pos=begin
            kind=r.u32();expressions=[r.cstring()[0] for _ in range(3)]
            limits=r.take(8);words=[r.u32() for _ in range(4)]
            detail.update(encoding='input-legacy',input_kind=kind,expressions=expressions,limit_bits=limits.hex(),input_words=words)
    elif name=='CAniClick':
        detail['action_texts']=[v.value for v in Array.parse(r,True).items]
        detail['action_flags']=Array.parse(r).items
        detail['action_ids']=Array.parse(r).items
        detail['tail_arrays']=[ByteArray.parse(r).value,ByteArray.parse(r).value]
        detail['reserved_word']=r.u32()
    else:raise FormatError('Unproven animation class '+name)
    return detail,r.data[start:r.pos]

@dataclass
class CommonEnvelope:
    record:ControlRecord
    prefix:bytes
    rect_offset:int
    pen_offset:int
    brush_offset:int
    animation_start:int
    animation_end:int
    animations:list
    name:CString
    metadata:ByteArray
    content:bytes
    @classmethod
    def parse(cls,record):
        r=Reader(record.payload);r.take(4);style=r.u32();r.u32()
        if style&0x100:r.take(8);r.cstring()
        ro=r.pos;r.take(16);po=r.pos;r.take(18);bo=r.pos;r.take(14)
        ast=r.pos;n=r.count();items=[]
        if n>1000:raise FormatError('Animation count too large')
        for _ in range(n):items.append(animation(r)[0])
        aend=r.pos;r.take(4)
        prefix=record.payload[:r.pos];name=CString.parse(r);meta=ByteArray.parse(r)
        return cls(copy.deepcopy(record),prefix,ro,po,bo,ast,aend,items,name,meta,record.payload[r.pos:])
    @property
    def rect(self):return tuple(struct.unpack_from('<4i',self.prefix,self.rect_offset))
    def to_record(self):
        result=copy.deepcopy(self.record)
        result.payload=self.prefix+self.name.to_bytes()+self.metadata.to_bytes()+self.content
        return result
    def set_rect(self,rect):
        if len(rect)!=4 or not all(type(v)is int for v in rect):raise ValueError('Invalid rectangle')
        # Native lines/polygons can retain reversed endpoints. Translation
        # and exact undo must preserve their direction rather than normalize it.
        prefix=bytearray(self.prefix);struct.pack_into('<4i',prefix,self.rect_offset,*rect);self.prefix=bytes(prefix)
    def set_common_colors(self,fill=None,border=None):
        prefix=bytearray(self.prefix)
        # brush/pen 均为 14/18 字节块：style 是 u16 @ +0（0=无，1=实），
        # COLORREF 在 brush+6 / pen+14（内存 R/G/B 顺序）。
        if fill is not None:
            struct.pack_into('<H',prefix,self.brush_offset,1)
            struct.pack_into('<I',prefix,self.brush_offset+6,fill)
        if border is not None:
            struct.pack_into('<H',prefix,self.pen_offset,1)
            struct.pack_into('<I',prefix,self.pen_offset+14,border)
        self.prefix=bytes(prefix)
    def project_without_animations(self):
        result=self.to_record();a,b=self.animation_start,self.animation_end
        result.payload=result.payload[:a]+write_count(0)+result.payload[b:]
        return result
    def restore_projected(self,projected):
        # Restore the original animation array and flags byte for byte after a
        # class-specific style edit. This never synthesizes an animation graph.
        p=CommonEnvelope.parse(projected)
        if p.animations:raise FormatError('Projected archive unexpectedly contains animations')
        raw=projected.payload;a,b=p.animation_start,p.animation_end
        result=copy.deepcopy(projected)
        result.payload=raw[:a]+self.prefix[self.animation_start:self.animation_end]+raw[b:]
        return result

@dataclass
class EventDispatch:
    header:bytes
    compiled:ByteArray
    empty_arrays:bytes
    event_id:int
    event_name:CString
    kind:int
    reserved:CString
    unknown:int
    source:CString
    tail_array:ByteArray
    @classmethod
    def parse(cls,r):
        start=r.pos
        if r.u16()!=0xffff or r.u16()!=0:raise FormatError('Unproven generic event class header')
        name=r.take(r.u16()).decode('ascii')
        if name!='CEventDispatch':raise FormatError('Unproven generic event class '+name)
        header=r.data[start:r.pos];compiled=ByteArray.parse(r)
        start=r.pos
        names, identifiers, flags = Array.parse(r, True), Array.parse(r), Array.parse(r)
        size = len(names.items)
        if (size not in (0, 4) or [entry.value for entry in names.items] != [''] * size
                or identifiers.items != [0xffffffff] * size or flags.items != [0] * size):
            raise FormatError('Unsupported generic-event argument slots')
        arrays=r.data[start:r.pos]
        return cls(header,compiled,arrays,r.u32(),CString.parse(r),r.u32(),CString.parse(r),r.u32(),CString.parse(r),ByteArray.parse(r))
    def to_bytes(self):
        return self.header+self.compiled.to_bytes()+self.empty_arrays+struct.pack('<I',self.event_id)+self.event_name.to_bytes()+struct.pack('<I',self.kind)+self.reserved.to_bytes()+struct.pack('<I',self.unknown)+self.source.to_bytes()+self.tail_array.to_bytes()
    def set_source(self,source):
        if self.source.value!=source:
            self.source.value=source;self.compiled.value=b'';self.tail_array.value=b''

@dataclass
class GenericMetadata:
    count_raw:bytes
    events:list[EventDispatch]
    tail:bytes
    @classmethod
    def parse(cls,data):
        r=Reader(data);start=r.pos;n=r.count();count=data[start:r.pos]
        if n>1:raise FormatError('Multiple generic event CArchive class maps require separate schema')
        events=[EventDispatch.parse(r) for _ in range(n)]
        return cls(count,events,data[r.pos:])
    def to_bytes(self):return self.count_raw+b''.join(v.to_bytes() for v in self.events)+self.tail


MOUSE_DOWN_EVENT = 0x106


def _mouse_down_metadata(envelope):
    metadata = GenericMetadata.parse(envelope.metadata.value)
    if metadata.to_bytes() != envelope.metadata.value:
        raise FormatError('动画按钮事件元数据无法准确回环')
    if metadata.events:
        event, = metadata.events
        if (event.event_id, event.event_name.value, event.kind, event.reserved.value, event.unknown) != (
            MOUSE_DOWN_EVENT, 'MouseDown', 3, '', 0xffffffff
        ):
            raise FormatError('动画按钮包含未支持的原生事件')
    return metadata


def mouse_down_script(envelope):
    metadata = _mouse_down_metadata(envelope)
    return metadata.events[0].source.value if metadata.events else ''


def set_mouse_down_script(envelope, source):
    metadata = _mouse_down_metadata(envelope)
    if not source:
        if metadata.events:
            metadata.events.clear()
            metadata.count_raw = write_count(0)
    elif metadata.events:
        metadata.events[0].set_source(source)
    else:
        def cstring(value):
            return CString.parse(Reader(write_cstring(value, True)))

        def empty_array():
            return ByteArray.parse(Reader(write_count(0)))

        class_name = b'CEventDispatch'
        header = struct.pack('<3H', 0xffff, 0, len(class_name)) + class_name
        # A MouseDown record has four unused argument slots in the measured archive.
        count = write_count(4)
        arguments = (count + write_cstring('', True) * 4 + count + struct.pack('<4I', *([0xffffffff] * 4))
                     + count + bytes(16))
        metadata.events = [EventDispatch(header, empty_array(), arguments, MOUSE_DOWN_EVENT, cstring('MouseDown'),
                                         3, cstring(''), 0xffffffff, cstring(source), empty_array())]
        metadata.count_raw = write_count(1)
    envelope.metadata.value = metadata.to_bytes()
    if mouse_down_script(envelope) != source:
        raise FormatError('鼠标按下脚本改写回读不一致')

@dataclass
class MultiChild:
    name:CString
    header:bytes
    picture:bytes|None
    caption:CString|None
    font:bytes|None
    tail:bytes
    @classmethod
    def parse(cls,r,kind,image_tail=12):
        name=CString.parse(r);header=r.take(72)
        if kind=='image':return cls(name,header,_picture(r),None,None,r.take(image_tail))
        if kind=='text':return cls(name,header,None,CString.parse(r),_font(r),r.take(28))
        raise FormatError('Unknown multi child kind')
    def to_bytes(self):
        return self.name.to_bytes()+self.header+(self.picture if self.picture is not None else self.caption.to_bytes()+self.font)+self.tail
    @property
    def rect(self):return tuple(struct.unpack_from('<4i',self.header,8))
    @property
    def parent_rect(self):return tuple(struct.unpack_from('<4i',self.header,24))
    @property
    def double_rect(self):return tuple(struct.unpack_from('<4d',self.header,40))
    def resize(self,old_size,new_size):
        ow,oh=old_size;nw,nh=new_size
        if min(ow,oh,nw,nh)<=0:raise ValueError('Invalid multi-state control size')
        sx,sy=nw/ow,nh/oh;h=bytearray(self.header)
        for offset in (8,24):
            vals=struct.unpack_from('<4i',h,offset)
            struct.pack_into('<4i',h,offset,*(round(v*(sx if i%2==0 else sy)) for i,v in enumerate(vals)))
        vals=struct.unpack_from('<4d',h,40)
        struct.pack_into('<4d',h,40,*(v*(sx if i%2==0 else sy) for i,v in enumerate(vals)))
        self.header=bytes(h)
    def relocate(self,old_rect,new_rect):
        """Move this child together with its control: scale by size, shift by origin.

        header+16 起依次是 (w, h, x1, y1, x2, y2)，都是**绝对**坐标。只做缩放
        不做平移，控件换个位置后图像仍留在模板原位、与邻居重叠。
        """
        ox1,oy1,ox2,oy2=old_rect;nx1,ny1,nx2,ny2=new_rect
        ow,oh=ox2-ox1,oy2-oy1;nw,nh=nx2-nx1,ny2-ny1
        if min(ow,oh,nw,nh)<=0:raise ValueError('Invalid multi-state control size')
        sx,sy=nw/ow,nh/oh;h=bytearray(self.header)
        w,hh,x1,y1,x2,y2=struct.unpack_from('<6i',h,16)
        struct.pack_into('<6i',h,16,
                         round(w*sx),round(hh*sy),
                         round((x1-ox1)*sx+nx1),round((y1-oy1)*sy+ny1),
                         round((x2-ox1)*sx+nx1),round((y2-oy1)*sy+ny1))
        self.header=bytes(h)
    def set_text_color(self,color):
        if self.caption is None:raise ValueError('Not a multi-state text child')
        # CTextInObj new-version Serialize e8c490 and property ID4 bridge
        # e8c960 map primary text COLORREF member+0x88 to tail DWORD 0.
        # DWORD 2 is member+0x8c, an auxiliary colour, not the primary ink.
        tail=bytearray(self.tail);struct.pack_into('<I',tail,0,color);self.tail=bytes(tail)

@dataclass
class MultiState:
    common:CommonEnvelope
    levels:list[float]
    fills:list[list[int]]
    images:list[list[MultiChild]]
    texts:list[list[MultiChild]]
    tail:bytes
    @classmethod
    def parse(cls,record):
        if record.type_id not in (0x5028,0x502a):raise FormatError('Not CDrawMulBtn/CDrawMulDis')
        # Two measured native child layouts differ by eight trailing image
        # bytes. Select a complete, unique structural parse, never a software
        # release whitelist; retain each child's original tail verbatim.
        candidates=[];failures=[]
        for image_tail in (12,4):
            try:
                common=CommonEnvelope.parse(record);r=Reader(common.content)
                n=r.u32()
                if n>1000:raise FormatError('Invalid multi-state count')
                levels=[r.unpack('<f') for _ in range(n)]
                n=r.u32()
                if n>1000:raise FormatError('Invalid multi-state fill count')
                fills=[[r.u32(),r.u32()] for _ in range(n)]
                collections=[]
                for kind in ('image','text'):
                    n=r.u32();groups=[]
                    if n>1000:raise FormatError('Invalid multi-state collection count')
                    for _ in range(n):
                        m=r.u32()
                        if m>1000:raise FormatError('Invalid multi-state child count')
                        groups.append([MultiChild.parse(r,kind,image_tail) for _ in range(m)])
                    collections.append(groups)
                if any(len(groups)!=len(levels) for groups in collections):
                    raise FormatError('Multi-state image/text state counts differ from thresholds')
                candidate=cls(common,levels,fills,*collections,common.content[r.pos:])
                if candidate.to_record().payload!=record.payload:raise FormatError('Multi-state byte roundtrip differs')
                if not candidates or candidate!=candidates[0]:candidates.append(candidate)
            except (ValueError,UnicodeError) as exc:failures.append(str(exc))
        if len(candidates)!=1:
            raise FormatError('Ambiguous multi-state child layout' if candidates else 'Unsupported multi-state child layout: '+'; '.join(failures))
        return candidates[0]
    def to_record(self):
        out=struct.pack('<I',len(self.levels))+struct.pack('<'+'f'*len(self.levels),*self.levels)
        out+=struct.pack('<I',len(self.fills))+b''.join(struct.pack('<2I',*v) for v in self.fills)
        for groups in (self.images,self.texts):
            out+=struct.pack('<I',len(groups))
            for children in groups:out+=struct.pack('<I',len(children))+b''.join(c.to_bytes() for c in children)
        self.common.content=out+self.tail
        return self.common.to_record()
    def resize(self,rect):
        old=self.common.rect;size=(old[2]-old[0],old[3]-old[1]);new=(rect[2]-rect[0],rect[3]-rect[1])
        for groups in (self.images,self.texts):
            for children in groups:
                for child in children:child.resize(size,new)
        self.common.set_rect(rect)
    def relocate(self,new_rect):
        """Move the control and carry every state child with it (scale + shift)."""
        old=self.common.rect
        for groups in (self.images,self.texts):
            for children in groups:
                for child in children:child.relocate(old,new_rect)
        self.common.set_rect(new_rect)
    def reorder_states(self, values, order):
        groups = (self.fills, self.images, self.texts)
        if order != list(range(len(values))):
            if self.fills and len(self.fills) != len(values):
                raise FormatError("填充分组与分段点数量不同，无法验证状态对应关系")
            for group in groups:
                if group:
                    group[:] = [group[i] for i in order]
        self.levels[:] = [values[i] for i in order]

    def select_state_groups(self, indices):
        count = len(self.levels)
        if self.fills and len(self.fills) != count:
            raise FormatError("填充分组与分段点数量不同，无法验证状态对应关系")
        existing = [i for i in indices if i is not None]
        if any(type(i) is not int or not 0 <= i < count for i in existing) or len(set(existing)) != len(existing):
            raise FormatError("原分段位置无效或重复")
        # New groups start from the same template as an appended state.
        for group in (self.levels, self.fills, self.images, self.texts):
            if group:
                group[:] = [copy.deepcopy(group[-1 if i is None else i]) for i in indices]

    def set_state_count(self,n):
        cur=len(self.levels)
        if n<=0 or n==cur:raise ValueError(f'状态数需为正且不同于当前 {cur}')
        if n<cur:
            self.levels=self.levels[:n];self.fills=self.fills[:n]
            self.images=self.images[:n];self.texts=self.texts[:n]
            return
        # 增加：复制最后一个状态，阈值递增（0,1,2...）
        for _ in range(n-cur):
            self.levels.append(self.levels[-1]+1.0)
            if self.fills:
                self.fills.append(list(self.fills[-1]))
            self.images.append([copy.deepcopy(c) for c in self.images[-1]])
            self.texts.append([copy.deepcopy(c) for c in self.texts[-1]])

    def set_images(self,container):
        """把每个状态的图片子项设成 `container`（完整图片容器字节）。

        有图片子项 → 原地替换；无图片子项（图像列表被删空）→ 按原生几何自动新增。
        返回被写入的状态数。
        """
        if not isinstance(container,(bytes,bytearray)) or not container:
            raise ValueError('多状态图片需要非空容器字节')
        container=bytes(container)
        if not any(self.images):
            return self.add_images(container)
        changed=0
        for group in self.images:
            for child in group:
                child.picture=container
                changed+=1
        return changed

    def set_state_texts(self, texts):
        """逐状态设置文本（2026-11-22 新增）。

        texts: 与状态数等长的列表；None = 保留该状态原文本（不覆盖）。
        无文本子项的状态用已有文本作模板新增（caption 置空后写入）。
        返回被改动的状态数。
        """
        n = len(self.texts)
        if len(texts) != n:
            raise ValueError('状态文本数 %d 与状态数 %d 不一致' % (len(texts), n))
        template = None
        for children in self.texts:
            if children:
                template = children[0]
                break
        changed = 0
        for i, t in enumerate(texts):
            if t is None:
                continue
            val = str(t)
            if self.texts[i]:
                for child in self.texts[i]:
                    child.caption.value = val
                changed += 1
            elif template is not None:
                child = copy.deepcopy(template)
                child.caption.value = val
                self.texts[i] = [child]
                changed += 1
            else:
                raise ValueError('第 %d 个状态无文本子项且无可参考模板，无法写入文本' % (i + 1))
        return changed

    def _make_image_child(self, container, tail=b'\x02\x00\x00\x00', name='图像0'):
        """按控件几何新建一个图片子项（无任何已有子项时用；与 add_images 同构）。"""
        container = bytes(container)
        raw = b'\xff\xfe\xff' + bytes([len(name)]) + name.encode('utf-16-le')
        header = self._image_header()
        return MultiChild(CString(name, name, raw, True), header, container, None, None, bytes(tail))

    def set_state_images(self, containers):
        """逐状态设置图片（2026-11-22 新增，对齐 v1 xlsx 多状态图片能力）。

        containers: 与状态数等长的列表，每项是图片容器字节（PNG 字节）；
                    None = 清空该状态的图片子项（保持状态本身）。
        某状态原本没有图片子项时：优先复制已有子项作模板；一个都没有时按控件几何新建。
        返回被改动的状态数。
        """
        n = len(self.images)
        if len(containers) != n:
            raise ValueError('状态图片数 %d 与状态数 %d 不一致' % (len(containers), n))
        # 模板：任一已有图片子项，用于给「空状态」新增
        template = None
        for group in self.images:
            if group:
                template = group[0]
                break
        changed = 0
        for i, cont in enumerate(containers):
            if cont is True:
                continue
            if cont is None:
                if self.images[i]:
                    self.images[i] = []
                    changed += 1
                continue
            if not isinstance(cont, (bytes, bytearray)) or not cont:
                raise ValueError('第 %d 个状态图片需要非空容器字节' % (i + 1))
            cont = bytes(cont)
            if self.images[i]:
                for child in self.images[i]:
                    child.picture = cont
                changed += 1
            elif template is not None:
                child = copy.deepcopy(template)
                child.picture = cont
                self.images[i] = [child]
                changed += 1
            else:
                # 整个控件没有任何图片子项（原生样本常见：无图动画显示）→ 按几何自建
                self.images[i] = [self._make_image_child(cont)]
                changed += 1
        return changed

    def _image_header(self):
        """图像子项的 72B 头部（全部由控件自身几何推导，无需外部样本）。

        实测对照（0x5028 多状态按钮 / 0x502a 多状态显示，均为原生带图）：
        头部 = u16(1) + u32(1) + u16(0) + rect + parent_rect + 4×double，
        其中 rect = (0,0,控件宽,控件高)、parent_rect = 控件 rect、4 个 double 与 rect 同值。
        """
        x0,y0,x1,y1=self.common.rect
        w,h=x1-x0,y1-y0
        if w<=0 or h<=0:raise ValueError('多状态控件尺寸非法，无法推导图片子项几何')
        out=struct.pack('<H',1)+struct.pack('<I',1)+struct.pack('<H',0)
        out+=struct.pack('<4i',0,0,w,h)
        out+=struct.pack('<4i',x0,y0,x1,y1)
        out+=struct.pack('<4d',0.0,0.0,float(w),float(h))
        return out

    def add_images(self,container,tail=b'\x02\x00\x00\x00',name='图像0'):
        """给每个状态新增一个图片子项（覆盖整个控件区域）。

        原生样本实证：图像子项名固定 `图像0`，尾部 4 字节 `02000000`，
        子项在状态内位于文本之前（序列化顺序 images → texts，由 to_record 保证）。
        """
        if not isinstance(container,(bytes,bytearray)) or not container:
            raise ValueError('多状态图片需要非空容器字节')
        container=bytes(container)
        if not isinstance(tail,(bytes,bytearray)) or len(tail)!=4:
            raise ValueError('图像子项尾部需为 4 字节')
        raw=b'\xff\xfe\xff'+bytes([len(name)])+name.encode('utf-16-le')
        header=self._image_header()
        child=MultiChild(CString(name,name,raw,True),header,container,None,None,bytes(tail))
        changed=0
        for i,group in enumerate(self.images):
            if group:
                for c in group:c.picture=container
            else:
                self.images[i]=[copy.deepcopy(child)]
            changed+=1
        return changed

    def ensure_texts(self, template=None):
        """确保每个状态都有文本子项：无文本的状态补空文本（复制 template 并清空文本）。

        规则（用户要求）：动画按钮/显示不管几个状态都要文本列表，没有就补空文本字段；
        不需要文本就留空，但不删除文本字段。template 缺省时从自身有文本的状态取。
        """
        if template is None:
            for children in self.texts:
                for child in children:
                    template = child
                    break
                if template is not None:
                    break
        if template is None:
            raise ValueError('无可参考的文本子项模板（补空文本需要模板）')
        changed = False
        for i, children in enumerate(self.texts):
            if not children:
                c = copy.deepcopy(template)
                c.caption.value = ''
                self.texts[i] = [c]
                changed = True
        if not changed:
            raise ValueError('所有状态都已有文本子项，无需补空文本')

@dataclass
class MultiButtonTail:
    input_expression:CString
    input_words:list
    output_expression:CString
    output_words:list
    rest:bytes
    @classmethod
    def parse(cls,data):
        r=Reader(data);a=CString.parse(r);aw=[r.u32() for _ in range(4)]
        b=CString.parse(r);bw=[r.u32() for _ in range(4)]
        return cls(a,aw,b,bw,data[r.pos:])
    def to_bytes(self):return self.input_expression.to_bytes()+struct.pack('<4I',*self.input_words)+self.output_expression.to_bytes()+struct.pack('<4I',*self.output_words)+self.rest
    def bind_ui_input(self,name,ident):
        # CDrawMulBtn::Serialize 0x91cd61 writes input source followed by
        # native resolved object ID, reserved DWORD, data type, reserved DWORD.
        # Current index29 resolves 配方程序画面变色; new IDs are obtained from
        # the fully parsed appended ObjData, never guessed or offset.
        self.input_expression.value=name;self.input_words[0]=ident

@dataclass
class GroupArchive:
    common:CommonEnvelope
    children:list
    tail:bytes
    @classmethod
    def parse(cls,record):
        if record.type_id!=0x503a:raise FormatError('Not native CDrawUnit group')
        return cls._read(record)

    @classmethod
    def read_container(cls, record):
        """Read the verified count-prefixed glyph and unit layouts."""
        if record.type_id not in (0x5039, 0x503a):
            raise FormatError('Not a glyph or unit')
        group = cls._read(record)
        if record.type_id == 0x5039 and (group.tail or not group.children
                or not all(0x5000 < child.type_id <= 0x5040 for child in group.children)):
            raise FormatError('Unsupported glyph child layout')
        return group

    @classmethod
    def _read(cls,record):
        common=CommonEnvelope.parse(record);r=Reader(common.content);n=r.u32();children=[]
        if n>10000:raise FormatError('Group child count invalid')
        for _ in range(n):
            start=r.pos;kind=r.u32();payload,prefix=r.byte_array()
            children.append(ControlRecord(kind,payload,prefix,start))
        return cls(common,children,common.content[r.pos:])
    def to_record(self):
        self.common.content=struct.pack('<I',len(self.children))+b''.join(c.to_bytes() for c in self.children)+self.tail
        return self.common.to_record()


def split_static_group(record):
    """Project relocatable leaves into window coordinates, retaining each raw record."""
    relocatable = {0x5002, 0x5004, 0x5005, 0x5006, 0x5008, *SYMBOL_DIRECTIONS}
    group_types = (0x5039, 0x503a)

    def flatten(node, parent=None):
        envelope = CommonEnvelope.parse(node)
        if GenericMetadata.parse(envelope.metadata.value).events:
            raise ValueError("组合内含原生事件，无法保持拆解后的行为")
        coords = envelope.rect
        if parent is not None:
            if any(not 0 <= value <= 10000 for value in coords):
                raise ValueError("子件坐标超出可验证的组合范围")
            left, top, right, bottom = parent
            widths = (right-left, bottom-top)
            coords = tuple(parent[i % 2] + (value*widths[i % 2]+5000)//10000
                           for i, value in enumerate(coords))
        if node.type_id in group_types:
            if envelope.animations:
                raise ValueError("组合本身含原生动画，无法保持拆解后的行为")
            group = GroupArchive.read_container(node)
            if group.tail or group.to_record().payload != node.payload or not group.children:
                raise ValueError("组合结构包含待确认的数据")
            return [leaf for child in group.children for leaf in flatten(child, coords)]
        if node.type_id not in relocatable or any(item["class_name"] != "CAniBrush" for item in envelope.animations):
            raise ValueError("组合内含需保留原生配置的构件")
        if node.type_id in SYMBOL_DIRECTIONS:
            symbol_fields(envelope)
        if node.type_id != 0x5002 and (coords[0] >= coords[2] or coords[1] >= coords[3]):
            raise ValueError("子件拆散后尺寸无效")
        envelope.set_rect(coords)
        return [envelope.to_record()]

    if record.type_id not in group_types:
        raise ValueError("所选构件不是原生组合")
    return flatten(record)


def simple_brush_preview(envelope):
    brush = next((item for item in envelope.animations if item["class_name"] == "CAniBrush"), None)
    if not brush or brush["thresholds"] != [0, 1] or len(brush["colors"]) != 2:
        return None
    equality = re.fullmatch(r"([^\W\d]\w*)\s*=\s*(-?\d+)", brush["expression"].strip())
    if not equality or not all(0 <= color <= 0xffffff for color in brush["colors"]):
        return None
    return {"variable": equality[1], "equals": int(equality[2]),
            "colors": [[(color >> shift) & 255 for shift in (0, 8, 16)] for color in brush["colors"]]}

def set_plugin_font(raw,height=None,family=None,weight=None):
    r=Reader(raw);flag=r.u8();n=r.u32();out=bytes([flag])+struct.pack('<I',n)
    if n>64:raise FormatError('Plugin font language count invalid')
    for _ in range(n):
        lang=r.take(4);b=bytearray(r.take(60))
        if height is not None:struct.pack_into('<i',b,0,-height)
        if weight is not None:struct.pack_into('<i',b,16,weight)
        if family is not None:
            value=family.encode('cp936')
            if len(value)>=32:raise ValueError('Plugin LOGFONTA face too long')
            b[28:60]=value+b'\0'*(32-len(value))
        out+=lang+bytes(b)
    if r.pos!=len(raw):raise FormatError('Plugin font tail not parsed')
    return out

def fonts(raw):
    r=Reader(raw);flags=r.u8();n=r.u32();items=[]
    if n>64:raise FormatError('Font language count invalid')
    for _ in range(n):
        lang=r.u32();b=r.take(28);face=r.cstring()[0]
        v=struct.unpack('<5i8B',b)
        items.append(dict(language=lang,height=abs(v[0]),height_raw=v[0],weight=v[4],family=face,flags=flags))
    if r.pos!=len(raw):raise FormatError('Unexpected font suffix')
    return items

def set_font(raw,height=None,family=None,weight=None):
    r=Reader(raw);flag=r.u8();n=r.u32();out=bytes([flag])+struct.pack('<I',n)
    if n>64:raise FormatError('Font language count invalid')
    for _ in range(n):
        lang=r.take(4);b=bytearray(r.take(28));face=CString.parse(r)
        if height is not None:
            if type(height)is not int or not 8<=height<=128:raise ValueError('Font height invalid')
            struct.pack_into('<i',b,0,-height)
        if weight is not None:struct.pack_into('<i',b,16,weight)
        if family is not None:face.value=family
        out+=lang+bytes(b)+face.to_bytes()
    if r.pos!=len(raw):raise FormatError('Unexpected font suffix')
    return out
