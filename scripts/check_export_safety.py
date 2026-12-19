"""Offline regression checks for export cancellation and committed apply reports."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "editor"), str(ROOT / "scripts/converter"), str(ROOT / "scripts")]
from export_job import Cancelled, ExportJob
from convert import _wait_export_worker, sha, verify_apply_receipt


def check_plan(directory):
    from planned_create import ExportPlan
    snapshot = directory / "snapshot"
    snapshot.mkdir()
    old = b"old"
    before = "binary:3:" + sha(old)
    row = dict(table="WndUser", row_key=1, lbObjects=dict(file="win.bin", bytes=3, sha256=sha(old)))
    (snapshot/"win.bin").write_bytes(old)
    (snapshot/"index.json").write_text(json.dumps(dict(sha256="real", rows=[row])))
    (snapshot/"fingerprints.json").write_text(json.dumps(dict(
        sha256="real", fingerprints={"WndUser":{"1":{"lbObjects":before}}})))
    plan = ExportPlan(snapshot, directory)
    manifest = directory / "patch.json"
    def stage(token, previous, data):
        (directory/"payload").write_bytes(data)
        op = dict(action="update", table="WndUser", key=1, before=dict(lbObjects=previous),
                  values=dict(lbObjects=dict(blob="payload", sha256=sha(data))))
        manifest.write_text(json.dumps(dict(input_sha256=token, operations=[op])))
        plan.virtual_apply(manifest)

    stage("real", before, b"one")
    token = json.loads((plan.root/"index.json").read_text())["sha256"]
    for digest, previous in [("real", before), (token, before)]:
        try:
            stage(digest, previous, b"two")
        except ValueError as error:
            assert "preimage" in str(error)
        else:
            raise AssertionError("stale plan accepted")
    stage(token, "binary:3:" + sha(b"one"), b"two")
    with patch("convert.run_apply") as apply, patch("convert.run_inspect", return_value=snapshot):
        try:
            plan.commit(directory/"source.mcp", directory)
        except ValueError as error:
            assert "readback mismatch" in str(error)
        else:
            raise AssertionError("incorrect physical readback accepted")
        apply.assert_called_once()
        merged = json.loads(apply.call_args.args[1].read_text())
        assert merged["input_sha256"] == "real" and len(merged["operations"]) == 1
        assert merged["operations"][0]["before"]["lbObjects"] == before
        assert (snapshot/"win.bin").read_bytes() == old


def check():
    with TemporaryDirectory() as folder:
        check_plan(Path(folder))
    job = ExportJob()
    job.begin("first", "project")
    assert not job.cancel("first", "other")["ok"]
    assert job.cancel("first", "project")["ok"]
    try:
        job.publish()
    except Cancelled:
        pass
    else:
        raise AssertionError("cancelled conversion could publish")
    job.finish()
    job.begin("next", "project")
    assert not job.cancel("first", "project")["ok"]
    job.publish()
    assert not job.cancel("next", "project")["ok"]
    job.finish()

    with TemporaryDirectory() as folder:
        source, manifest, out, report = [Path(folder) / name for name in ("input", "plan", "output", "receipt")]
        for path in source, manifest, out:
            path.write_bytes(path.name.encode())
        receipt = dict(input=str(source), target=str(out), input_sha256=sha(source.read_bytes()),
                       manifest_sha256=sha(manifest.read_bytes()), output_sha256=sha(out.read_bytes()),
                       committed=True, source_written=False, in_place=False, preflight_passed=True,
                       all_original_rows_preserved=True, all_written_values_reread_equal=True,
                       all_unlisted_fields_unchanged=True)
        report.write_text(json.dumps(receipt), encoding="utf8")
        proc = Mock()
        proc.wait.side_effect = [subprocess.TimeoutExpired("apply", .25),
                                 subprocess.TimeoutExpired("apply", 2), 1]
        assert _wait_export_worker(proc, ["apply"], 180, report)
        proc.kill.assert_called_once()
        verify_apply_receipt(report, source, manifest, out)
        for changes in (None, {"committed": False}, {"all_written_values_reread_equal": False},
                        {"input_sha256": ""}, {"manifest_sha256": ""}, {"output_sha256": ""}):
            if changes is None:
                report.unlink()
            else:
                report.write_text(json.dumps({**receipt, **changes}), encoding="utf8")
            try:
                verify_apply_receipt(report, source, manifest, out)
            except RuntimeError:
                continue
            raise AssertionError("unverified output accepted")
    print("PASS export cancellation, publication boundary and apply receipts")


if __name__ == "__main__":
    check()
