from pathlib import Path
import sys,json,struct,hashlib
from collections import Counter
import argparse
S=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(S/'scripts/native'))
ap=argparse.ArgumentParser(description='逐构件校验绑定、两态、逐态图/填充/对齐/固定字体与动画安全条件')
ap.add_argument('--spec',required=True);ap.add_argument('--mcp',required=True);ap.add_argument('--export',required=True);ap.add_argument('--json',required=True)
args=ap.parse_args()
from mcs_window_archive import WindowArchive,Reader
from 原生界面样式 import CommonEnvelope as CE,MultiState,MultiButtonTail
from mcs_input_text import InputRecord,LabelRecord
from mcs_button_control import ButtonArchive
from anim_vissec import read as security
ex=Path(args.export);idx=json.loads((ex/'index.json').read_text(encoding='utf-8'));spec=json.loads(Path(args.spec).read_text(encoding='utf-8'));expected={(w['name'],c['name']):c for w in spec['windows'] for c in w['controls']};types={v['name']:v['type'] for v in spec['variables']};diff=[];counts=Counter();detail=[]
assert hashlib.sha256(Path(args.mcp).read_bytes()).hexdigest()==idx['sha256'],'MCP与反读缓存哈希不一致'
def rgb(x):return None if x is None else x[0]|(x[1]<<8)|(x[2]<<16)
def ft(b):return dict(height=struct.unpack_from('<i',b,9)[0],weight=struct.unpack_from('<i',b,25)[0],family=Reader(b,37).cstring()[0])
def ck(case,k,a,b):
 if a!=b:diff.append(dict(control=case,field=k,want=b,actual=a))
for w in idx['rows']:
 if w['table']!='WndUser':continue
 for rec in WindowArchive.parse((ex/w['lbObjects']['file']).read_bytes()).controls:
  e=CE.parse(rec);case=w['strName']+'/'+e.name.value;c=expected[w['strName'],e.name.value];x,y,a,b=c['rect'];ck(case,'rect',list(e.rect),[x,y,x+a,y+b]);counts['geometry']+=1
  if rec.type_id==0x5008:
   q=LabelRecord.parse(e.project_without_animations());ck(case,'align',[q.style,q.appearance_prefix[2]],[c.get('align',1),c.get('valign',1)]);ck(case,'font_weight',ft(q.font)['weight'],700);counts['label']+=1
  elif rec.type_id==0x5025:
   q=InputRecord.parse(e.project_without_animations());ck(case,'inputVar',q.variable,c.get('inputVar',''));ck(case,'var_type',q.variable_type,{'整数':1,'浮点数':2,'字符串':3}.get(types.get(c.get('inputVar')),0));ck(case,'font_weight',ft(q.font)['weight'],700);counts['input_binding']+=1
  elif rec.type_id==0x5027:
   q=ButtonArchive.parse(e.project_without_animations());m=q.metadata.properties
   for side in ['up','down']:
    st=dict({k:c.get(k) for k in ('text','fontSize','align','valign','fill','border')},**c.get(side,{}));up=side=='up';ck(case,side+'.text',m.caption.value if up else q.caption.value,st['text']);ck(case,side+'.font_height',abs(ft(m.font if up else q.font)['height']),round(st['fontSize']*4/3));ck(case,side+'.weight',ft(m.font if up else q.font)['weight'],700);ck(case,side+'.align',m.words[12:14] if up else q.alignment,[st['align'],st['valign']]);ck(case,side+'.fill_switch',m.words[8 if up else 10],int(st['fill'] is not None));ck(case,side+'.border_switch',m.words[9 if up else 11],int(st['border'] is not None))
    if st['fill'] is not None:ck(case,side+'.fill',m.words[6 if up else 1],rgb(st.get('fill',c.get('fill'))))
    if st['border'] is not None:ck(case,side+'.border',m.words[7 if up else 2],rgb(st['border']))
   ck(case,'sameImage',bool(m.flags_up.items[2]),bool(c.get('sameImage',False)))
   counts['standard_two_states']+=1
  elif c['kind'] in ('矩形','圆角矩形','椭圆','直线'):
   for key,offset,color_offset in [('border',e.pen_offset,14),('fill',e.brush_offset,6)]:
    if key=='fill' and c['kind']=='直线':continue
    if key not in c:continue
    value=c[key];ck(case,key+'.switch',struct.unpack_from('<H',e.prefix,offset)[0],int(value is not None))
    if value is not None:ck(case,key+'.color',struct.unpack_from('<I',e.prefix,offset+color_offset)[0],rgb(value))
   counts['shape_appearance']+=1
  elif rec.type_id==0x5031:
   from appearance_patch import slider_fields
   fields=slider_fields(rec.payload)
   for k in ['fill','bg','color']:
    value=c.get(k)
    expected_rgb=None if value is None else (value[0]<<16)|(value[1]<<8)|value[2]
    ck(case,k,fields[k],expected_rgb)
   ck(case,'border',fields['border'],c['borderType']);ck(case,'hidePercent',not fields['show_percent'],c['hidePercent']);counts['percentage']+=1
  elif rec.type_id in (0x5028,0x502a):
   m=MultiState.parse(rec);counts['animation']+=1
   for i,st in enumerate(c['states']):
    ck(case,f'state{i}.images',len(m.images[i]),int(bool(st.get('image'))))
    for ch in m.texts[i]:
     ck(case,f'state{i}.align',list(struct.unpack_from('<HH',ch.header,0)),[st['align'],st['valign']]);ck(case,f'state{i}.font_height',abs(ft(ch.font)['height']),round(st['fontSize']*4/3));ck(case,f'state{i}.weight',ft(ch.font)['weight'],700)
    value=st.get('fill',c.get('fill'));ck(case,f'state{i}.fill_style',m.fills[i][0],2 if value is None else 0x10002)
    if value is not None:ck(case,f'state{i}.fill_color',m.fills[i][1],rgb(value))
   if rec.type_id==0x5028:
    t=MultiButtonTail.parse(m.tail);ss=security(rec);ck(case,'security',ss['security'],c.get('enabledExpression',''));ck(case,'invert',ss['invert'],int(c.get('enabledInvert',False)));ck(case,'disabled_style',ss['style'],c.get('disabledAppearance',0))
    for key,off in [('delay',24),('interval',28)]:
     if c.get(key) is not None:ck(case,key,struct.unpack_from('<I',t.rest,off)[0],c[key])
    if 'same_variable' in c:ck(case,'same_variable',struct.unpack_from('<I',t.rest,0)[0],int(c['same_variable']))
    if c.get('same_variable'):ck(case,'same_variables',[t.input_expression.value,t.input_words[0]],[t.output_expression.value,t.output_words[0]])
report=dict(ok=not diff,mcp=str(Path(args.mcp).resolve()),sha256=idx['sha256'],counts=dict(counts),diffs=diff)
Path(args.json).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(dict(ok=not diff,counts=dict(counts),diff_count=len(diff),diffs=diff[:8]),ensure_ascii=False,indent=2))


raise SystemExit(0 if report["ok"] else 1)
