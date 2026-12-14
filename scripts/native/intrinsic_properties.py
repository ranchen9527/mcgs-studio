"""Sample-backed intrinsic visibility and alarm-object fields (not CAniVisible)."""
import struct
from mcs_window_archive import Reader, write_count, write_cstring
from mcs_button_control import CString
from mcs_plugin_controls import PluginControl
from 原生界面样式 import CommonEnvelope


def numeric_cache(expression, variables):
    """Preserve source expressions; only emit bytecode for proven scalar references.

    Compound expressions use the native empty/uncompiled cache and are compiled
    by McgsPro. Never attach bytecode for a different or guessed expression.
    """
    if not expression:
        return b''
    if not isinstance(expression,str) or '\x00' in expression:
        raise ValueError('表达式须为不含NUL的字符串')
    v = (variables or {}).get(expression.strip())
    if v and v['kind'] not in (1, 2):
        raise ValueError('可见度不能直接绑定非数值变量：'+expression)
    if not v:
        return b''
    prefix = bytes.fromhex('0300000000000000010000000300000000000000')
    token = bytes([0x25 if v['kind'] == 1 else 0x26]) + struct.pack('<I', v['id'])
    return prefix + token + (b'G' if v['kind'] == 1 else b'') + bytes.fromhex('2c0000000001')


def slider_visibility(record, change=None, variables=None):
    from appearance_patch import slider_layout
    env, base, fs, fe = slider_layout(record.payload)
    r = Reader(env.content, fe)
    r.cstring(); r.take(8)
    start = r.pos
    expression = r.cstring()[0]
    mode_at = r.pos
    mode = r.u32()
    if mode not in (0, 1):
        raise ValueError('百分比填充可见条件结构不符')
    if change is None:
        return dict(expression=expression, mode=mode)
    expression = str(change.get('expression') or '')
    mode = int(change.get('mode', 0))
    if mode not in (0, 1): raise ValueError('visibility mode需0/1')
    rr = Reader(env.content)
    rr.byte_array(); cache_end = rr.pos
    # 第一数组为可见度编译缓存；第二数组为数值表达式缓存，原样保留。
    cache = numeric_cache(expression, variables)
    env.content = (write_count(len(cache)) + cache + env.content[cache_end:start]
                   + write_cstring(expression) + struct.pack('<I', mode)
                   + env.content[mode_at+4:])
    return env.to_record()


def alarm_layout(core):
    if len(core) < 160 or core[8:16] != struct.pack('<d', -1.0):
        raise ValueError('报警条核心结构未实证')
    size = struct.unpack_from('<I', core, 0x25)[0]
    if size > 1000 or 0x29+size+5 > len(core): raise ValueError('报警对象名越界')
    binding = core[0x29:0x29+size].decode('utf-8')
    candidates = []
    # 尾结构：UTF8表达式长度/内容、u32缓存长度/内容、u8条件。
    for start in range(140+size, len(core)-8):
        n = struct.unpack_from('<I', core, start)[0]
        at = start+4+n
        if n > 4096 or at+5 > len(core): continue
        length = struct.unpack_from('<I', core, at)[0]
        if at+4+length+1 != len(core) or core[-1] not in (0,1): continue
        if core[start-1] not in (0,255): continue  # 紧邻边线alpha。
        try: expression = core[start+4:at].decode('utf-8')
        except UnicodeError: continue
        if any(ord(c)<32 for c in expression): continue
        cache = core[at+4:-1]
        if cache and not cache.startswith(bytes.fromhex('03000000')): continue
        candidates.append((start,expression,cache))
    if len(candidates)!=1: raise ValueError('报警条可见属性尾结构不唯一')
    start,expression,cache=candidates[0]
    return dict(binding=binding,binding_length=size,binding_id=struct.unpack_from('<I',core,0x29+size)[0],
                binding_group=core[0x2d+size],visibility_start=start,
                expression=expression,mode=core[-1],cache=cache)


def alarm_properties(record, visibility=None, binding=None, variables=None):
    q=PluginControl.parse(record)
    q.checked_core('alarm_bar')
    core = q.core
    info=alarm_layout(core)
    if visibility is None and binding is None: return info
    if visibility is not None:
        expression=str(visibility.get('expression') or '')
        mode=int(visibility.get('mode',0))
        if mode not in (0,1):raise ValueError('visibility mode需0/1')
        raw=expression.encode('utf-8');cache=numeric_cache(expression,variables)
        core=core[:info['visibility_start']]+struct.pack('<I',len(raw))+raw+struct.pack('<I',len(cache))+cache+bytes([mode])
    if binding is not None:
        name=str(binding.get('name') or '')
        v=(variables or {}).get(name) if name else None
        if name and not v:raise ValueError('报警对象不存在：'+name)
        raw=name.encode('utf-8');start=0x25;end=0x29+info['binding_length']+5
        core=core[:start]+struct.pack('<I',len(raw))+raw+struct.pack('<I',v['id'] if v else 0xffffffff)+bytes([int(v['kind']==0xffffffff) if v else 0])+core[end:]
    return q.replace_core(core)
