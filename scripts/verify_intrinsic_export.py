"""Read delivered MCP fields/pictures independently of converter instructions."""
from pathlib import Path
import argparse,sys,json,struct,hashlib
from collections import Counter
S=Path(__file__).resolve().parent.parent
sys.path[:0]=[str(S/'scripts/native'),str(S/'scripts/converter')]
from mcs_window_archive import WindowArchive
from 原生界面样式 import CommonEnvelope as CE,MultiState
from mcs_input_text import InputRecord,unit_slot
from mcs_button_control import ButtonArchive
from appearance_patch import slider_fields,combo_image_area
from intrinsic_properties import slider_visibility,alarm_properties
from 报警条原生样式 import AlarmScrollBarStyle
import convert as C

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--spec',required=True);ap.add_argument('--mcp',required=True);ap.add_argument('--export',required=True);ap.add_argument('--json',required=True);a=ap.parse_args()
    sp=Path(a.spec).resolve();source=json.loads(sp.read_text(encoding='utf-8'));ex=Path(a.export);idx=json.loads((ex/'index.json').read_text(encoding='utf-8'))
    assert hashlib.sha256(Path(a.mcp).read_bytes()).hexdigest()==idx['sha256']
    expected={(w['name'],c['name']):c for w in source['windows'] for c in w['controls']};vs={v['name']:v for v in C.read_mcp_variables(Path(a.mcp).resolve())};counts=Counter();diff=[];seen=set()
    def ck(case,field,actual,want):
        if actual!=want:diff.append(dict(case=case,field=field,actual=actual,want=want))
    def png(name):
        if not name:return None
        C.ASSETS_DIR=next(p/'素材' for p in [sp.parent,*sp.parents] if (p/'素材').is_dir());C.ASSET_DIRS=[p for p in [C.ASSETS_DIR/'user',C.ASSETS_DIR/'ai',C.ASSETS_DIR] if p.exists()]
        p=C.resolve_asset(name)
        if not p:raise ValueError('缺少素材：'+str(name))
        return p.read_bytes()
    def picture(case,field,raw,name):
        want=png(name)
        if want is not None:
            ck(case,field+'.mode',int.from_bytes(raw[:4],'little'),2)
            ck(case,field+'.png_sha',hashlib.sha256(raw[16:]).hexdigest(),hashlib.sha256(want).hexdigest())
        else:ck(case,field+'.empty',len(raw)<=16,True)
    for row in idx['rows']:
        if row['table']!='WndUser':continue
        for rec in WindowArchive.parse((ex/row['lbObjects']['file']).read_bytes()).controls:
            e=CE.parse(rec);key=(row['strName'],e.name.value);seen.add(key);case='/'.join(key);c=expected[key]
            if c['kind']=='输入框':
                q=InputRecord.parse(e.project_without_animations());end=unit_slot(q.appearance,20)[1]
                if q.variable_type==2:
                    ck(case,'roundHalf',bool(struct.unpack_from('<I',q.appearance,8)[0]),bool(c.get('roundHalf',True)))
                    width,places=struct.unpack_from('<2I',q.appearance,end+8)
                    natural=c.get('naturalDecimal',True)
                    ck(case,'naturalDecimal',places==0xffffffff,natural)
                    if natural:ck(case,'maxSignificantDigits',width,c.get('maxSignificantDigits',0))
                    else:
                        ck(case,'minIntegerDigits',width,c.get('minIntegerDigits',1))
                        ck(case,'decimals',places,c.get('decimals',2))
                    counts['input_float_formats']+=1
            if c['kind']=='标准按钮':
                q=ButtonArchive.parse(e.project_without_animations());m=q.metadata.properties;same=bool(c.get('sameImage'));up=c.get('up',{}).get('image',c.get('image'));down=c.get('down',{}).get('image',c.get('image'))
                ck(case,'sameImage',bool(m.flags_up.items[2]),same)
                ck(case,'sameImage.render_mirror',bool(m.flags_up.items[0]),same)
                picture(case,'up',m.picture,up)
                if same:ck(case,'shared_down_slot',q.picture,struct.pack('<IIII',2,0,0,0))
                else:picture(case,'down',q.picture,down)
                ck(case,'global_image_gate',bool(m.words[0]),bool(up or (down and not same)))
                ck(case,'pressScript',m.press_script.value,c.get('pressScript',''));ck(case,'releaseScript',q.release_script.value,c.get('releaseScript',''))
                for action in c.get('actions') or []:
                    if 'bit' in action:
                        ck(case,'bit.index_encoded',m.action_parameters[4],action['bit']+1)
                        ck(case,'bit.variable_id',q.action_ids.items[7],vs[action['target']]['id']);counts['bit_actions']+=1
                counts['standard_images_flags']+=1
            if c['kind']=='组合框':
                ar=combo_image_area(e.content);ci=c.get('comboImages') or {};pos=0
                for side in ('show','drop'):
                    ck(case,side+'.enabled',ar[side],int(bool(ci.get(side))))
                    if ci.get(side):picture(case,side,ar['images'][pos],ci[side]);pos+=1
                counts['combo_images']+=1
            if c['kind']=='百分比填充':
                f=slider_fields(rec.payload)
                for prop in ['fill','bg','color']:
                    x=c.get(prop);ck(case,prop,f[prop],None if x is None else (x[0]<<16)|(x[1]<<8)|x[2])
                ck(case,'visibility',slider_visibility(rec),c.get('visibility') or {'expression':'','mode':0})
                ck(case,'obsolete_CAniVisible',any(x['class_name']=='CAniVisible' for x in e.animations),False);counts['percentage_intrinsic']+=1
            if c['kind'] in ('动画按钮','动画显示'):
                m=MultiState.parse(rec)
                for i,st in enumerate(c['states']):
                    fill=st.get('fill',c.get('fill'));mode=m.fills[i][0]
                    ck(case,f'state{i}.style',mode&0xffff,2)
                    ck(case,f'state{i}.fill_enabled',mode>>16,int(fill is not None))
                    if fill is not None:ck(case,f'state{i}.fill_color',m.fills[i][1],fill[0]|(fill[1]<<8)|(fill[2]<<16))
                    for prop in ['border','borderWidth','line_width']:ck(case,f'state{i}.{prop}_absent',prop in st,False)
                counts['animation_fill_styles']+=1
            if c['kind']=='报警条':
                info=alarm_properties(rec);binding=c.get('alarmObject','');ck(case,'alarmObject',info['binding'],binding)
                ck(case,'alarmObject.id',info['binding_id'],vs[binding]['id'] if binding else 0xffffffff)
                ck(case,'alarmObject.group',info['binding_group'],int(vs[binding]['kind']==0xffffffff) if binding else 0)
                ck(case,'visibility',dict(expression=info['expression'],mode=info['mode']),c.get('visibility') or {'expression':'','mode':0})
                from mcs_plugin_controls import PluginControl
                st=AlarmScrollBarStyle(PluginControl.parse(rec).core)
                ck(case,'font_height',st.value('font_height'),-round(c.get('fontSize',14)*4/3))
                ck(case,'text_color',list(st.data[24:27]),c.get('color',[255,0,0]))
                ck(case,'fill_enabled',bool(st.value('fill_switch')),c.get('fill') is not None)
                if c.get('fill') is not None:
                    ck(case,'fill_color',list(st.data[20:23]),c['fill'])
                ck(case,'border_enabled',bool(st.value('border_alpha')),c.get('border') is not None)
                if c.get('border') is not None:
                    at=st.fields['border_color'][0];ck(case,'border_color',list(st.data[at:at+3]),c['border'])
                ck(case,'obsolete_CAniVisible',any(x['class_name']=='CAniVisible' for x in e.animations),False);counts['alarm_intrinsic']+=1
    ck('project','control_set',sorted(seen),sorted(expected))
    for var in source['variables']:
        if var.get('type')=='组对象':
            ext=vs[var['name']]['extension'];n=struct.unpack_from('<I',ext,0)[0];members=list(struct.unpack_from('<'+'I'*n,ext,4));ck(var['name'],'members',members,[vs[n]['id'] for n in var.get('members',[])]);counts['groups']+=1
    report=dict(ok=not diff,sha256=idx['sha256'],counts=dict(counts),diffs=diff,vendor_compile_verified=False)
    Path(a.json).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(dict(ok=not diff,counts=dict(counts),diffs=diff[:8]),ensure_ascii=False));return 0 if not diff else 1

if __name__=='__main__':raise SystemExit(main())

