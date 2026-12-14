"""McgsPro 工程文件命令行工具。

职责边界：
- 只处理工程级事务：整表读取、按计划改写、新建输出、结果回读；
- 每次落盘后都把输出整表读回并与计划比对，比对不过就当失败，不产出"半对"的文件；
- 源文件在计划执行前后各取一次摘要，中途被外部改动则中止。
"""

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import uuid

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import native_format as nf
from mcs_input_text import InputRecord
from mcs_window_archive import ControlRecord
from mcgs_templates_336 import CONTROL_MODULES, VARIABLE_RECORDS
from wndcontrol_startup import set_startup

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = _HERE.parent
NAME_LIMIT = 32
CONTROL_TYPES = {"label": 0x5008, "line": 0x5002, "rectangle": 0x5004, "numeric-input": 0x5025}
EDITABLE_KINDS = tuple(CONTROL_TYPES.values())
VARIABLE_TYPES = {"boolean": 1, "number": 2, "string": 3}
SEED_DIRECTORY = ROOT.parent / "skeletons"
CREATE_TEMPLATE_VERSION = "McgsPro 3.3.6.6354 SP1.3"


# ---------------------------------------------------------------- 通用工具

def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def powershell():
    """定位 PowerShell 7；未配置且不在 PATH 时报明确错误。"""
    configured = os.environ.get("MCGS_PWSH")
    found = configured or shutil.which("pwsh")
    if not found or not Path(found).is_file():
        raise ValueError("需要 PowerShell 7，可用环境变量 MCGS_PWSH 指定可执行文件")
    return Path(found)


