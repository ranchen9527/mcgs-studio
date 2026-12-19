"""Serialize editor startup and find interactive pages, including sleeping Edge tabs."""
from contextlib import contextmanager
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser


@contextmanager
def startup_lock(directory, port):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"startup-{port}.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt
            deadline = time.monotonic() + 65
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        # Closing the handle releases the lock, including after a crash.
        yield


def desktop_tab(port, last_connected=0):
    """Check browser tab headers only. Timers and network may stop during tab discard."""
    if sys.platform != "win32":
        return False
    script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$element = [System.Windows.Automation.AutomationElement]
$scope = [System.Windows.Automation.TreeScope]
$browser = [System.Windows.Automation.PropertyCondition]::new($element::ClassNameProperty,'Chrome_WidgetWin_1')
$tab = [System.Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty,[System.Windows.Automation.ControlType]::TabItem)
$unknown = $false
foreach ($window in $element::RootElement.FindAll($scope::Children,$browser)) {
    try {
        if ($window.Current.Name.StartsWith('Mcgs Studio [PORT]')) { exit 0 }
        $tabs = $window.FindAll($scope::Descendants,$tab)
        # Minimized Chromium windows can remove the entire tab strip from UIA.
        # Only trust the previous live stream if that browser predates it.
        if (!$tabs.Count -and LASTLIVE -gt 0) {
            $state = $window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern)
            if ($state.Current.WindowVisualState -eq 'Minimized') {
                $started = (Get-Process -Id $window.Current.ProcessId).StartTime
                if (([DateTimeOffset]$started).ToUnixTimeMilliseconds() -le LASTLIVE) { $unknown = $true }
            }
        }
        foreach ($item in $tabs) {
            if ($item.Current.Name.StartsWith('Mcgs Studio [PORT]')) { exit 0 }
        }
    } catch [System.Windows.Automation.ElementNotAvailableException] { continue }
}
if ($unknown) { exit 0 }
exit 1
"""
    script = script.replace("PORT", str(port)).replace("LASTLIVE", str(last_connected))
    try:
        result = subprocess.run(
            [os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
             "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=4, capture_output=True)
        if result.returncode not in (0, 1) or result.stderr:
            print("无法核对休眠标签页，使用页面连接状态。")
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        print("核对休眠标签页超时或不可用，使用页面连接状态。")
        return False


def connected(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "api/page-status", timeout=1) as response:
            return json.load(response).get("connected") is True
    except (OSError, ValueError):
        return False


def wait_for_page(url, seconds):
    deadline = time.monotonic() + seconds
    while not connected(url):
        if time.monotonic() >= deadline:
            return False
        time.sleep(.15)
    return True


def sync_page(url, port, started, directory, requested):
    # The previous process may have just dispatched the same browser request.
    stamp = directory / f"browser-{port}.stamp"
    if connected(url) or (stamp.exists() and stamp.stat().st_mtime_ns >= requested):
        return
    live = directory / f"page-{port}.live"
    try:
        last_connected = live.stat().st_mtime_ns // 1_000_000
    except FileNotFoundError:
        last_connected = 0
    # A fresh service with no previous browser request has no page to reconnect.
    if not started or last_connected or stamp.exists():
        deadline = time.monotonic() + (2.5 if started else .4)
        if desktop_tab(port, last_connected) or wait_for_page(url, max(0, deadline - time.monotonic())):
            return
    if webbrowser.open(url):
        stamp.touch()
        # Keep simultaneous entry points serialized until the document registers.
        wait_for_page(url, 4)
    else:
        print("请在浏览器中打开", url)
