"""字节级回写器：`apply -Write bytes|auto` 的实现。

对**已复制的输出文件**做原位替换：BLOB 等长、文件大小与 Jet 页结构完全不变，
原厂软件看不出差异。任何一条前置校验失败立即中止，绝不猜位置。

前提（缺一不可）：
1. 目标文件 SHA256 == manifest.input_sha256（没被别的改动污染）
2. manifest 里每个 operation 都带 before_blob（原 BLOB 字节）
3. 新旧 BLOB 等长
4. 原 BLOB 在文件里唯一连续命中（分页则拒绝，由调用方回退数据库路径）

用法：
    python direct_apply.py --target out.MCP --manifest prep/manifest.json --report prep/direct.json
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blob_locator import replace_once


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_manifest(path) -> dict:
    m = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if m.get("format") != "mcgs-native-bounded-update-v1":
        raise ValueError("不是 mcgs-native-bounded-update-v1 manifest")
    if not isinstance(m.get("operations"), list) or not m["operations"]:
        raise ValueError("operations 为空")
    return m


def fingerprint_parts(fp):
    """把 `binary:<len>:<sha256>` 拆成 (len, sha256)；格式不符返回 (None, None)。"""
    if isinstance(fp, str) and fp.startswith("binary:"):
        parts = fp.split(":", 2)
        if len(parts) == 3:
            try:
                return int(parts[1]), parts[2].lower()
            except ValueError:
                pass
    return None, None


def apply(target, manifest_path) -> dict:
    target = Path(target).resolve()
    mpath = Path(manifest_path).resolve()
    mdir = mpath.parent
    m = read_manifest(mpath)
    baseline = m["input_sha256"].lower()

    data = target.read_bytes()
    initial_size = len(data)
    actual = sha(data)
    if actual != baseline:
        raise ValueError(f"目标文件 SHA256 与 manifest 基线不符：{actual} != {baseline}")

    plans = []
    for i, op in enumerate(m["operations"]):
        if op.get("action") != "update":
            raise ValueError(f"operation[{i}] 不是 update")
        table, key = op["table"], str(op["key"])
        before_name = op.get("before_blob")
        if not before_name:
            raise ValueError(f"{table}/{key}: manifest 缺少 before_blob，无法直改")
        if not isinstance(op.get("values"), dict) or not op["values"]:
            raise ValueError(f"{table}/{key}: values 为空")
        before_path = (mdir / before_name).resolve()
        if not before_path.is_relative_to(mdir):
            raise ValueError("before_blob 路径逃逸 manifest 目录")
        before = before_path.read_bytes()
        for field, value in op["values"].items():
            after_path = (mdir / value["blob"]).resolve()
            if not after_path.is_relative_to(mdir):
                raise ValueError("values.blob 路径逃逸 manifest 目录")
            after = after_path.read_bytes()
            if sha(after) != value["sha256"].lower():
                raise ValueError(f"{table}/{key}/{field}: 新 BLOB sha256 不符")
            size, digest = fingerprint_parts(op.get("before", {}).get(field))
            if size is not None and (size != len(before) or digest != sha(before)):
                raise ValueError(f"{table}/{key}/{field}: 原 BLOB 与 before 指纹不符")
            if len(before) != len(after):
                raise ValueError(
                    f"{table}/{key}/{field}: 长度不等 {len(before)}B -> {len(after)}B，"
                    "直改无法原位替换"
                )
            plans.append({"table": table, "key": key, "field": field,
                          "before": before, "after": after})

    done = []
    for p in plans:
        data, pos = replace_once(data, p["before"], p["after"])
        done.append({"table": p["table"], "key": p["key"], "field": p["field"],
                     "offset": pos, "bytes": len(p["after"])})

    target.write_bytes(data)
    written = target.read_bytes()
    if sha(written) != sha(data):
        raise ValueError("写回后重新读取不一致")
    return {"write_path": "bytes", "target": str(target),
            "input_sha256": baseline, "output_sha256": sha(written),
            "file_size": len(written), "operations": done,
            "output_reread_equal": True,
            "file_size_unchanged": len(written) == initial_size}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="已复制的输出文件（原地修改）")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--report", help="报告 JSON 输出路径")
    args = parser.parse_args()
    try:
        report = apply(args.target, args.manifest)
    except Exception as exc:  # 交给调用方决定回退还是报错
        message = f"{type(exc).__name__}: {exc}"
        if args.report:
            Path(args.report).write_text(
                json.dumps({"write_path": "failed", "error": message}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
        print(f"DIRECT_FAILED: {message}", file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
