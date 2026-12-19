"""Create 0x5008 labels on McgsPro 3.3.6.6354 by cloning the built-in default
module and ticking the features the caller asks for.

Design (matches how the vendor UI works):

  1. every label starts from DEFAULT_LABEL_PAYLOAD — one measured default module
     (pen 黑宽2 / brush 白 / 宋体 -19 加粗 / 居中 / 无动画);
  2. caption / rect / name are then overwritten;
  3. each ticked feature appends ONE animation block, in the vendor's own order.
     "显示输出" and "按钮动作" are separate ticks, never a combined template.

Measured bytes only: the animation blocks come from ANIMATION_TEMPLATES, and the
only edit inside a block is replacing its expression string. CAniOutput and
CAniClick additionally expose their parameters (off/on text, fields, actions).

Tick order (same as the reference project's combined controls):
brush, pen, text_color, hmove, vmove, size, output, input, click, visible, blink
"""
from __future__ import annotations
import struct

from mcs_window_archive import ControlRecord, WindowArchive, write_count
from mcs_input_text import LabelRecord
from 原生界面样式 import CommonEnvelope
import mcgs_templates_336 as T

ACTION_FLAGS = {
    'set1': 0, '置1': 0, 'on': 0,
    'set0': 1, '置0': 1, 'off': 1,
    'invert': 2, '取反': 2, 'toggle': 2,
    'press_release_1_0': 3, '按1松0': 3,
    'press_release_0_1': 4, '按0松1': 4,
}

# 标准按钮固定动作的槽位与文本（336 实测）
SYSTEM_ACTIONS = {
    'strategy': (0, None, None),          # 槽 0 执行策略，text=策略名，id=策略 ID
    'open_window': (1, None, None),       # 槽 1 打开窗口
    'close_window': (2, None, None),      # 槽 2 关闭窗口
    'print': (4, '打印当前屏幕', 0xFFFFFFFF),
    'exit': (6, '退出运行环境', 0xFFFFFFFF),
}
DATA_OBJECT_BIT = 0x80000000
CLICK_SLOTS = 8
FEATURE_ORDER = ['brush', 'pen', 'text_color', 'hmove', 'vmove', 'size',
                 'output', 'input', 'click', 'visible', 'blink']


def text(value):
    """Native CString (FF FE FF + UTF-16LE code units)."""
    if not isinstance(value, str) or '\x00' in value:
        raise ValueError('Text must be a string without NUL')
    from mcs_window_archive import write_cstring
    return write_cstring(value)



def class_ref(name):
    return b'\xff\xff' + struct.pack('<H', 0) + struct.pack('<H', len(name)) + name.encode('ascii')


def _class_ref_end(block):
    return 6 + struct.unpack_from('<H', block, 4)[0]


def _cstring_end(block, pos):
    head = block[pos]
    if head != 0xFF:
        return pos + 1 + head
    marker = struct.unpack_from('<H', block, pos+1)[0]
    if marker == 0xFFFE:
        count = block[pos+3]
        if count == 0xFF:
            count = struct.unpack_from('<H', block, pos+4)[0]
            return pos + 6 + count*2
        return pos + 4 + count*2
    if marker == 0xFFFF:
        size = struct.unpack_from('<I', block, pos+3)[0]
        return pos + 7 + size
    return pos + 3 + marker


def render_animation(feature, expression=None):
    """Clone one measured animation block, replacing its expression string."""
    block = T.ANIMATION_TEMPLATES[feature]
    if expression is None:
        return block
    start = _class_ref_end(block) + 4          # class ref + 1.0f initial value
    end = _cstring_end(block, start)
    return block[:start] + text(expression) + block[end:]


def animation_output(expression='', off_text='关', on_text='开', fields=None):
    if fields is None:
        fields = [1, 0xFFFFFFFF, 0, 0]
    fields = list(fields)
    if len(fields) != 4 or not all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in fields):
        raise ValueError('CAniOutput fields require four unsigned dwords')
    return (class_ref('CAniOutput') + struct.pack('<f', 1.0)
            + text(expression) + text(off_text) + text(on_text)
            + struct.pack('<4I', *fields))


