"""Compile the full final state in a virtual export, then apply one guarded database transaction."""
from pathlib import Path
import json,shutil,hashlib,sys,time,os,uuid
import convert as C
import convert_create as CC
sys.path.insert(0,str(C.NATIVE_TOOL.parent))
import native_tool as NT

class ExportPlan:
    """Stage BLOB changes on a private snapshot and verify the physical result."""

    def __init__(self, export, out):
        self.original = NT.Export(export)
        self.root = out / 'plan_export'
        shutil.copytree(export, self.root)
        self.touched = {}
        self.sequence = 0

    def virtual_apply(self, manifest):
        root, touched = self.root, self.touched
        base=NT.Export(root);m=NT.load(manifest)
        if m['input_sha256']!=base.index['sha256']:raise ValueError('Virtual plan preimage mismatch')
        idx=base.index;fp=base.fp
        for op in m['operations']:
            table,key=op['table'],str(op['key'])
            if op['action']!='update':raise ValueError('Virtual plan supports bounded existing-row updates only')
            row=next(r for r in idx['rows'] if r['table']==table and str(r['row_key'])==key)
            for field,value in op['values'].items():
                if fp['fingerprints'][table][key][field]!=op['before'][field]:raise ValueError('Virtual field preimage mismatch')
                source=(Path(manifest).parent/value['blob']).resolve()
                if not source.is_relative_to(Path(manifest).parent.resolve()):raise ValueError('Plan blob path escaped')
                raw=source.read_bytes()
                if C.sha(raw)!=value['sha256']:raise ValueError('Plan payload SHA mismatch')
                filename = row[field]['file']
                dest = (root / filename).resolve()
                if not dest.is_relative_to(root.resolve()):
                    raise ValueError('Snapshot BLOB path escaped')
                dest.write_bytes(raw)
                row[field]=dict(file=filename,bytes=len(raw),sha256=C.sha(raw))
                fp['fingerprints'][table][key][field]='binary:'+str(len(raw))+':'+C.sha(raw)
                touched[table,key,field]=raw
        self.sequence+=1
        # Synthetic SHA cannot pass a real database apply guard by accident.
        token=hashlib.sha256(('virtual-plan:'+str(self.sequence)+json.dumps(fp['fingerprints'],sort_keys=True)).encode()).hexdigest()
        idx['sha256']=fp['sha256']=token;idx['input']=fp['input']='virtual-plan-not-a-database'
        (root/'index.json').write_text(json.dumps(idx,ensure_ascii=False),encoding='utf-8')
        (root/'fingerprints.json').write_text(json.dumps(fp,ensure_ascii=False),encoding='utf-8')

    def commit(self, mcp, out):
        original, touched = self.original, self.touched
        forced=set()
        registry=('System','StgyAndTrigger','lbContext')
        if registry in touched and touched[registry]!=original.blob(*registry):
            peer=('Stgy','0','lbObjects');touched.setdefault(peer,original.blob(*peer));forced.add(peer)
        merged=out/'final_plan';merged.mkdir();ops=[]
        for i,((table,key,field),raw) in enumerate(touched.items()):
            before=original.fp['fingerprints'][table][key][field]
            if before=='binary:'+str(len(raw))+':'+C.sha(raw) and (table,key,field) not in forced:continue
            name=str(i)+'.bin';(merged/name).write_bytes(raw)
            ops.append(dict(action='update',table=table,key_column={'System':'strName','Stgy':'iStgyID'}.get(table,'iID'),key=key if table=='System' else int(key),before={field:before},values={field:dict(blob=name,sha256=C.sha(raw))}))
        manifest=merged/'manifest.json';manifest.write_text(json.dumps(dict(format='mcgs-native-bounded-update-v1',input_sha256=original.index['sha256'],operations=ops)),encoding='utf-8')
        target=out/'applied_final.mcp'
        if ops:C.run_apply(mcp,manifest,target)
        else:shutil.copy2(mcp,target)
        # One complete physical readback; compare every compiled target value before publishing.
        final_export=C.run_inspect(target,out/'final_export');actual=NT.Export(final_export)
        for (table,key,field),raw in touched.items():
            if actual.blob(table,key,field)!=raw:raise ValueError('Final compiled data readback mismatch: '+str((table,key,field)))
        return target, final_export, len(ops)


