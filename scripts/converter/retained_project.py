"""Retain opaque vendor project settings explicitly stored in JSON, excluding compiled caches."""
from pathlib import Path
import json
ALLOWED={('System','MCGSTPCSize'),('System','StgyAndTrigger'),('Trigger','2')}

def capture(export,resolution):
    export=Path(export);idx=json.loads((export/'index.json').read_text(encoding='utf-8'));rows=[]
    for row in idx['rows']:
        table,key=row['table'],str(row['row_key'])
        if (table,key) in ALLOWED:
            rows.append(dict(table=table,key=key,hex=(export/row['lbContext']['file']).read_bytes().hex()))
    return dict(resolution=list(resolution),retainedRows=rows)

def apply(mcp,project):
    saved=project.get('nativeProject')
    if saved is None:return dict(stage='retained_project',changed=0)
    if set(saved)!={'resolution','retainedRows'} or saved['resolution']!=project.get('resolution'):
        raise ValueError('原生工程保真数据的分辨率与JSON不一致，不能套用旧机型设置')
    import pyodbc
    cn=pyodbc.connect('DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ='+str(mcp),autocommit=False)
    changed=[];seen=set()
    try:
        cur=cn.cursor()
        for row in saved['retainedRows']:
            table,key=row['table'],str(row['key'])
            if set(row)!={'table','key','hex'} or (table,key) not in ALLOWED or (table,key) in seen:raise ValueError('不支持或重复的原生工程保留行')
            seen.add((table,key));raw=bytes.fromhex(row['hex'])
            column='strName' if table=='System' else 'iID';param=key if table=='System' else int(key)
            before=cur.execute('SELECT lbContext FROM ['+table+'] WHERE ['+column+']=?',param).fetchone()
            if before is None:raise ValueError('骨架缺少原生工程配置行：'+table+'/'+key)
            if bytes(before[0])==raw:continue
            cur.execute('UPDATE ['+table+'] SET lbContext=? WHERE ['+column+']=?',pyodbc.Binary(raw),param)
            back=cur.execute('SELECT lbContext FROM ['+table+'] WHERE ['+column+']=?',param).fetchone()
            if bytes(back[0])!=raw:raise ValueError('原生工程保留行写入反读不一致')
            changed.append(table+'/'+key)
        cn.commit()
        return dict(stage='retained_project',changed=len(changed),rows=changed,compiled_caches_copied=False)
    except Exception:
        cn.rollback();raise
    finally:cn.close()