def animation_click(actions):
    """actions: [{'action': 'invert', 'target': '测试1', 'target_id': 5}, ...]"""
    if not isinstance(actions, list) or not actions or len(actions) > CLICK_SLOTS:
        raise ValueError('CAniClick requires 1..8 actions')
    texts = ['']*CLICK_SLOTS
    flags = [0]*CLICK_SLOTS
    ids = [0xFFFFFFFF]*CLICK_SLOTS
    slot = CLICK_SLOTS-1
    for item in actions:
        if not isinstance(item, dict):
            raise ValueError('Each action requires action/target')
        name = item.get('action')
        target = item.get('target')
        target_id = item.get('target_id')
        # 系统动作（2026-11-21 加）：打开/关闭窗口 —— flags=槽号，target=窗口名，target_id=窗口 ID
        if name in ('open_window', 'openWindow', 'close_window', 'closeWindow'):
            sysname = 'open_window' if name in ('open_window', 'openWindow') else 'close_window'
            if not isinstance(target, str) or not target:
                raise ValueError('Window action requires a window name')
            if type(target_id) is not int or not 0 <= target_id <= 0xFFFFFFFF:
                raise ValueError('Window action requires the native window id')
            texts[slot] = target
            flags[slot] = SYSTEM_ACTIONS[sysname][0]
            ids[slot] = target_id
            slot -= 1
            continue
        if name not in ACTION_FLAGS:
            raise ValueError('Unknown action %r; expected one of %s'
                             % (name, sorted(set(ACTION_FLAGS)) | {'open_window', 'close_window'}))
        if not isinstance(target, str) or not target:
            raise ValueError('Action target requires a variable name')
        if type(target_id) is not int or not 0 <= target_id <= 0xFFFFFFFF:
            raise ValueError('Action target_id requires the native variable id')
        texts[slot] = target
        flags[slot] = DATA_OBJECT_BIT | ACTION_FLAGS[name]
        ids[slot] = target_id
        slot -= 1
    out = class_ref('CAniClick') + struct.pack('<f', 1.0) + text('')
    out += struct.pack('<H', CLICK_SLOTS) + b''.join(text(t) for t in texts)
    out += struct.pack('<H', CLICK_SLOTS) + b''.join(struct.pack('<I', v) for v in flags)
    out += struct.pack('<H', CLICK_SLOTS) + b''.join(struct.pack('<I', v) for v in ids)
    out += struct.pack('<H', 0) + struct.pack('<H', 0) + struct.pack('<I', 0)
    return out


def _feature_block(feature, params):
    if params is True or params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError('feature %r requires an object or true' % feature)
    if feature == 'output':
        extra = set(params) - {'expression', 'off_text', 'on_text', 'fields'}
        if extra:
            raise ValueError('Unknown output keys: %s' % sorted(extra))
        return animation_output(params.get('expression', ''),
                                params.get('off_text', '关'),
                                params.get('on_text', '开'),
                                params.get('fields'))
    if feature == 'click':
        extra = set(params) - {'actions', 'expression'}
        if extra:
            raise ValueError('Unknown click keys: %s' % sorted(extra))
        actions = params.get('actions')
        if not actions:
            # 勾选但未配动作：沿用实测的空动作块（8 槽全空）
            return render_animation('click', params.get('expression'))
        return animation_click(actions)
    extra = set(params) - {'expression'}
    if extra:
        raise ValueError('Unknown %s keys: %s' % (feature, sorted(extra)))
    return render_animation(feature, params.get('expression'))


def _to_native_rect(rect, allow_nonpositive=False):
    """[x, y, w, h] -> native (x1, y1, x2, y2).

    底层 set_rect / MultiState.resize 存的是左上角和右下角两个点，不是宽高。
    传错一次，控件就会变成负高度，渲染时整体错位。
    直线（0x5002）的 w/h 是 MCGS 逻辑参数：横线 h=0、竖线 w=0、负值=反向——allow_nonpositive=True 时直通。
    """
    if (not isinstance(rect, (list, tuple)) or len(rect) != 4
            or not all(type(v) is int for v in rect)):
        raise ValueError('rect requires four integers [x, y, width, height]')
    x, y, w, h = rect
    if not allow_nonpositive and (w <= 0 or h <= 0):
        raise ValueError('rect width and height must be positive: %r (allow=%s)' % (rect, allow_nonpositive))
    return [x, y, x + w, y + h]


