"""Windows file dialogs and Explorer activation for the local editor."""
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as w
import os
from pathlib import Path
import subprocess
from uuid import UUID


def foreground_editor_window():
    """Use the desktop browser showing Mcgs Studio as the native dialog owner."""
    user = ct.windll.user32
    user.GetForegroundWindow.restype = w.HWND
    user.GetClassNameW.argtypes = (w.HWND, w.LPWSTR, ct.c_int)
    user.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ct.c_int)
    hwnd = user.GetForegroundWindow()
    if hwnd:
        class_name = ct.create_unicode_buffer(64)
        caption = ct.create_unicode_buffer(512)
        user.GetClassNameW(hwnd, class_name, len(class_name))
        user.GetWindowTextW(hwnd, caption, len(caption))
        if class_name.value in {"Chrome_WidgetWin_1", "MozillaWindowClass"} and caption.value.startswith("Mcgs Studio"):
            return hwnd
    return None


@contextmanager
def shell_apartment():
    ole = ct.windll.ole32
    check_result(ole.CoInitializeEx(None, 2))  # COINIT_APARTMENTTHREADED
    try:
        yield ole
    finally:
        ole.CoUninitialize()


@contextmanager
def raise_dialog(title):
    """Raise the dialog after the Shell sets its title and makes it visible."""
    user = ct.windll.user32
    timer_proc = ct.WINFUNCTYPE(None, w.HWND, w.UINT, ct.c_size_t, w.DWORD)
    enum_proc = ct.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.SetTimer.argtypes = (w.HWND, ct.c_size_t, w.UINT, timer_proc)
    user.SetTimer.restype = ct.c_size_t
    user.KillTimer.argtypes = (w.HWND, ct.c_size_t)
    user.EnumThreadWindows.argtypes = (w.DWORD, enum_proc, w.LPARAM)
    user.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ct.c_int)
    user.IsWindowVisible.argtypes = (w.HWND,)
    user.SetForegroundWindow.argtypes = (w.HWND,)
    user.SetWindowPos.argtypes = (w.HWND, w.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, w.UINT)
    thread = ct.windll.kernel32.GetCurrentThreadId()

    @enum_proc
    def raise_matching_window(hwnd, timer_id):
        caption = ct.create_unicode_buffer(len(title) + 2)
        user.GetWindowTextW(hwnd, caption, len(caption))
        if caption.value != title or not user.IsWindowVisible(hwnd):
            return True
        if not user.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0013):  # TOPMOST, NOACTIVATE, keep bounds
            return False
        user.SetForegroundWindow(hwnd)
        user.KillTimer(None, timer_id)
        return False

    @timer_proc
    def on_timer(_hwnd, _msg, timer_id, _time):
        user.EnumThreadWindows(thread, raise_matching_window, timer_id)

    timer = user.SetTimer(None, 0, 50, on_timer)
    if not timer:
        raise ct.WinError()
    try:
        yield
    finally:
        user.KillTimer(None, timer)


def check_result(result):
    if result < 0:
        raise OSError(f"Windows 文件操作失败（0x{result & 0xFFFFFFFF:08X}）")


def com_call(obj, slot, *types, result=w.LONG):
    table = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
    return ct.WINFUNCTYPE(result, ct.c_void_p, *types)(table[slot])


def guid(value):
    return (ct.c_byte * 16).from_buffer_copy(UUID(value).bytes_le)


class FileFilter(ct.Structure):
    _fields_ = [("name", w.LPCWSTR), ("pattern", w.LPCWSTR)]


