"""Canonical Studio v2 source fields. Native manifests/spec/2 are separate formats."""
from copy import deepcopy
import json
import math
import struct
from variable_properties import normalize as normalize_variable_properties

SCHEMA='mcgs-studio/v2'
VARIABLE_TYPES={'整数':'整数','int':'整数','integer':'整数','开关':'整数',
 '浮点数':'浮点数','浮点':'浮点数','数值':'浮点数','float':'浮点数','number':'浮点数',
 '字符串':'字符串','字符':'字符串','string':'字符串','组对象':'组对象','group':'组对象'}
OUTPUT_TYPES={'number':'number','int':'number','float':'number','switch':'switch','string':'string'}
COLOR_FIELDS={'fill','border','color','bg','textColor','oddBg','evenBg'}
CURVE_KINDS=("实时曲线","历史曲线")
CURVE_SOURCE_FIELDS={"_nativeControlName","name","kind","rect","z","template","locked"}

class ContractError(ValueError):pass

def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ContractError('JSON重复键：'+key)
        result[key]=value
    return result

def loads(text):
    return json.loads(text,object_pairs_hook=unique_object,
      parse_constant=lambda value:(_ for _ in ()).throw(ContractError('JSON不允许非有限数值：'+value)))

def segment_order(values):
    native = []
    for value in values:
        if type(value) not in (int, float) or type(value) is float and not math.isfinite(value):
            raise ContractError("分段点必须是有限数值")
        try:
            native.append(struct.unpack("<f", struct.pack("<f", value))[0])
        except (OverflowError, struct.error) as exc:
            raise ContractError("分段点超出浮点数范围") from exc
    if len(set(native)) != len(native):
        raise ContractError("分段点在 MCP 浮点精度下不能重复")
    return sorted(range(len(native)), key=native.__getitem__)


def normalize_animation(control):
    states = control.get("states")
    levels = control.get("levels")
    is_button = control["kind"] == "动画按钮"
    mode = control.get("display_mode" if is_button else "bit_display")
    bit_display = str(mode) in ("bit", "位", "位显示", "1")
    if bit_display:
        bit = control.get("display_bit" if is_button else "bit", 0)
        if type(bit) is not int or not 0 <= bit <= 31:
            raise ContractError("位显示的位号须为 0–31 的整数")
    if states is None and levels is None:
        return
    if states is not None and (not isinstance(states, list) or not 1 <= len(states) <= 50):
        raise ContractError("动画构件须有 1–50 个分段点")
    if levels is not None and (not isinstance(levels, list) or not 1 <= len(levels) <= 50
                               or states is not None and len(levels) != len(states)):
        raise ContractError("levels 须为与状态数量一致的分段点数组")
    count = len(states) if states is not None else len(levels)
    if bit_display and count != 2:
        raise ContractError("位显示需要恰好两个状态")
    values = []
    for i in range(count):
        state = states[i] if states is not None else {}
        if not isinstance(state, dict):
            raise ContractError("状态必须是对象")
        fallback = levels[i] if levels is not None else i
        value = state.get("value", fallback)
        if levels is not None and "value" in state and value != fallback:
            raise ContractError("states[].value 与 levels 不一致")
        values.append(value)
    order = segment_order(values)
    if states is not None:
        control["states"] = [{**states[i], "value": values[i]} for i in order]
        control.pop("levels", None)
    # A legacy levels-only patch uses the native state order as its input order.
    return order


def check_public_windows(windows):
    refs = {w.get("name"): w.get("refWindow", "") for w in windows}
    for name, target in refs.items():
        if not isinstance(target, str) or target and target not in refs:
            raise ContractError(f"窗口 {name} 的公共窗口引用不存在或无效：{target}")
    for name in refs:
        visited = set()
        current = name
        while current:
            if current in visited:
                raise ContractError(f"公共窗口引用存在循环：{name} → {current}")
            visited.add(current)
            current = refs.get(current, "")


def require_project(spec):
    if not isinstance(spec, dict) or spec.get("schema") != SCHEMA:
        raise ContractError(f"请选择 {SCHEMA} 格式的工程 JSON")
    if not isinstance(spec.get("project"), dict) or not isinstance(spec.get("windows"), list):
        raise ContractError("工程 JSON 缺少有效的 project 或 windows")
    return spec


