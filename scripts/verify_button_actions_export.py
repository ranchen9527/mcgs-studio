"""Check button-enable blocks and every supported graphic action against MCP bytes."""
from pathlib import Path
from collections import Counter
import argparse,json,sys,hashlib
ROOT=Path(__file__).resolve().parent.parent
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'scripts/native'),str(ROOT/'scripts/converter')]
from mcs_window_archive import WindowArchive
from 原生界面样式 import CommonEnvelope
from click_actions import normalize_source_actions,read_click_actions,click_dispatch_enabled
import convert as C

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--spec',required=True);ap.add_argument('--mcp',required=True);ap.add_argument('--export',required=True);ap.add_argument('--json',required=True);a=ap.parse_args()
    spec=json.loads(Path(a.spec).read_text(encoding='utf-8'));ex=Path(a.export);index=json.loads((ex/'index.json').read_text(encoding='utf-8'));mcp=Path(a.mcp).resolve()
    assert hashlib.sha256(mcp.read_bytes()).hexdigest()==index['sha256']
    expected={(w['name'],c['name']):c for w in spec['windows'] for c in w['controls']}
    wids={w['strName']:w['iID'] for w in index['rows'] if w['table']=='WndUser'}
    variables={v['name']:v for v in C.read_mcp_variables(mcp)}
    diffs=[];counts=Counter();cases=[]
    for row in index['rows']:
        if row['table']!='WndUser':continue
        for rec in WindowArchive.parse((ex/row['lbObjects']['file']).read_bytes()).controls:
            env=CommonEnvelope.parse(rec);c=expected[row['strName'],env.name.value]
            if c['kind'] not in ('矩形','圆角矩形','椭圆','位图','标签'):continue
            source=c.get('actions');enabled=isinstance(source,list)
            block=[x for x in env.animations if x['class_name']=='CAniClick']
            actual=read_click_actions(rec)
            want=[]
            for item in normalize_source_actions(source or [],wids):
                typ=item['action'];target=item['target']
                if typ in ('openWindow','closeWindow','printWindow'):want.append((typ,target,int(wids[target])))
                elif typ=='exit':want.append(('exit','',0xffffffff))
                else:want.append(('data',typ,target,variables[target]['id']))
            got=[]
            for item in actual:
                if item['type']=='data':got.append(('data',item['op'],item['var'],item['var_id']))
                elif item['type']=='exit':got.append(('exit','',0xffffffff))
                else:got.append((item['type'],item['window'],item['window_id']))
            result=dict(window=row['strName'],name=c['name'],kind=c['kind'],enabled=enabled,dispatch_enabled=click_dispatch_enabled(rec),block_count=len(block),wanted=want,actual=got)
            if len(block)!=int(enabled) or click_dispatch_enabled(rec)!=enabled or sorted(got)!=sorted(want):diffs.append(result)
            if c['name'].startswith('T_ACT_'):
                counts[c['kind']]+=1;cases.append(result)
    report=dict(ok=not diffs,mcp=str(mcp),sha256=index['sha256'],test_counts=dict(counts),test_cases=cases,diffs=diffs,vendor_run_verified=False)
    Path(a.json).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(dict(ok=report['ok'],test_counts=dict(counts),diffs=diffs[:3]),ensure_ascii=False));return 0 if report['ok'] else 1

if __name__=='__main__':raise SystemExit(main())
