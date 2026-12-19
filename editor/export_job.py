"""Cancellable staged conversion. Publishing and cancellation are mutually exclusive."""
import os
import signal
import subprocess
import tempfile
import threading
import time


class Cancelled(Exception):
    pass


class ExportJob:
    def __init__(self):
        self.guard = threading.Lock()
        self.stop = threading.Event()
        self.owner = None
        self.publishing = False

    def begin(self, token, project):
        with self.guard:
            self.stop.clear()
            self.owner = (token, project)
            self.publishing = False

    def cancel(self, token, project):
        with self.guard:
            if not token or (token, project) != self.owner:
                return {"ok": False, "error": "未找到对应的导出任务"}
            if self.publishing:
                return {"ok": False, "error": "正在保存目标文件，请等待写入完成"}
            self.stop.set()
            return {"ok": True}

    def finish(self):
        with self.guard:
            self.owner = None

    def check(self):
        if self.stop.is_set():
            raise Cancelled()

    def publish(self):
        with self.guard:
            self.check()
            self.publishing = True

    def run(self, command, timeout=600):
        self.check()
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            with subprocess.Popen(command, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                  start_new_session=os.name != "nt",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                deadline = time.monotonic() + timeout
                try:
                    while proc.poll() is None:
                        if self.stop.wait(.1):
                            raise Cancelled()
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(command, timeout)
                finally:
                    if proc.poll() is None:
                        stop_tree(proc)
                self.check()
                stdout.seek(0)
                stderr.seek(0)
                return subprocess.CompletedProcess(command, proc.returncode,
                    stdout.read().decode("utf-8", "replace"), stderr.read().decode("utf-8", "replace"))


def stop_tree(proc):
    """Stop this conversion and its native writers, never other editor workers."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait()