def normalize(spec):
    """Return a canonical copy; conflicting aliases fail without mutating the caller."""
    require_project(spec)
    result=deepcopy(spec);result['schema']=SCHEMA
    def fail(path,message):raise ContractError(path+'：'+message)
    def assign(obj,key,value,path):
        if key in obj and (obj[key]!=value or type(obj[key])!=type(value)):
            fail(path,'字段冲突 '+key+'，请保留一种写法')
        obj[key]=value
    def output_type(value,path):
        if not isinstance(value,str) or value not in OUTPUT_TYPES:fail(path,'输出类型须为switch/number/string')
        return OUTPUT_TYPES[value]
    def visibility(value,path):
        if value is None or value is False:return None
        if isinstance(value,str):return {'expression':value,'mode':0}
        if not isinstance(value,dict):fail(path,'可见度须为对象或null')
        if set(value)-{'expression','mode','enabled'}:fail(path,'可见度存在未定义字段')
        if value.get('enabled') is False:return None
        expr=value.get('expression','');mode=value.get('mode',0)
        if not isinstance(expr,str) or type(mode)is not int or mode not in (0,1):fail(path,'可见度expression须为字符串，mode须为0/1')
        return {'expression':expr,'mode':mode}
    def appearance(obj,path):
        for key in COLOR_FIELDS & obj.keys():
            value=obj[key]
            if value is False:obj[key]=None;continue
            if value is not None and not (isinstance(value,list) and len(value)==3 and all(type(x)is int and 0<=x<=255 for x in value)):
                fail(path+'.'+key,'颜色须为三个0..255整数或null')
    if not isinstance(result.get('project'),dict):fail('project','必须是对象')
    for key in ('windows','variables'):
        if not isinstance(result.get(key),list):fail(key,'必须是数组')
    for i,v in enumerate(result['variables']):
        path='variables['+str(i)+']'
        if not isinstance(v,dict):fail(path,'必须是对象')
        value=v.get('type','整数')
        if not isinstance(value,str) or value not in VARIABLE_TYPES:fail(path+'.type','未知变量类型，禁止自动当字符串写入')
        v['type']=VARIABLE_TYPES[value]
        try:
            v.update(normalize_variable_properties(v, numeric=v['type'] in ('整数','浮点数'),
                                                   scalar=v['type'] != '组对象'))
        except ValueError as error:
            fail(path, str(error))
    variable_types = {v.get("name"): v["type"] for v in result["variables"]}
    for wi,w in enumerate(result['windows']):
        path='windows['+str(wi)+']'
        if not isinstance(w,dict) or not isinstance(w.get('controls'),list):fail(path,'窗口须含controls数组')
        if 'refPublic' in w:
            value=w.pop('refPublic')
            if value is None:value=''
            if isinstance(value,dict):value=value.get('window','')
            if not isinstance(value,str):fail(path+'.refPublic','旧数字引用需改成实际窗口名，不能猜测ID')
            assign(w,'refWindow',value,path)
        if w.get('wid') is None:
            w.pop('wid',None)
        elif type(w['wid']) is not int or not 0 < w['wid'] <= 0x7fffffff:
            fail(path+'.wid','窗口 ID 须为原 MCP 的正整数 iID')
        appearance(w,path)
        for ci,c in enumerate(w['controls']):
            cp=path+'.controls['+str(ci)+']'
            if not isinstance(c,dict):fail(cp,'构件必须是对象')
            kind=c.get('kind')
            c['z']=ci  # MCP serializes controls in array order; browser uses the same derived order.
            if kind in CURVE_KINDS:
                w['controls'][ci]={key:value for key,value in c.items() if key in CURVE_SOURCE_FIELDS}
                continue
            if isinstance(c.get('actions'),list):
                for action in c['actions']:
                    if isinstance(action,dict) and (action.get('target') or action.get('window')):
                        action.pop('target_id',None);action.pop('window_id',None)
            if kind=='标准按钮' and c.get('actions'):
                action_names={a.get('action') or a.get('type') for a in c['actions'] if isinstance(a,dict)}
                channels=[('openWindow',{'openWindow','open_window'}),('closeWindow',{'closeWindow','close_window'}),
                    ('windowAction',{'openWindow','open_window','closeWindow','close_window'}),
                    ('dataAction',{'set1','set0','invert','press_release_1_0','press_release_0_1'}),('systemAction',{'print','exit'})]
                for old,names in channels:
                    if c.get(old) is not None and action_names & names:fail(cp,'actions与'+old+'重复定义同一动作通道')
            appearance(c,cp)
            if kind in ("三角形", "箭头"):
                if c.get("direction", "up") not in ("up", "right", "down", "left"):
                    fail(cp+".direction", "方向须为上、右、下或左")
                percent = c.get("tipPercent", 50)
                if "tipPercent" in c and (kind != "三角形" or type(percent) is not int or not 0 <= percent <= 100):
                    fail(cp+".tipPercent", "仅三角形支持 0 到 100 的整数顶点位置")
            for side in ('up','down'):
                if isinstance(c.get(side),dict):appearance(c[side],cp+'.'+side)
            if isinstance(c.get('states'),list):
                for n,st in enumerate(c['states']):
                    if not isinstance(st,dict):fail(cp+'.states['+str(n)+']','状态必须是对象')
                    appearance(st,cp+'.states['+str(n)+']')
            if kind in ('动画按钮','动画显示'):
                try:normalize_animation(c)
                except ContractError as error:fail(cp,str(error))
                mode = c.get("display_mode" if kind == "动画按钮" else "bit_display")
                if str(mode) in ("bit", "位", "位显示", "1"):
                    binding = c.get("binding")
                    if isinstance(binding, str) and binding in variable_types and variable_types[binding] != "整数":
                        fail(cp, "位显示只使用整数变量")
            if 'visible' in c:
                value=visibility(c.pop('visible'),cp+'.visible')
                if 'visibility' in c:c['visibility']=visibility(c['visibility'],cp+'.visibility')
                assign(c,'visibility',value,cp)
            elif 'visibility' in c:c['visibility']=visibility(c['visibility'],cp+'.visibility')
            if kind=='输入框' and 'binding' in c:assign(c,'inputVar',c.pop('binding'),cp)
            if kind=='标签':
                if 'outputType' in c:c['outputType']=output_type(c['outputType'],cp+'.outputType')
                legacy=c.pop('output',None)
                if legacy is not None:
                    if not isinstance(legacy,dict) or set(legacy)-{'enabled','type','expression','var','offText','onText'}:
                        fail(cp+'.output','旧output包含未支持字段，不能静默丢弃')
                    for old,new in (('enabled','showOutput'),('type','outputType'),('offText','offText'),('onText','onText')):
                        if old in legacy:assign(c,new,output_type(legacy[old],cp+'.output.type') if old=='type' else legacy[old],cp)
                    # expression is authoritative even when explicitly empty; var is only an old fallback.
                    expr=legacy.get('expression',legacy.get('var'))
                    if expr is not None:assign(c,'expression',expr,cp)
                    if legacy.get('var') and 'expression' in legacy and legacy['var']!=legacy['expression']:
                        fail(cp+'.output','var与expression不一致')
                if 'displayVar' in c:
                    old=c.pop('displayVar')
                    if old and 'expression' in c and c['expression']!=old:fail(cp,'displayVar与expression不一致')
                    if 'expression' not in c:c['expression']=old or ''
                    if 'showOutput' not in c:c['showOutput']=bool(old)
                for key in ('expression','offText','onText'):
                    if key in c and not isinstance(c[key],str):fail(cp+'.'+key,'须为字符串，空文本使用空字符串')
                if 'showOutput' in c and type(c['showOutput'])is not bool:fail(cp+'.showOutput','须为布尔值')
                from label_output_format import numeric_format
                try:numeric_format(c)
                except ValueError as error:fail(cp,str(error))
                if 'maxSignificantDigits' in c and not c.get('naturalDecimal',True):
                    c['maxSignificantDigits']=0
            if kind=='输入框':
                for key,low,high in (('maxSignificantDigits',0,16),('minIntegerDigits',1,16),('decimals',0,6)):
                    if key in c and (type(c[key]) is not int or not low<=c[key]<=high):
                        fail(cp+'.'+key,f'须为 {low}..{high} 的整数')
                if 'naturalDecimal' in c and type(c['naturalDecimal']) is not bool:
                    fail(cp+'.naturalDecimal','须为布尔值')
                if 'maxSignificantDigits' in c and not c.get('naturalDecimal',True):
                    c['maxSignificantDigits']=0
            if kind in ('标签', '输入框'):
                if 'showUnit' in c and type(c['showUnit']) is not bool:
                    fail(cp+'.showUnit', '须为布尔值')
                if c.get('unit') is not None and (not isinstance(c['unit'], str) or '\0' in c['unit']):
                    fail(cp+'.unit', '单位须为不含空字符的文本')
                if 'previewMode' in c and c['previewMode'] not in ('auto', 'manual'):
                    fail(cp+'.previewMode', '须为 auto 或 manual')
                if 'previewSample' in c and (not isinstance(c['previewSample'], str) or '\0' in c['previewSample']):
                    fail(cp+'.previewSample', '样值须为不含空字符的文本')
        names = set()
        for c in w["controls"]:
            if "name" in c:
                name = c["name"]
                if not isinstance(name, str) or not name.strip() or "\x00" in name or name in names:
                    fail(path, "构件名称无效或同窗重名")
                names.add(name)
        for c in w["controls"]:
            if c.get("unitLabel") and c["unitLabel"] not in names:
                fail(path, "单位标签引用不存在：" + str(c["unitLabel"]))
        if "editorGroups" in w:
            group_path = path + ".editorGroups"
            available = {c.get("name") for c in w["controls"]
                         if isinstance(c.get("name"), str) and not c.get("locked") and c.get("kind") != "外挂构件"}
            groups = w["editorGroups"]
            if not isinstance(groups, list):
                fail(group_path, "组合须为数组")
            for group in groups:
                if (not isinstance(group, list) or len(group) < 2 or any(not isinstance(name, str) for name in group)
                        or len(set(group)) != len(group) or not set(group) <= available):
                    fail(group_path, "每组须含至少两个未锁定的唯一构件，同一构件只可属于一个组")
                available.difference_update(group)
    check_public_windows(result['windows'])
    return result