def build_label(name, caption=None, rect=None, features=None):
    """Clone the default label module and tick the requested features."""
    if not isinstance(name, str) or not name:
        raise ValueError('Label requires a name')
    template = ControlRecord(0x5008, T.DEFAULT_LABEL_PAYLOAD,
                             write_count(len(T.DEFAULT_LABEL_PAYLOAD)), 0)
    cm = CommonEnvelope.parse(template)
    if cm.animations:
        raise ValueError('Default label module unexpectedly carries animations')
    # 默认模块自带占位名，调用方总会改名；这里不依赖任何具体名字。
    projected = cm.project_without_animations()
    q = LabelRecord.parse(projected)
    if q.to_bytes() != projected.payload:
        raise ValueError('Default label module does not roundtrip')

    if caption is not None:
        if not isinstance(caption, str) or '\x00' in caption:
            raise ValueError('caption must be a string without NUL')
        q.caption = caption
        projected.payload = q.to_bytes()
        if LabelRecord.parse(projected).to_bytes() != projected.payload:
            raise ValueError('Caption change does not roundtrip')

    ticks = features or {}
    if not isinstance(ticks, dict):
        raise ValueError('features requires an object')
    unknown = [k for k in ticks if k not in T.FEATURE_CLASSES]
    if unknown:
        raise ValueError('Unknown features %s; available: %s'
                         % (unknown, FEATURE_ORDER))
    blocks = [_feature_block(k, ticks[k]) for k in FEATURE_ORDER if k in ticks]

    prefix = (cm.prefix[:cm.animation_start] + struct.pack('<H', len(blocks))
              + b''.join(blocks) + cm.prefix[cm.animation_end:])
    # 用 caption 改写后的 projected（含新 content），不能回落到模板 cm.content，
    # 否则 caption 会被模板占位文字覆盖。
    pcm = CommonEnvelope.parse(projected)
    payload = prefix + text(name) + pcm.metadata.to_bytes() + pcm.content
    record = ControlRecord(0x5008, payload, write_count(len(payload)), 0)

    check = CommonEnvelope.parse(record)
    if check.name.value != name:
        raise ValueError('Label name does not roundtrip')
    if len(check.animations) != len(blocks):
        raise ValueError('Animation count does not roundtrip')
    if [a['class_name'] for a in check.animations] != [T.FEATURE_CLASSES[k] for k in FEATURE_ORDER if k in ticks]:
        raise ValueError('Animation classes do not roundtrip')
    if LabelRecord.parse(check.project_without_animations()).to_bytes() != check.project_without_animations().payload:
        raise ValueError('Class body does not roundtrip')

    if rect is not None:
        target = _to_native_rect(rect)
        check.set_rect(target)
        record = check.to_record()
        if CommonEnvelope.parse(record).rect != tuple(target):
            raise ValueError('rect does not roundtrip')
    if "click" in ticks:
        from click_actions import set_click_dispatch
        record=set_click_dispatch(record, True)
    return record


def insert_control(window, record, index=None):
    """Insert a control record into a parsed WindowArchive and verify the result."""
    if not isinstance(window, WindowArchive):
        raise ValueError('insert_control requires a parsed WindowArchive')
    controls = list(window.controls)
    if index is None:
        index = len(controls)
    if type(index) is not int or not 0 <= index <= len(controls):
        raise ValueError('Control index outside the existing range')
    controls.insert(index, record)
    candidate = WindowArchive(window.prefix, controls, window.trailer, b'')
    blob = candidate.to_bytes()
    reparsed = WindowArchive.parse(blob)
    if len(reparsed.controls) != len(controls):
        raise ValueError('Inserted window does not roundtrip')
    if reparsed.to_bytes() != blob:
        raise ValueError('Inserted window serialisation differs')
    return candidate


def module_size(module_key):
    """Default width/height from the module, ignoring the template's position."""
    key = resolve_module(module_key)
    module = T.CONTROL_MODULES[key]
    kind_id = int(key.split(':')[0], 16)
    record = ControlRecord(kind_id, module['payload'], write_count(len(module['payload'])), 0)
    cm = CommonEnvelope.parse(record)
    x1, y1, x2, y2 = cm.rect
    return (max(1, x2-x1), max(1, y2-y1))


