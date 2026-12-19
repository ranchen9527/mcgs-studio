"""Portable McgsPro audit and bounded control/strategy/recipe preparation (3.3.6.6354 / ObjData 12.0).

Never opens an MCP database, launches vendor code or writes an input export.
McgsStu (MCS) is out of scope.
"""
from __future__ import annotations
import argparse
import copy
from functools import cache
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import re
import struct
import sys

sys.dont_write_bytecode = True
NATIVE = Path(__file__).resolve().parent / 'native'
sys.path.insert(0, str(NATIVE))
import mcgs_native_zip as nz
import mcgs_recipe_strategy as st
from mcs_window_archive import WindowArchive
from 窗口事件归档 import 窗口事件

def unwrapped(raw):
    return nz.unpack(raw) if raw.startswith(nz.MARKER) else raw

def wrapped_like(original, plain):
    return nz.pack(plain) if original.startswith(nz.MARKER) else plain

@cache
def pro_format():
    path = Path(__file__).resolve().parents[1] / 'assets/native-cli/scripts/native_format.py'
    spec = importlib.util.spec_from_file_location('mcgs_pro_native_format', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def save(path, data):
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')

class Export:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.index = load(self.directory / 'index.json')
        self.fp = load(self.directory / 'fingerprints.json')
        if self.index['sha256'] != self.fp['sha256']:
            raise ValueError('Export and fingerprints have different baselines')
        self.rows = {(r['table'], str(r['row_key'])): r for r in self.index['rows']}
        if ('System', 'MCGSVER') in self.rows:
            version = unwrapped(self.blob('System', 'MCGSVER', 'lbContext')).decode('utf-16le').rstrip('\0')
            match = re.match(r'McgsPro (\d+\.\d+\.\d+)(?=\D|$)', version)
            self.index['project_version'] = version
            self.index['project_version_tag'] = match.group(1) if match else 'unknown'
            if version.startswith('McgsPro '):
                self.index['project_family'] = 'Pro'
            elif version.startswith('McgsStu '):
                self.index['project_family'] = 'Stu'
            else:
                self.index['project_family'] = 'unrecognized'

    def blob(self, table, key, field):
        info = self.rows[table, str(key)][field]
        path = (self.directory / info['file']).resolve()
        if not path.is_relative_to(self.directory):
            raise ValueError('Export BLOB path escapes its directory')
        raw = path.read_bytes()
        if len(raw) != info['bytes'] or sha(raw) != info['sha256']:
            raise ValueError('Export BLOB fingerprint mismatch')
        return raw

    def strategy_pair(self):
        raw = self.blob('Stgy', '0', 'lbObjects')
        registry_raw = self.blob('System', 'StgyAndTrigger', 'lbContext')
        # Stu may wrap these archives; the measured Pro corpus stores them raw.
        plain, registry_plain = unwrapped(raw), unwrapped(registry_raw)
        nodes, registry = st.parse_strategy_array(plain), st.StrategyAndTrigger.parse(registry_plain)
        if st.serialize_strategy_array(nodes) != plain or registry.serialize() != registry_plain:
            raise ValueError('Strategy containers do not round-trip exactly')
        if st.serialize_strategy_array(registry.strategies) != plain:
            raise ValueError('The two native strategy arrays disagree')
        return nodes, registry, plain, registry_plain

def audit_pro(export):
    result = {'input_sha256': export.index['sha256'], 'project_family': 'Pro',
              'project_version': export.index.get('project_version'), 'software_version_gate': False,
              'project_version_tag': export.index.get('project_version_tag', 'unknown'),
              'picture_format': export.index.get('picture_format', 'unknown'),
              'windows': [], 'unsupported': [], 'source_written': False,
              'native_compile_verified': False, 'native_runtime_verified': False, 'physically_tested': False}
    module = pro_format()
    raw = unwrapped(export.blob('System', 'ObjData', 'lbContext'))
    try:
        values = module.variables(raw)
        if module.pack_variables(values) != raw:
            raise ValueError('Pro ObjData byte roundtrip differs')
        result['object_count'] = len(values)
        result['objects_roundtrip_equal'] = True
    except (ValueError, UnicodeError) as exc:
        result['unsupported'].append({'feature': 'ObjData', 'reason': str(exc)})
    try:
        nodes, registry, _, _ = export.strategy_pair()
        result.update(strategy_count=len(nodes), trigger_count=len(registry.triggers), two_strategy_containers_equal=True)
    except (ValueError, UnicodeError) as exc:
        result['unsupported'].append({'feature': 'strategy_pair', 'reason': str(exc)})
    if ('System', 'MCGS_RECIPE_DATA') in export.rows:
        try:
            names = st.parse_recipe_index(unwrapped(export.blob('System', 'MCGS_RECIPE_DATA', 'lbContext')))
            for name in names:
                raw = unwrapped(export.blob('System', 'MCGS_RECIPE_' + name, 'lbContext'))
                group = st.RecipeGroup.parse(raw)
                if group.name != name or group.serialize() != raw:
                    raise ValueError('Recipe registration/definition mismatch')
            result['recipe_group_count'] = len(names)
        except (ValueError, UnicodeError) as exc:
            result['unsupported'].append({'feature': 'recipes', 'reason': str(exc)})
    for (table, key), row in export.rows.items():
        if table != 'WndUser':
            continue
        try:
            raw = unwrapped(export.blob(table, key, 'lbObjects'))
            window = WindowArchive.parse(raw)
            settings = window.settings()
            if window.to_bytes() != raw or settings.to_bytes() != window.trailer:
                raise ValueError('Pro window/settings byte roundtrip differs')
            event = 窗口事件.解析(settings.event_tail)
            if event.序列化() != settings.event_tail:
                raise ValueError('Pro window events byte roundtrip differs')
            result['windows'].append({'id': key, 'controls': len(window.controls), 'roundtrip_equal': True})
        except (ValueError, UnicodeError) as exc:
            result['unsupported'].append({'table': table, 'key': key, 'reason': str(exc)})
    result['supported_archives_roundtrip'] = not result['unsupported']
    return result

def _audit_basic(export):
    family = export.index.get('project_family')
    if family != 'Pro':
        raise ValueError('This skill supports McgsPro projects only (got family %r); McgsStu is out of scope.' % (family,))
    return audit_pro(export)

def audit(export):
    from collections import Counter
    from 原生界面样式 import CommonEnvelope,GroupArchive,MultiState
    from mcs_input_text import InputRecord,InputMetadata,LabelRecord
    from mcs_button_control import ButtonArchive
    from mcs_plugin_controls import PluginControl,RecipeCore,XYCore
    from 原生趋势样式 import HistoryCurveStyle
    from 当前存盘浏览样式 import parse_current_save_data
    from combo_history_style import parse_combo
    from 报警表原生样式 import AlarmStyle
    from mcs_file_browser import FileBrowserCore
    result=_audit_basic(export)
    result.update(project_family=export.index.get('project_family'),project_version=export.index.get('project_version'),software_version_gate=False)
    counts=Counter();types=Counter();defects=[];opaque_plugins=Counter()
    def equal(a,b):
        if a!=b:raise ValueError('Archive byte roundtrip differs')
    def visit(c,window,path):
        types[hex(c.type_id)]+=1
        try:
            cm=CommonEnvelope.parse(c);equal(cm.to_record().payload,c.payload);counts['common']+=1
            projected=cm.project_without_animations()
            if c.type_id in (0x5008,0x5025,0x5027):
                parser={0x5008:LabelRecord,0x5025:InputRecord,0x5027:ButtonArchive}[c.type_id]
                q=parser.parse(projected);equal(q.to_bytes(),projected.payload)
                equal(cm.restore_projected(projected).payload,c.payload)
                counts[{0x5008:'label',0x5025:'input',0x5027:'button'}[c.type_id]]+=1
                if c.type_id==0x5025:
                    try:InputMetadata.parse(q.common.metadata)
                    except ValueError:defects.append({'window':window,'path':path,'name':cm.name.value,'reason':'stale nested metadata lengths; primary and mirror appearance match; explicit normalize-inputs available'})
            elif c.type_id in (0x5028,0x502a):
                equal(MultiState.parse(c).to_record().payload,c.payload);counts['multi_state']+=1
            elif c.type_id==0x503a:
                g=GroupArchive.parse(c);equal(g.to_record().payload,c.payload);counts['group']+=1
                for i,child in enumerate(g.children):visit(child,window,path+[i])
            elif c.type_id==0x503d:
                p=PluginControl.parse(projected);equal(p.to_record().payload,projected.payload);counts['plugin_envelope']+=1
                lower=p.path.lower()
                if 'recipe' in lower:equal(RecipeCore.parse(p.core).to_bytes(),p.core);counts['recipe_control']+=1
                elif 'xy' in lower:equal(XYCore.parse(p.core).to_bytes(),p.core);counts['xy_control']+=1
                elif 'alarmtableview' in lower:equal(AlarmStyle(p.core).to_bytes(),p.core);counts['alarm_table']+=1
                elif 'filebrowser' in lower:equal(FileBrowserCore.parse(p.core).to_bytes(),p.core);counts['file_browser']+=1
                else:opaque_plugins[p.path]+=1
            elif c.type_id==0x502e:
                equal(HistoryCurveStyle(cm.content).to_bytes(),cm.content);counts['history_curve']+=1
            elif c.type_id==0x5033:
                equal(parse_current_save_data(cm.content).to_bytes(),cm.content);counts['save_data']+=1
            elif c.type_id==0x503c:
                equal(parse_combo(cm.content).to_bytes(),cm.content);counts['combo']+=1
        except (ValueError,UnicodeError) as exc:result['unsupported'].append({'window':window,'control_path':path,'type':hex(c.type_id),'reason':str(exc)})
    for (table,key),row in export.rows.items():
        if table=='WndUser':
            try:
                w=WindowArchive.parse(unwrapped(export.blob(table,key,'lbObjects')))
                for i,c in enumerate(w.controls):visit(c,key,[i])
            except (ValueError,UnicodeError) as exc:result['unsupported'].append({'window':key,'reason':str(exc)})
    registered=[]
    if ('System','MCGS_RECIPE_DATA') in export.rows:
        registered=st.parse_recipe_index(unwrapped(export.blob('System','MCGS_RECIPE_DATA','lbContext')))
    definitions=[]
    for (table,key),row in export.rows.items():
        if table=='System' and key.startswith('MCGS_RECIPE_') and key!='MCGS_RECIPE_DATA':
            try:
                raw=unwrapped(export.blob(table,key,'lbContext'));q=st.RecipeGroup.parse(raw);equal(q.serialize(),raw)
                if key!='MCGS_RECIPE_'+q.name:raise ValueError('Recipe definition name differs from row key')
                definitions.append(q.name)
            except (ValueError,UnicodeError) as exc:result['unsupported'].append({'recipe_row':key,'reason':str(exc)})
    result.update(control_types=dict(types),control_archives_checked=dict(counts),known_input_metadata_length_defects=defects,
                  opaque_plugins_preserved=dict(opaque_plugins),recipe_definition_count=len(definitions),
                  orphan_recipe_definitions_preserved=[n for n in definitions if n not in registered],
                  supported_archives_roundtrip=not result['unsupported'])
    return result

def selected_program(block, action_path=None):
    if action_path is None:
        return st.single_program_action(block)
    if len(action_path)!=3 or any(type(i)is not int or i<0 for i in action_path):
        raise ValueError('Action path must be row,cell,action: three nonnegative indexes')
    row,cell,action=action_path
    try:node=block.fields['rows'][row].fields['cells'][cell].fields['actions'][action]
    except (IndexError,KeyError,TypeError):raise ValueError('Action path does not exist')
    if node is None or node.class_name!='CStgyFuncProg':
        raise ValueError('Selected action is not a native script action')
    return node

def strategy_source(export, name, source_path, output, action_path=None):
    nodes, registry, plain, registry_plain = export.strategy_pair()
    matches = [i for i, node in enumerate(nodes) if node.fields['name'] == name]
    if len(matches) != 1:
        raise ValueError('Strategy name must match exactly one existing native strategy')
    index = matches[0]
    before = selected_program(nodes[index],action_path)
    # Preserve the user's file newlines. The source is the change contract.
    source = Path(source_path).read_bytes().decode('utf-8-sig')
    if not source.strip() or '\x00' in source:
        raise ValueError('Source must be nonempty UTF-8 text without NUL')
    # This byte editor is not the vendor compiler. Preserve supplied source;
    # language legality is verified on the actual Stu/Pro compiler afterwards.
    if before.fields['source'] == source:
        raise ValueError('Source is unchanged; no patch is needed')
    changed = copy.deepcopy(nodes)
    action = selected_program(changed[index],action_path)
    action.fields['source'], action.fields['compiled'] = source, b''
    for i, (old, new) in enumerate(zip(nodes, changed)):
        if i != index and st.serialize_strategy_array([old]) != st.serialize_strategy_array([new]):
            raise ValueError('Unrelated strategy changed')
    updated = copy.deepcopy(registry)
    updated.strategies = changed
    if [st.serialize_trigger_payload(t) for t in updated.triggers] != [st.serialize_trigger_payload(t) for t in registry.triggers]:
        raise ValueError('Trigger changed')
    inverse = copy.deepcopy(changed)
    inverse_action=selected_program(inverse[index],action_path)
    inverse_action.fields['source']=before.fields['source']
    inverse_action.fields['compiled']=before.fields['compiled']
    inv_registry = copy.deepcopy(updated)
    inv_registry.strategies = inverse
    if st.serialize_strategy_array(inverse) != plain or inv_registry.serialize() != registry_plain:
        raise ValueError('Inverse strategy patch is not byte exact')
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    operations = []
    for table, key, field, key_column, filename, original, plain_new in (
        ('Stgy', '0', 'lbObjects', 'iStgyID', 'Stgy_0_lbObjects.bin', export.blob('Stgy','0','lbObjects'), st.serialize_strategy_array(changed)),
        ('System', 'StgyAndTrigger', 'lbContext', 'strName', 'System_StgyAndTrigger_lbContext.bin', export.blob('System','StgyAndTrigger','lbContext'), updated.serialize()),
    ):
        raw = wrapped_like(original, plain_new)
        (out / filename).write_bytes(raw)
        operation = {'action': 'update', 'table': table, 'key_column': key_column,
                     'key': 0 if table == 'Stgy' else key,
                     'before': {field: export.fp['fingerprints'][table][key][field]},
                     'values': {field: {'blob': filename, 'sha256': sha(raw)}}}
        if len(raw) == len(original):
            before_name = 'before-' + filename
            (out / before_name).write_bytes(original)
            operation['before_blob'] = before_name
        operations.append(operation)
    manifest = {'format': 'mcgs-native-bounded-update-v1', 'input_sha256': export.index['sha256'],
                'description': 'Existing strategy source replacement; changed action cache only; both containers',
                'operations': operations}
    save(out / 'manifest.json', manifest)
    proof = {'strategy_name': name, 'strategy_index': index, 'action_path':action_path,
             'before_source_sha256': sha(before.fields['source'].encode('utf-8')),
             'after_source_sha256': sha(source.encode('utf-8')),
             'changed_action_cache_bytes': 0, 'other_strategy_nodes_and_caches_exact': True,
             'all_triggers_exact': True, 'inverse_both_containers_exact': True,
             'candidate_not_database_reread': True, 'mcs_written': False,
             'source_syntax_checked':False,
             'native_compile_verified': False, 'native_runtime_verified': False}
    save(out / 'preparation.json', proof)
    return {'manifest': str(out / 'manifest.json'), **proof}

def recipe_cell(export,name,row,column,value,output):
    if name in ('*',''):
        # 只有一个可解析配方组时自动定位，避免命令行传中文组名被按 ANSI 解码
        found=[]
        for (table,candidate) in export.rows:
            if table!='System' or not candidate.startswith('MCGS_RECIPE_'):continue
            try:found.append((candidate,st.RecipeGroup.parse(unwrapped(export.blob('System',candidate,'lbContext')))))
            except ValueError:continue
        if len(found)!=1:raise ValueError('Group "*" needs exactly one parsable recipe group; got %d'%len(found))
        key,recipe=found[0];name=recipe.name
    else:
        key='MCGS_RECIPE_'+name
        recipe=st.RecipeGroup.parse(unwrapped(export.blob('System',key,'lbContext')))
    original=export.blob('System',key,'lbContext');plain=unwrapped(original)
    if recipe.name!=name or recipe.serialize()!=plain:
        raise ValueError('Recipe identity or original byte roundtrip differs')
    if not 0<=row<len(recipe.records) or not 0<=column<len(recipe.fields):
        raise ValueError('Recipe row/column is outside existing records')
    if '\0' in value:raise ValueError('Recipe value must not contain NUL')
    old=recipe.records[row][column]
    if old==value:raise ValueError('Recipe value unchanged')
    recipe.records[row][column]=value;new_plain=recipe.serialize()
    if st.RecipeGroup.parse(new_plain).serialize()!=new_plain:raise ValueError('Changed recipe roundtrip differs')
    recipe.records[row][column]=old
    if recipe.serialize()!=plain:raise ValueError('Recipe inverse differs')
    out=Path(output).resolve();out.mkdir(parents=True,exist_ok=False)
    raw=wrapped_like(original,new_plain)
    (out/'recipe.bin').write_bytes(raw)
    op={'action':'update','table':'System','key_column':'strName','key':key,'before':{'lbContext':export.fp['fingerprints']['System'][key]['lbContext']},'values':{'lbContext':{'blob':'recipe.bin','sha256':sha(raw)}}}
    if len(raw)==len(original):
        (out/'before-recipe.bin').write_bytes(original);op['before_blob']='before-recipe.bin'
    manifest={'format':'mcgs-native-bounded-update-v1','input_sha256':export.index['sha256'],'operations':[op]}
    save(out/'manifest.json',manifest)
    proof={'input_sha256':export.index['sha256'],'group':name,'row':row,'column':column,'other_fields_and_cells_preserved':True,'inverse_exact':True,'native_compile_verified':False,'native_runtime_verified':False,'source_written':False}
    save(out/'preparation.json',proof)
    return {'manifest':str(out/'manifest.json'),**proof}

def del_controls_patch(export,spec,output):
    """按摘要删除整条构件记录并校验窗口回环。

    spec = {"input_sha256": ..., "deletions": [{"window": "<key>", "sha256": "<控件 payload sha>"}]}
    默认只允许不带动画事件的装饰件。列表对齐入口确认后可删除带功能的整条记录。
    """
    # 2026-11-23：allow_functional=True 时放开「只删装饰件」限制（设计要求：多余构件整体删掉，
    # 已在上层做过二次确认）。默认仍只放行装饰件。
    spec = dict(spec)
    _allow_functional = bool(spec.pop('allow_functional', False))
    align_objects = spec.pop('align_objects', False) is True
    if set(spec)!={'input_sha256','deletions'} or spec['input_sha256']!=export.index['sha256']:
        raise ValueError('Delete spec requires current input_sha256 and deletions')
    if not isinstance(spec['deletions'],list) or not spec['deletions']:
        raise ValueError('Empty deletions list')
    family=export.index.get('project_family')
    if family!='Pro':raise ValueError('This skill supports McgsPro projects only (got family %r)' % (family,))
    from 原生界面样式 import CommonEnvelope
    DECOR={0x5004,0x5005,0x5006,0x5002,0x5009}      # 矩形/圆角矩形/椭圆/直线/位图
    windows={};originals={};removed=[]
    for change in spec['deletions']:
        if set(change)!={'window','sha256'}:
            raise ValueError('Delete operation requires window/sha256')
        key=str(change['window'])
        if key not in windows:
            original=export.blob('WndUser',key,'lbObjects');plain=unwrapped(original)
            w=WindowArchive.parse(plain)
            if w.to_bytes()!=plain:raise ValueError('Window original roundtrip differs')
            windows[key]=w;originals[key]=original
        w=windows[key]
        # 按 payload SHA 定位（不用 path，删多个时索引会变）
        hit=None
        for i,rec in enumerate(w.controls):
            if sha(rec.payload)==change['sha256']:
                hit=i;break
        if hit is None:raise ValueError('Control not found by sha256: %s' % change['sha256'][:12])
        rec=w.controls[hit]
        if rec.type_id == 0x503d and not align_objects:
            from mcs_plugin_controls import PluginControl
            if PluginControl.parse(rec).kind is None:
                raise ValueError('未知外挂构件只允许整块保留')
        if rec.type_id not in DECOR and not (_allow_functional or align_objects):
            raise ValueError('只允许删除装饰件（矩形/圆角矩形/椭圆/直线/位图），当前 0x%04x'
                             '（如需整体对齐 JSON，请传 allow_functional=true）' % rec.type_id)
        if not align_objects and CommonEnvelope.parse(rec).animations:
            raise ValueError('控件带事件/脚本，禁止删除（只允许纯外观装饰件）')
        before=w.to_bytes()
        w.controls.pop(hit)
        after=w.to_bytes()
        # 逆向校验：把控件插回原位，字节必须与删除前完全一致
        w.controls.insert(hit,rec)
        if w.to_bytes()!=before:raise ValueError('Delete inverse changed other bytes')
        w.controls.pop(hit)
        if WindowArchive.parse(after).to_bytes()!=after:raise ValueError('Changed window roundtrip differs')
        removed.append({'window':key,'type':'0x%04x' % rec.type_id})
    from pathlib import Path as _P
    out=_P(output).resolve();out.mkdir(parents=True,exist_ok=False);operations=[]
    for key,w in windows.items():
        filename='window-'+key+'.bin';raw=wrapped_like(originals[key],w.to_bytes())
        (out/filename).write_bytes(raw)
        operation={'action':'update','table':'WndUser','key_column':'iID','key':int(key),
                   'before':{'lbObjects':export.fp['fingerprints']['WndUser'][key]['lbObjects']},
                   'values':{'lbObjects':{'blob':filename,'sha256':sha(raw)}}}
        if len(raw)==len(originals[key]):
            before_name='before-window-'+key+'.bin';(out/before_name).write_bytes(originals[key])
            operation['before_blob']=before_name
        operations.append(operation)
    save(out/'manifest.json',{'format':'mcgs-native-bounded-update-v1',
                              'input_sha256':export.index['sha256'],'operations':operations})
    proof={'removed':removed,'window_count':len(windows),
           'only_decorations':not (_allow_functional or align_objects),'no_events':not align_objects,'inverse_exact':True}
    save(out/'proof.json',proof)
    return {'ok':True,'removed':len(removed),'windows':len(windows),'manifest':str(out/'manifest.json'),'proof':proof}


def controls_patch(export,spec,output):
    import control_patch as cp
    if set(spec)!={'input_sha256','controls'} or spec['input_sha256']!=export.index['sha256']:
        raise ValueError('Control spec requires current input_sha256 and controls')
    if not isinstance(spec['controls'],list) or not spec['controls']:raise ValueError('Empty controls list')
    family=export.index.get('project_family')
    if family!='Pro':raise ValueError('This skill supports McgsPro projects only (got family %r)' % (family,))
    raw=export.blob('System','ObjData','lbContext')
    variables=pro_format().variables(unwrapped(raw))
    variables={v['name']:v for v in variables}
    window_ids=None
    def _window_ids():
        nonlocal window_ids
        if window_ids is None:
            ids={}
            for k in export.fp['fingerprints']['WndUser']:
                try:
                    w=WindowArchive.parse(unwrapped(export.blob('WndUser',k,'lbObjects')))
                    ids[w.settings().properties[1].value]=int(k)
                except Exception:
                    continue
            window_ids=ids
        return window_ids
    windows={};originals={};paths=[];skipped_no_change=[];replacements={}
    for change in spec['controls']:
        if set(change)!={'window','path','sha256','edits'}:raise ValueError('Control operation requires window/path/sha256/edits')
        key=str(change['window']);path=change['path']
        for oldkey,oldpath in paths:
            if oldkey==key and (path[:len(oldpath)]==oldpath or oldpath[:len(path)]==path):raise ValueError('Duplicate or overlapping control paths')
        paths.append((key,path))
        if key not in windows:
            original=export.blob('WndUser',key,'lbObjects');plain=unwrapped(original);w=WindowArchive.parse(plain)
            if w.to_bytes()!=plain:raise ValueError('Window original roundtrip differs')
            windows[key]=w;originals[key]=original
        w=windows[key];record=cp.at_path(w.controls,path)
        if sha(record.payload)!=change['sha256']:raise ValueError('Control preimage SHA differs')
        edits=dict(change['edits']);actions={}
        clear_actions=bool(edits.pop('clear_actions',False))
        button_slots=edits.pop('button_slots',None)
        for _name in ('window_action','system_action','data_action','strategy_action','bit_op'):
            if _name in edits:actions[_name]=edits.pop(_name)
        replacement=cp.edit(record,edits,variables) if edits else record
        if button_slots is not None:
            if actions or clear_actions:
                raise ValueError('Cannot combine slot edits with legacy button action edits')
            from mcs_button_control import patch_action_slots
            replacement=patch_action_slots(replacement,button_slots,_window_ids(),variables)
        if actions or clear_actions:
            if record.type_id!=0x5027:raise ValueError('动作字段只支持标准按钮 0x5027')
            import label_create as lc
            if clear_actions:
                from mcs_button_control import ButtonArchive as _BA
                probe=_BA.parse(replacement)
                for _slot in range(len(probe.action_texts.items)):
                    replacement=lc.set_action(replacement,_slot,'',0,0)
            if 'bit_op' in actions:
                _cfg=actions['bit_op']
                if _cfg is not False:
                    _tgt=(actions.get('data_action') or {}).get('target') if isinstance(actions.get('data_action'),dict) else None
                    if _tgt:
                        _v=variables.get(_tgt)
                        if _v is not None and _v['kind']!=1:
                            raise ValueError('位操作变量必须是整数（kind=1 开关/整数），%r 是 kind=%s' % (_tgt,_v['kind']))
                from mcs_button_control import ButtonArchive as _BA2
                ba=_BA2.parse(replacement);pr=ba.metadata.properties;cfg=actions['bit_op']
                if cfg is False:
                    pr.action_words[1]=0;pr.action_parameters[2]=0xFFFFFFFF;pr.action_parameters[4]=0
                elif isinstance(cfg,dict) and cfg.get('variable'):
                    v=variables.get(cfg['variable'])
                    if v is None:raise ValueError('位号变量不存在：%r' % cfg['variable'])
                    pr.action_words[1]=1;pr.action_parameters[2]=v['id'];pr.action_parameters[4]=0
                else:
                    bit=int(cfg.get('bit',1) if isinstance(cfg,dict) else cfg)
                    if not 0<=bit<=31:raise ValueError('位号需 0..31')
                    pr.action_words[1]=1;pr.action_parameters[2]=0xFFFFFFFF;pr.action_parameters[4]=bit+1
                replacement=ba.to_record()
            if 'strategy_action' in actions:
                a=actions['strategy_action'];nm=a.get('target') if isinstance(a,dict) else a
                sid=a.get('id') if isinstance(a,dict) else None
                if not nm or sid is None:raise ValueError('strategy_action 需要 {"target": "<策略名>", "id": <策略ID>}（离线不解析策略名→ID）')
                replacement=lc.set_action(replacement,0,nm,int(sid),1)
            if 'window_action' in actions:
                # 2026-11-24 兼容：converter 统一产列表 [{"action","window","wid"}]（快档
                # control_patch 就是这个格式），本工具原来只收单个 {"target","action","slot"}，
                # 全档导出会直接 TypeError: unhashable type: 'list'。两种都接受，支持多动作。
                a=actions['window_action']
                ids=_window_ids()
                for it in (a if isinstance(a,list) else [a]):
                    if not isinstance(it,dict):
                        continue
                    tgt=it.get('window') or it.get('target')
                    if not tgt:
                        continue
                    closing=str(it.get('action') or 'open') in ('close','关闭')
                    slot=int(it.get('slot', 2 if closing else 1))
                    wid=ids.get(tgt, it.get('wid'))
                    if wid is None:
                        raise ValueError('窗口 %r 不存在；已知：%s' % (tgt,sorted(ids)))
                    replacement=lc.set_window_action(replacement,slot,tgt,int(wid))
            if 'system_action' in actions:
                t=actions['system_action'];nm=t if isinstance(t,str) else t.get('action')
                if nm not in ('print','exit'):raise ValueError('system_action 只支持 print / exit')
                s_slot,s_text,s_id=lc.SYSTEM_ACTIONS[nm]
                replacement=lc.set_action(replacement,s_slot,s_text,s_id,1)
            if 'data_action' in actions:
                d=actions['data_action']
                # 2026-11-24 兼容：converter 对全档/快档统一产 {"var":名字,"op":动作}
                # （control_patch 通道用的键名），而本工具历来收 {"target","action"}。
                # 两种写法都接受，避免全档导出在标准按钮变量动作上直接失败。
                if isinstance(d,dict) and 'target' not in d and 'var' in d:
                    d={'target': d.get('var'), 'action': d.get('op','set1'), 'slot': d.get('slot',7)}
                if not isinstance(d,dict) or 'target' not in d:raise ValueError('data_action 需要 {"action":...,"target":"<变量名>"}，可带 slot')
                v=variables.get(d['target'])
                if v is None:raise ValueError('变量不存在：%r' % d['target'])
                if v['kind']==0xffffffff:raise ValueError('不能对组对象做数据操作')
                act=d.get('action','set1')
                if act not in lc.ACTION_FLAGS:raise ValueError('未知动作 %r；可选 %s' % (act,sorted(set(lc.ACTION_FLAGS))))
                replacement=lc.set_data_action(replacement,int(d.get('slot',7)),lc.DATA_OBJECT_BIT|lc.ACTION_FLAGS[act],d['target'],v['id'])
        if replacement.payload==record.payload:
            # 2026-11-24：原实现在此 raise「Control operation has no change」，导致
            # **整次导出失败**（浏览器"更新 MCP"直接报错）。语义上空变化 = 该项目无需改动，
            # 应当跳过并如实统计，而不是中断整单（约定：更新 MCP 失败排查）。
            skipped_no_change.append({'window':change.get('window'),'path':change.get('path')})
            continue
        cp.replace_path(w.controls,path,replacement)
        replacements.setdefault(key,[]).append((path,record,replacement))
    # Validate the complete window once, then undo/redo the complete non-overlapping batch.
    # This preserves outside-record/inverse checks without serializing the whole window per control.
    for key,changes in replacements.items():
        w=windows[key];after=w.to_bytes()
        if WindowArchive.parse(after).to_bytes()!=after:raise ValueError('Changed window roundtrip differs')
        for path,record,replacement in reversed(changes):cp.replace_path(w.controls,path,record)
        if w.to_bytes()!=unwrapped(originals[key]):raise ValueError('Control batch inverse changed another record or window field')
        for path,record,replacement in changes:cp.replace_path(w.controls,path,replacement)
        if w.to_bytes()!=after:raise ValueError('Control batch redo differs')
    out=Path(output).resolve();out.mkdir(parents=True,exist_ok=False);operations=[]
    for key,w in windows.items():
        filename='window-'+key+'.bin';raw=wrapped_like(originals[key],w.to_bytes())
        (out/filename).write_bytes(raw)
        operation={'action':'update','table':'WndUser','key_column':'iID','key':int(key),'before':{'lbObjects':export.fp['fingerprints']['WndUser'][key]['lbObjects']},'values':{'lbObjects':{'blob':filename,'sha256':sha(raw)}}}
        if len(raw)==len(originals[key]):
            before_name='before-window-'+key+'.bin';(out/before_name).write_bytes(originals[key]);operation['before_blob']=before_name
        operations.append(operation)
    save(out/'manifest.json',{'format':'mcgs-native-bounded-update-v1','input_sha256':export.index['sha256'],'operations':operations})
    proof={'control_count':len(paths),'changed_control_count':sum(len(v) for v in replacements.values()),'validation_scope':'window_batch','skipped_no_change':skipped_no_change,
           'window_count':len(windows),'outside_target_records_exact':True,'window_fields_and_events_exact':True,'animations_preserved':True,'inverse_replacement_exact':True,'source_written':False,'native_compile_verified':False,'native_runtime_verified':False}
    save(out/'preparation.json',proof)
    return {'manifest':str(out/'manifest.json'),**proof}

def normalize_inputs(export,output):
    import control_patch as cp
    from mcs_input_text import InputRecord,InputMetadata
    from 原生界面样式 import CommonEnvelope,GroupArchive
    changes=[]
    def visit(controls,key,path=()):
        for i,record in enumerate(controls):
            current=list(path)+[i]
            if record.type_id==0x503a:visit(GroupArchive.parse(record).children,key,current)
            if record.type_id!=0x5025:continue
            q=InputRecord.parse(CommonEnvelope.parse(record).project_without_animations())
            try:InputMetadata.parse(q.common.metadata)
            except ValueError:
                changes.append({'window':int(key),'path':current,'sha256':sha(record.payload),'edits':{'repair_input_metadata':True}})
    for (table,key),row in export.rows.items():
        if table=='WndUser':visit(WindowArchive.parse(unwrapped(export.blob(table,key,'lbObjects'))).controls,key)
    if not changes:raise ValueError('No measured stale nested input metadata counts found')
    result=controls_patch(export,{'input_sha256':export.index['sha256'],'controls':changes},output)
    save(Path(output)/'repairs.json',{'scope':'only nested metadata length prefixes; exact primary/mirror appearance required','controls':changes})
    return result

def variables_patch(export, spec, output):
    """变量表变更（改名 / 改属性 / 克隆新增），产出可直接 apply 的 manifest。

    spec:
        {"input_sha256": sha,
         "operations": [
             {"op": "rename", "name": "旧名", "new_name": "新名"},
             {"op": "set",    "name": "变量名", "note": "...", "unit": "...", "initial": "..."},
             {"op": "clone",  "source": "模板变量", "name": "新名", "id": 可选,
                              "note": "...", "unit": "...", "initial": "..."}
         ]}

    只改已有变量的名字/注释/单位/初值/ID，或在同类型变量克隆的基础上新增；
    每条记录的原生 prefix/extension 结构原样保留（不能凭空构造新类型变量）。
    """
    import struct
    from variable_properties import GROUP_SPACE_DEFAULT, SETTINGS, check_pointer, group_save_values, normalize
    pf = pro_format()
    if set(spec) - {'input_sha256', 'operations'} or not spec.get('operations'):
        raise ValueError('Variable spec requires input_sha256 and non-empty operations')
    if spec['input_sha256'] != export.index['sha256']:
        raise ValueError('Variable spec requires current input_sha256')
    family = export.index.get('project_family')
    if family != 'Pro':
        raise ValueError('This skill supports McgsPro projects only (got family %r)' % (family,))
    raw = export.blob('System', 'ObjData', 'lbContext')
    plain = unwrapped(raw)
    original = pf.variables(plain)
    rows = [dict(row) for row in original]
    by_name = {row['name']: row for row in rows}
    touched_initial = set()
    touched_struct = set()   # 2026-11-24：结构字节被显式改写的行（组对象 members/save），跳过"字节不变"校验
    configured = {}
    renamed = {}
    report = []

    def name_of(value):
        if not isinstance(value, str) or not value or '\x00' in value:
            raise ValueError('invalid variable name: %r' % value)
        if len(value) > 128:
            raise ValueError('variable name too long: %r' % value)
        pf.text(value)                      # 编码/长度可行性校验（text 返回 CString 字节）
        return value

    def label_of(value):
        if not isinstance(value, str) or '\x00' in value:
            raise ValueError('invalid text field: %r' % value)
        pf.text(value)
        return value

    def initial_of(row, value):
        value = label_of(value)
        if row['kind'] in (1, 2):
            try:
                float(value)
            except ValueError:
                raise ValueError('numeric variable initial must be a number: %r' % value)
        return value

    def power_hold_of(row, value):
        """2026-11-24 实证：prefix@12(u32 0/1) = MCGS 数据对象属性'变化时自动保存初值'(掉电保持)。
        变化保存的原生记录：勾选的 整数0/浮点数0/字符串0 @12=1，未勾同类 @12=0。
        只改 @12；mid28[12](存盘周期)与它独立(组对象未勾也可为0)，原样保留。"""
        on = value if isinstance(value, bool) else bool(int(value))
        pre = row['prefix']
        if len(pre) < 16:
            raise ValueError('prefix too short for power_hold flag')
        b = bytearray(pre)
        struct.pack_into('<I', b, 12, 1 if on else 0)
        row['prefix'] = bytes(b)
        return on

    for op in spec['operations']:
        if not isinstance(op, dict) or 'op' not in op:
            raise ValueError('Each operation requires op')
        action = op['op']
        if action == '_warn':
            # converter 侧的提示性操作（如组成员尚未建立），只记录不写盘
            report.append({'op': '_warn', 'message': op.get('message', '')})
            continue
        if action == 'rename':
            row = by_name.get(op.get('name')) if isinstance(op.get('name'), str) else None
            if row is None:
                raise ValueError('unknown variable: %r' % op.get('name'))
            new = name_of(op.get('new_name'))
            if new in by_name and by_name[new] is not row:
                raise ValueError('variable name already exists: %r' % new)
            old = row['name']
            del by_name[old]
            row['name'] = new
            by_name[new] = row
            renamed[old] = new
            report.append({'op': 'rename', 'from': old, 'to': new, 'id': row['id']})
        elif action == 'set':
            row = by_name.get(op.get('name')) if isinstance(op.get('name'), str) else None
            if row is None:
                raise ValueError('unknown variable: %r' % op.get('name'))
            extra = set(op) - {'op', 'name', 'note', 'unit', 'initial', 'power_hold', *SETTINGS}
            if extra:
                raise ValueError('unsupported variable fields: %s' % sorted(extra))
            for key in ('note', 'unit'):
                if key in op:
                    row[key] = label_of(op[key])
            if 'initial' in op:
                row['initial'] = initial_of(row, op['initial'])
                touched_initial.add(rows.index(row))
            if 'power_hold' in op:
                power_hold_of(row, op['power_hold'])
                touched_struct.add(rows.index(row))
            if fields := {k: op[k] for k in SETTINGS if k in op}:
                configured.setdefault(row['id'], {}).update(fields)
            report.append({'op': 'set', 'name': row['name'], 'id': row['id'],
                           'fields': [k for k in ('note', 'unit', 'initial', 'power_hold', *SETTINGS) if k in op]})
        elif action == 'clone':
            src = by_name.get(op.get('source')) if isinstance(op.get('source'), str) else None
            if src is None:
                raise ValueError('unknown clone source: %r' % op.get('source'))
            if src['kind'] == 0xffffffff:
                raise ValueError('cloning a group object is not supported (member vector would be duplicated)')
            new = name_of(op.get('name'))
            if new in by_name:
                raise ValueError('variable name already exists: %r' % new)
            row = copy.deepcopy(src)
            row['name'] = new
            new_id = op.get('id')
            if new_id is None:
                new_id = max(item['id'] for item in rows) + 1
            if type(new_id) is not int or not 0 <= new_id <= 0xffffffff:
                raise ValueError('invalid native variable id')
            if any(item['id'] == new_id for item in rows):
                raise ValueError('native variable id already used: %d' % new_id)
            row['id'] = new_id
            for key in ('note', 'unit'):
                if key in op:
                    row[key] = label_of(op[key])
            if 'initial' in op:
                row['initial'] = initial_of(src, op['initial'])
                touched_initial.add(len(rows))
            if 'power_hold' in op:
                power_hold_of(row, op['power_hold'])
                touched_struct.add(len(rows))
            rows.append(row)
            by_name[new] = row
            if fields := {k: op[k] for k in SETTINGS if k in op}:
                configured[new_id] = fields
            report.append({'op': 'clone', 'source': src['name'], 'name': new,
                           'id': new_id, 'kind': src['kind'], 'initial': row['initial']})
        elif action in ('add_group', 'set_group'):
            # 2026-11-24 组对象支持（kind=0xffffffff）：成员存 u32 ID 向量，
            # prefix 用样本实证模板，存盘参数按偏移覆盖；报警/指针化等字段原样保留。
            import mcgs_templates_336 as _T
            import struct as _st

            def _build_group_ext(member_ids, alarm_flag=0, n1_ids=()):
                ids = [int(x) for x in (member_ids or [])]
                if any(x < 0 or x > 0xffffffff for x in ids):
                    raise ValueError('invalid group member id')
                n1 = [int(x) for x in (n1_ids or [])]
                return (b''.join([
                    _st.pack('<I', len(ids)),
                    b''.join(_st.pack('<I', x) for x in ids),
                    _st.pack('<I', int(alarm_flag)),     # alarm_flag（本次固定 0，报警不处理）
                    _st.pack('<I', len(n1)),             # group1 向量（实测全空）
                    b''.join(_st.pack('<I', x) for x in n1),
                    pf.text(''),                         # 空 CString 尾串
                ]))

            def _apply_save_params(prefix, params):
                """把存盘参数写到 prefix 实证偏移；params 缺省保持模板值。
                2026-11-24 按原厂属性页对齐：@20 存盘方式(0不存盘/1定时存储到磁盘/2定时存储到内存)、
                @8 存盘周期×0.1秒、@52 存储空间（磁盘 MB、内存 KB）、@48 空间勾选。
                旧键名 count_limit/save_companion 兼容映射。"""
                b = bytearray(prefix)
                params = group_save_values(params)
                for key, off in pf.GROUP_SAVE_OFFSETS.items():
                    if key in params:
                        val = params[key]
                        if val < 0 or val > 0xffffffff:
                            raise ValueError('invalid save param %s' % key)
                        _st.pack_into('<I', b, off, val)
                return bytes(b)

            if action == 'add_group':
                new = name_of(op.get('name'))
                if new in by_name:
                    raise ValueError('variable name already exists: %r' % new)
                new_id = op.get('id')
                if new_id is None:
                    new_id = max((item['id'] for item in rows), default=-1) + 1
                if type(new_id) is not int or not 0 <= new_id <= 0xffffffff:
                    raise ValueError('invalid native variable id')
                if any(item['id'] == new_id for item in rows):
                    raise ValueError('native variable id already used: %d' % new_id)
                prefix = bytearray(_T.GROUP_VARIABLE_PREFIX)
                _st.pack_into('<I', prefix, 86, new_id)   # prefix 内嵌 id
                if op.get('power_hold'):
                    _st.pack_into('<I', prefix, 12, 1)    # 掉电保持（须在 _apply_save_params 之前，其返回 bytes 不可写）
                prefix = _apply_save_params(bytes(prefix), {'save_space_on': 0, 'save_space': GROUP_SPACE_DEFAULT,
                                                           **(op.get('save') or {})})
                # initial 字段组对象也是 '0'（模板已含），但按 text 重写确保自校验一致
                _, mid = pf.string(prefix, 36)
                init_at = mid + 28
                _, init_end = pf.string(prefix, init_at)
                prefix = bytes(prefix[:init_at]) + pf.text(str(op.get('initial', '0'))) + bytes(prefix[init_end:])
                row = {'id': new_id, 'name': new,
                       'note': label_of(op.get('note', '')), 'unit': label_of(op.get('unit', '')),
                       'kind': 0xffffffff, 'initial': str(op.get('initial', '0')),
                       'prefix': prefix, 'extension': _build_group_ext(op.get('members'))}
                rows.append(row)
                by_name[new] = row
                touched_struct.add(len(rows) - 1)
                report.append({'op': 'add_group', 'name': new, 'id': new_id,
                               'members': len(op.get('members') or [])})
            else:  # set_group
                row = by_name.get(op.get('name')) if isinstance(op.get('name'), str) else None
                if row is None:
                    raise ValueError('unknown variable: %r' % op.get('name'))
                if row['kind'] != 0xffffffff:
                    raise ValueError('set_group requires a group object (kind=0xffffffff)')
                # 成员列表：工程JSON给的是成员名 → 这里要求调用方已转成 id（见 converter）
                if 'members' in op:
                    if 'alarm_flag' in op or 'members1' in op:
                        row['extension'] = _build_group_ext(
                            op['members'], op.get('alarm_flag', 0), op.get('members1') or ())
                    else:
                        existing = row['extension']
                        _, by_member_name, members_end, *_ = pf.variable_extension(row)
                        members = [int(x) for x in op['members']]
                        names = {item['id']: item['name'] for item in rows}
                        encoded = (b''.join(pf.text(names[ident]) for ident in members) if by_member_name else
                                   b''.join(_st.pack('<I', ident) for ident in members))
                        row['extension'] = (_st.pack('<I', len(members)) +
                                            encoded + existing[members_end:])
                if 'save' in op:
                    row['prefix'] = _apply_save_params(row['prefix'], op['save'])
                for key in ('note', 'unit'):
                    if key in op:
                        row[key] = label_of(op[key])
                if 'power_hold' in op:
                    power_hold_of(row, op['power_hold'])
                touched_struct.add(rows.index(row))
                report.append({'op': 'set_group', 'name': row['name'], 'id': row['id'],
                               'fields': [k for k in ('members', 'save', 'note', 'unit', 'power_hold') if k in op]})
        else:
            raise ValueError('unsupported variable op: %r' % action)

    kinds = {row['name']: row['kind'] for row in rows}
    for index, row in enumerate(rows):
        fields = normalize(configured.get(row['id'], {}), numeric=row['kind'] in (1, 2), scalar=row['kind'] != 0xFFFFFFFF)
        if renamed and 'pointer' not in fields:
            pointer = pf.variable_properties(row).get('pointer')
            if pointer:
                updated = {'index': renamed.get(pointer['index'], pointer['index']),
                           'targets': [renamed.get(target, target) for target in pointer['targets']]}
                if updated != pointer:
                    fields['pointer'] = updated
        if fields.get('pointer'):
            check_pointer(row['name'], row['kind'], fields['pointer'], kinds)
        if fields:
            pf.set_variable_properties(row, fields)
            touched_struct.add(index)

    header = getattr(original, 'document_header', struct.pack('<f', 12.0))
    blob = pf.pack_variables(pf.VariableRecords(rows, header))
    back = pf.variables(blob)
    if len(back) != len(rows):
        raise ValueError('variable count changed unexpectedly after packing')
    for index, (before, after) in enumerate(zip(rows, back)):
        if (before['name'], before['id'], before['note'], before['unit'], before['initial']) != \
           (after['name'], after['id'], after['note'], after['unit'], after['initial']):
            raise ValueError('variable roundtrip semantics differ for %r' % before['name'])
        if index not in touched_initial and index not in touched_struct and \
           (before['prefix'] != after['prefix'] or before['extension'] != after['extension']):
            raise ValueError('variable structural bytes changed for %r' % before['name'])

    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    filename = 'ObjData_lbContext.bin'
    new_raw = wrapped_like(raw, blob)
    (out / filename).write_bytes(new_raw)
    operation = {'action': 'update', 'table': 'System', 'key_column': 'strName', 'key': 'ObjData',
                 'before': {'lbContext': export.fp['fingerprints']['System']['ObjData']['lbContext']},
                 'values': {'lbContext': {'blob': filename, 'sha256': sha(new_raw)}}}
    save(out / 'manifest.json', {'format': 'mcgs-native-bounded-update-v1',
                                 'input_sha256': export.index['sha256'],
                                 'operations': [operation]})
    save(out / 'variables-report.json', {'before_count': len(original),
                                         'after_count': len(rows),
                                         'changes': report})
    return {'manifest': str(out / 'manifest.json'),
            'before_count': len(original), 'after_count': len(rows),
            'changes': report, 'source_written': False,
            'native_compile_verified': False}


def strategy_add(export, spec, output):
    """追加用户策略（供按钮调用）：克隆内置最小模板 → 改名/ID → 双容器写回。"""
    import mcgs_strategy_templates_336 as TS
    if set(spec) != {'input_sha256', 'strategies'} or spec['input_sha256'] != export.index['sha256']:
        raise ValueError('Strategy spec requires current input_sha256 and strategies')
    items = spec['strategies']
    if not isinstance(items, list) or not items:
        raise ValueError('Empty strategies list')
    nodes, registry, plain, registry_plain = export.strategy_pair()
    names = {n.fields['name'] for n in nodes}
    base_id = max(n.fields['tail_words'][2] for n in nodes) + 1
    base_tid = max(t.fields['trigger_id'] for t in registry.triggers) + 1
    new_nodes, new_triggers, mapping = list(nodes), list(registry.triggers), []
    for i, it in enumerate(items):
        if set(it) - {'name', 'source', 'comment'}:
            raise ValueError('Strategy item accepts name/source/comment')
        name = it.get('name')
        if not isinstance(name, str) or not name or len(name) > 32 or name in names:
            raise ValueError('Strategy name must be 1..32 chars and unique: %r' % name)
        source = it.get('source') or ''
        if '\x00' in source:
            raise ValueError('source must not contain NUL')
        block = copy.deepcopy(TS.strategy_user_template())
        action = st.single_program_action(block)
        action.fields['source'], action.fields['compiled'] = source, b''
        block.fields['name'] = name
        block.fields['comment'] = it.get('comment') or '供按钮/其他策略调用'
        block.fields['tail_words'][2] = base_id + i
        st.refresh_strategy_metadata_length(block)
        trigger = copy.deepcopy(TS.trigger_user_template())
        trigger.fields['trigger_id'] = base_tid + i
        trigger.fields['strategy_id'] = base_id + i
        new_nodes.append(block); new_triggers.append(trigger); names.add(name)
        mapping.append({'name': name, 'strategy_id': base_id + i,
                        'trigger_id': base_tid + i, 'trigger_type': 3})
    new_plain = st.serialize_strategy_array(new_nodes)
    if st.serialize_strategy_array(st.parse_strategy_array(new_plain)) != new_plain:
        raise ValueError('Changed strategy array does not round-trip')
    updated = copy.deepcopy(registry)
    updated.strategies, updated.triggers = new_nodes, new_triggers
    reg_new = updated.serialize()
    if st.StrategyAndTrigger.parse(reg_new).serialize() != reg_new:
        raise ValueError('Changed strategy registry does not round-trip')
    out = Path(output).resolve(); out.mkdir(parents=True, exist_ok=False)
    operations = []
    for table, key, field, key_column, filename, original, plain_new in (
        ('Stgy', '0', 'lbObjects', 'iStgyID', 'Stgy_0_lbObjects.bin',
         export.blob('Stgy', '0', 'lbObjects'), new_plain),
        ('System', 'StgyAndTrigger', 'lbContext', 'strName',
         'System_StgyAndTrigger_lbContext.bin', export.blob('System', 'StgyAndTrigger', 'lbContext'), reg_new),
    ):
        raw = wrapped_like(original, plain_new)
        (out / filename).write_bytes(raw)
        op = {'action': 'update', 'table': table, 'key_column': key_column,
              'key': 0 if table == 'Stgy' else key,
              'before': {field: export.fp['fingerprints'][table][key][field]},
              'values': {field: {'blob': filename, 'sha256': sha(raw)}}}
        if len(raw) == len(original):
            bn = 'before-' + filename
            (out / bn).write_bytes(original)
            op['before_blob'] = bn
        operations.append(op)
    # Trigger 表索引行：合并进同一份 manifest（strategy_transaction.ps1 一次执行）
    rows = export.index.get('rows', [])
    trig_ids = [int(r['iID']) for r in rows if r.get('table') == 'Trigger' and 'iID' in r]
    next_trg = (max(trig_ids) if trig_ids else 0) + 1
    if next_trg != base_tid:
        raise ValueError("Trigger index and registry IDs disagree")
    trows = []
    for i, mp in enumerate(mapping):
        payload = st.serialize_trigger_payload(new_triggers[len(registry.triggers) + i])
        fname = 'trigger-%d.bin' % mp['strategy_id']
        (out / fname).write_bytes(payload)
        row = {'iID': next_trg + i, 'lStgyID': mp['strategy_id'], 'lType': 3,
               'lbContext': {'blob': fname, 'sha256': sha(payload)}}
        operations.append({'action': 'insert', 'table': 'Trigger', 'key_column': 'iID',
                           'key': next_trg + i, 'values': row})
        trows.append({'iID': next_trg + i, 'lStgyID': mp['strategy_id'], 'lType': 3,
                      'blob': fname, 'sha256': sha(payload)})

    manifest = {'format': 'mcgs-native-bounded-update-v1',
                'input_sha256': export.index['sha256'], 'operations': operations}
    save(out / 'manifest.json', manifest)

    proof = {'strategies_added': mapping, 'strategy_count_before': len(nodes),
             'strategy_count_after': len(new_nodes), 'trigger_count_after': len(new_triggers),
             'strategy_array_roundtrip': True, 'registry_roundtrip': True,
             'trigger_rows_in_manifest': trows,
             'next_step': 'pwsh -File scripts/strategy_transaction.ps1 -Project "<工程>" -Manifest "%s"'
                          % (out / 'manifest.json'),
             'source_written': False, 'native_compile_verified': False}
    save(out / 'preparation.json', proof)
    return {'manifest': str(out / 'manifest.json'), **proof}






def _sync_multidisplay_cell(record, rect):
    """0x502a 内部 CDrawCell 的 rect 跟随控件 rect（克隆模板会残留模板坐标）。"""
    i = record.payload.find(b'\x09\x00CDrawCell')
    if i < 0 or i + 23 + 16 > len(record.payload):
        return record
    payload = (record.payload[:i + 23] + struct.pack('<4i', *rect)
               + record.payload[i + 23 + 16:])
    out = copy.deepcopy(record)
    out.payload = payload
    return out


def create_patch(export, spec, output):
    """按 336 实测模板新建变量与标签构件（336 only）。

    spec:
        {"input_sha256": sha,
         "operations": [
             {"op": "add_variable", "name": "测试", "kind": "string", "initial": "0",
              "note": "", "unit": ""},
             {"op": "add_label", "window": "1", "name": "标签_0", "caption": "标签",
              "rect": [x, y, w, h],
              "output": {"expression": "测试", "off_text": "关", "on_text": "开",
                         "fields": [2, 2, 1, 0]},
              "click": [{"action": "invert", "target": "测试1"}]}
         ]}

    变量来自 mcgs_templates_336 的实测记录模板；标签来自打包的默认标签 payload
    再拼入 CAniOutput / CAniClick。控件与变量一旦生成，仍走 apply 事务写入文件。
    """
    import struct
    import control_patch as cp
    import label_create as lc
    import mcgs_templates_336 as T
    from 原生界面样式 import CommonEnvelope
    pf = pro_format()
    if set(spec) != {'input_sha256', 'operations'} or not spec.get('operations'):
        raise ValueError('Create spec requires input_sha256 and non-empty operations')
    if spec['input_sha256'] != export.index['sha256']:
        raise ValueError('Create spec requires current input_sha256')
    if export.index.get('project_family') != 'Pro':
        raise ValueError('This skill supports McgsPro projects only')
    if export.index.get('project_version_tag') != '3.3.6':
        raise ValueError('create is measured on McgsPro 3.3.6 only (got %r)'
                         % export.index.get('project_version_tag'))

    raw = export.blob('System', 'ObjData', 'lbContext')
    plain = unwrapped(raw)
    original = pf.variables(plain)
    rows = [dict(row) for row in original]
    by_name = {row['name']: row for row in rows}
    next_id = max((row['id'] for row in rows), default=-1) + 1
    variable_report = []
    variables_changed = False
    from variable_properties import normalize, check_pointer
    configured = {}

    for op in spec['operations']:
        if not isinstance(op, dict):
            raise ValueError('Each operation requires a dict')
        action = op.get('op')
        if action == 'add_variable':
            name = op.get('name')
            if not isinstance(name, str) or not name or '\x00' in name:
                raise ValueError('add_variable requires a name')
            if name in by_name and not op.get('update_existing'):
                # 2026-11-22：变量已存在时**跳过而不是整批失败**（导出可重复执行；
                # 之前重复导出会因「variable name already exists」直接中断）。
                variable_report.append({'name': name, 'skipped': 'already_exists',
                                        'id': by_name[name].get('id')})
                continue
            kind = op.get('kind')
            if isinstance(kind, str):
                if kind not in T.KIND_ALIASES:
                    raise ValueError('unknown variable kind: %r' % kind)
                kind = T.KIND_ALIASES[kind]
            if kind not in T.VARIABLE_RECORDS:
                raise ValueError('variable kind must be one of %s' % sorted(T.VARIABLE_RECORDS))
            fields = normalize(op, numeric=kind in (1, 2), scalar=True)
            if name in by_name:
                row = by_name[name]
                if row['kind'] != kind:
                    raise ValueError(f"模板变量 {name} 的类型与工程不符")
                for key in ('initial', 'note', 'unit'):
                    if key in op and row[key] != str(op[key]):
                        row[key] = str(op[key])
                        variables_changed = True
                if 'power_hold' in op and pf.u32(row['prefix'], 12) != int(op['power_hold']):
                    prefix = bytearray(row['prefix'])
                    struct.pack_into('<I', prefix, 12, int(op['power_hold']))
                    row['prefix'] = bytes(prefix)
                    variables_changed = True
                if fields:
                    configured[name] = fields
                continue
            template = T.VARIABLE_RECORDS[kind]
            initial = op.get('initial', '0')
            if kind in (1, 2):
                try:
                    float(initial)
                except (TypeError, ValueError):
                    raise ValueError('numeric initial must be a number: %r' % initial)
            explicit = op.get('id')
            if explicit is None:
                new_id = next_id
            else:
                if type(explicit) is not int or explicit < 0:
                    raise ValueError('invalid native variable id')
                if any(item['id'] == explicit for item in rows):
                    raise ValueError('native variable id already used: %d' % explicit)
                new_id = explicit
            next_id = max(next_id, new_id + 1)
            prefix_new = template['prefix']
            if op.get('power_hold') and len(prefix_new) >= 16:
                _b = bytearray(prefix_new)
                struct.pack_into('<I', _b, 12, 1)   # 变化时自动保存初值（掉电保持）
                prefix_new = bytes(_b)
            row = {'name': name, 'note': op.get('note', ''), 'unit': op.get('unit', ''),
                   'kind': kind, 'initial': str(initial), 'prefix': prefix_new,
                   'extension': template['extension'], 'id': new_id}
            rows.append(row)
            by_name[name] = row
            variables_changed = True
            if fields:
                configured[name] = fields
            variable_report.append({'name': name, 'id': new_id, 'kind': kind, 'initial': row['initial']})
        elif action in ('add_label', 'add_control'):
            continue
        else:
            raise ValueError('unsupported create op: %r' % action)

    kinds = {row['name']: row['kind'] for row in rows}
    for name, fields in configured.items():
        if fields.get('pointer'):
            check_pointer(name, kinds[name], fields['pointer'], kinds)
        row = by_name[name]
        if any(pf.variable_properties(row).get(k) != value for k, value in fields.items()):
            pf.set_variable_properties(row, fields)
            variables_changed = True

    new_obj_blob = None
    if variables_changed:
        header = getattr(original, 'document_header', struct.pack('<f', 12.0))
        blob = pf.pack_variables(pf.VariableRecords(rows, header))
        back = pf.variables(blob)
        if [r['name'] for r in back] != [r['name'] for r in rows]:
            raise ValueError('variable order changed after packing')
        for before, after in zip(rows, back):
            if (before['name'], before['id'], before['kind'], before['initial']) != \
               (after['name'], after['id'], after['kind'], after['initial']):
                raise ValueError('variable roundtrip differs for %r' % before['name'])
        new_obj_blob = wrapped_like(raw, blob)
        by_name = {row['name']: row for row in back}

    # --- 预扫描：没有显式 rect 的控件按窗口尺寸自动布局（模板坐标一律不参考）
    window_ids = {}
    for (table, key), row in export.rows.items():
        if table == 'WndUser':
            window_ids[row.get('strName')] = int(key)
    layout_plan = {}
    pending_by_window = {}
    for op in spec['operations']:
        if op.get('op') not in ('add_label', 'add_control'):
            continue
        if op.get('rect'):
            continue
        pending_by_window.setdefault(str(op.get('window', '')), []).append(op)
    for key, items in pending_by_window.items():
        if ('WndUser', key) not in export.rows:
            raise ValueError('unknown window: %r' % key)
        window_blob = export.blob('WndUser', key, 'lbObjects')
        window_obj = WindowArchive.parse(unwrapped(window_blob))
        props = window_obj.settings().properties
        if len(props) < 8:
            raise ValueError('window %s has no size properties' % key)
        width, height = int(props[6].value), int(props[7].value)
        occupied = []
        for existing in window_obj.controls:
            try:
                occupied.append(CommonEnvelope.parse(existing).rect)
            except (ValueError, UnicodeError):
                pass
        sizes = []
        for op in items:
            if op.get('size'):
                size = op['size']
                if (not isinstance(size, (list, tuple)) or len(size) != 2
                        or not all(type(v) is int and v > 0 for v in size)):
                    raise ValueError('size requires two positive integers [w, h]')
                sizes.append((size[0], size[1]))
            else:
                module_key = '0x5008' if op['op'] == 'add_label' else op.get('kind')
                sizes.append(lc.module_size(module_key))
        rects = lc.auto_layout(sizes, width, height, occupied=occupied)
        for op, rect in zip(items, rects):
            layout_plan[id(op)] = rect

    windows = {}
    originals = {}
    existing_names={}
    inserted={}
    label_report = []
    _expr_warnings = []      # 表达式里引用了未建对象的警告（不阻断创建，2026-11-22）
    for op in spec['operations']:
        if op.get('op') not in ('add_label', 'add_control'):
            continue
        kind_key = '0x5008' if op.get('op') == 'add_label' else op.get('kind')
        module_key = lc.resolve_module(kind_key)
        kind_id = int(module_key.split(':')[0], 16)
        key = str(op.get('window', ''))
        if not key:
            raise ValueError('add_label requires a window id')
        if ('WndUser', key) not in export.rows:
            raise ValueError('unknown window: %r' % key)
        if key not in windows:
            original_blob = export.blob('WndUser', key, 'lbObjects')
            window = WindowArchive.parse(unwrapped(original_blob))
            if window.to_bytes() != unwrapped(original_blob):
                raise ValueError('Window original roundtrip differs')
            windows[key] = window
            originals[key] = original_blob
            existing_names[key]=set()
            for existing in window.controls:
                try:existing_names[key].add(CommonEnvelope.parse(existing).name.value)
                except (ValueError,UnicodeError):pass
        window=windows[key]
        name=op.get('name')
        if not isinstance(name,str) or not name:raise ValueError('add_label requires a name')
        if name in existing_names[key]:raise ValueError('control name already exists: %r'%name)
        existing_names[key].add(name)
        features = op.get('features')
        if features is None:
            features = {}
        if not isinstance(features, dict):
            raise ValueError('features requires an object')
        extra = set(op) - {'op', 'window', 'kind', 'name', 'caption', 'rect', 'size', 'features', 'index'}
        if extra:
            raise ValueError('Unknown create keys: %s' % sorted(extra))
        if kind_id != 0x5008 and op.get('caption'):
            raise ValueError('caption is only implemented for 0x5008 标签')
        features = dict(features)
        for feature_name, feature_value in features.items():
            if not isinstance(feature_value, dict):
                continue
            expression = feature_value.get('expression')
            if expression:
                # 2026-11-22：未建但被引用的对象**不阻断**（既定规则：红字列出），
                # 否则工程JSON里任一表达式引用缺失变量都会让整个 create 失败。
                lc.check_expression(expression, by_name,
                                    'features.%s.expression' % feature_name,
                                    strict=False, warnings=_expr_warnings)
            for action in (feature_value.get('actions') or []):
                if isinstance(action, dict) and action.get('target'):
                    act_name = action.get('action')
                    if act_name in ('open_window', 'openWindow', 'close_window', 'closeWindow'):
                        # 窗口动作：target 是窗口名（不校验变量），由动画块写入窗口 ID
                        continue
                    if action['target'] not in by_name:
                        raise ValueError('click 目标不是工程里的变量：%r' % action['target'])
        if 'output' in features:
            out_spec = features['output']
            if out_spec is True or out_spec is None:
                out_spec = {}
            if not isinstance(out_spec, dict):
                raise ValueError('features.output requires an object or true')
            if 'fields' not in out_spec:
                expression = out_spec.get('expression', '')
                target = by_name.get(expression) if isinstance(expression, str) else None
                if target is None:
                    raise ValueError('features.output.fields is required when the expression is not an existing variable: %r'
                                     % (expression,))
                out_spec = dict(out_spec)
                out_spec['fields'] = [2, 2, 1, 0] if target['kind'] == 3 else [1, 0xffffffff, 0, 0]
            features['output'] = out_spec
        if 'click' in features:
            click_spec = features['click']
            if click_spec is True or click_spec is None:
                click_spec = {}
            if not isinstance(click_spec, dict):
                raise ValueError('features.click requires an object with actions')
            raw_actions = click_spec.get('actions')
            if raw_actions is None:
                # 勾选但未配动作：写入实测的空动作块
                features['click'] = {}
            else:
                if not isinstance(raw_actions, list) or not raw_actions:
                    raise ValueError('features.click.actions requires a non-empty list')
                resolved = []
                for item in raw_actions:
                    if not isinstance(item, dict) or 'target' not in item:
                        raise ValueError('each click action requires action/target')
                    if item.get('action') in ('open_window', 'openWindow', 'close_window', 'closeWindow'):
                        resolved.append(dict(item))     # 窗口动作：target=窗口名，不查变量
                        continue
                    target = by_name.get(item['target'])
                    if target is None:
                        raise ValueError('click target is not an existing variable: %r' % item['target'])
                    if target['kind'] == 0xffffffff:
                        raise ValueError('click target cannot be a group object')
                    resolved.append({'action': item.get('action', 'invert'),
                                     'target': item['target'], 'target_id': target['id']})
                features['click'] = {'actions': resolved}
        index = op.get('index')
        rect = op.get('rect') or layout_plan.get(id(op))
        if kind_id == 0x5008:
            record = lc.build_control(module_key, name, caption=op.get('caption'),
                                      rect=rect, features=features)
        else:
            anim_supported = T.CONTROL_FEATURES.get('0x%04x' % kind_id, [])
            anim_ticks = {k: v for k, v in (features or {}).items() if k in anim_supported}
            field_ticks = {k: v for k, v in (features or {}).items() if k not in anim_supported}
            jump = field_ticks.pop('window_jump', None)
            data_action = field_ticks.pop('data_action', None)
            system_tick = field_ticks.pop('system_action', None)
            states_tick = field_ticks.pop('states', None)
            anim_ticks = dict(anim_ticks)
            if states_tick is not None:
                anim_ticks['states'] = states_tick
            record = lc.build_control(module_key, name, rect=rect, features=anim_ticks)
            if field_ticks:
                allowed = {'0x5025': {'binding', 'minimum', 'maximum', 'unit', 'text_color',
                                      'align', 'valign', 'font', 'fill', 'border', 'image',
                                      'format', 'password', 'enabled_expression',
                                      'natural_decimal', 'input_digits', 'decimals', 'round_half'},
                           '0x5027': {'text', 'text_color', 'align', 'font', 'fill', 'border',
                                      'image', 'press_source', 'release_source'}}.get(
                                      '0x%04x' % kind_id, set())
                unknown = sorted(set(field_ticks) - allowed)
                if unknown:
                    raise ValueError('control 0x%04x does not accept features %s (allowed: %s)'
                                     % (kind_id, unknown, sorted(allowed)))
                record = cp.edit(record, field_ticks, by_name)
            if jump is not None:
                if kind_id != 0x5027:
                    raise ValueError('window_jump is only implemented for 0x5027 标准按钮')
                target = jump.get('target') if isinstance(jump, dict) else jump
                if not isinstance(target, str) or not target:
                    raise ValueError('window_jump requires {"target": "<窗口名>"}')
                if target not in window_ids:
                    raise ValueError('window %r does not exist; known: %s'
                                     % (target, sorted(window_ids)))
                is_close = isinstance(jump, dict) and jump.get('action') in ('close', '关闭')
                slot = int(jump.get('slot', 2 if is_close else 1)) if isinstance(jump, dict) else 1
                record = lc.set_window_action(record, slot, target, window_ids[target])
            if system_tick is not None:
                if kind_id != 0x5027:
                    raise ValueError('system_action is only implemented for 0x5027 标准按钮')
                sys_name = system_tick if isinstance(system_tick, str) else system_tick.get('action')
                if sys_name not in ('print', 'exit'):
                    raise ValueError('system_action 只支持 print / exit')
                sys_slot, sys_text, sys_id = lc.SYSTEM_ACTIONS[sys_name]
                record = lc.set_action(record, sys_slot, sys_text, sys_id, 1)
            if data_action is not None:
                if kind_id != 0x5027:
                    raise ValueError('data_action is only implemented for 0x5027 标准按钮')
                if not isinstance(data_action, dict) or 'target' not in data_action:
                    raise ValueError('data_action requires {"action": ..., "target": "<变量>"}')
                target_name = data_action['target']
                target = by_name.get(target_name)
                if target is None:
                    raise ValueError('data_action target is not an existing variable: %r' % target_name)
                if target['kind'] == 0xffffffff:
                    raise ValueError('data_action target cannot be a group object')
                flag_name = data_action.get('action', 'set1')
                if flag_name not in lc.ACTION_FLAGS:
                    raise ValueError('unknown data_action %r; expected one of %s'
                                     % (flag_name, sorted(set(lc.ACTION_FLAGS))))
                record = lc.set_data_action(record, int(data_action.get('slot', 7)),
                                            lc.DATA_OBJECT_BIT | lc.ACTION_FLAGS[flag_name],
                                            target_name, target['id'])
        if kind_id == 0x502a:
            record = _sync_multidisplay_cell(record, CommonEnvelope.parse(record).rect)
        at=len(window.controls) if index is None else index
        if type(at) is not int or not 0<=at<=len(window.controls):raise ValueError('Control insertion index outside window')
        window.controls.insert(at,record)
        inserted.setdefault(key,[]).append((at,record))
        final = CommonEnvelope.parse(record)
        label_report.append({'window': key, 'kind': module_key, 'name': name,
                             'rect': list(final.rect),
                             'caption': op.get('caption'),
                             'features': sorted(features or {}),
                             'payload_bytes': len(record.payload),
                             'animations': [a['class_name'] for a in final.animations]})

    for key,changes in inserted.items():
        window=windows[key];after=window.to_bytes()
        if WindowArchive.parse(after).to_bytes()!=after:raise ValueError('Created window roundtrip differs')
        for at,record in reversed(changes):
            removed=window.controls.pop(at)
            if removed.type_id!=record.type_id or removed.payload!=record.payload:raise ValueError('Created control inverse differs')
        if window.to_bytes()!=unwrapped(originals[key]):raise ValueError('Creation batch changed original window fields or records')
        for at,record in changes:window.controls.insert(at,record)
        if window.to_bytes()!=after:raise ValueError('Creation batch redo differs')

    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    operations = []
    if new_obj_blob is not None:
        filename = 'ObjData-lbContext.bin'
        (out/filename).write_bytes(new_obj_blob)
        operations.append({'action': 'update', 'table': 'System', 'key_column': 'strName',
                           'key': 'ObjData',
                           'before': {'lbContext': export.fp['fingerprints']['System']['ObjData']['lbContext']},
                           'values': {'lbContext': {'blob': filename, 'sha256': sha(new_obj_blob)}}})
    for key, window in windows.items():
        filename = 'window-'+key+'.bin'
        blob = wrapped_like(originals[key], window.to_bytes())
        (out/filename).write_bytes(blob)
        operations.append({'action': 'update', 'table': 'WndUser', 'key_column': 'iID',
                           'key': int(key),
                           'before': {'lbObjects': export.fp['fingerprints']['WndUser'][key]['lbObjects']},
                           'values': {'lbObjects': {'blob': filename, 'sha256': sha(blob)}}})
    if not operations:
        raise ValueError('Create spec produced no change')
    save(out/'manifest.json', {'format': 'mcgs-native-bounded-update-v1',
                               'input_sha256': export.index['sha256'],
                               'operations': operations})
    proof = {'variables_added': variable_report, 'labels_added': label_report,
             'expression_warnings': _expr_warnings,
             'operation_count': len(operations), 'source_written': False,
             'native_compile_verified': False, 'native_runtime_verified': False}
    save(out/'create-report.json', proof)
    return {'manifest': str(out/'manifest.json'), **proof}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    check = commands.add_parser('audit')
    check.add_argument('--export', dest='export_dir', required=True)
    patch = commands.add_parser('strategy-source')
    patch.add_argument('--export', dest='export_dir', required=True)
    patch.add_argument('--strategy-name', required=True)
    patch.add_argument('--source', required=True)
    patch.add_argument('--out', required=True)
    patch.add_argument('--action-path',help='Explicit existing script row,cell,action indexes')
    recipe=commands.add_parser('recipe-cell')
    recipe.add_argument('--export',dest='export_dir',required=True)
    recipe.add_argument('--group',required=True)
    recipe.add_argument('--row',type=int,required=True)
    recipe.add_argument('--column',type=int,required=True)
    recipe.add_argument('--value',required=True)
    recipe.add_argument('--out',required=True)
    controls=commands.add_parser('controls')
    controls.add_argument('--export',dest='export_dir',required=True)
    controls.add_argument('--spec',required=True)
    controls.add_argument('--out',required=True)
    delc=commands.add_parser('del-controls')
    delc.add_argument('--export',dest='export_dir',required=True)
    delc.add_argument('--spec',required=True)
    delc.add_argument('--out',required=True)
    normalize=commands.add_parser('normalize-inputs')
    normalize.add_argument('--export',dest='export_dir',required=True)
    normalize.add_argument('--out',required=True)
    variables=commands.add_parser('variables')
    variables.add_argument('--export',dest='export_dir',required=True)
    variables.add_argument('--spec',required=True)
    variables.add_argument('--out',required=True)
    create=commands.add_parser('create')
    create.add_argument('--export',dest='export_dir',required=True)
    create.add_argument('--spec',required=True)
    create.add_argument('--out',required=True)
    strategy_add_p = commands.add_parser('strategy-add')
    strategy_add_p.add_argument('--export', dest='export_dir', required=True)
    strategy_add_p.add_argument('--spec', required=True)
    strategy_add_p.add_argument('--out', required=True)
    args = parser.parse_args()
    export = Export(args.export_dir)
    if args.command=='audit':result=audit(export)
    elif args.command=='normalize-inputs':result=normalize_inputs(export,args.out)
    elif args.command=='controls':result=controls_patch(export,load(Path(args.spec)),args.out)
    elif args.command=='del-controls':result=del_controls_patch(export,load(Path(args.spec)),args.out)
    elif args.command=='variables':result=variables_patch(export,load(Path(args.spec)),args.out)
    elif args.command=='create':result=create_patch(export,load(Path(args.spec)),args.out)
    elif args.command=='strategy-add':result=strategy_add(export,load(Path(args.spec)),args.out)
    elif args.command=='recipe-cell':result=recipe_cell(export,args.group,args.row,args.column,args.value,args.out)
    else:
        path=[int(v) for v in args.action_path.split(',')] if args.action_path else None
        result=strategy_source(export,args.strategy_name,args.source,args.out,path)
    print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8',errors='replace')
    try:
        main()
    except Exception as error:
        print(json.dumps({'ok': False, 'error': str(error), 'mcs_written': False}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


