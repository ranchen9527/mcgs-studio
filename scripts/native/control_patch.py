"""Bounded existing-control edits shared by Stu and Pro. No database access."""
from __future__ import annotations
import copy
import math
import struct
from 原生界面样式 import CommonEnvelope, GroupArchive, MultiState, MultiChild, set_font, MultiButtonTail, set_mouse_down_script, edit_symbol, SYMBOL_DIRECTIONS
from mcs_input_text import InputRecord, LabelRecord, InputMetadata, change_font
from mcs_button_control import ButtonArchive, CString
from mcs_window_archive import ControlRecord, Reader, write_count
from mcs_plugin_controls import PluginControl, CORE_CODECS
from appearance_patch import patch as patch_appearance, TRANS, combo_image_area, combo_image_patch, combo_set_bg, combo_set_images
import 可见动画通用 as _vis_common

def _apply_visibility(record, vis):
    """把 v2 visibility 写入文件到 CAniVisible（通用动画数组）。

    vis: None/False/空表达式=剥除；{expression,mode}=设置。
    仅对通用 common-prefix 控件生效；其它类型（动画类/组合框等）跳过并保留原样，
    由上层 converter 给出“create 阶段写入/无通道”提示。
    """
    if vis == '<<none>>':
        return record
    try:
        if not vis or (isinstance(vis, dict) and not str(vis.get('expression') or '').strip()):
            return _vis_common.remove_visibility(record)
    except Exception:
        return record  # 不支持的控件类型：不破坏 payload，原样返回
    expr = vis.get('expression') if isinstance(vis, dict) else str(vis)
    mode = int(vis.get('mode', 0)) if isinstance(vis, dict) else 0
    try:
        return _vis_common.set_visibility(record, str(expr), mode)
    except Exception:
        return record  # 不支持：原样返回（converter 侧有提示）

def text(value):
    if not isinstance(value,str) or '\0' in value:raise ValueError('Expected text without NUL')
    return value


def _resolve_binding(value,variables,label,allow_expression=False,numeric_only=False):
    """把绑定字段解析成 (写入文本, 变量 ID, 变量类型)。

    返回三元组：
      - 变量名命中变量表 → (名字, 真实 ID, kind)
      - 未命中且 `allow_expression` → (表达式原文, `0xFFFFFFFF`, None)，ID 位表示"未解析到单一变量"
      - `None` 表示解绑 → ('', `0xFFFFFFFF`, None)

    `numeric_only` 只约束**单变量**绑定（分段点比较是浮点），表达式不做类型推断。
    """
    if value is None:
        return '',0xFFFFFFFF,None
    name=text(value)
    target=(variables or {}).get(name)
    if target is None:
        if not allow_expression:
            raise ValueError(f'{label} requires an existing variable: {name}')
        return name,0xFFFFFFFF,None
    if target['kind'] not in (1,2,3):
        raise ValueError(f'{label} must resolve to a scalar object, got kind {target["kind"]}')
    if numeric_only and target['kind']==3:
        raise ValueError(f'{label} needs a switch/numeric variable (分段点是数值), got character: {name}')
    return name,target['id'],target['kind']


def _multidis_bind_tail(tail,value,variables,display=None,bit=None):
    """动画显示 0x502a tail = u32 显示模式 + CString 变量名/表达式 + u32 位号 + 其余固定字段。

    显示模式：0=数值显示、1=位显示（实测：浮点数数值=0、整数位显示=1）；位号紧跟 CString。
    只改传入的字段，其余字节原样保留。
    """
    r=Reader(tail);mode=r.u32();name=CString.parse(r);pos=r.pos
    out=bytearray(tail)
    if value is not None:
        resolved,_,_=_resolve_binding(value,variables,'display binding',allow_expression=True,numeric_only=True)
        name.value=resolved
        out=bytearray(tail[:4]+name.to_bytes()+tail[pos:])
        pos=4+len(name.to_bytes())
    if display is not None:
        struct.pack_into('<I',out,0,1 if str(display) in ('bit','位','位显示','1') else 0)
    if bit is not None:
        if not 0<=int(bit)<=31:raise ValueError('位号需 0..31（0 基）')
        struct.pack_into('<I',out,pos,int(bit))
    return bytes(out)

ABTN_BOOL_OPS = {'set1': 0, '置1': 0, 'set0': 1, '置0': 1, 'invert': 2, '取反': 2,
                 'press1_release0': 3, '按1松0': 3, 'press0_release1': 4, '按0松1': 4}
ABTN_VALUE_OPS = {'switch_segment': 0, '切换分段点': 0, 'set_const': 1, '设置常量': 1,
                  'add': 2, '加': 2, 'sub': 3, '减': 3, 'inc': 4, '递加': 4, 'dec': 5, '递减': 5,
                  'cycle_add': 6, '循环加': 6, 'cycle_sub': 7, '循环减': 7,
                  'period_add': 8, '周期加': 8, 'period_sub': 9, '周期减': 9}
ABTN_CATEGORY = {'bool': 0, '布尔': 0, 'bit': 1, '位': 1, '位操作': 1,
                 'value': 2, '数值': 2, '数值操作': 2}


def _abtn_edit(mt, changes, variables):
    """动画按钮 0x5028：显示/设置变量、类别、位号、同变量开关、op、参数（实测字段见 02 §3.7）。"""
    if 'binding' in changes:
        name, ident, _ = _resolve_binding(changes['binding'], variables, 'display binding',
                                          allow_expression=True, numeric_only=True)
        mt.input_expression.value = name
        mt.input_words[0] = ident
        _v = (variables or {}).get(name)
        if _v is not None:
            if _v['kind'] not in (1, 2):
                raise ValueError('动画按钮只支持整数/数值变量，%r 是 kind=%s' % (name, _v['kind']))
            mt.input_words[2] = 1 if _v['kind'] == 1 else 2
    if 'display_mode' in changes:
        mt.input_words[1] = 1 if str(changes['display_mode']) in ('bit', '位', '位显示', '1') else 0
    if 'display_bit' in changes and changes['display_bit'] is not None:
        # 2026-11-22：工程JSON里 display_bit 常为 null（未启用位显示），None 时不写、保持原值
        b = int(changes['display_bit'])
        if not 0 <= b <= 31:
            raise ValueError('display_bit 需 0..31（0 基）')
        mt.input_words[3] = b
    if 'output_binding' in changes:
        name, ident, _ = _resolve_binding(changes['output_binding'], variables, 'output binding',
                                          allow_expression=True, numeric_only=True)
        mt.output_expression.value = name
        mt.output_words[0] = ident
        _v = (variables or {}).get(name)
        if _v is not None:
            if _v['kind'] not in (1, 2):
                raise ValueError('动画按钮只支持整数/数值变量，%r 是 kind=%s' % (name, _v['kind']))
            mt.output_words[2] = 1 if _v['kind'] == 1 else 2
    if 'output_category' in changes:
        key = str(changes['output_category'])
        if key not in ABTN_CATEGORY:
            raise ValueError('output_category 需 bool/bit/value（中文亦可）')
        mt.output_words[1] = ABTN_CATEGORY[key]
    if 'output_bit' in changes:
        b = int(changes['output_bit'])
        if not 0 <= b <= 31:
            raise ValueError('output_bit 需 0..31（0 基）')
        mt.output_words[3] = b
    rest = bytearray(mt.rest)
    if len(rest) < 44:
        raise ValueError('动画按钮 rest 过短，无法写操作参数')
    if 'same_variable' in changes:
        struct.pack_into('<I', rest, 0, 1 if changes['same_variable'] else 0)
    if 'op' in changes:
        name = str(changes['op'])
        cat = mt.output_words[1]
        table = ABTN_VALUE_OPS if cat == 2 else ABTN_BOOL_OPS
        if name not in table:
            raise ValueError('op %r 不适用于当前类别（%s）；可用：%s'
                             % (name, '数值' if cat == 2 else '布尔/位', sorted(set(table))))
        struct.pack_into('<I', rest, 8, table[name])
    for key, off in (('operand', 12), ('upper', 16), ('lower', 20)):
        if key in changes:
            struct.pack_into('<f', rest, off, float(changes[key]))
    for key, off in (('delay', 24), ('interval', 28)):
        if key in changes:
            v = int(changes[key])
            if v < 0:
                raise ValueError('%s 需非负整数' % key)
            struct.pack_into('<I', rest, off, v)
    if changes.get('same_variable'):
        mt.output_expression.value=mt.input_expression.value
        mt.output_words[0]=mt.input_words[0]
        mt.output_words[2]=mt.input_words[2]
    mt.rest = bytes(rest)
    return mt


