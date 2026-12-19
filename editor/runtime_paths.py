"""Managed editor runtime storage and local failure records."""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Lock

_lock = Lock()


def runtime_root():
    value = os.environ.get("MCGS_EDITOR_RUNTIME")
    return Path(value).resolve() if value else None


def project_runtime(project, spec):
    root = runtime_root()
    if root is None:
        # 多份 JSON 可以位于同一目录。保留目录同名工程原有的 work。
        if os.path.normcase(spec.stem) == os.path.normcase(project.name):
            return project
        root = project / "work"
    identity = os.path.normcase(str(spec.resolve()))
    key = sha256(identity.encode("utf-8")).hexdigest()[:16]
    return root / "projects" / f"{project.name}-{key}"


def undo_snapshots(history):
    return [path for path in history.glob("*.json") if path.stem.isdecimal() and path.is_file()]


def project_undo_history(spec):
    return spec.parent / "history" / "JSON" / spec.name


def record_failure(error, **fields):
    target = os.environ.get("MCGS_FAILURE_LOG")
    if not target:
        return
    path = Path(target)
    entry = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "role": os.environ.get("MCGS_SESSION_ROLE", ""),
        "version": os.environ.get("MCGS_SESSION_BUILD", ""),
        **fields,
        "error": str(error),
    }
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + chr(10))
