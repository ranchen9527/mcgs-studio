"""Preserve vendor common fields when rebuilding from JSON; no whole-record payload copies."""
import copy,struct
from 原生界面样式 import CommonEnvelope

def read_common(rec):
    e=CommonEnvelope.parse(rec)
    value={'flags':struct.unpack_from('<I',rec.payload,e.animation_end)[0]}
    if rec.type_id==0x5027:
        value['penColor']=list(e.prefix[e.pen_offset+14:e.pen_offset+17])
        value['brushColor']=list(e.prefix[e.brush_offset+6:e.brush_offset+9])
    return value

def apply_common(rec,value):
    if not isinstance(value,dict) or set(value)-{'flags','penColor','brushColor'}:
        raise ValueError('nativeCommon字段不符合保真结构')
    e=CommonEnvelope.parse(rec);raw=bytearray(rec.payload)
    if 'flags' in value:
        saved=value['flags']
        if type(saved) is not int or not 0<=saved<=0xffffffff:raise ValueError('nativeCommon.flags需要u32')
        current=struct.unpack_from('<I',raw,e.animation_end)[0]
        # 已知按钮0x2由actions派生，禁止保存快照覆盖启用/关闭的新设置。
        flags=(saved&~2)|(current&2) if rec.type_id in (0x5004,0x5005,0x5006,0x5008,0x5009) else saved
        struct.pack_into('<I',raw,e.animation_end,flags)
    for name,at in [('penColor',e.pen_offset+14),('brushColor',e.brush_offset+6)]:
        if name not in value:continue
        if rec.type_id!=0x5027:raise ValueError('公共颜色副本只保留标准按钮')
        rgb=value[name]
        if not isinstance(rgb,list) or len(rgb)!=3 or any(type(x)is not int or not 0<=x<=255 for x in rgb):raise ValueError('公共颜色需要RGB3')
        raw[at:at+3]=bytes(rgb)
    result=copy.deepcopy(rec);result.payload=bytes(raw)
    assert CommonEnvelope.parse(result).to_record().payload==result.payload
    return result
