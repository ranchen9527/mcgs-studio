"""Accept only the exact append plan reproducible from the inspected MCP."""
from pathlib import Path
import json
import sys

import native_tool as nt


def validate(export_dir, manifest):
    export = nt.Export(export_dir)
    plan = nt.load(manifest)
    if plan["input_sha256"] != export.index["sha256"]:
        raise ValueError("Strategy baseline changed")
    current, registry, _, _ = export.strategy_pair()
    index = {r["iID"]: r for r in export.index["rows"] if r["table"] == "Trigger"}
    if len(index) != len(registry.triggers):
        raise ValueError("Incomplete Trigger index")
    for trigger in registry.triggers:
        fields = trigger.fields
        row = index.pop(fields["trigger_id"])
        payload = export.blob("Trigger", str(row["iID"]), "lbContext")
        if nt.unwrapped(payload) != nt.st.serialize_trigger_payload(trigger):
            raise ValueError("Trigger payload differs from the strategy registry")
        if (row["lStgyID"], row["lType"]) != (fields["strategy_id"], fields["trigger_type"]):
            raise ValueError("Existing Trigger index disagrees with registry")
    ops = plan["operations"]
    if len(ops) < 3 or [op["action"] for op in ops] != ["update"] * 2 + ["insert"] * (len(ops) - 2):
        raise ValueError("Expected two container updates followed by Trigger inserts")

    def payload(value):
        file = (manifest.parent / value["blob"]).resolve(strict=True)
        if file.parent != manifest.parent or file.name != value["blob"]:
            raise ValueError("Expected a local strategy payload")
        data = file.read_bytes()
        if nt.sha(data) != value["sha256"]:
            raise ValueError("Strategy payload changed")
        return data

    raw = payload(ops[0]["values"]["lbObjects"])
    nodes = nt.st.parse_strategy_array(nt.unwrapped(raw))
    items = []
    for node in nodes[len(current):]:
        action = nt.st.single_program_action(node)
        items.append(dict(name=node.fields["name"], comment=node.fields["comment"],
                          source=action.fields["source"]))
    # Recompile from the actual baseline, including the original container bytes,
    # before fingerprints, IDs and Trigger payloads. Never execute caller SQL names.
    verified = export_dir / "verified"
    nt.strategy_add(export, dict(input_sha256=export.index["sha256"], strategies=items), verified)
    expected = nt.load(verified / "manifest.json")
    if json.dumps(plan, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("Strategy operations differ from the verified append plan")
    for op in ops:
        for value in op["values"].values():
            if isinstance(value, dict):
                payload(value)
    return verified


if __name__ == "__main__":
    validate(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