def call_db(request):
    """把请求交给 PowerShell 侧的数据库脚本，返回其解析后的结果。"""
    proc = subprocess.run(
        [str(powershell()), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
         "-File", str(ROOT / "scripts/database.ps1")],
        input=json.dumps(request, ensure_ascii=True).encode("ascii"),
        capture_output=True,
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode:
        detail = proc.stderr.decode("utf-8-sig", errors="replace")
        raise RuntimeError("数据库操作失败：" + detail[:1200])
    return json.loads(proc.stdout.decode("utf-8-sig"))


def only_one(items, what="对象"):
    items = list(items)
    if len(items) != 1:
        raise ValueError("%s必须唯一，实际匹配 %d 个" % (what, len(items)))
    return items[0]


def table_row(data, name):
    return only_one((r for r in data["System"]["rows"] if r["strName"] == name), "系统行 " + name)


def normalized(data):
    """把整库内容规范化成可比较形态：字段、索引、行都排序后再比。"""
    out = {}
    for table, body in data.items():
        out[table] = {
            "fields": [(f["name"], f["type"], f.get("auto_increment", False), f["size"]) for f in body["fields"]],
            "indexes": sorted((i["name"], i["primary"], i["unique"], tuple(i["columns"]))
                              for i in body.get("indexes", [])),
            "rows": sorted(json.dumps(r, sort_keys=True, ensure_ascii=True) for r in body["rows"]),
        }
    return out


def check_name(value):
    """工程对象名：1..32 个 UTF-16 单元，且不含 NUL。"""
    if not isinstance(value, str) or not value:
        raise ValueError("对象名不能为空")
    if len(value.encode("utf-16le")) // 2 > NAME_LIMIT:
        raise ValueError("对象名不能超过 %d 个字符" % NAME_LIMIT)
    if "\x00" in value:
        raise ValueError("对象名不能包含 NUL")
    return value


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 变量

def apply_variables(data, additions, updates):
    """在变量表上追加与修改记录，返回 name -> row 的索引。"""
    row = table_row(data, "ObjData")
    rows = nf.variables(nf.binary(row["lbContext"]))

    needs_initial = {item["name"] for item in additions}
    needs_initial.update(item["name"] for item in updates if "initial" in item)

    for item in additions:
        extra = set(item) - {"name", "type", "initial", "note", "unit"}
        if extra:
            raise ValueError("变量存在未定义属性：%s" % sorted(extra))
        name = check_name(item["name"])
        vtype = item["type"]
        if any(r["name"] == name for r in rows):
            raise ValueError("变量名重复：%s" % name)
        if vtype not in VARIABLE_TYPES:
            raise ValueError("不支持的变量类型：%s" % vtype)
        preset = VARIABLE_RECORDS[VARIABLE_TYPES[vtype]]
        rows.append({
            "id": max((r["id"] for r in rows), default=-1) + 1,
            "name": name,
            "kind": preset["kind"],
            "note": item.get("note", ""),
            "unit": item.get("unit", ""),
            "initial": str(item.get("initial", "0")),
            "prefix": preset["prefix"],
            "extension": preset["extension"],
        })

    for item in updates:
        extra = set(item) - {"name", "initial", "note", "unit"}
        if extra:
            raise ValueError("变量更新存在未定义属性：%s" % sorted(extra))
        target = only_one((r for r in rows if r["name"] == item["name"]),
                          "变量 " + str(item["name"]))
        if target["kind"] not in (1, 2, 3):
            raise ValueError("只有标量变量允许改初值、注释与单位")
        for key in ("initial", "note", "unit"):
            if key in item:
                target[key] = str(item[key])

    for record in rows:
        if record["name"] not in needs_initial or record["kind"] not in (1, 2):
            continue
        try:
            value = float(record["initial"])
        except ValueError:
            raise ValueError("数值变量需要可解析的初值：%s" % record["name"])
        if not math.isfinite(value):
            raise ValueError("数值初值不能为无穷或 NaN：%s" % record["name"])
        if record["kind"] == 1 and value not in (0, 1):
            raise ValueError("开关型变量初值只能是 0 或 1：%s" % record["name"])

    if additions or updates:
        row["lbContext"] = nf.wrap(nf.pack_variables(rows))
    return {r["name"]: r for r in rows}


# ---------------------------------------------------------------- 控件

def build_control(item, variables):
    """按预设载荷 + 字段覆盖构造一个新控件，返回 (类型, 载荷)。"""
    extra = set(item) - {"type", "name", "bounds", "text", "binding", "minimum", "maximum"}
    if extra:
        raise ValueError("控件存在未定义属性：%s" % sorted(extra))
    kind = CONTROL_TYPES.get(item["type"])
    if kind is None:
        raise ValueError("不支持的控件类型：%s" % item["type"])

    edits = {k: v for k, v in item.items() if k != "type"}
    check_name(edits["name"])

    if "binding" in edits:
        target = variables.get(edits["binding"])
        if target is None:
            raise ValueError("绑定的变量不存在：%s" % edits["binding"])
        if target["kind"] not in (1, 2):
            raise ValueError("数值控件只能绑定数值型变量")
        edits["binding_id"] = target["id"]
        edits["binding_type"] = target["kind"]
    elif item["type"] == "numeric-input":
        raise ValueError("数值输入框必须指定绑定变量")

    payload = CONTROL_MODULES[f"0x{kind:04x}"]["payload"]
    if kind == CONTROL_TYPES["numeric-input"]:
        parsed = InputRecord.parse(ControlRecord(kind, payload, b"", 0))
        parsed.disable_images()
        payload = parsed.to_bytes()
    return kind, nf.edit_control(kind, payload, edits)


# ---------------------------------------------------------------- 工程构建

def build_project(spec, data):
    """在原生空工程的快照上准备窗口、构件和变量。"""
    extra = set(spec) - {"variables", "pages", "resolution"}
    if extra:
        raise ValueError("工程存在未定义属性：%s" % sorted(extra))

    variables = apply_variables(data, spec.get("variables", []), [])

    base = only_one(data["WndUser"]["rows"], "空白工程窗口")
    _, existing_controls, _ = nf.window(nf.binary(base["lbObjects"]))
    if existing_controls:
        raise ValueError("基础模板必须是空窗口")
    from window_add import default_record
    from window_props_patch import patch_props

    pages = []
    for page_id, page in enumerate(spec["pages"], base["iID"]):
        extra = set(page) - {"name", "controls"}
        if extra:
            raise ValueError("页面存在未定义属性：%s" % sorted(extra))
        name = check_name(page["name"])
        records = [build_control(c, variables) for c in page.get("controls", [])]
        names = {nf.common(payload)["name"] for _, payload in records}
        if len(names) != len(records):
            raise ValueError("页面内控件名重复：%s" % name)
        row = copy.deepcopy(base)
        row.update(iID=page_id, strName=name, iCompileFlag=0)
        raw = default_record(first=page_id == base["iID"])
        head, _, props = nf.window(patch_props(raw, size=spec.get("resolution", [800,480])))
        props = nf.page_properties(props, ident=page_id, name=name)
        row["lbObjects"] = nf.wrap(nf.pack_window(head, records, props))
        pages.append(row)

    if not pages:
        raise ValueError("至少需要一个页面")
    if len({r["strName"] for r in pages}) != len(pages):
        raise ValueError("页面名不能重复")
    data["WndUser"]["rows"] = pages

    root = only_one(data["WndControl"]["rows"], "主控窗口")
    root["lbObjects"] = nf.wrap(
        set_startup(nf.binary(root["lbObjects"]), pages[0]["strName"], pages[0]["iID"])
    )
    return data


def describe_project(data):
    """输出工程摘要：版本、变量、页面与控制项。"""
    version = nf.binary(table_row(data, "MCGSVER")["lbContext"]).decode("utf-16le").rstrip("\x00")
    result = {"version": version, "variables": [], "pages": []}
    for row in nf.variables(nf.binary(table_row(data, "ObjData")["lbContext"])):
        result["variables"].append({k: row[k] for k in ("id", "name", "kind", "initial", "note", "unit")})
    for row in data["WndUser"]["rows"]:
        _, records, _ = nf.window(nf.binary(row["lbObjects"]))
        controls = []
        for index, (kind, payload) in enumerate(records):
            item = {"index": index, "kind": hex(kind), "sha256": hashlib.sha256(payload).hexdigest()}
            try:
                info = nf.common(payload)
                item.update(name=info["name"], bounds=info["bounds"])
                if kind == 0x5008 and nf.u32(payload, info["name_end"]) == 12:
                    item["text"] = nf.string(payload, info["name_end"] + 14)[0]
            except (ValueError, UnicodeError, struct.error):
                item["properties"] = "opaque"
            controls.append(item)
        result["pages"].append({"id": row["iID"], "name": row["strName"], "controls": controls})
    return result


def modify_project(data, spec):
    """按计划修改已有工程的变量与控件。"""
    extra = set(spec) - {"source_sha256", "add_variables", "variables", "pages"}
    if extra:
        raise ValueError("修改计划存在未定义属性：%s" % sorted(extra))

    variables = apply_variables(data, spec.get("add_variables", []), spec.get("variables", []))

    for page in spec.get("pages", []):
        extra = set(page) - {"id", "controls", "add_controls"}
        if extra:
            raise ValueError("页面修改存在未定义属性：%s" % sorted(extra))
        row = only_one((r for r in data["WndUser"]["rows"] if r["iID"] == page["id"]),
                       "页面 id=%s" % page["id"])
        head, records, tail = nf.window(nf.binary(row["lbObjects"]))

        for change in page.get("controls", []):
            if set(change) != {"name", "sha256", "edits"}:
                raise ValueError("控件修改需要 name、sha256、edits 三项")
            hits = []
            for index, (_, payload) in enumerate(records):
                try:
                    if nf.common(payload)["name"] == change["name"]:
                        hits.append(index)
                except (ValueError, UnicodeError, struct.error):
                    continue
            index = only_one(hits, "控件 " + str(change["name"]))
            kind, payload = records[index]
            if hashlib.sha256(payload).hexdigest() != change["sha256"]:
                raise ValueError("控件原始摘要不符，计划已过期：%s" % change["name"])
            edits = dict(change["edits"])
            if "name" in edits:
                check_name(edits["name"])
            if "binding" in edits:
                target = variables.get(edits["binding"])
                if target is None or target["kind"] not in (1, 2):
                    raise ValueError("绑定目标必须是已存在的数值变量：%s" % edits["binding"])
                edits["binding_id"] = target["id"]
                edits["binding_type"] = target["kind"]
            records[index] = (kind, nf.edit_control(kind, payload, edits))

        records.extend(build_control(c, variables) for c in page.get("add_controls", []))
        seen = []
        for _, payload in records:
            try:
                seen.append(nf.common(payload)["name"])
            except (ValueError, UnicodeError, struct.error):
                continue
        if len(set(seen)) != len(seen):
            raise ValueError("页面内控件名重复")
        row["lbObjects"] = nf.wrap(nf.pack_window(head, records, tail))
        row["iCompileFlag"] = 0
    return data


# ---------------------------------------------------------------- 落盘

def read_back(path):
    return call_db({"action": "read", "path": str(Path(path).resolve())})


def guard_output(path):
    """新输出必须是尚不存在的 .mcp，且路径上不能有符号链接/重解析点。"""
    target = Path(path).absolute()
    if target.suffix.lower() != ".mcp":
        raise ValueError("输出文件必须使用 .mcp 后缀")
    if target.exists():
        raise ValueError("输出文件已存在，请换一个名字")
    if not target.parent.is_dir():
        raise ValueError("输出目录不存在")
    for node in (target, *target.parents):
        if node.is_symlink():
            raise ValueError("输出路径包含符号链接")
        if node.exists() and getattr(node.stat(), "st_file_attributes", 0) & 1024:
            raise ValueError("输出路径包含重解析点")
    return target


def check_family(data):
    """只接受 McgsPro 家族工程；具体版本号仅作记录，不参与能力判定。"""
    version = nf.binary(table_row(data, "MCGSVER")["lbContext"]).decode("utf-16le").rstrip("\x00")
    if not version.startswith("McgsPro "):
        raise ValueError("目标不是 McgsPro 工程（实测版本：%r）" % version)
    return version


def template_data():
    data = load_json(SEED_DIRECTORY / "project_seed_336.json")
    lingua = table_row(data, "MCGSLINGUIST")
    source = SEED_DIRECTORY / "linguist_336.bin"
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != lingua["lbContext"]["sha256"]:
        raise ValueError("原生语言模板摘要不符")
    lingua["lbContext"] = nf.wrap(raw)
    return data


def project_seed(resolution):
    from mcgs_skeleton_336 import resize_tpcinfo

    if (not isinstance(resolution, (tuple,list)) or len(resolution) != 2
            or any(type(v) is not int or v <= 0 for v in resolution)):
        raise ValueError("工程分辨率应为两个正整数")
    data = template_data()
    info = table_row(data, "TPCInfo")
    info["lbContext"] = nf.wrap(resize_tpcinfo(nf.binary(info["lbContext"]), *resolution))
    return data


def create_verified(path, data):
    call_db({"action": "create", "path": str(path.resolve()), "seed": data})
    actual = read_back(path)
    if normalized(actual) != normalized(data):
        raise ValueError("生成底库的整表回读与模板不一致")
    return actual


def studio_seed(resolution, windows, start):
    from window_add import DEFAULT_BG, DEFAULT_NOTE, default_record, make_window_blob, verify_window
    from window_props_patch import encode_bg

    data = project_seed(resolution)
    rows = data["WndUser"]["rows"]
    ids = {win["name"]: i for i, win in enumerate(windows, 1)}
    if len(ids) != len(windows):
        raise ValueError("窗口名称重复")
    rows.clear()
    for win in windows:
        name = win["name"]
        ident = ids[name]
        ref = win.get("refWindow", win.get("refPublic"))
        if isinstance(ref, dict):
            ref = ref.get("name")
        if ref and ref not in ids:
            raise ValueError("公共窗口不存在：" + ref)
        bg = win.get("bg")
        mode = win.get("childMode")
        raw = make_window_blob(default_record(first=ident == 1), name=name,
                               size=win.get("size") or resolution, new_id=ident,
                               bg=DEFAULT_BG if bg is None else encode_bg(bg),
                               child=bool(win.get("child")), child_mode=1 if mode is None else mode,
                               ref_public=ids.get(ref))
        verify_window(raw, ident, name)
        rows.append(dict(iID=ident, strName=name, strNote=str(win.get("note", DEFAULT_NOTE) or ""),
                         lbObjects=nf.wrap(raw), iDeleteFlag=0, iCompileFlag=0))
    if windows:
        name = start or windows[0]["name"]
        if name not in ids:
            raise ValueError("启动窗口不存在：" + name)
        root = only_one(data["WndControl"]["rows"], "主控窗口")
        root["lbObjects"] = nf.wrap(set_startup(nf.binary(root["lbObjects"]), name, ids[name]))
    return data


def commit_project(output, spec, source=None):
    """执行计划、落盘、整表回读比对。任一步不符即抛错。"""
    target = guard_output(output)

    with TemporaryDirectory(prefix=".mcgs-output-", dir=target.parent) as workdir:
        staged = Path(workdir) / target.name
        if source is None:
            seed = project_seed(spec.get("resolution", [800, 480]))
            version = check_family(seed)
            if version != CREATE_TEMPLATE_VERSION:
                raise ValueError("默认基础工程版本不匹配：" + version)
            actual = create_verified(staged, build_project(spec, seed))
        else:
            origin = Path(source).resolve()
            baseline = digest(origin)
            if baseline != spec.get("source_sha256"):
                raise ValueError("源文件摘要与计划不符")
            shutil.copyfile(origin, staged)
            if digest(staged) != baseline or digest(origin) != baseline:
                raise ValueError("复制期间源文件被改动")
            current = read_back(staged)
            version = check_family(current)
            adds_records = spec.get("add_variables") or any(page.get("add_controls") for page in spec.get("pages", []))
            release = version.removeprefix("McgsPro ").partition(" ")[0]
            if adds_records and release.split(".")[:3] != ["3", "3", "6"]:
                raise ValueError("本命令只在 McgsPro 3.3.6 系列工程中新增原生构件和变量")
            planned = modify_project(copy.deepcopy(current), spec)
            changes = []
            for table in ("System", "WndControl", "WndUser"):
                original = {r["iID"]: r for r in current[table]["rows"]}
                desired = {r["iID"]: r for r in planned[table]["rows"]}
                if original.keys() - desired.keys():
                    raise ValueError("工程计划意外删除数据行")
                for key, row in desired.items():
                    if key not in original:
                        raise ValueError("工程计划意外新增数据行")
                    delta = {field: value for field, value in row.items() if original[key][field] != value}
                    if delta:
                        changes.append({"action": "update", "table": table, "key": "iID",
                                        "id": key, "values": delta})
            if changes:
                call_db({"action": "write", "path": str(staged), "changes": changes})

            actual = read_back(staged)
            if normalized(actual) != normalized(planned):
                raise ValueError("输出文件整表回读与计划不一致，拒绝接受该结果")
            if digest(origin) != baseline:
                raise ValueError("原文件在流程中被改动，拒绝接受该结果")
        # The Windows rename refuses to overwrite a concurrently created target.
        staged.rename(target)

    return {
        "status": "file_readback_passed",
        "output": str(target),
        "sha256": digest(target),
        "source_unchanged": True if source else None,
        "tables_checked": len(actual),
        "project_version": version,
        "pages": len(actual["WndUser"]["rows"]),
        "host_validation": "pending",
        "physically_tested": False,
    }


# ---------------------------------------------------------------- 命令

def cmd_doctor(args):
    result = call_db({"action": "doctor"})
    folder = Path(args.workdir).resolve()
    if not folder.is_dir():
        raise ValueError("需要一个已存在的可写工作目录")
    scratch = folder / (".mcgs-doctor-" + uuid.uuid4().hex + ".mdb")
    seed = {"Probe": {
        "fields": [{"name": "iID", "type": 3, "size": 4},
                   {"name": "payload", "type": 205, "size": 4}],
        "rows": [{"iID": 1, "payload": nf.wrap(bytes([0, 1, 2, 255]))}],
    }}
    try:
        call_db({"action": "create", "path": str(scratch), "seed": seed})
        observed = read_back(scratch)
        if normalized(observed) != normalized(seed):
            raise ValueError("ACE 提供程序未能原样回读二进制字段")
        result["ace_create_and_blob_readback"] = True
    finally:
        if scratch.is_file():
            scratch.unlink()
    result.update(
        python=sys.version,
        python_packages_required=[],
        mcp_server_required=False,
        target_family="McgsPro",
        template_provenance="包内原生空工程 MCP",
        create_template_version=CREATE_TEMPLATE_VERSION,
        software_version_gate=False,
    )
    return result


def cmd_demo(args):
    folder = Path(args.directory).absolute()
    folder.mkdir(exist_ok=False)
    initial = load_json(ROOT / "examples/create.json")

    first = commit_project(folder / "demo.mcp", initial)
    observed = describe_project(read_back(folder / "demo.mcp"))
    label = only_one((c for c in observed["pages"][0]["controls"] if c.get("name") == "标题"),
                     "示例标题控件")
    plan = {
        "source_sha256": first["sha256"],
        "variables": [{"name": "设定值", "initial": "35"}],
        "pages": [{"id": 1, "controls": [{
            "name": "标题", "sha256": label["sha256"],
            "edits": {"text": "离线修改后的工程标题"},
        }]}],
    }
    (folder / "edit.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    second = commit_project(folder / "demo-edited.mcp", plan, folder / "demo.mcp")
    result = {"create": first, "edit": second, "host_validation": "pending"}
    (folder / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def cmd_inspect(args):
    result = describe_project(read_back(args.source))
    result["source_sha256"] = digest(args.source)
    return result


def cmd_create(args):
    return commit_project(args.output, load_json(args.spec))


def cmd_edit(args):
    return commit_project(args.output, load_json(args.spec), args.source)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--workdir", default=".")
    doctor.set_defaults(handler=cmd_doctor)

    demo = sub.add_parser("demo")
    demo.add_argument("--directory", required=True)
    demo.set_defaults(handler=cmd_demo)

    inspect = sub.add_parser("inspect")
    inspect.add_argument("source")
    inspect.set_defaults(handler=cmd_inspect)

    create = sub.add_parser("create")
    create.add_argument("--spec", required=True)
    create.add_argument("--output", required=True)
    create.set_defaults(handler=cmd_create)

    edit = sub.add_parser("edit")
    edit.add_argument("--spec", required=True)
    edit.add_argument("--output", required=True)
    edit.add_argument("--source", required=True)
    edit.set_defaults(handler=cmd_edit)
    return parser


def main(argv=None):
    if sys.version_info < (3, 11):
        raise ValueError("需要 Python 3.11 或更高版本")
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except Exception as exc:
        print(json.dumps({"status": "error", "type": type(exc).__name__, "message": str(exc)},
                         ensure_ascii=False))
        sys.exit(1)