def auto_layout(sizes, width, height, margin=20, gap=20, occupied=None):
    """Flow-layout the requested sizes inside the window.

    Template positions are never reused; only template sizes are. ``occupied`` is a
    list of native (x1, y1, x2, y2) rects already in the window — the new block is
    placed below them so it cannot overlap existing controls.
    """
    if not sizes:
        return []
    if width <= margin*2 or height <= margin*2:
        raise ValueError('window too small for layout: %dx%d' % (width, height))
    start_y = margin
    if occupied:
        start_y = max(r[3] for r in occupied) + gap
    rows = []
    x, row_h, row = margin, 0, []
    for w, h in sizes:
        if x > margin and x + w > width - margin:
            rows.append((row, row_h))
            x, row_h, row = margin, 0, []
        row.append((x, w, h))
        x += w + gap
        row_h = max(row_h, h)
    if row:
        rows.append((row, row_h))

    total_h = sum(h for _, h in rows) + gap*(len(rows)-1)
    if start_y + total_h > height - margin:
        raise ValueError('layout needs %d px from y=%d but window height is %d'
                         % (total_h, start_y, height))
    y = start_y
    if not occupied:
        y = margin + (height - margin*2 - total_h)//2

    rects = []
    for row, row_h in rows:
        for x, w, h in row:
            rects.append([x, y, w, h])
        y += row_h + gap
    return rects


def _shift_multi_children(payload, kind_id, dx, dy):
    """Translate the absolute coordinates stored inside multi-state children.

    0x5028/0x502a 的每个状态子项（图像/文本）在自己的 header 里存了一份**绝对**
    rect：+16 宽、+20 高、+24 x1、+28 y1、+32 x2、+36 y2。只改外层控件 rect 而不
    平移这些坐标，图像就会留在模板的原位置，看起来和邻居重叠。
    """
    if not dx and not dy:
        return payload
    from 原生界面样式 import MultiState
    rec = ControlRecord(kind_id, payload, write_count(len(payload)), 0)
    state = MultiState.parse(rec)
    moved = 0
    for group in list(state.images) + list(state.texts):
        for child in group:
            header = bytearray(child.header)
            if len(header) < 40:
                raise ValueError('multi-state child header too short to relocate')
            for off, delta in ((24, dx), (32, dx), (28, dy), (36, dy)):
                value = struct.unpack_from('<i', header, off)[0] + delta
                struct.pack_into('<i', header, off, value)
            child.header = bytes(header)
            moved += 1
    if not moved:
        raise ValueError('multi-state control has no child rects to relocate')
    return state.to_record().payload


def set_action(record, slot, text_value, obj_id, mode):
    """按钮动作数组的通用写入：texts 存名字、ids 存对象 ID、modes 存类型。

    336 实测槽位（多组按钮样本）：
      0 执行策略   1 打开窗口   2 关闭窗口   4 打印当前屏幕   6 退出运行环境
      7 数据对象操作（modes = 0x80000000 | N）
    """
    from mcs_button_control import ButtonArchive, CString
    q = ButtonArchive.parse(record)
    texts, ids, modes = q.action_texts, q.action_ids, q.action_modes
    if not (0 <= slot < len(texts.items) == len(ids.items) == len(modes.items)):
        raise ValueError('action slot %r outside the button action arrays' % (slot,))
    current = texts.items[slot]
    if not isinstance(current, CString):
        raise ValueError('button action text slot is not a string array')
    current.value = text_value
    ids.items[slot] = obj_id
    modes.items[slot] = mode
    out = q.to_record()
    check = ButtonArchive.parse(out)
    if (check.action_texts.items[slot].value, check.action_ids.items[slot],
            check.action_modes.items[slot]) != (text_value, obj_id, mode):
        raise ValueError('action does not roundtrip')
    return out


def set_window_action(record, slot, window_name, window_id):
    """标准按钮的「打开窗口」动作：action_modes=1 表示跳窗口。实测槽位 1。"""
    return set_action(record, slot, window_name, window_id, 1)


def set_data_action(record, slot, flag, variable_name, variable_id):
    """标准按钮的「数据对象操作」：槽位 7，action_modes = 0x8000000N。

    N：0=置1、1=置0、2=取反、3=按1松0、4=按0松1（全部实测到）。
    """
    return set_action(record, slot, variable_name, variable_id, flag)


_EXPR_TOKEN = None