def run(spec,mcp,export,out,args,report,baseline_spec,started):
    plan = ExportPlan(export, out)
    root, touched = plan.root, plan.touched
    virtual_apply = C._timed_external(plan.virtual_apply)
    _,wids,_=C.index_meta(root)
    creates,_=CC.build_create_spec(spec,wids)
    variables=None if args.no_variables else CC.build_variables_spec(spec,with_groups=False,update_existing=True)
    operations=(variables or {}).get('operations',[])+creates['operations']
    if operations:
        path=out/'plan_create.json';path.write_text(json.dumps(dict(input_sha256=C.index_meta(root)[0],operations=operations),ensure_ascii=False),encoding='utf-8')
        try:result=C.run_native('create',path,out/'plan_create',root)
        except ValueError as error:
            if str(error)!='Create spec produced no change':raise
            result=None
        if result is not None:virtual_apply(Path(result['manifest']))
    if not args.no_variables:
        groups=[v for v in spec.get('variables',[]) if v.get('name') and (v.get('type') in ('组对象','group') or v.get('kind')==0xffffffff)]
        if groups:
            current=NT.Export(root);rows=NT.pro_format().variables(NT.unwrapped(current.blob('System','ObjData','lbContext')));ids={v['name']:v['id'] for v in rows};ops=[]
            for g in groups:
                missing=[n for n in g.get('members',[]) if n not in ids]
                if missing:raise ValueError('Group members absent: '+str(missing))
                ops.append(dict(op='add_group',name=g['name'],members=[ids[n] for n in g.get('members',[])],note=g.get('note',''),unit=g.get('unit',''),save={k:g['save'][k] for k in ('save_space','save_flag','save_space_on','save_period') if g.get('save',{}).get(k) is not None},**({'power_hold':True} if g.get('power_hold') else {})))
            path=out/'plan_groups.json';path.write_text(json.dumps(dict(input_sha256=C.index_meta(root)[0],operations=ops),ensure_ascii=False),encoding='utf-8')
            result=C.run_native('variables',path,out/'plan_groups',root);virtual_apply(Path(result['manifest']))
    edits,skipped=C._timed_external(CC.build_edit_spec)(spec,root,C.load_json(root/'index.json'),{},baseline_spec)
    if edits['controls']:
        path=out/'plan_attributes.json';path.write_text(json.dumps(edits,ensure_ascii=False),encoding='utf-8')
        result=C.run_native('controls',path,out/'plan_attributes',root);virtual_apply(Path(result['manifest']))
    window_plan=C._timed_external(CC.plan_window_properties)(spec,root)
    for item in window_plan.get('pending',[]):
        table=item.get('table','WndUser');key=str(item['iID']);raw=item['raw'] if 'raw' in item else Path(item['blobFile']).read_bytes();touched[table,key,'lbObjects']=raw
    import retained_project as RP
    saved=(spec.get('project') or {}).get('nativeProject')
    if saved is not None:
        if set(saved)!={'resolution','retainedRows'} or saved['resolution']!=spec['project'].get('resolution') or saved['resolution']!=(report.get('resolution') or {}).get('to',saved['resolution']):raise ValueError('Retained project resolution mismatch')
        seen=set()
        for r in saved['retainedRows']:
            k=r['table'],str(r['key'])
            if set(r)!={'table','key','hex'} or k not in RP.ALLOWED or k in seen:raise ValueError('Invalid retained project row')
            seen.add(k);touched[k[0],k[1],'lbContext']=bytes.fromhex(r['hex'])
    target, final_export, written = plan.commit(mcp, out)
    C.verify_control_names(spec, final_export)
    deliver=Path(args.deliver).resolve() if args.deliver else out/'created.mcp';deliver.parent.mkdir(parents=True,exist_ok=True)
    if deliver==mcp.resolve():raise ValueError('Cannot publish over the generated base')
    publishing=deliver.parent/('.mcgs_export_'+uuid.uuid4().hex+'.tmp')
    try:
        shutil.copy2(target,publishing)
        if C.sha(publishing.read_bytes())!=C.sha(target.read_bytes()):raise ValueError('Published copy fingerprint differs')
        os.replace(publishing,deliver)
    finally:
        if publishing.exists():publishing.unlink()
    report.update(deliver=str(deliver),final_export=str(final_export),pipeline='memory_plan_single_apply',timings=dict(total_seconds=time.perf_counter()-started,external_steps=C.STAGE_TIMINGS),plan=dict(written_fields=written,virtual_stages=plan.sequence,physical_apply_count=1 if written else 0,final_readback_equal=True),skipped=skipped)
    (out/'convert-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(report,ensure_ascii=False,indent=2))