def pick_path(title, *, folders=False):
    """Use IFileDialog to return a filesystem path or None when cancelled."""
    clsid = guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7")  # FileOpenDialog
    iid = guid("42f85136-db7e-439c-85f1-e4075d135fc8")     # IFileDialog
    owner = foreground_editor_window()
    with shell_apartment() as ole, raise_dialog(title):
        dialog = ct.c_void_p()
        check_result(ole.CoCreateInstance(ct.byref(clsid), None, 1, ct.byref(iid), ct.byref(dialog)))
        try:
            options = w.DWORD()
            check_result(com_call(dialog, 10, ct.POINTER(w.DWORD))(dialog, ct.byref(options)))  # GetOptions
            flags = 0x40 | (0x20 if folders else 0)  # FOS_FORCEFILESYSTEM | FOS_PICKFOLDERS
            check_result(com_call(dialog, 9, w.DWORD)(dialog, options.value | flags))  # SetOptions
            check_result(com_call(dialog, 17, w.LPCWSTR)(dialog, title))  # SetTitle
            if folders:
                check_result(com_call(dialog, 18, w.LPCWSTR)(dialog, "选择文件夹"))  # SetOkButtonLabel
            else:
                choices = [
                    FileFilter("MCGS 工程 JSON / MCP (*.json;*.mcp)", "*.json;*.mcp"),
                    FileFilter("所有文件 (*.*)", "*.*")]
                filters = (FileFilter * len(choices))(*choices)
                check_result(com_call(dialog, 4, w.UINT, ct.POINTER(FileFilter))(dialog, len(filters), filters))
            result = com_call(dialog, 3, w.HWND)(dialog, owner)  # IModalWindow::Show
            if result & 0xFFFFFFFF == 0x800704C7:  # HRESULT_FROM_WIN32(ERROR_CANCELLED)
                return None
            check_result(result)
            item = ct.c_void_p()
            check_result(com_call(dialog, 20, ct.POINTER(ct.c_void_p))(dialog, ct.byref(item)))  # GetResult
            try:
                path = ct.c_void_p()
                check_result(com_call(item, 5, w.DWORD, ct.POINTER(ct.c_void_p))(
                    item, 0x80058000, ct.byref(path)))  # IShellItem::GetDisplayName(SIGDN_FILESYSPATH)
                try:
                    return Path(ct.wstring_at(path))
                finally:
                    ole.CoTaskMemFree(path)
            finally:
                com_call(item, 2, result=w.ULONG)(item)  # IUnknown::Release
        finally:
            com_call(dialog, 2, result=w.ULONG)(dialog)


def open_in_explorer(file):
    """Open the file's folder and select the file when it exists."""
    selected = False
    if file.is_file():
        with shell_apartment():
            shell = ct.windll.shell32
            shell.ILCreateFromPathW.argtypes = (w.LPCWSTR,)
            shell.ILCreateFromPathW.restype = ct.c_void_p
            shell.SHOpenFolderAndSelectItems.argtypes = (ct.c_void_p, w.UINT, ct.c_void_p, w.DWORD)
            shell.ILFree.argtypes = (ct.c_void_p,)
            pidl = shell.ILCreateFromPathW(str(file))
            if pidl:
                try:
                    selected = shell.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0
                finally:
                    shell.ILFree(pidl)
    if not selected:
        os.startfile(str(file.parent))
    return selected, raise_explorer(file.parent)


def raise_explorer(folder):
    """Find the Explorer window by its full path, including an already-open tab."""
    script = r'''
$shell = New-Object -ComObject Shell.Application
$target = $env:MCGS_REVEAL_FOLDER.TrimEnd('\')
for ($attempt = 0; $attempt -lt 12; $attempt++) {
    foreach ($window in $shell.Windows()) {
        $path = $window.Document.Folder.Self.Path
        if ($path -and $path.TrimEnd('\') -eq $target) {
            [Console]::Write([int64]$window.HWND)
            exit
        }
    }
    Start-Sleep -Milliseconds 100
}
'''
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                env=dict(os.environ, MCGS_REVEAL_FOLDER=str(folder)),
                                capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        hwnd = int(result.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return False
    user = ct.windll.user32
    user.GetAncestor.argtypes = (w.HWND, w.UINT)
    user.GetAncestor.restype = w.HWND
    hwnd = user.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT for tab-hosted Explorer views
    user.IsIconic.argtypes = (w.HWND,)
    user.ShowWindowAsync.argtypes = (w.HWND, ct.c_int)
    user.SetForegroundWindow.argtypes = (w.HWND,)
    user.SetWindowPos.argtypes = (w.HWND, w.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, w.UINT)
    if user.IsIconic(hwnd):
        user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
    if user.SetForegroundWindow(hwnd):
        return True
    # Explorer can refuse keyboard activation. Raise it above normal windows, then unpin it.
    flags = 0x0013  # SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE
    if not user.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags):
        return False
    return bool(user.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags))
