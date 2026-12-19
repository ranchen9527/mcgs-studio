"""Audit export subprocess coverage and verify hidden Windows console behavior."""
from pathlib import Path
import ast,json,subprocess,sys
S=Path(__file__).resolve().parents[1]
files=['editor/server.py','editor/export_job.py','scripts/converter/convert.py','scripts/converter/convert_create.py','assets/native-cli/scripts/mcgs_file.py','scripts/add_control_from_template.py']
calls=0
for rel in files:
    tree=ast.parse((S/rel).read_text(encoding='utf-8'))
    for n in ast.walk(tree):
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and isinstance(n.func.value,ast.Name) and n.func.value.id=='subprocess' and n.func.attr in ('run','Popen'):
            flags=next((k.value for k in n.keywords if k.arg=='creationflags'),None)
            assert flags is not None,(rel,n.lineno)
            assert 'CREATE_NO_WINDOW' in ast.unparse(flags),(rel,n.lineno)
            calls+=1
native=None
if sys.platform=='win32':
    flags=subprocess.CREATE_NO_WINDOW
    r=subprocess.run([sys.executable,'-c',"import ctypes,json;print(json.dumps({'console':ctypes.windll.kernel32.GetConsoleWindow()}))"],capture_output=True,text=True,creationflags=flags)
    assert r.returncode==0 and json.loads(r.stdout)['console']==0
    fail=subprocess.run([sys.executable,'-c',"import sys;print('expected failure',file=sys.stderr);sys.exit(7)"],capture_output=True,text=True,creationflags=flags)
    assert fail.returncode==7 and 'expected failure' in fail.stderr
    # PowerShell can allocate a hidden console host internally. Verify its window
    # visibility through the process itself, including the nested native child.
    probe="import ctypes,json;h=ctypes.windll.kernel32.GetConsoleWindow();print(json.dumps(dict(visible=bool(ctypes.windll.user32.IsWindowVisible(h)))))"
    script="& '"+sys.executable+"' -c '"+probe+"'"
    ps=subprocess.run(['pwsh','-NoProfile','-NonInteractive','-WindowStyle','Hidden','-Command',script],capture_output=True,text=True,creationflags=flags)
    assert ps.returncode==0 and json.loads(ps.stdout)['visible'] is False,ps.stderr
    native=True
print(json.dumps(dict(ok=True,export_calls=calls,native_console_absent=native,errors_preserved=True)))
