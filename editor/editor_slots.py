"""Two local editor slots. Only a free process can load a project."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import urllib.error
import urllib.request

from editor_pages import startup_lock
from runtime_paths import runtime_root

PORTS = (8888, 8889)
HERE = Path(__file__).resolve().parent
LOCKS = Path.home() / ".mcgs-studio" / "locks"
PORT = None
_handles = []


def history_lock():
    return startup_lock(LOCKS, "recent")


def check_root(path):
    root = os.environ.get("MCGS_EDITOR_PROJECT_ROOT")
    if root and not Path(path).resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("开发编辑器只允许打开开发临时区 projects 内的工程副本")


def same_project(path, current):
    if not path or not current or current == "None":
        return False
    path, current = Path(path).resolve(), Path(current).resolve()
    if path.is_dir():
        return path == current.parent
    return any(path == other or (path.exists() and other.exists() and path.samefile(other))
               for other in (current, current.with_suffix(".mcp")))


def release(handles=None):
    if handles is None:
        handles = _handles
    while handles:
        handles.pop().close()


def claim(path, handles=None):
    """Lock paths across installations, including a not-yet-created import destination."""
    check_root(path)
    if not PORT:
        return
    if handles is None:
        handles = _handles
    if handles:
        raise ValueError("该端口已有工程，请先保存并关闭")
    LOCKS.mkdir(parents=True, exist_ok=True)
    try:
        keys = set()
        for item in (path.resolve(), path.with_suffix(".mcp").resolve()):
            keys.add(os.path.normcase(str(item)))
            if item.is_file():
                st = item.stat()
                if st.st_ino:
                    keys.add(f"{st.st_dev}/{st.st_ino}")
        for key in sorted(keys):
            name = hashlib.sha256(key.encode()).hexdigest()
            handle = (LOCKS / (name + ".lock")).open("a+b")
            handles.append(handle)
            handle.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        release(handles)
        raise ValueError("工程已打开或无法取得独占锁，禁止重复打开") from exc


def request(port, endpoint, body=None):
    url = f"http://127.0.0.1:{port}/api/{endpoint}"
    data = None if body is None else json.dumps(body).encode()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, data, timeout=120 if data else 2) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if body is None:
            raise
        return json.load(exc)


def port_free(port):
    # Windows 连接未监听的回环端口会重试数秒，先检查能否绑定。
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
            return True
    except OSError:
        return False


def status(port):
    if port_free(port):
        return {}
    try:
        health = request(port, "health")
        root = runtime_root()
        if (health.get("slots") == list(PORTS) and health.get("ok")
                and health.get("runtime") == (str(root) if root else "")
                and health.get("source_build", "") == os.environ.get("MCGS_EDITOR_BUILD", "")):
            return health
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            return {}
    except (OSError, ValueError, AttributeError):
        pass
    return {"unavailable": True}


def occupied(state):
    return bool(state.get("busy") or state.get("unavailable") or state.get("spec") not in (None, "", "None"))


def choose(path, states):
    for port, state in states.items():
        if same_project(path, state.get("spec")):
            raise ValueError(f"该工程已在 {port} 打开，禁止重复打开。")
    for port in PORTS:
        if not occupied(states[port]):
            return port
    raise ValueError("两个端口均已占用。请先选择一个工程，保存并关闭后重试。")


def forward(port, endpoint, payload):
    if port not in PORTS or port == PORT:
        raise ValueError("无效的编辑器端口")
    state = status(port)
    if not state:
        command = [sys.executable, "-B", str(HERE / "launch.py"), "--port", str(port),
                   "--background", "--no-open", "--empty"]
        subprocess.run(command, check=True, timeout=35, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        state = status(port)
    if not state or occupied(state):
        raise ValueError(f"{port} 已被占用或未就绪，请重新选择工程")
    result = request(port, endpoint, dict(payload, expect_open_id=None))
    if result.get("ok"):
        result["opened_port"] = port
    return result
