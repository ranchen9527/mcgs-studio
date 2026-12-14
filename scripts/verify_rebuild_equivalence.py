"""Compare rebuilt MCP against a vendor-saved reference without hiding control byte differences."""
from pathlib import Path
from collections import Counter
import argparse,json,hashlib,sys
S=Path(__file__).resolve().parent.parent
sys.path[:0]=[str(S/'scripts/native'),str(S/'scripts/converter')]
from mcs_window_archive import WindowArchive
from 原生界面样式 import CommonEnvelope
import convert as C
import wndcontrol_startup as WS

def read(mcp,export):
    index=json.loads((export/'index.json').read_text(encoding='utf-8'))
    assert hashlib.sha256(mcp.read_bytes()).hexdigest()==index['sha256'],'反读缓存不属于目标MCP'
    windows={};startup=None
    for row in index['rows']:
        if row['table']=='WndUser':
            raw=(export/row['lbObjects']['file']).read_bytes()
            windows[row['strName']]=(raw,WindowArchive.parse(raw))
        if row['table']=='WndControl' and row.get('iID')==1:
            startup=WS.parse((export/row['lbObjects']['file']).read_bytes())
    return windows,C.read_mcp_variables(mcp),startup,index

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--reference',required=True);ap.add_argument('--reference-export',required=True);ap.add_argument('--mcp',required=True);ap.add_argument('--export',required=True);ap.add_argument('--json',required=True);a=ap.parse_args()
    ref=Path(a.reference).resolve();mcp=Path(a.mcp).resolve();rw,rv,rs,ri=read(ref,Path(a.reference_export));nw,nv,ns,ni=read(mcp,Path(a.export))
    diffs=[];counts=Counter();byte_equal_windows=0
    if rw.keys()!=nw.keys():diffs.append(dict(field='window_set',reference=sorted(rw),rebuilt=sorted(nw)))
    for name in rw.keys()&nw.keys():
        raw,before=rw[name];reb,after=nw[name]
        counts['windows']+=1
        if raw==reb:byte_equal_windows+=1
        if before.prefix!=after.prefix:diffs.append(dict(window=name,field='window_prefix'))
        if before.trailer!=after.trailer:diffs.append(dict(window=name,field='window_settings_and_events'))
        rc={CommonEnvelope.parse(c).name.value:c for c in before.controls};nc={CommonEnvelope.parse(c).name.value:c for c in after.controls}
        if list(rc)!=list(nc):diffs.append(dict(window=name,field='control_order_or_names'))
        for cname in rc.keys()&nc.keys():
            r,n=rc[cname],nc[cname];counts['controls']+=1
            if r.type_id!=n.type_id or r.payload!=n.payload:
                diffs.append(dict(window=name,control=cname,field='native_control_bytes',reference_length=len(r.payload),rebuilt_length=len(n.payload)))
            else:counts['byte_equal_controls']+=1
    if rv!=nv:diffs.append(dict(field='variables_including_ids_types_initial_values_groups_and_opaque_extensions'))
    if rs!=ns:diffs.append(dict(field='startup',reference=rs,rebuilt=ns))
    # Check all stored table values too. Rebuild output must remain uncompiled;
    # vendor compile flags and VARCOLLECTTABLE are allowed to be regenerated.
    compiler_differences=[]
    rows_before={(r['table'],str(r['row_key'])):r for r in ri['rows']}
    rows_after={(r['table'],str(r['row_key'])):r for r in ni['rows']}
    for key in rows_before.keys()|rows_after.keys():
        if key==('System','VARCOLLECTTABLE'):
            if rows_before.get(key)!=rows_after.get(key):compiler_differences.append(dict(key=key,field='compiled_variable_collection'))
            continue
        if key not in rows_before or key not in rows_after:
            diffs.append(dict(key=key,field='table_row_set'));continue
        x,y=rows_before[key],rows_after[key]
        for field in x.keys()|y.keys():
            u,v=x.get(field),y.get(field)
            if isinstance(u,dict) and 'file' in u and isinstance(v,dict) and 'file' in v:
                equal=(Path(a.reference_export)/u['file']).read_bytes()==(Path(a.export)/v['file']).read_bytes()
            else:equal=u==v
            if equal:continue
            if key[0]=='WndUser' and field=='iCompileFlag':compiler_differences.append(dict(key=key,field=field,reference=u,rebuilt=v))
            else:diffs.append(dict(key=key,field=field))
    report=dict(ok=not diffs,reference=str(ref),reference_sha256=ri['sha256'],mcp=str(mcp),mcp_sha256=ni['sha256'],counts=dict(counts),byte_equal_windows=byte_equal_windows,variables_equal=rv==nv,variable_count=len(rv),startup_equal=rs==ns,diffs=diffs,file_binary_equal=ri['sha256']==ni['sha256'],scope='窗口封套、全部构件属性块、窗口设置和事件、变量完整记录、启动窗口；其余全部表字段也比较；仅允许编译标志、变量收集编译缓存重建，MDB容器不作文件二进制相等承诺',vendor_runtime_comparison_passed=False,expected_compiler_differences=compiler_differences)
    Path(a.json).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(report,ensure_ascii=False,indent=2));return 0 if report['ok'] else 1
if __name__=='__main__':raise SystemExit(main())
