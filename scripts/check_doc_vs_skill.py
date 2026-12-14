"""Verify generated browser/document defaults against the shared editor policy."""
from pathlib import Path
import argparse,json
from editor_defaults import load


def generated(root):
    defaults=load(root)
    browser="  const DEFAULT_PARAMS = "+json.dumps(defaults,ensure_ascii=False,separators=(",",":"))+";"
    rows=["| 构件 | 缺省尺寸（像素） | 字号 | 主要默认字段 |","|---|---|---|---|"]
    for kind,c in defaults.items():
        rect=c.get('rect');size=str(rect[2])+"×"+str(rect[3]) if rect else '由原生模板提供'
        selected={k:v for k,v in c.items() if k not in ('rect','fontSize','fontFamily','bold','up','down','states')}
        detail=json.dumps(selected,ensure_ascii=False,separators=(',',':')).replace('|','&#124;')
        rows.append('| '+kind+' | '+size+' | '+str(c.get('fontSize','—'))+' | `'+detail+'` |')
    rows.append('')
    return browser,'\n'.join(rows)


def compare(root=None,update=False):
    root=Path(root) if root is not None else Path(__file__).resolve().parents[1]
    browser,table=generated(root);diffs=[]
    entries=[(root/'editor/static/app.js','  // BEGIN GENERATED EDITOR DEFAULTS\n','\n  // END GENERATED EDITOR DEFAULTS',browser),
      (root/'references/ui-design.md','<!-- BEGIN GENERATED DEFAULTS -->\n','<!-- END GENERATED DEFAULTS -->',table)]
    for path,start,end,value in entries:
        text=path.read_text(encoding='utf-8');a=text.index(start)+len(start);b=text.index(end,a)
        if text[a:b]!=value:
            diffs.append(dict(file=path.relative_to(root).as_posix(),field='generated_defaults'))
            if update:path.write_text(text[:a]+value+text[b:],encoding='utf-8')
    return dict(ok=not diffs or update,updated=bool(update and diffs),diffs=diffs)


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--update',action='store_true');ap.add_argument('--json',action='store_true');a=ap.parse_args()
    result=compare(update=a.update);print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result['ok'] else 1

if __name__=='__main__':raise SystemExit(main())