def check_expression(expression, variables, where='expression', *, strict=True, warnings=None):
    """MCGS 表达式的最小合法性检查：引用的对象必须存在，字符型不能与数值比较。

    原厂表达式用单等号做比较、允许空格（`总开关=1`、`整数 = 0` 两种都在样本里
    出现过）；真正会被原厂拒绝的是**引用了不存在的对象**和**类型不匹配**的写法，
    例如拿字符型变量跟数字比。

    strict=False（2026-11-22）：引用了工程里没建的变量时**只记警告不抛错**——
    既定规则是「未建但被引用不阻断，红字列出」（对象可能后续由 PLC/变量表补建）。
    """
    import re
    if not isinstance(expression, str):
        raise ValueError('%s must be a string' % where)
    text = expression.strip()
    if not text:
        return
    # 2026-11-22 设计要求：字符串常量必须成对（`"你好"` 合法；`"你好` 是语法错误，
    # 导出时必须**明确提示**，不能当成未定义变量混过去）。
    # 双引号与单引号分别配对检查（引号内的引号不参与计数由朴素计数覆盖常见场景）。
    for _q, _nm in (('"', '双引号'), ("'", '单引号')):
        if text.count(_q) % 2 != 0:
            raise ValueError('%s 字符串常量%s未闭合：%s' % (where, _nm, expression))
    # 字符串字面量里的内容不是对象引用（`"你好"` 曾被当成变量名报错）。
    clean = re.sub(r'"[^"]*"', ' ', text)
    clean = re.sub(r"'[^']*'", ' ', clean)
    names = re.findall(r'[A-Za-z_\u3400-\u9fff][A-Za-z0-9_\u3400-\u9fff]*', clean)
    keywords = {'AND', 'OR', 'NOT', 'TRUE', 'FALSE', 'and', 'or', 'not', 'true', 'false'}
    for token in names:
        if token in keywords:
            continue
        if token.startswith('$') or ('$' + token) in text:
            continue  # $Date/$Time 等系统变量：不在变量表，运行期由原厂解析
        if token not in variables:
            msg = '%s 引用了工程里不存在的对象 %r：%s' % (where, token, expression)
            if strict:
                raise ValueError(msg)
            if warnings is not None:
                warnings.append(msg)
            continue
    match = re.match(r'^\s*([A-Za-z_\u3400-\u9fff][\w\u3400-\u9fff]*)\s*'
                     r'(=|<>|<=|>=|<|>)\s*(-?\d+(?:\.\d+)?)\s*$', text)
    if match:
        name, _op, number = match.groups()
        target = variables.get(name)
        if target is not None and target.get('kind') == 3:
            raise ValueError('%s：%s 是字符型变量，不能与数值 %s 比较（%s）'
                             % (where, name, number, expression))


def set_data_action(record, slot, flag, variable_name, variable_id):
    """标准按钮的「数据对象操作」：槽位 7，action_modes = 0x8000000N。

    N 的取值按原厂动作下拉顺序：0=置1、1=置0、2=取反、3=按1松0、4=按0松1。
    """
    from mcs_button_control import ButtonArchive, CString
    q = ButtonArchive.parse(record)
    texts, ids, modes = q.action_texts, q.action_ids, q.action_modes
    if not (0 <= slot < len(texts.items) == len(ids.items) == len(modes.items)):
        raise ValueError('action slot %r outside the button action arrays' % (slot,))
    current = texts.items[slot]
    if not isinstance(current, CString):
        raise ValueError('button action text slot is not a string array')
    current.value = variable_name
    ids.items[slot] = variable_id
    modes.items[slot] = flag
    out = q.to_record()
    check = ButtonArchive.parse(out)
    if (check.action_texts.items[slot].value, check.action_ids.items[slot],
            check.action_modes.items[slot]) != (variable_name, variable_id, flag):
        raise ValueError('data action does not roundtrip')
    return out


# ---------------------------------------------------------------- generic create

# 只记录、不开放新建/修改的构件：模块字节留在库里，create 明确拒绝。
# 仪表/XY曲线/GIF/二维码 的内部配置（曲线条数、动图帧、二维码内容）尚未解到可安全改写的程度。
RECORD_ONLY = {'0x5032', '0x503d:XYPicture', '0x503d:DrawGif', '0x503d:DrawQRcode'}

