"""Offline regression checks for shared defaults, public paths and release boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import importlib.util,json,sys
from editor_defaults import load
from check_doc_vs_skill import compare
from check_repository import package_files,check_sources
from check_spec import check
from path_resolve import project_paths

def run():
    root=Path(__file__).resolve().parents[1];passed=[]
    def require(name,condition):
        if not condition:raise AssertionError(name)
        passed.append(name)
    require('generated defaults agree with policy',compare(root)['ok'])
    a,b=load(root),load(root);a['标签']['fontSize']=40
    require('defaults are independent copies',b['标签']['fontSize']==14)
    spec=importlib.util.spec_from_file_location('architecture_editor_server',root/'editor/server.py')
    server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
    source=dict(schema='mcgs-studio/v2',project=dict(name='sample',resolution=[800,480]),variables=[],windows=[dict(name='sample',controls=[])])
    server.apply_patch(source,dict(op='add_control',window='sample',control_obj=dict(kind='标签',name='sample',rect=[10,10,200,40],fill=[12,34,56],fontSize=18,text='sample')))
    server._fixed_text_policy(source);control=source['windows'][0]['controls'][0]
    require('explicit creation fields retained',control['fill']==[12,34,56] and control['fontSize']==18 and control['text']=='sample')
    require('missing defaults and fixed policy applied',control['border']==[0,0,0] and control['fontFamily']=='宋体' and control['bold'] is True)
    require('default API uses shared creation policy',server.component_defaults()['kinds']['输入框']['defaults']['roundHalf'] is True)
    server.apply_patch(source,dict(op='add_control',window='sample',control_obj=dict(kind='位图',name='bitmap',rect=[0,0,200,80])))
    bitmap=source['windows'][0]['controls'][-1]
    require('new bitmap uses generic creation image',bitmap['image']=='@sys:位图_新建默认图片.png' and (root/'assets/system-library/_default/位图_新建默认图片.png').is_file())
    bitmap['image']='@sys:位图_默认图片.png';server._fixed_text_policy(source)
    require('existing bitmap image retained',bitmap['image']=='@sys:位图_默认图片.png')
    from check_repository import session_builds, editor_runtime_build, file_manifest
    paths = package_files(root)
    names = {p.relative_to(root).as_posix() for p in paths}
    require("single-pass launch digests match independent reads", session_builds(root) == (
        file_manifest(root, paths)["descriptor_sha256"], editor_runtime_build(root)))
    sys.path.insert(0, str(root / "assets/native-cli/scripts"))
    from mcgs_file import nf, studio_seed, table_row
    from window_props_patch import read_props
    from wndcontrol_startup import parse, child_ids, set_children, set_startup
    from window_add import unwrap
    seed = studio_seed((1024, 600), [dict(name="A00", size=[320,240], child=True), dict(name="A01")], "A01")
    info = nf.binary(table_row(seed, "TPCInfo")["lbContext"]).decode("utf-16le")
    require("initial seed has target resolution", info.startswith("其他型号(1024x600):1024:600:"))
    windows = [read_props(unwrap(nf.binary(row["lbObjects"]))) for row in seed["WndUser"]["rows"]]
    require("initial windows keep distinct sizes", [win["size"] for win in windows] == [[320,240],[1024,600]])
    start = parse(nf.binary(seed["WndControl"]["rows"][0]["lbObjects"]))
    require("initial startup matches requested window", start["name"] == "A01" and start["wid"] == 2)
    master = nf.binary(seed["WndControl"]["rows"][0]["lbObjects"])
    require("seed registers child windows", windows[0]["child"] and child_ids(master) == [1])
    master = set_startup(master, "LongerStartup", 2)
    master = set_children(master, {65537: True, 8: True})
    updated = set_children(master, {1: False, 8: True, 9: True})
    require("child list preserves unpaired ids and startup", child_ids(updated) == [65537, 8, 9]
            and parse(master) == parse(updated) and updated[:-14] == master[:-14])
    require("child registration is idempotent", set_children(updated, {9: True}) == updated)
    require("rebuild drops unrelated ids", child_ids(set_children(updated, {8: True}, rebuild=True)) == [8])
    for bad in (master[:-1], master + b"x", master[:-4] + master[-8:-4]):
        try:
            set_children(bad, {8: False})
        except ValueError:
            continue
        raise AssertionError("Malformed child list accepted")
    require("public package ships no database", not any(name.lower().endswith(".mcp") for name in names))
    require('local project history excluded' ,'editor/projects.json' not in names)
    require('duplicate reference directory absent',not (root/'references/references').exists())
    with TemporaryDirectory(prefix='mcgs_architecture_') as directory:
        project=Path(directory)/'sample';project.mkdir();(project/'sample.json').write_text('{}',encoding='utf-8')
        paths=project_paths(project)
        require('current project convention',paths['spec']==project/'sample.json' and paths['assets']==project/'素材' and paths['deliver']==project/'sample.mcp')
        private=project/'references/private.md';private.parent.mkdir()
        private.write_text('C:'+chr(92)+'Users'+chr(92)+'example'+chr(92)+'project',encoding='utf-8')
        errors,_=check_sources(project,[private])
        require('private host path blocks release',bool(errors))
        private.write_text('\u6296\u97f3\u53f7',encoding='utf-8')
        require('promotion in documentation blocks release',bool(check_sources(project,[private])[0]))
        fixture = project / 'references/fixture.json'
        private_name = 'SampleCustomer-HMI'
        fixture.write_text(json.dumps({'title': private_name}), encoding='utf-8')
        require('configured project name blocks release', bool(check_sources(project, [fixture], [private_name])[0]))
        fixture.write_text(json.dumps({'project': {}, 'windows': [], 'variables': []}), encoding='utf-8')
        require('project JSON blocks release regardless of filename', bool(check_sources(project, [fixture])[0]))
        asset = project / "assets" / "defaults" / "component_defaults.json"
        asset.parent.mkdir(parents=True)
        import base64
        for field, encoded in (
            ("hex", private_name.encode("utf-16-le").hex()),
            ("binary", base64.b64encode(private_name.encode()).decode("ascii")),
        ):
            asset.write_text(json.dumps({field: encoded}), encoding="utf-8")
            require("encoded private identifier blocks release " + field,
                    bool(check_sources(project, [asset], [private_name])[0]))
        asset.write_text('{"safe": true}', encoding="utf-8")
        require("known runtime asset allowed", not check_sources(project, [asset])[0])
        unknown_asset = asset.with_name("new-sample.json")
        unknown_asset.write_bytes(asset.read_bytes())
        require("unknown asset JSON blocked", bool(check_sources(project, [unknown_asset])[0]))
        misplaced = project / "editor" / "sample.json"
        misplaced.parent.mkdir()
        misplaced.write_bytes(asset.read_bytes())
        require("undeclared editor JSON blocked", bool(check_sources(project, [misplaced])[0]))
        private_path = chr(67)+chr(58)+chr(92)+"Users"+chr(92)+"Example"+chr(92)+"sample.json"
        asset.write_text(json.dumps({"payload": private_path.encode("utf-16-le").hex()}), encoding="utf-8")
        require("encoded local path blocks release", bool(check_sources(project, [asset])[0]))
        scratch = project / "scripts" / ".cache"
        scratch.mkdir(parents=True)
        (scratch / "output.json").write_text("{}", encoding="utf-8")
        require("cache contents excluded", not any(scratch in p.parents for p in package_files(project)))
        unexpected = fixture.with_suffix('.zip')
        unexpected.write_bytes(b'local archive')
        require('unexpected release payload blocked', bool(check_sources(project, [unexpected])[0]))
        page=project/'editor/static/index.html';page.parent.mkdir(parents=True)
        welcome='<div id="welcome"><!-- BEGIN WELCOME PROMOTION -->\u6296\u97f3\u53f7<!-- END WELCOME PROMOTION --></div><script src="app.js"></script>'
        page.write_text(welcome,encoding='utf-8')
        require('welcome promotion allowed',not check_sources(project,[page])[0])
        page.write_text(welcome+'\u6296\u97f3\u53f7',encoding='utf-8')
        require('promotion outside welcome blocks release',bool(check_sources(project,[page])[0]))
        page.write_text(welcome.replace('<div id="welcome">','<div>'),encoding='utf-8')
        require('promotion requires welcome container',bool(check_sources(project,[page])[0]))
    text_only=dict(schema='mcgs-studio/v2',project=dict(name='sample',resolution=[800,480]),variables=[],windows=[dict(name='sample',size=[800,480],type='标准窗口',public=False,bg=[255,255,255],controls=[dict(kind='标签',name='label_'+str(i),rect=[0,i*10,100,10],text='sample',fontSize=10) for i in range(45)])])
    issues,_=check(text_only)
    require('native text-only layout is not a format error',not any(p['level']=='error' and p['rule'] in ('asset_none','kind_state_missing','kind_misuse') for p in issues))
    return passed

if __name__=='__main__':print(json.dumps(dict(ok=True,passed=run()),ensure_ascii=False,indent=2))
