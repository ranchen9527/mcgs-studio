"""Schema-bounded read-only ODBC inspect; fail back to ACE inspector for unsupported types/schema."""
from pathlib import Path
import json,hashlib,re
RAW={'Alarm','Data','DDEConnection','DDEConnectionPoint','Stgy','System','Trigger','WndControl','WndDevice','WndUser'}
SAFE=re.compile(r'^(ObjData|ObjPointerRule|StgyAndTrigger|MCGS_RECIPE_.+|MCGSVER|MCGSTPCSize|ProWndBGColor|MCGS_PICTURE_.+|VARCOLLECTTABLE|VARCOLLECTTABLEWND|TPCInfo)$')
def sha(b):return hashlib.sha256(b).hexdigest()
def inspect(mcp,out,schema_file):
 import pyodbc
 mcp=Path(mcp).resolve();out=Path(out);template=json.loads(Path(schema_file).read_text(encoding='utf-8'));before=sha(mcp.read_bytes());blobs={};rows=[];fps={};schemas=[];version=''
 try:
  cn=pyodbc.connect('DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ='+str(mcp),autocommit=True,attrs_before={101:1})
 except pyodbc.Error:return False
 try:
  actual={r.table_name for r in cn.cursor().tables(tableType='TABLE')}
  expected={t['table'] for t in template['tables']}
  if actual!=expected:return False
  for t in template['tables']:
   table=t['table'];safe=table in RAW
   if not re.fullmatch(r'[A-Za-z0-9_]+',table):return False
   sqltypes={'DBTYPE_I4':4,'DBTYPE_BOOL':-7,'DBTYPE_R4':7,'DBTYPE_WVARCHAR':-9,'DBTYPE_WLONGVARCHAR':-10,'DBTYPE_LONGVARBINARY':-4}
   metadata={c.column_name:c.data_type for c in cn.cursor().columns(table=table)}
   if any(metadata.get(c['name'])!=sqltypes.get(c['type']) for c in t['columns']):return False
   cur=cn.cursor();cur.execute('SELECT * FROM ['+table+']')
   if [c[0] for c in cur.description]!=[c['name'] for c in t['columns']]:return False
   tablefp={};count=0
   for record in cur:
    count+=1;key=str(record[[c['name'] for c in t['columns']].index('strName')]) if table=='System' else str(record[0]);safe=table in RAW;fpkey=key if safe else 'rowkey_sha256:'+sha(key.encode());f={};row=dict(table=table,row_key=fpkey);allowed=safe and (table!='System' or SAFE.fullmatch(key))
    if fpkey in tablefp:raise ValueError('Duplicate database key')
    for c,v in zip(t['columns'],record):
     name,typ=c['name'],c['type']
     if v is None:f[name]='null'
     elif isinstance(v,bytes):f[name]='binary:'+str(len(v))+':'+sha(v)
     else:
      if typ=='DBTYPE_I4' and type(v)is int:text='System.Int32:'+str(v)
      elif typ=='DBTYPE_BOOL' and isinstance(v,(bool,int)):text='System.Boolean:'+str(bool(v))
      elif typ in ('DBTYPE_WLONGVARCHAR','DBTYPE_WVARCHAR') and isinstance(v,str):text='System.String:'+v
      else:return False
      f[name]=sha(text.encode())
     if allowed:
      if isinstance(v,bytes):
       filename=table+'_'+sha(key.encode())[:16]+'_'+name+'.bin';blobs[filename]=v;row[name]=dict(file=filename,bytes=len(v),sha256=sha(v))
       if table=='System' and key=='MCGSVER':version=v.decode('utf-16le').rstrip('\0')
      else:row[name]=v
    tablefp[fpkey]=f
    if allowed:rows.append(row)
   fps[table]=tablefp;schemas.append(dict(t,rows=count,account_values_withheld=not safe))
 except pyodbc.Error:
  return False
 finally:cn.close()
 if sha(mcp.read_bytes())!=before:raise ValueError('Project changed during read-only inspect')
 tag=re.match(r'McgsPro (\d+\.\d+\.\d+)(?=\D|$)',version)
 if not tag or tag.group(1)!='3.3.6':return False
 common=dict(tables=schemas,project_version=version,project_version_tag=tag.group(1) if tag else 'unknown',project_family='Pro',picture_format='library' if any(k.startswith('MCGS_PICTURE_DATA_') for k in fps['System']) else 'embedded',input=str(mcp),sha256=before,table_count=len(schemas),source_unchanged=True,provider='ODBC Microsoft Access Driver',mode='ODBC ReadOnly',all_field_values_fingerprinted=True,account_values_withheld=True,native_compile_verified=False,native_runtime_verified=False,physically_tested=False)
 out.mkdir(parents=True,exist_ok=False)
 for name,raw in blobs.items():(out/name).write_bytes(raw)
 (out/'index.json').write_text(json.dumps(dict(common,rows=rows),ensure_ascii=False,indent=2),encoding='utf-8')
 (out/'fingerprints.json').write_text(json.dumps(dict(common,fingerprints=fps),ensure_ascii=False,indent=2),encoding='utf-8')
 return True