ALIASES = {
    'label': '0x5008', '标签': '0x5008', 'text': '0x5008',
    'input': '0x5025', '输入框': '0x5025',
    'button': '0x5027', '标准按钮': '0x5027',
    'multibutton': '0x5028', '动画按钮': '0x5028',
    'multidisplay': '0x502a', '动画显示': '0x502a',
    'curve': '0x502d', 'realtime': '0x502d', '实时曲线': '0x502d',
    'history': '0x502e', '历史曲线': '0x502e',
    'percent': '0x5031', '百分比填充': '0x5031',
    'savedata': '0x5033', '存盘数据浏览': '0x5033', '存盘浏览': '0x5033',
    'meter': '0x5032', '仪表': '0x5032',
    'combo': '0x503c', '组合框': '0x503c',
    'xy': '0x503d:XYPicture', 'XY曲线': '0x503d:XYPicture', 'xycurve': '0x503d:XYPicture',
    'line': '0x5002', '直线': '0x5002',
    'rect': '0x5004', '矩形': '0x5004',
    'roundrect': '0x5005', '圆角矩形': '0x5005',
    'ellipse': '0x5006', '椭圆': '0x5006',
    '三角形': '0x5013', '箭头': '0x501b',
    'bitmap': '0x5009', '位图': '0x5009',
    'qrcode': '0x503d:DrawQRcode', '二维码': '0x503d:DrawQRcode',
    'alarmbar': '0x503d:AlarmScrollBar', '报警条': '0x503d:AlarmScrollBar',
    'alarmtable': '0x503d:AlarmTableView', '报警浏览': '0x503d:AlarmTableView',
    'recipe': '0x503d:DrawRecipe', '配方': '0x503d:DrawRecipe',
    'gif': '0x503d:DrawGif', '动图': '0x503d:DrawGif',
}


def resolve_module(key):
    """Accept a module key, a hex kind, or a human alias."""
    if not isinstance(key, str) or not key:
        raise ValueError('kind requires a module key or alias')
    if key in T.CONTROL_MODULES:
        module_key = key
    else:
        alias = ALIASES.get(key) or ALIASES.get(key.lower())
        if alias:
            module_key = alias
        elif key.lower() in T.CONTROL_MODULES:
            module_key = key.lower()
        else:
            raise ValueError('unknown control kind %r; available: %s'
                             % (key, sorted(T.CONTROL_MODULES)))
    if module_key in RECORD_ONLY:
        raise ValueError('%s 只记录、不开放新建/修改（内部配置未解到可安全改写的程度）'
                         % module_key)
    return module_key


def self_name_slot(cm):
    """定位 3.3.6 的构件自引用，不搜索或替换列名、绑定和显示文本。"""
    from mcs_window_archive import Reader
    kind = cm.record.type_id
    if kind not in (0x502e, 0x5033):
        return None
    r = Reader(cm.content)
    try:
        if kind == 0x502e:
            from 原生趋势样式 import HistoryCurveStyle
            spans = HistoryCurveStyle(cm.content).spans
            r.pos = next(span.offset for span in spans if span.name == '4c')
        else:
            from 当前存盘浏览样式 import parse_current_save_data
            fields = parse_current_save_data(cm.content).metadata
            r.pos = fields['native_name_span'][0]
        start = r.pos
        value, _, wide = r.cstring()
        if not wide or not value or '\x00' in value:
            raise ValueError('无效的内部名称')
        return start, r.pos, value
    except ValueError as error:
        raise ValueError(f'构件 {cm.name.value!r} 无法解析内部名称，停止导出') from error


def verify_control_name(cm):
    slot = self_name_slot(cm)
    if slot and slot[2] != cm.name.value:
        raise ValueError(f'构件名称 {cm.name.value!r} 与内部引用 {slot[2]!r} 不一致')


def rename_control(cm, name):
    if not isinstance(name, str) or not name.strip() or '\x00' in name:
        raise ValueError('构件名称无效')
    slot = self_name_slot(cm)
    if slot and slot[2] != name:
        start, end, _ = slot
        cm.content = cm.content[:start] + text(name) + cm.content[end:]
    cm.name.value = name
    check = CommonEnvelope.parse(cm.to_record())
    if check.name.value != name:
        raise ValueError('Control name does not roundtrip')
    verify_control_name(check)
    return check


