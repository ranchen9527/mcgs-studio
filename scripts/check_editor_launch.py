"""Check page reuse without touching the user's service, browser or runtime."""
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import Mock, patch

S = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(S / "editor"))
import launch
import editor_pages as pages


def check(runtime):
    results = []
    from editor_slots import choose
    first = runtime / "first" / "panel.json"
    second = runtime / "second" / "panel.json"
    states = {8888: {}, 8889: {}}
    assert choose(first, states) == 8888
    states[8888] = {"spec": str(first)}
    assert choose(second, states) == 8889
    for path in (first, first.with_suffix(".mcp")):
        try:
            choose(path, states)
        except ValueError as error:
            assert "重复" in str(error)
        else:
            raise AssertionError("duplicate project accepted")
    states[8889] = {"spec": str(second)}
    try:
        choose(runtime / "third.json", states)
    except ValueError as error:
        assert "关闭" in str(error)
    else:
        raise AssertionError("third project accepted")
    states[8888] = {"spec": "None"}
    assert choose(first, states) == 8888
    results.append("primary_backup_duplicate_and_capacity")
    for no_open in (False, True):
        process = Mock()
        process.poll.return_value = None
        saved = sys.stdout, sys.stderr
        args = ["launch.py", "--background"] + (["--no-open"] if no_open else [])
        try:
            with (patch.object(sys, "argv", args), patch.object(launch, "resolve_project", return_value=""),
                  patch.object(launch, "port_alive", side_effect=[False, True]),
                  patch("subprocess.Popen", return_value=process) as spawn,
                  patch.object(launch, "sync_page") as sync):
                assert launch.main() == 0
                assert sync.call_count == int(not no_open)
                if not no_open:
                    assert sync.call_args.args[2] is True
                kwargs = spawn.call_args.kwargs
                assert kwargs["stdout"] is not None and kwargs["stdin"] == -3
                if sys.platform == "win32":
                    import subprocess
                    assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
                process.wait.assert_not_called()
                kwargs["stdout"].close()
        finally:
            if sys.stdout is not saved[0]:
                sys.stdout.close()
            sys.stdout, sys.stderr = saved
        results.append("hidden_no_open" if no_open else "hidden_sync")

    url = "http://127.0.0.1:8888/"
    with (patch.object(sys, "argv", ["launch.py"]),
          patch.object(launch, "resolve_project", return_value=""),
          patch.object(launch, "port_alive", return_value=True),
          patch.object(launch.urllib.request, "build_opener") as opener,
          patch.object(pages, "connected", return_value=True) as live,
          patch.object(pages, "desktop_tab", return_value=False) as sleeping,
          patch.object(pages, "wait_for_page", return_value=False) as wait,
          patch.object(pages.webbrowser, "open", return_value=True) as opened,
          patch("subprocess.Popen") as spawn):
        data = json.dumps({"current":"", "runtime":str(runtime)}).encode()
        opener.return_value.open.side_effect = lambda *a, **kw: io.BytesIO(data)
        assert launch.main() == launch.main() == 0
        opened.assert_not_called()
        sleeping.assert_not_called()
        results.append("connected_page_reused")
        live.return_value = False
        sleeping.return_value = True
        assert launch.main() == 0
        opened.assert_not_called()
        results.append("sleeping_tab_reused")
        sleeping.return_value = False
        fresh = runtime / "fresh"
        fresh.mkdir()
        sleeping.reset_mock()
        wait.reset_mock()
        pages.sync_page(url, 8888, True, fresh, time.time_ns())
        sleeping.assert_not_called()
        opened.assert_called_once_with(url)
        wait.assert_called_once_with(url, 4)
        opened.reset_mock()
        results.append("first_open_no_reconnect_delay")
        (runtime / "page-8888.live").touch()
        wait.return_value = True
        pages.sync_page(url, 8888, True, runtime, time.time_ns())
        opened.assert_not_called()
        results.append("restart_reconnected")
        wait.return_value = False
        earlier = time.time_ns() - 10000000
        assert launch.main() == 0
        pages.sync_page(url, 8888, False, runtime/"editor-service", earlier)
        opened.assert_called_once_with(url)
        spawn.assert_not_called()
        results.append("closed_page_opens_once")

    assert "wscript.exe" in (S/"editor/start_editor.bat").read_text(encoding="ascii")
    assert "shell.Run(command, 0, False)" in (S/"editor/start_editor.vbs").read_text(encoding="ascii")
    return results


with TemporaryDirectory() as tmp, patch.object(launch, "RUNTIME", Path(tmp)):
    print(json.dumps(dict(ok=True, passed=check(Path(tmp)))))
