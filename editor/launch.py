# -*- coding: utf-8 -*-
"""mcgs-studio 编辑器启动器（2026-11-21 项目化：单端口 8888 + 项目记忆）。

用法：
    python launch.py                       # 装载上次项目（projects.json 的 last）
    python launch.py --project <项目目录>   # 打开指定项目目录
    python launch.py --spec 工程.json      # 兼容旧用法

可选覆盖：--port（默认 8888）--no-open
热切换：浏览器顶栏「项目 ▾」→ /api/project/open（服务不重启）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from runtime_paths import runtime_root
from editor_pages import startup_lock, sync_page

RUNTIME = runtime_root()
PROJECTS_FILE = (RUNTIME or HERE) / "projects.json"
DEFAULT_PORT = 8888


def load_projects() -> dict:
    try:
        return json.loads(PROJECTS_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"last": "", "list": []}


def port_alive(port: int) -> bool:
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            return json.load(r).get("ok") is True
    except Exception:
        return False


def resolve_project(a) -> str:
    """优先级：--project > MCGS_PROJECT > projects.json 的 last > ""（空载启动）。
    2026-11-24 设计要求：打开载体是空的——无参启动不自动建项目，前端显示新建/打开欢迎页。"""
    import os
    if a.project:
        return str(Path(a.project).resolve())
    env = os.environ.get("MCGS_PROJECT")
    if env:
        return str(Path(env).resolve())
    pd = load_projects()
    if pd.get("last") and Path(pd["last"]).exists():
        return pd["last"]
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="mcgs-studio 编辑器")
    ap.add_argument("--project", default="", help="项目目录或工程 JSON 路径")
    ap.add_argument("--spec", default="", help="（兼容旧用法）显式工程JSON路径")
    ap.add_argument("--json", default="", help="项目目录下的工程JSON文件名（工程JSON名≠目录名时用）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-open", action="store_true", help="仅在已有浏览器工具负责同步界面或明确只需后台时使用")
    ap.add_argument("--background", action="store_true", help="隐藏服务控制台，就绪后退出启动器")
    requested = time.time_ns()
    a = ap.parse_args()

    runtime_dir = (RUNTIME or HERE.parent / "local-artifacts") / "editor-service"
    runtime_dir.mkdir(parents=True,exist_ok=True)
    if a.background:
        startup_log=open(runtime_dir/'launcher.log','a',encoding='utf-8',buffering=1)
        sys.stdout=startup_log;sys.stderr=startup_log
    with startup_lock(runtime_dir, a.port):
        result = start(a, runtime_dir, requested)
    if isinstance(result, int):
        return result
    try:
        return result.wait()
    except KeyboardInterrupt:
        result.terminate()
        return 0


def start(a, runtime_dir, requested):
    url = f"http://127.0.0.1:{a.port}/"
    if a.spec:
        # 显式路径保留文件名，避免同目录的其他 JSON 被当作当前工程。
        project = str(Path(a.spec).resolve())
    else:
        project = resolve_project(a)

    if port_alive(a.port):
        # 只在目标工程变化时切换，保留同工程的打开标识和编辑状态。
        try:
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if RUNTIME:
                with op.open(url + "api/health", timeout=2) as r:
                    if json.load(r).get("runtime") != str(RUNTIME):
                        print("端口上的编辑器属于其他工作入口。请先关闭该服务，再启动当前入口。", file=sys.stderr)
                        return 4
            with op.open(url + "api/projects", timeout=2) as r:
                pj = json.load(r)
            if project:
                current_key = "current_spec" if Path(project).is_file() else "current"
                if not pj.get(current_key) or Path(pj[current_key]).resolve() != Path(project).resolve():
                    req = urllib.request.Request(url + "api/project/open",
                                                 data=json.dumps({"path": project}).encode(),
                                                 headers={"Content-Type": "application/json"}, method="POST")
                    with op.open(req, timeout=30) as r:
                        info = json.load(r)
                    if not info.get("ok"):
                        print("切换项目失败：", info.get("error", ""), file=sys.stderr)
                        return 2
                    print("已热切换项目:", info.get("project"), "控件数:", info.get("controls"))
                else:
                    print("服务已在运行，且已是该项目:", project)
        except Exception as e:
            print("热切换失败（服务在跑但切换出错）:", e)
            return 2
        if not a.no_open:
            sync_page(url, a.port, False, runtime_dir, requested)
        return 0

    if project and not Path(project).exists():
        print("项目路径不存在:", project)
        print("  用 --project 指定，或在 projects.json 里配置 last")
        return 2

    print("项目:", project or "（空载体——请在前端新建或打开项目）")
    cmd = [sys.executable, "-B", "-X", "utf8", str(HERE / "server.py"), "--port", str(a.port)]
    if project:
        cmd += ["--project", project]
    if getattr(a, "json", ""):
        cmd += ["--json", a.json]

    import subprocess
    # Keep background service output out of the launcher pipe and hidden console.
    server_log=open(runtime_dir/'server.log','a',encoding='utf-8',buffering=1)
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=server_log,
                            stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if sys.platform=='win32' else 0)
    for _ in range(50):
        if port_alive(a.port):
            break
        time.sleep(0.4)
    else:
        print("服务启动失败，请检查 server.py 输出")
        proc.terminate()
        return 3

    print("已启动:", url)
    if not a.no_open:
        sync_page(url, a.port, True, runtime_dir, requested)
    return 0 if a.background else proc


if __name__ == "__main__":
    raise SystemExit(main())