def build_control(kind, name, caption=None, rect=None, features=None):
    """Clone a default control module, rename it, then tick the requested features.

    Only 0x5008 currently supports caption edits and animation ticks; every other
    kind is created as the default module with a new name and rectangle.
    """
    module_key = resolve_module(kind)
    kind_id = int(module_key.split(':')[0], 16)
    if kind_id == 0x5008:
        return build_label(name, caption=caption, rect=rect, features=features)
    if caption not in (None, ''):
        raise ValueError('caption editing is only implemented for 0x5008 标签')
    module = T.CONTROL_MODULES[module_key]
    payload = module['payload']
    cm = CommonEnvelope.parse(ControlRecord(kind_id, payload, write_count(len(payload)), 0))
    if cm.animations:
        raise ValueError('default module for %s unexpectedly carries animations' % module_key)
    supported = T.CONTROL_FEATURES.get('0x%04x' % kind_id, [])
    ticks = dict(features or {})
    if not isinstance(ticks, dict):
        raise ValueError('features requires an object')
    states = ticks.pop('states', None)
    if states is not None and kind_id not in (0x5028, 0x502a):
        raise ValueError('states is only valid for 0x5028/0x502a')
    unknown = [k for k in ticks if k not in supported]
    if unknown:
        raise ValueError('control 0x%04x cannot tick %s (supports %s)'
                         % (kind_id, sorted(unknown), supported))
    blocks = [_feature_block(k, ticks[k]) for k in FEATURE_ORDER if k in ticks]
    if blocks:
        prefix = (cm.prefix[:cm.animation_start] + struct.pack('<H', len(blocks))
                  + b''.join(blocks) + cm.prefix[cm.animation_end:])
        raw = prefix + cm.name.to_bytes() + cm.metadata.to_bytes() + cm.content
        cm = CommonEnvelope.parse(ControlRecord(kind_id, raw, write_count(len(raw)), 0))
        if len(cm.animations) != len(blocks):
            raise ValueError('Animation count does not roundtrip')
        if [a['class_name'] for a in cm.animations] != [T.FEATURE_CLASSES[k] for k in FEATURE_ORDER if k in ticks]:
            raise ValueError('Animation classes do not roundtrip')
    check = rename_control(cm, name)
    record = check.to_record()
    if rect is not None:
        target = _to_native_rect(rect, allow_nonpositive=(kind_id == 0x5002))   # 直线逻辑参数允许 0/负
        if kind_id in (0x5028, 0x502a):
            # 多状态构件的每个状态子项在自己的 header 里存了绝对 rect，
            # 必须走 MultiState.resize 一并缩放平移，否则图像会留在模板原位置。
            from 原生界面样式 import MultiState
            state = MultiState.parse(record)
            state.relocate(target)
            record = state.to_record()
            again = MultiState.parse(record)
            for groups in (again.images, again.texts):
                for children in groups:
                    for child in children:
                        cx1, cy1, cx2, cy2 = struct.unpack_from('<4i', child.header, 24)
                        if (cx1, cy1, cx2, cy2) != tuple(target):
                            raise ValueError('multi-state child rect did not follow the control '
                                             '(child=%s control=%s)' % ((cx1, cy1, cx2, cy2), tuple(target)))
            # 同步控件内部 CDrawCell 的 rect 副本（MCGS 打开/保存时会按控件 rect 重算；
            # 不同步则原厂自愈一次，这里主动对齐，保持与原厂保存结果一致）。
            tpl = T.CONTROL_MODULES[module_key]['payload']
            tpl_rect = struct.unpack_from('<4i', tpl, 12)
            cell_head = bytes.fromhex('cd8c9e43') + bytes(8)
            import struct as _st
            old_rect = cell_head + _st.pack('<4i', *tpl_rect)
            new_rect = cell_head + _st.pack('<4i', *target)
            if old_rect in record.payload:
                payload = record.payload.replace(old_rect, new_rect, 1)
                record = ControlRecord(kind_id, payload, write_count(len(payload)), 0)
                check2 = CommonEnvelope.parse(record)
                if check2.rect != tuple(target):
                    raise ValueError('CDrawCell rect sync does not roundtrip')
        else:
            check.set_rect(target)
            record = check.to_record()
        if CommonEnvelope.parse(record).rect != tuple(target):
            raise ValueError('rect does not roundtrip')
    if states is not None:
        from 原生界面样式 import MultiState
        state = MultiState.parse(record)
        if len(state.levels) != int(states):
            state.set_state_count(int(states))
            record = state.to_record()
        if len(MultiState.parse(record).levels) != int(states):
            raise ValueError('state count does not roundtrip')
    final = CommonEnvelope.parse(record)
    verify_control_name(final)
    if final.name.value != name:
        raise ValueError('Control name does not roundtrip')
    if "click" in ticks:
        from click_actions import set_click_dispatch
        record=set_click_dispatch(record, True)
    return record