def _to_cref(rgb):
    """0xRRGGBB -> 存储 u32（0x00BBGGRR，内存 R/G/B 顺序，即 byte0=R）"""
    return (rgb & 0xFF) << 16 | (rgb & 0xFF00) | ((rgb >> 16) & 0xFF)

def png_container(source):
    """把 PNG 包成原生内嵌图片容器：`mode(2) + u32 w + u32 h + u32 size + PNG 原始字节`。

    `source` 可为 PNG 文件路径或 PNG 字节；w/h 取 PNG 的 IHDR 真实尺寸（原生写法，
    小端存储、尺寸来自大端 IHDR），显示时由组态软件缩放到控件区域。
    """
    if isinstance(source,str):
        with open(source,'rb') as fh:source=fh.read()
    if not isinstance(source,(bytes,bytearray)):raise ValueError('image 需要 PNG 路径或 PNG 字节')
    data=bytes(source)
    if data[:8]!=b'\x89PNG\r\n\x1a\n':raise ValueError('图片必须是 PNG（文件魔数不符）')
    if len(data)<24:raise ValueError('PNG 头部不完整')
    w,h=struct.unpack('>II',data[16:24])
    if not (0<w<=8192 and 0<h<=8192):raise ValueError('PNG 尺寸超出支持范围')
    return struct.pack('<IIII',2,w,h,len(data))+data


def _image_container(value):
    """把 spec 里的 image 值转成图片容器字节（支持 PNG 路径 / hex / 原始字节）。"""
    if isinstance(value,dict):
        if 'file' in value:return png_container(text(value['file']))
        if 'hex' in value:return png_container(bytes.fromhex(text(value['hex']).replace(' ','').replace('\n','')))
        raise ValueError('image 对象需含 file（PNG 路径）或 hex（PNG hex）')
    return png_container(value)


def _sync_input_appearance(q):
    """把 appearance 整段镜像到 metadata+14。

    输入框的外观有两份：`appearance`（54B 起）和 `metadata[14:14+len(appearance)]`。
    只改一份，原厂打开会以后写的为准，另一份成了脏数据。336 实测：用户手工修正
    后的工程里两者逐字节相同。
    """
    appearance = bytes(q.appearance)
    meta = bytearray(q.common.metadata)
    if len(meta) < 14 + len(appearance):
        raise ValueError('input metadata 太短，无法镜像 appearance（%d < %d）'
                         % (len(meta), 14 + len(appearance)))
    meta[14:14 + len(appearance)] = appearance
    q.common.metadata = bytes(meta)


