"""Check that a UI optimization preserves the bounds of off-window MCP controls."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "converter"))
import mcp_sync as sync
from incremental_windows import names_by_id
from 原生界面样式 import CommonEnvelope


def check(spec, mcp, export):
    digest, windows, index = sync.C.index_meta(export)
    renames = names_by_id(spec, windows, allow_missing=True)
    targets = {window["name"]: window for window in spec["windows"]}
    protected = []
    violations = []
    for row in index["rows"]:
        if row["table"] != "WndUser":
            continue
        original = row["strName"]
        name = renames.get(original, original)
        if name not in targets:
            continue  # A native-only window is preserved by incremental export.
        width, height = sync.SP.window_properties(export, row)["size"]
        order = [CommonEnvelope.parse(record) for record in sync.C.window_control_records(export, index, windows[original])]
        source_order = {control.name.value: ordinal for ordinal, control in enumerate(order)}
        controls = {control["name"]: control for control in targets[name]["controls"]}
        revised_order = {control: ordinal for ordinal, control in enumerate(controls)}
        for entry in order:
            x, y, right, bottom = entry.rect
            if 0 <= x < width and 0 <= y < height:
                continue
            control = entry.name.value
            rect = [x, y, right - x, bottom - y]
            protected.append({"window": name, "control": control, "rect": rect})
            if control not in controls or controls[control].get("rect") != rect:
                violations.append({"window": name, "control": control, "reason": "窗口外构件的原位置和尺寸须保留"})
                continue
            for other in source_order.keys() & revised_order.keys():
                if ((source_order[other] < source_order[control]) !=
                        (revised_order[other] < revised_order[control])):
                    violations.append({"window": name, "control": control, "reason": "窗口外构件的原层级须保留"})
                    break
    if sync.fingerprint(mcp) != digest:
        raise ValueError("核对期间基础 MCP 已变化，请重新核对")
    return {"ok": not violations, "source_sha256": digest, "protected": protected,
            "violations": violations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path, help="Working JSON")
    parser.add_argument("--mcp", required=True, type=Path, help="Unmodified base MCP")
    parser.add_argument("--work", required=True, type=Path, help="Directory for native readback")
    args = parser.parse_args()
    args.work.mkdir(exist_ok=True, parents=True)
    export = sync.inspect(args.mcp, args.work)
    result = check(sync.C.load_json(args.spec), args.mcp, export)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