def edit(record,changes,variables=None):
    # 2026-11-27：state_text_colors 的实现（逐态字符色）早已写在下方，却漏登记在 allowed 里，
    # 导致 cp.edit 入口直接抛 "Unknown or empty control edit"、被 self_filter 静默剔除。
    allowed={'bounds','fill','border','line_width','text','text_color','align','valign','font','ensure_text','image','unit','binding','output_binding','colors','font_height','bit_display','bit','display_mode','display_bit','output_category','output_bit','same_variable','op','operand','upper','lower','delay','interval','minimum','maximum','format','password','enabled_expression','natural_decimal','input_digits','decimals','round_half','disabled_style','disabled_when_nonzero','enabled_invert','disabled_appearance','window_action','data_action','system_action','press_source','release_source','repair_input_metadata','appearance','states','state_images','state_texts','state_text_colors','levels','combo_bg','radius','up','down','same_attr','same_image','state_fills','state_fonts','state_aligns','state_groups','click_actions','label_output','visibility','alarm_object','native_common'}
    if record.type_id == 0x5028:
        allowed.add('mouse_down_source')
    if record.type_id in SYMBOL_DIRECTIONS:
        allowed.update(('direction', 'tipPercent'))
    allowed.add("unit_settings")
    if not changes or set(changes)-allowed:raise ValueError('Unknown or empty control edit')
    changes=dict(changes)
    if "unit_settings" in changes:
        settings = changes.pop("unit_settings")
        if not isinstance(settings, dict) or set(settings) != {"unit", "showUnit"} or type(settings["showUnit"]) is not bool:
            raise ValueError("无效的原生单位设置")
        result = edit(record, changes, variables) if changes else record
        cm = CommonEnvelope.parse(result)
        projected = cm.project_without_animations()
        if record.type_id == 0x5008:
            label = LabelRecord.parse(projected)
            if label.appearance_suffix[0] not in (0, 1):
                raise ValueError("标签单位开关布局未验证")
            label.unit = text(settings["unit"])
            label.appearance_suffix[0] = int(settings["showUnit"])
            projected.payload = label.to_bytes()
        elif record.type_id == 0x5025:
            item = InputRecord.parse(projected)
            item.set_unit(text(settings["unit"]), show=settings["showUnit"])
            projected.payload = item.to_bytes()
        else:
            raise ValueError("单位设置仅适用于标签和输入框")
        return cm.restore_projected(projected)
    if record.type_id == 0x503d:
        plugin = PluginControl.parse(record)
        if plugin.kind is None:
            raise ValueError('未知外挂构件只允许整块保留')
        if plugin.kind in CORE_CODECS:
            plugin.checked_core()
    if 'native_common' in changes:
        from common_properties import apply_common
        native_common=changes.pop('native_common')
        result=edit(record,changes,variables) if changes else copy.deepcopy(record)
        return apply_common(result,native_common)
    if record.type_id in (0x5028,0x502a) and set(changes)&{'border','line_width'}:
        raise ValueError('动画按钮/动画显示不提供边线配置')
    if 'click_actions' in changes or 'label_output' in changes:
        import sys
        from pathlib import Path
        sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
        from click_actions import build_click_record,build_click_block,normalize_source_actions,set_click_dispatch
        import label_create
        from 原生界面样式 import animation
        click=changes.pop('click_actions','<<none>>')
        output=changes.pop('label_output','<<none>>')
        result=edit(record,changes,variables) if changes else copy.deepcopy(record)
        if click!='<<none>>' and click is not None:
            ops={'set1','set0','invert','press_release_1_0','press_release_0_1'}
            acts=[]
            for item in normalize_source_actions(click):
                action=item.get('action',item.get('type'));target=item.get('target')
                if action in ops:
                    v=(variables or {}).get(target)
                    if not v:raise ValueError('按钮动作变量不存在：'+str(target))
                    if v['kind'] not in (1,2):raise ValueError('数值操作要求整数/浮点变量：'+str(target))
                    acts.append(dict(type='data',op={'press_release_1_0':'press1_release0','press_release_0_1':'press0_release1'}.get(action,action),var=target,var_id=v['id']))
                elif action in ('openWindow','closeWindow','printWindow'):
                    if item.get('target_id') is None:raise ValueError('按钮动作窗口缺少真实ID')
                    acts.append(dict(type=action,window=target,window_id=item['target_id']))
                elif action=='exit':acts.append(dict(type='exit'))
                else:raise ValueError('未支持的图形按钮动作：'+str(action))
            result=build_click_record(result,acts)
        if click!='<<none>>' and (click is None or click==[]):
            cm=CommonEnvelope.parse(result);r=Reader(result.payload,cm.animation_start);blocks=[]
            for _ in range(r.count()):
                detail,raw=animation(r)
                if detail['class_name']!='CAniClick':blocks.append(raw)
            if click is not None:blocks.append(build_click_block([]))
            result.payload=result.payload[:cm.animation_start]+write_count(len(blocks))+b''.join(blocks)+result.payload[cm.animation_end:]
        if output!='<<none>>':
            cm=CommonEnvelope.parse(result);r=Reader(result.payload,cm.animation_start);blocks=[]
            for _ in range(r.count()):
                detail,raw=animation(r)
                if detail['class_name']!='CAniOutput':blocks.append(raw)
            if output and (output.get('enabled') is True or output.get('expression')):
                blocks.append(label_create.animation_output(output.get('expression',''),output.get('off_text','关'),output.get('on_text','开'),output.get('fields')))
            result.payload=result.payload[:cm.animation_start]+write_count(len(blocks))+b''.join(blocks)+result.payload[cm.animation_end:]
            if output and output.get('numeric_format') is not None:
                fmt=output['numeric_format']
                if not isinstance(fmt,dict) or set(fmt)!={'format','round_half'}:raise ValueError('Invalid label numeric format')
                cm=CommonEnvelope.parse(result)
                projected=cm.project_without_animations();q=LabelRecord.parse(projected)
                q.set_output_number_format(fmt['format'],fmt['round_half'])
                projected.payload=q.to_bytes();result=cm.restore_projected(projected)
        if click != "<<none>>":
            result=set_click_dispatch(result, click is not None)
        CommonEnvelope.parse(result)
        return result
    # 可见度走独立通用通道（CAniVisible 在动画数组内，改动会变长；必须避开下方
    # “Animation bytes changed” 校验 —— 校验只针对不含可见度的常规编辑结果）。
    _vis = changes.pop('visibility', '<<none>>')
    if record.type_id==0x5031 and _vis!='<<none>>':
        from intrinsic_properties import slider_visibility
        record=_apply_visibility(record,None)
        record=slider_visibility(record,_vis or {},variables)
        _vis='<<none>>'
    if record.type_id==0x503d and (_vis!='<<none>>' or 'alarm_object' in changes):
        from intrinsic_properties import alarm_properties
        record=_apply_visibility(record,None)
        record=alarm_properties(record,visibility=(_vis or {}) if _vis!='<<none>>' else None,
                                binding=changes.pop('alarm_object',None),variables=variables)
        _vis='<<none>>'
    # 动画类（0x5028/0x502a）：安全属性/可见度**不在 common 动画数组**（399 工程实证动画数组恒空），
    # 而是藏在 MultiButtonTail.rest / MultiState.tail 的 CString 里 → 走类专属通道（2026-11-22）。
    if record.type_id in (0x5028, 0x502a):
        import anim_vissec as _av
        _sec = changes.pop('enabled_expression', None) if 'enabled_expression' in changes else None
        _einv = changes.pop('enabled_invert', None) if 'enabled_invert' in changes else None
        _eapp = changes.pop('disabled_appearance', None) if 'disabled_appearance' in changes else None
        _visexpr = '<<none>>'
        if _vis != '<<none>>':
            if not _vis or (isinstance(_vis, dict) and not str(_vis.get('expression') or '').strip()):
                _visexpr = ''
            elif isinstance(_vis, dict):
                _visexpr = str(_vis.get('expression') or '')
                if record.type_id == 0x502a and _visexpr.strip() and int(_vis.get('mode') or 0) == 1:
                    # 动画显示只有可见度表达式串；不借用安全属性的取反槽。
                    # mode=1 用已支持的“表达式等于零”条件表达同一显隐语义。
                    _visexpr = '(' + _visexpr + ')=0'
            else:
                _visexpr = str(_vis)
        if _sec is not None or _visexpr != '<<none>>' or _einv is not None or _eapp is not None:
            _kw = {}
            if _sec is not None:
                _kw['security'] = '' if _sec in (None, False) else str(_sec)
            if _visexpr != '<<none>>':
                _kw['visible'] = _visexpr
            # 取反/失效样式：0x5028使用安全CString后的10B尾；0x502a保留其专属布局。
            if record.type_id in (0x5028,0x502a):
                if _einv is not None:
                    _kw['invert'] = bool(_einv)
                if _eapp is not None:
                    _kw['style'] = int(_eapp)
            try:
                if _kw:
                    record = _av.write(record, **_kw)
            except ValueError:
                pass      # 该类没有这个通道
            _vis = '<<none>>'   # 已处理，不再走通用 CAniVisible 通道
    original=copy.deepcopy(record)
    if record.type_id==0x5031 and set(changes)=={'border'}:
        v=changes['border']
        if v is None:v=0
        if v not in (0,1,2):raise ValueError('百分比填充边框类型只能是 0无/1普通/2三维')
        from appearance_patch import _slider_patch
        out = ControlRecord(record.type_id,_slider_patch(record.payload, {'border': v}),record.length_prefix,record.source_offset)
        return _apply_visibility(out, _vis)   # 2026-11-22：border+可见度同批时不能丢可见度
    cm=CommonEnvelope.parse(record)
    if cm.to_record().payload!=record.payload:raise ValueError('Control original roundtrip differs')
    if 'bounds' in changes:
        rect=changes['bounds']
        if not isinstance(rect,list) or len(rect)!=4 or any(type(x)is not int or abs(x)>32768 for x in rect):
            raise ValueError('Invalid positive control bounds: %r' % (rect,))
        # 直线（0x5002）的 bounds 是逻辑参数：横线 t==b、竖线 l==r、负向 l>r/t>b 均合法；其余控件要求正向矩形
        if record.type_id == 0x5002:
            # 直线存的是有方向的两端点：零宽高、反向端点均合法。
            # 数值类型/范围已在上方校验，不能再按正向矩形限制方向。
            _ok_bounds = True
        else:
            _ok_bounds = (rect[0] < rect[2] and rect[1] < rect[3])
        if not _ok_bounds:
            raise ValueError('Invalid positive control bounds: %r' % (rect,))
        if record.type_id in (0x5028,0x502a):
            # 多状态子项各自存了绝对 rect；只缩放不平移会让图像留在原位。
            m=MultiState.parse(record);m.relocate(rect);record=m.to_record()
        else:
            cm.set_rect(rect);record=cm.to_record()
    if 'state_groups' in changes and not {'states', 'levels'} <= changes.keys():
        raise ValueError('state_groups requires states and levels')
    if 'states' in changes:
        if record.type_id not in (0x5028,0x502a):raise ValueError('states requires multi-state button/display')
        n=changes['states']
        if type(n) is not int or not 1<=n<=50:raise ValueError('动画状态数须为 1–50')
        m = MultiState.parse(record)
        if 'state_groups' in changes:
            indices = changes.pop('state_groups')
            if not isinstance(indices, list) or len(indices) != n:
                raise ValueError('原分段位置数组长度与分段点数不一致')
            m.select_state_groups(indices)
            record = m.to_record()
        elif len(m.levels) != n:
            m.set_state_count(n)
            record = m.to_record()
    if 'levels' in changes:
        if record.type_id not in (0x5028, 0x502a):
            raise ValueError('levels requires multi-state button/display')
        from source_contract import segment_order
        m = MultiState.parse(record)
        values = changes['levels']
        if len(values) != len(m.levels):
            raise ValueError(f'分段点数量必须等于状态数（当前 {len(m.levels)} 段）')
        order = segment_order(values)
        m.reorder_states(values, order)
        record = m.to_record()
        for key in ('state_images', 'state_texts', 'state_text_colors', 'state_fills', 'state_fonts', 'state_aligns'):
            if key in changes:
                items = changes[key]
                if len(items) != len(order):
                    raise ValueError(f'{key} 的项目数与分段点数不一致')
                changes[key] = [items[i] for i in order]
    # 多状态图片逐状态写入（2026-11-22 新增，承载 v1 xlsx 的多状态图片能力）：
    # state_images = [容器字节 或 None(清空该状态图) ...]，长度必须等于状态数。
    if 'state_images' in changes:
        if record.type_id not in (0x5028,0x502a):raise ValueError('state_images requires multi-state button/display')
        m=MultiState.parse(record)
        conts=[]
        for i,val in enumerate(changes['state_images']):
            if val is True:
                conts.append(True)
            elif val in (None,'',False):
                conts.append(None)
            else:
                conts.append(_image_container(val))
        m.set_state_images(conts);record=m.to_record()
    # 多状态文本逐状态写入（2026-11-22 新增）：state_texts = [文本 或 None(保留原文本) ...]
    if 'state_texts' in changes:
        if record.type_id not in (0x5028,0x502a):raise ValueError('state_texts requires multi-state button/display')
        m=MultiState.parse(record)
        m.set_state_texts(list(changes['state_texts']));record=m.to_record()
    # 逐态文本颜色（2026-11-26）：state_text_colors=[c0,c1,...]，None=该态不改。
    # 官方 m.texts[态] 是独立的 children 组，各有 set_text_color —— 支持每态不同色
    # （运行绿/停机灰/故障红），这是已验证要求的能力，之前工具只有"统一色"实现。
    if 'state_text_colors' in changes:
        if record.type_id not in (0x5028,0x502a):raise ValueError('state_text_colors requires multi-state button/display')
        m=MultiState.parse(record)
        for idx,col in enumerate(changes['state_text_colors']):
            if col is None or idx>=len(m.texts):continue
            if isinstance(col,list):col=(col[0]<<16)|(col[1]<<8)|col[2]
            cref=_to_cref(int(col))
            for child in m.texts[idx]:
                child.set_text_color(cref)
        record=m.to_record()
    cm=CommonEnvelope.parse(record)
    kind=record.type_id
    for key in ('fill','border'):
        if key in changes and changes[key] is not None and (type(changes[key])is not int or not 0<=changes[key]<=0xffffff):raise ValueError('Colors use integer COLORREF 0..0xffffff or null')
    # 标签/输入框/动画按钮/动画显示：brush/pen vt（@+0，u16）是填充/边线开关（0=无，1=有）
    # 标准按钮(0x5027)例外：brush/pen vt 恒为 1（总有 brush/pen 对象），真正的填充/边线开关
    # 在 ButtonProperties.words[8..11]（每状态 2 开关），由下方 class-specific 处理。
    prefix=bytearray(cm.prefix)
    if kind != 0x5027:
        if 'fill' in changes:
            v=changes['fill']
            if v is None:
                struct.pack_into('<H',prefix,cm.brush_offset,0)
            else:
                struct.pack_into('<H',prefix,cm.brush_offset,1)
                struct.pack_into('<I',prefix,cm.brush_offset+6,_to_cref(v))
        if 'border' in changes:
            v=changes['border']
            if v is None:
                struct.pack_into('<H',prefix,cm.pen_offset,0)
            else:
                struct.pack_into('<H',prefix,cm.pen_offset,1)
                struct.pack_into('<I',prefix,cm.pen_offset+14,_to_cref(v))
        if 'line_width' in changes:
            w=changes['line_width']
            if type(w) is not int or not 1<=w<=30:raise ValueError('line_width 需为 1..30 的整数')
            struct.pack_into('<I',prefix,cm.pen_offset+6,w)    # pen width_x
            struct.pack_into('<I',prefix,cm.pen_offset+10,w)   # pen width_y
        cm.prefix=bytes(prefix)
    symbol = {key: changes.pop(key) for key in ("direction", "tipPercent") if key in changes}
    if symbol:
        edit_symbol(cm, symbol)
    record=cm.to_record()
    if 'radius' in changes:
        if kind!=0x5005:
            raise ValueError('radius requires a rounded rectangle (0x5005)')
        v=changes['radius']
        if isinstance(v,(list,tuple)) and len(v)==2:
            rx,ry=int(v[0]),int(v[1])
        else:
            rx=ry=int(v)
        if not (0<=rx<=999 and 0<=ry<=999):
            raise ValueError('radius must be 0..999 (x,y)')
        if len(cm.content)!=8:
            raise ValueError('rounded rectangle content must be 8 bytes, got %d' % len(cm.content))
        cm.content=struct.pack('<II',rx,ry)
        record=cm.to_record()
        if CommonEnvelope.parse(record).content!=cm.content:
            raise ValueError('rounded rectangle radius roundtrip differs')
    if 'appearance' in changes:
        spec=changes['appearance']
        if not isinstance(spec,dict) or not spec:raise ValueError('appearance needs a non-empty object')
        before=record.payload
        after=patch_appearance(record.type_id,before,spec)
        if len(after)!=len(before):
            # 2026-11-24：组合框使能表达式是变长宽 cstring（示例_组合框 #11 实证「整数 > 0」）。
            # ControlRecord.to_bytes 会按新 payload 长度自动重算长度前缀，所以这里放行 0x503C。
            if record.type_id != 0x503C:
                raise ValueError('appearance edit changed payload length')
            record=ControlRecord(record.type_id,after,write_count(len(after)),record.source_offset)
        else:
            record=ControlRecord(record.type_id,after,record.length_prefix,record.source_offset)
    special=set(changes)-{'bounds','fill','border','line_width','appearance','state_images','state_texts','state_text_colors','radius'}
    # 输入框/按钮的 fill/border 在 class-specific 处理（props/words），需保留到 special
    if kind in (0x5025, 0x5027):
        special |= ({'fill','border'} & set(changes))
    if not special:return _apply_visibility(record, _vis)
    kind=record.type_id
    if kind in (0x5028,0x502a):
        m=MultiState.parse(record)
        if 'mouse_down_source' in changes:
            set_mouse_down_script(m.common, text(changes['mouse_down_source']))
        if 'image' in changes and 'state_images' not in changes:
            if changes['image'] is False:
                # 取消背景图 = 每个状态的图像子项清空（状态数与阈值保留），
                # 等价于属性页把各状态「图像」删掉；文本子项不受影响。
                m.images=[[] for _ in m.images]
            else:
                m.set_images(_image_container(changes['image']))
        if 'text_color' in changes:
            rgb=changes['text_color']
            if type(rgb) is not int or not 0<=rgb<=0xffffff:raise ValueError('text_color needs 0..0xffffff')
            cref=_to_cref(rgb)
            for children in m.texts:
                for child in children:
                    child.set_text_color(cref)
        if 'font' in changes:
            font=changes['font']
            if not isinstance(font,dict) or not font or set(font)-{'height','weight','family'}:raise ValueError('Unknown font property')
            for children in m.texts:
                for child in children:
                    child.font=set_font(child.font,height=font.get('height'),weight=font.get('weight'),family=font.get('family'))
        if 'align' in changes:
            al=changes['align']
            if type(al) is int and 0<=al<=2:h=v=al
            elif isinstance(al,(list,tuple)) and len(al)==2 and all(type(x) is int and 0<=x<=2 for x in al):h,v=al
            else:raise ValueError('align needs 0..2 或 [水平,垂直]')
            for children in m.texts:
                for child in children:
                    hdr=bytearray(child.header)
                    struct.pack_into('<H',hdr,0,h)      # 水平对齐（0左/1中/2右）
                    struct.pack_into('<H',hdr,2,v)
                    child.header=bytes(hdr)
        if 'state_fills' in changes:
            values=changes['state_fills']
            if len(values)!=len(m.levels):raise ValueError('逐态填充数与状态数不一致')
            for i,value in enumerate(values):
                if value is True:continue
                if value is None:m.fills[i]=[2,m.fills[i][1]]
                else:m.fills[i]=[0x10002,_to_cref(value)]
        if 'state_fonts' in changes:
            values=changes['state_fonts']
            if len(values)!=len(m.texts):raise ValueError('逐态字体数与状态数不一致')
            for children,font in zip(m.texts,values):
                if font is None:continue
                for child in children:
                    child.font=set_font(child.font,height=font['height'],weight=700,family='宋体')
        if 'state_aligns' in changes:
            values=changes['state_aligns']
            if len(values)!=len(m.texts):raise ValueError('逐态对齐数与状态数不一致')
            for children,align in zip(m.texts,values):
                if align is None:continue
                for child in children:
                    hdr=bytearray(child.header);struct.pack_into('<HH',hdr,0,*align);child.header=bytes(hdr)
        if 'ensure_text' in changes:
            tpl=changes['ensure_text']
            if isinstance(tpl,str):tpl=bytes.fromhex(tpl)
            if not isinstance(tpl,bytes) or not tpl:raise ValueError('ensure_text needs template text-child bytes(或 hex 字符串)')
            template=MultiChild.parse(Reader(tpl),'text',12)
            m.ensure_texts(template)
        if {'binding','output_binding','bit_display','bit','display_mode','display_bit',
            'output_category','output_bit','same_variable','op','operand','upper','lower','delay','interval'} & set(changes):
            # 0x5028 两个变量（设置变量 + 显示变量），0x502a 只有显示变量
            if kind==0x5028:
                mb=_abtn_edit(MultiButtonTail.parse(m.tail),changes,variables)
                m.tail=mb.to_bytes()
            else:
                if 'output_binding' in changes:
                    raise ValueError('动画显示只有显示变量，请用 binding')
                if str(changes.get('bit_display','')) in ('bit','位','位显示','1'):
                    target=str(changes.get('binding') or '')
                    v=(variables or {}).get(target)
                    if v is not None and v['kind']!=1:
                        raise ValueError('位显示要求整数变量（kind=1 开关/整数），%r 是 kind=%s；浮点/字符会报错' % (target,v['kind']))
                m.tail=_multidis_bind_tail(m.tail,changes.get('binding'),variables,
                                           changes.get('bit_display'),changes.get('bit'))
        if {"levels", "states", "display_mode", "bit_display"} & changes.keys():
            mode = MultiButtonTail.parse(m.tail).input_words[1] if kind == 0x5028 else Reader(m.tail).u32()
            if mode == 1 and len(m.levels) != 2:
                raise ValueError("位显示需要恰好两个状态")
        if special & {'text','unit','minimum','maximum','press_source','release_source','repair_input_metadata'}:
            raise ValueError('Multi-state button/display supports text_color/font/align/ensure_text/bounds/fill/border/states/binding/output_binding/bit_display/bit')
        record=m.to_record()
        if CommonEnvelope.parse(record).to_record().payload!=record.payload:raise ValueError('Changed multi-state roundtrip differs')
        return _apply_visibility(record, _vis)
    projected=cm.project_without_animations()
    # 位图 0x5009：content 就是图片容器，整段替换（原生「装载图片」实测背书，变长安全）
    if kind==0x5009:
        extra=set(changes)-{'bounds','image'}
        if extra:raise ValueError(f'位图仅支持 bounds/image，不支持: {sorted(extra)}')
        if 'image' in changes:
            if changes['image'] is False:raise ValueError('位图控件不能取消图片（它就是图片本身）')
            cm.content=_image_container(changes['image'])
        out=cm.to_record()
        if CommonEnvelope.parse(out).to_record().payload!=out.payload:raise ValueError('位图 roundtrip 不一致')
        return _apply_visibility(out, _vis)
    # 组合框 0x503C：显示栏/下拉栏背景图（勾选位 + mode=3 空占位 / mode=2 真实内嵌图）
    # 2026-11-22 样本实证：安全属性（条件+失效样式）在 content 末尾倒数第10/9字节，
    # 即行高 u32 之前的 when/style 两字节；示例_组合框_安全属性 16 控件覆盖 6 种组合。
    if kind==0x503C:
        extra=set(changes)-{'bounds','image','combo_bg','appearance',
                            'enabled_expression','disabled_when_nonzero','disabled_style'}
        if extra:raise ValueError(f'组合框仅支持 bounds/image/combo_bg/appearance/安全属性，不支持: {sorted(extra)}')
        # 安全属性（表达式变长）优先处理，产出新 record 后重新 parse，
        # 后续图片/外观改动都基于新 record，避免字节错位。
        _sec = {k: changes[k] for k in ('enabled_expression','disabled_when_nonzero','disabled_style')
                if k in changes}
        if _sec:
            import 组合框安全属性 as _cs
            rec = record
            expr = str(_sec['enabled_expression']) if 'enabled_expression' in _sec else None
            when = int(_sec['disabled_when_nonzero']) if 'disabled_when_nonzero' in _sec else None
            sty = int(_sec['disabled_style']) if 'disabled_style' in _sec else None
            record = _cs.set_security(rec, expression=expr, when=when, style=sty)
        # appearance（文本色/行高/奇偶行等）可能已改过 record，必须重新解析，否则改动被丢弃
        cm=CommonEnvelope.parse(record)
        before_content=cm.content
        before_area=combo_image_area(before_content)
        if before_area is None:
            raise ValueError('组合框改写前无法解析背景图区，拒绝写入文件')
        if 'combo_bg' in changes:
            bg=changes['combo_bg']
            show=drop=None
            show_img=drop_img=None
            if isinstance(bg,(list,tuple)) and len(bg)==2:
                show,drop=bg
            elif isinstance(bg,dict):
                show,drop=bg.get('show'),bg.get('drop')
                for key,attr in (('show_image','show_img'),('show_file','show_img'),
                                 ('drop_image','drop_img'),('drop_file','drop_img')):
                    if key not in bg:continue
                    val=bg[key]
                    val=False if val is False else _image_container(val)
                    if attr=='show_img':show_img=val
                    else:drop_img=val
            else:
                raise ValueError('combo_bg 需为 [show,drop] 或 {"show":..,"drop":..,"show_image":..,"drop_image":..}')
            # 给了真实图却没显式给勾选 → 自动勾选该栏
            if show is None and show_img not in (None,False):show=1
            if drop is None and drop_img not in (None,False):drop=1
            cm.content=combo_set_images(cm.content,show,drop,show_img,drop_img)
        elif 'image' in changes:
            # 兼容旧语义：image=False 取消显示栏勾选，其余值写入显示栏真实图
            cm.content=combo_set_images(cm.content,
                                        show=0 if changes['image'] is False else 1,
                                        show_img=False if changes['image'] is False else _image_container(changes['image']))
        out=cm.to_record()
        if CommonEnvelope.parse(out).to_record().payload!=out.payload:raise ValueError('组合框 roundtrip 不一致')
        new_content=CommonEnvelope.parse(out).content
        new_area=combo_image_area(new_content)
        if new_area is None:
            raise ValueError('组合框背景图写入后无法复解析，已拒绝写入文件')
        # 自校验 ①：图片区之外必须逐字节未变（确保只动勾选位与图片区）。
        # 安全属性在改 record 后已并入 before_content，因此表达式变长不会影响此比对。
        if new_content[:before_area['start']]!=before_content[:before_area['start']]:
            raise ValueError('组合框改写动了图片区之前的字节，已拒绝写入文件')
        if new_content[new_area['end']:]!=before_content[before_area['end']:]:
            raise ValueError('组合框改写动了图片区之后的字节，已拒绝写入文件')
        # 自校验 ②：幂等（再写一次同状态必须完全不变）
        if combo_set_images(new_content)!=new_content:
            raise ValueError('组合框背景图改写不幂等，已拒绝写入文件')
        # 自校验 ③：勾选数与容器数必须一致
        if new_area['show']+new_area['drop']!=len(new_area['images']):
            raise ValueError('组合框勾选数与图片容器数不一致，已拒绝写入文件')
        return _apply_visibility(out, _vis)
    # 报警条 0x503D（AlarmScrollBar）：只开放已证实的两支颜色
    if kind==0x503D:
        plugin = PluginControl.parse(record)
        if plugin.kind != 'alarm_bar':
            raise ValueError('该外挂构件无对应的参数写入通道')
        extra=set(changes)-{'bounds','colors','font_height'}
        if extra:raise ValueError(f'报警条仅支持 bounds/colors/font_height，不支持: {sorted(extra)}')
        if 'colors' in changes or 'font_height' in changes:
            st = plugin.checked_core('alarm_bar')
            # 2026-11-24：字号通道此前只在错误文案里声明、未属性映射（convert 已生成 font_height，
            # native 直接拒收导致报警条改字号整批失败）。set_font_height 已实证，补接。
            if 'font_height' in changes and changes['font_height'] is not None:
                fh = int(changes['font_height'])
                if not -200 <= fh <= -6:
                    raise ValueError('报警条字号（lfHeight）需为 -200..-6')
                st.set_font_height(fh)
            if 'colors' in changes:
                if changes.get('colors'):
                    if not isinstance(changes['colors'],dict):
                        raise ValueError('colors 需为 {"fill":[r,g,b],"text":[r,g,b]}')
                    for role,val in changes['colors'].items():
                        if role not in ('fill','fill_color','text','text_color','border','border_color'):
                            raise ValueError(f'报警条颜色只支持 fill/text/border，收到 {role}')
                        # 2026-11-27 修：val=None 表示"清掉这个角色的颜色"，
                        # 直接 set_color(None) 会在 `[int(v) for v in rgb]` 处报
                        # "'NoneType' object is not iterable"。border 清空 → 关掉边线开关。
                        if val is None:
                            if role in ('fill','fill_color'):
                                st.set_fill_visible(False)
                            if role in ('border', 'border_color'):
                                try:
                                    st.set_border_visible(False)
                                except Exception:
                                    pass
                            continue
                        st.set_color(role,val)
                        if role in ('fill','fill_color'):st.set_fill_visible(True)
                        if role in ('border','border_color'):st.set_border_visible(True)

            record = plugin.replace_core(st.to_bytes())
        return _apply_visibility(record, _vis)
    # 百分比填充 0x5031：bounds 走通用段、fill/show_percent/border/font 走 appearance(_slider_patch)，
    # 处理完直接返回——不能再落到类专属判定（0x5031 没有 parsers 记录类）。
    if kind == 0x5031:
        return _apply_visibility(record, _vis)
    parsers={0x5008:LabelRecord,0x5025:InputRecord,0x5027:ButtonArchive}
    if kind not in parsers:raise ValueError('Class-specific edit requires label/input/standard button')
    q=parsers[kind].parse(projected)
    if q.to_bytes()!=projected.payload:raise ValueError('Class original roundtrip differs')
    if 'repair_input_metadata' in changes:
        if kind!=0x5025 or changes['repair_input_metadata'] is not True:raise ValueError('Metadata length repair requires an input and true')
        metadata=InputMetadata.parse(q.common.metadata,q.appearance);metadata.normalize_counts()
        q.common.metadata=metadata.to_bytes();InputMetadata.parse(q.common.metadata)
    if 'image' in changes:
        if changes['image'] is False:
            if kind==0x5025:
                q.disable_images()      # 输入框：两处镜像门控 + 描述符一起清
            else:
                q.disable_image()       # 标签 suffix[3] / 标准按钮 words[0]+words[16]+两层图
        else:
            container=_image_container(changes['image'])
            if kind==0x5008:
                q.appearance_suffix[3]=1        # 背景图门控
                q.background_picture=container
            elif kind==0x5025:
                q.set_images(container)         # 两处镜像同写（漏一处 MCGS 判定不一致）
            else:
                q.set_image(container)          # 内层抬起 + 外层按下，同一张
    if 'text' in changes:
        value=text(changes['text'])
        if kind==0x5008:q.caption=value
        elif kind==0x5027:q.caption.value=q.metadata.properties.caption.value=value
        else:raise ValueError('Caption requires label or button')
    if 'text_color' in changes:
        rgb=changes['text_color']
        if type(rgb) is not int or not 0<=rgb<=0xffffff:raise ValueError('text_color needs 0..0xffffff')
        cref=_to_cref(rgb)
        if kind==0x5008:q.colour=cref
        elif kind==0x5025:q.properties[0]=cref
        elif kind==0x5027:
            q.metadata.properties.words[5]=cref;q.caption_words[1]=cref
        else:raise ValueError('text_color requires label/input/standard button')
    if 'align' in changes or 'valign' in changes:
        al=changes.get('align')
        if al is None:
            h=None
            v=changes['valign']
            if type(v) is not int or not 0<=v<=2:
                raise ValueError('valign 需要 0..2（0 上 / 1 中 / 2 下）')
        else:
            if type(al) is int and 0<=al<=2:h=v=al
            elif isinstance(al,(list,tuple)) and len(al)==2 and all(type(x) is int and 0<=x<=2 for x in al):h,v=al
            else:raise ValueError('align needs 0..2 (水平=垂直) 或 [水平,垂直]')
        if kind==0x5008:
            if h is not None:q.style=q.appearance_prefix[1]=h
            q.appearance_prefix[2]=v
        elif kind==0x5025:
            if h is not None:q.properties[3]=h          # 水平对齐（props[3]）
            md=InputMetadata.parse(q.common.metadata,q.appearance)
            pv=bytearray(md.properties.value)
            if len(pv)<4:raise ValueError('输入框元数据过短，无法定位垂直对齐字段')
            struct.pack_into('<I',pv,0,v)           # 垂直对齐（metadata.properties.value[0]）
            md.properties.value=bytes(pv);md.normalize_counts()
            q.common.metadata=md.to_bytes()
            ap=bytearray(q.appearance)
            if len(ap)<4:raise ValueError('输入框外观过短，无法定位垂直对齐字段')
            struct.pack_into('<I',ap,0,v)           # 垂直对齐（appearance[0]，副本需同步）
            q.appearance=bytes(ap)
            _sync_input_appearance(q)
        elif kind==0x5027:
            if h is not None and v is not None:q.alignment=[h,v]
            elif v is not None:
                q.alignment=[q.alignment[0],v] if len(q.alignment)==2 else [1,v]
            elif h is not None:
                q.alignment=[h,q.alignment[1]] if len(q.alignment)==2 else [h,1]
        else:raise ValueError('align requires label/input/standard button')
    if kind==0x5027 and 'same_attr' in changes:
        # 「相同属性」勾选标志：reserved 窗口 +0x2E（按 blob 末尾反推定位，禁绝对偏移）。
        # 定长 4 字节原地写，不改 blob 长度 → 不破坏 ACE 页结构。true/1=两态联动，false/0=两态独立（默认）。
        sa = changes['same_attr']
        if isinstance(sa, bool):
            sa = 1 if sa else 0
        if sa not in (0, 1):
            raise ValueError('same_attr 只能是 0/1 或 true/false')
        q.metadata.properties.same_attr = sa
    if 'fill' in changes or 'border' in changes:
        if kind==0x5025:
            if 'fill' in changes:
                # 输入框「无填充」用透明魔数（336 样本实测 0x77A470FC），不是 0。
                q.properties[1]=0x77A470FC if changes['fill'] is None else _to_cref(changes['fill'])
            if 'border' in changes:
                b=changes['border']
                q.properties[2]=0 if b is None else b   # 边框类型 0无/1普通/2三维
        elif kind==0x5027:
            if 'fill' in changes:
                v=0 if changes['fill'] is None else _to_cref(changes['fill'])
                q.metadata.properties.words[1]=v;q.metadata.properties.words[6]=v
                s=0 if changes['fill'] is None else 1
                q.metadata.properties.words[8]=s;q.metadata.properties.words[10]=s   # 状态0/1 填充开关
            if 'border' in changes:
                v=0 if changes['border'] is None else _to_cref(changes['border'])
                q.metadata.properties.words[2]=v;q.metadata.properties.words[7]=v
                s=0 if changes['border'] is None else 1
                q.metadata.properties.words[9]=s;q.metadata.properties.words[11]=s   # 状态0/1 边线开关
    if 'font' in changes:
        font=changes['font']
        if not isinstance(font,dict) or not font or set(font)-{'height','weight','family'}:raise ValueError('Unknown font property')
        if 'family' in font and font['family'] not in ('','宋体','SimSun'):raise ValueError('字体名仅支持宋体（默认），其他字体名需原厂设置')
        q.font=change_font(q.font,height=font.get('height'),weight=font.get('weight'))
        if kind==0x5027:q.metadata.properties.font=change_font(q.metadata.properties.font,height=font.get('height'),weight=font.get('weight'))
    if kind==0x5027 and ('up' in changes or 'down' in changes):
        def _cref2(v):
            if v is None:return 0
            if isinstance(v,(list,tuple)):
                r,g,b=(int(x) for x in v[:3]);return _to_cref((r<<16)|(g<<8)|b)
            return _to_cref(v)
        # 标准按钮抬起/按下两状态独立设置。字段归属见 references/02-控件字段字典 §3.4 实测对照。
        # 颜色槽反直觉：填充 words[6]=抬起/words[1]=按下；边线 words[7]=抬起/words[2]=按下；
        # 文字色 words[5]=抬起/caption_words[1]=按下；文本 metadata.caption=抬起/caption=按下。
        for state_key in ('up','down'):
            st=changes.get(state_key)
            if not isinstance(st,dict):continue
            up=(state_key=='up')
            words=q.metadata.properties.words
            if 'text' in st:
                val=text(st['text'])
                if up:q.metadata.properties.caption.value=val
                else:q.caption.value=val
            # 字色：native 历史键 text_color；v2 工程JSON up/down 子对象用 color（规范 §工程JSON字段规范 210-211）。
            # 「相同属性」联动写的是 up.color/down.color，必须兼容，否则导出丢字色（2026-11-22 实测坐实）。
            ck = 'text_color' if 'text_color' in st else ('color' if 'color' in st else None)
            if ck:
                cref=_cref2(st[ck])
                if up:words[5]=cref
                else:q.caption_words[1]=cref
            if 'fill' in st:
                cref=_cref2(st['fill'])
                sw=0 if st['fill'] is None else 1
                if up:words[6]=cref;words[8]=sw
                else:words[1]=cref;words[10]=sw
            if 'border' in st:
                cref=_cref2(st['border'])
                sw=0 if st['border'] is None else 1
                if up:words[7]=cref;words[9]=sw
                else:words[2]=cref;words[11]=sw
            if 'fontSize' in st:
                # 字体块两状态各一：抬起=ButtonProperties.font、按下=ButtonArchive.font；+9 = lfHeight(i32,负)
                pt = int(st['fontSize'])
                lfh = -max(7, min(128, round(pt * 4 / 3)))
                src = q.metadata.properties.font if up else q.font
                buf = bytearray(src)
                if len(buf) < 13:
                    raise ValueError('字体块过短，无法写入字号')
                struct.pack_into('<i', buf, 9, lfh)
                struct.pack_into('<i', buf, 25, 700)
                if up:
                    q.metadata.properties.font = bytes(buf)
                else:
                    q.font = bytes(buf)
            if 'align' in st:
                al=st['align']
                if isinstance(al,(list,tuple)) and len(al)==2:h,v=int(al[0]),int(al[1])
                elif isinstance(al,int):h=v=al
                else:raise ValueError('up/down align needs 0..2 or [h,v]')
                if up:words[12]=h;words[13]=v
                else:q.alignment=[h,v]
            if 'image' in st:
                iv=st['image']
                if up:
                    if iv is False or iv in (None,''):
                        words[0]=0;words[16]=0;q.metadata.properties.picture=b''
                    else:
                        words[0]=1;words[16]=1;q.metadata.properties.picture=_image_container(iv)
                else:
                    if iv is False or iv in (None,''):
                        q.picture=struct.pack("<III",3,0,0)
                    else:
                        q.picture=_image_container(iv)
    if kind==0x5027 and 'same_image' in changes:
        q.metadata.properties.flags_up.items[0]=int(bool(changes['same_image']))
        q.metadata.properties.flags_up.items[2]=int(bool(changes['same_image']))
        if changes['same_image']:
            q.picture=struct.pack('<IIII',2,0,0,0)
    if kind==0x5027 and any(k in changes for k in ('up','down','image','same_image')):
        has_up=bool(q.metadata.properties.words[16] and q.metadata.properties.picture)
        has_down=(len(q.picture)>16 and int.from_bytes(q.picture[:4],'little')==2
                  and int.from_bytes(q.picture[12:16],'little')>0)
        q.metadata.properties.words[0]=int(has_up or has_down)
    # 标准按钮安全属性（2026-11-21 设计要求：功能页"安全属性"）——
    # 必须在输入框 special 分支之前拦下（enabled_expression 与输入框同名）
    if kind == 0x5027:
        _btn = {k: changes.pop(k) for k in ('enabled_expression', 'enabled_invert', 'disabled_appearance') if k in changes}
        if _btn:
            if 'enabled_expression' in _btn:
                q.enabled_expression.value = text(_btn['enabled_expression'])
                q.enable_compiled.value = b''
            if 'enabled_invert' in _btn:
                v = int(_btn['enabled_invert'])
                if v not in (0, 1):
                    raise ValueError('取反只能是 0/1')
                q.enabled_invert = v
            if 'disabled_appearance' in _btn:
                v = int(_btn['disabled_appearance'])
                if v < 0:
                    raise ValueError('失效样式必须 >=0')
                q.disabled_appearance = v
            special -= {'enabled_expression', 'enabled_invert', 'disabled_appearance'} & set(_btn)

    if special & {'unit','binding','minimum','maximum','format','password','enabled_expression','display_mode','display_bit','output_category','output_bit','same_variable','op','operand','upper','lower','delay','interval',
                  'natural_decimal','input_digits','decimals','round_half','disabled_when_nonzero','disabled_style'}:
        if kind!=0x5025:raise ValueError('Input properties require an input control')
        if 'binding' in changes:
            binding = changes['binding']
            name, ident, bound_kind = _resolve_binding(None if binding == '' else binding, variables, '输入框绑定')
            input_kind = bound_kind or 0
            if (q.variable, q.variable_id, q.variable_type) != (name, ident, input_kind):
                if q.variable_type != input_kind and 'format' not in changes:
                    changes['format'] = 0xffffffff if input_kind in (2, 3) else 0
                q.variable = name
                q.properties[5:7] = [ident, input_kind]
                q.expression_cache = b''
        if {'natural_decimal','input_digits','decimals'} & changes.keys():
            from mcs_input_text import unit_slot
            offset=unit_slot(q.appearance,20)[1]+8
            old_width,old_decimals=struct.unpack_from('<2I',q.appearance,offset)
            was_natural=old_decimals==0xffffffff
            natural=changes.get('natural_decimal',was_natural)
            width=changes.get('input_digits',old_width if bool(natural)==was_natural else (0 if natural else 1))
            places=changes.get('decimals',2 if was_natural else old_decimals)
            if type(width) is not int or not (0 if natural else 1)<=width<=16:
                raise ValueError('输入框最大有效位数应为 0..16，最小整数位数应为 1..16')
            if not natural and (type(places) is not int or not 0<=places<=6):
                raise ValueError('固定小数位数应为 0..6')
            appearance=bytearray(q.appearance)
            struct.pack_into('<2I',appearance,offset,width,0xffffffff if natural else places)
            q.appearance=bytes(appearance)
            _sync_input_appearance(q)
        if 'format' in changes:
            # appearance+12：0 十进制 / 1 十六进制 / 2 二进制 / 0xFFFFFFFF 自然（浮点、字符）
            value=changes['format']
            if value not in (0,1,2,0xffffffff):
                raise ValueError('格式只能是 0(十进制)/1(十六进制)/2(二进制)/0xFFFFFFFF(自然)')
            appearance=bytearray(q.appearance)
            struct.pack_into('<I',appearance,12,value)
            q.appearance=bytes(appearance)
            _sync_input_appearance(q)
        if 'password' in changes:
            value=changes['password']
            if value not in (0,1):
                raise ValueError('密码格式只能是 0(明文)/1(密码)')
            appearance=bytearray(q.appearance)
            struct.pack_into('<I',appearance,16,value)
            q.appearance=bytes(appearance)
            _sync_input_appearance(q)
        if 'round_half' in changes:
            # 更新输入框样本控件22(关)/25(开)及用户12-06确认：固定头+8。
            value=changes['round_half']
            if value not in (0,1):raise ValueError('round_half需0/1')
            appearance=bytearray(q.appearance)
            struct.pack_into('<I',appearance,8,int(value))
            q.appearance=bytes(appearance)
            _sync_input_appearance(q)
        if 'enabled_expression' in changes:
            q.enabled_expression=text(changes['enabled_expression'])
            q.expression_cache=b''
        if 'unit' in changes:q.set_unit(text(changes['unit']))
        if special & {'minimum','maximum'}:
            if q.variable_type==3:raise ValueError('Numeric range cannot be applied to a character input')
            low=changes.get('minimum',struct.unpack('<f',q.min_raw)[0]);high=changes.get('maximum',struct.unpack('<f',q.max_raw)[0])
            largest=struct.unpack('<f',bytes.fromhex('ffff7f7f'))[0]
            if not all(type(v)in (int,float) and math.isfinite(v) and abs(v)<=largest for v in (low,high)) or low>high:raise ValueError('Invalid finite input range')
            if 'minimum' in changes:q.min_raw=struct.pack('<f',low)
            if 'maximum' in changes:q.max_raw=struct.pack('<f',high)
        # 安全属性（条件设置/失效样式）与最小值最大值无关，必须独立成块；
        # 原实现误嵌在 minimum/maximum 分支内，导致只改安全属性时静默失效。
        if 'disabled_when_nonzero' in changes:
            v=int(changes['disabled_when_nonzero'])
            if v not in (0,1):raise ValueError('条件设置只能是 0(表达式为0时失效)/1(表达式非0时失效)')
            q.disabled_when_nonzero=v
        if 'disabled_style' in changes:
            v=int(changes['disabled_style'])
            if v not in (0,1,2):raise ValueError('失效样式只能是 0(构件不可见)/1(变灰不可用)/2(加禁用图标)')
            q.disabled_style=v
    # 标准按钮安全属性（2026-11-21 设计要求：功能页"安全属性"）：
    # 使能表达式/取反/失效样式均为 ButtonArchive 原生字段（已在 special 分支前拦下并写入）

    # 标准按钮动作（2026-11-21 设计要求，按 references/02 槽位表）：
    # 槽1=打开窗口 / 槽2=关闭窗口 / 槽4=打印 / 槽6=退出 / 槽7=数据对象操作（modes=0x80000000|N）
    if kind == 0x5027 and ({'window_action', 'data_action', 'system_action'} & set(changes)):
        # 动作槽位在 ButtonArchive 层（action_texts / action_ids / action_modes 三个 Array）
        q.action_texts.clear_values()
        q.action_ids.clear_values(0xFFFFFFFF)
        q.action_modes.clear_values(0)
        DATA_OP_N = {'set1': 0, 'set0': 1, 'invert': 2, 'press_release_1_0': 3, 'press_release_0_1': 4}
        if 'window_action' in changes and changes['window_action']:
            # 支持单个对象或列表（多动作：打开+关闭可同时勾选）
            wa_items = changes['window_action']
            if not isinstance(wa_items, list):
                wa_items = [wa_items]
            for wa in wa_items:
                wa = wa or {}
                wname = text(wa.get('window') or "")
                if not wname:
                    raise ValueError('窗口动作需要窗口名')
                slot = 2 if str(wa.get('action') or "open") == "close" else 1
                wid = wa.get('wid')
                if wid is None:
                    raise ValueError('窗口动作需要窗口 ID（工程JSON openWindow/closeWindow 的 wid）')
                q.action_texts.items[slot].value = wname
                q.action_ids.items[slot] = int(wid) & 0xFFFFFFFF
                q.action_modes.items[slot] = 1
        if 'system_action' in changes and changes['system_action']:
            sa = str(changes['system_action'])
            if sa == 'print':
                q.action_texts.items[4].value = "打印当前屏幕"
                q.action_ids.items[4] = 0xFFFFFFFF
                q.action_modes.items[4] = 1
            elif sa == 'exit':
                q.action_texts.items[6].value = "退出运行环境"
                q.action_ids.items[6] = 0xFFFFFFFF
                q.action_modes.items[6] = 1
            else:
                raise ValueError('未知系统动作：%s' % sa)
        if 'data_action' in changes and changes['data_action']:
            da = changes['data_action'] or {}
            vname = text(da.get('var') or "")
            op = str(da.get('op') or "set1")
            if not vname or op not in DATA_OP_N:
                raise ValueError('数据对象操作需要变量名与合法 op（set1/set0/invert/press_release_1_0/press_release_0_1）')
            target = (variables or {}).get(vname)
            if target is None:
                raise ValueError('数据对象不存在：%s' % vname)
            q.action_texts.items[7].value = vname
            q.action_ids.items[7] = int(target.get('id', target.get('var_id', 0xFFFFFFFF))) & 0xFFFFFFFF
            q.action_modes.items[7] = 0x80000000 | DATA_OP_N[op]
            bit=da.get('bit')
            if bit is not None:
                if target['kind']!=1 or type(bit) is not int or not 0<=bit<=31:raise ValueError('接位动作仅整数变量且位号0..31')
                q.metadata.properties.action_words[1]=1
                q.metadata.properties.action_parameters[2]=0xffffffff
                q.metadata.properties.action_parameters[4]=bit+1
            else:
                q.metadata.properties.action_words[1]=0
                q.metadata.properties.action_parameters[2]=0xffffffff


    for key in ('press_source','release_source'):
        if key in changes:
            if kind!=0x5027:raise ValueError('Native press/release source requires a standard button')
            value=text(changes[key]);owner=q.metadata.properties if key=='press_source' else q
            attr='press_script' if key=='press_source' else 'release_script'
            cache='press_compiled' if key=='press_source' else 'release_compiled'
            if getattr(owner,attr).value!=value:
                getattr(owner,attr).value=value;getattr(owner,cache).value=b''
    projected.payload=q.to_bytes()
    # Reparse both the class body and the animation-bearing native result.
    if parsers[kind].parse(projected).to_bytes()!=projected.payload:raise ValueError('Changed class roundtrip differs')
    out=cm.restore_projected(projected)
    if CommonEnvelope.parse(out).to_record().payload!=out.payload:raise ValueError('Changed common roundtrip differs')
    if CommonEnvelope.parse(out).prefix[cm.animation_start:cm.animation_end]!=cm.prefix[cm.animation_start:cm.animation_end]:raise ValueError('Animation bytes changed')
    return _apply_visibility(out, _vis)

def at_path(controls,path):
    if not isinstance(path,list) or not path or any(type(i)is not int or i<0 for i in path):raise ValueError('Control path requires nonnegative indexes')
    try:
        record=controls[path[0]]
        if len(path)==1:return record
        return at_path(GroupArchive.read_container(record).children,path[1:])
    except IndexError:raise ValueError('Control path outside existing records')

def replace_path(controls,path,replacement):
    if len(path)==1:controls[path[0]]=replacement;return
    group=GroupArchive.read_container(controls[path[0]])
    replace_path(group.children,path[1:],replacement)
    controls[path[0]]=group.to_record()





