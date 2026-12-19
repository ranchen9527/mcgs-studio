# -*- coding: utf-8 -*-
"""mcgs-studio 浏览器编辑器后端（零依赖，标准库 http.server）。

职责：读写工程JSON v2 spec（原子 PATCH + revision + history 快照 + 撤回），
导出时调 工具/converter 的转换器生成 MCP。绝不实时写 MCP。

用法：
  python server.py --project <项目目录> [--port 8888]（无 --project 时空载体欢迎页）
  兼容旧用法：python server.py --spec <工程JSONv2.json> [--port 8888]
"""
from __future__ import annotations
import select
import argparse, copy, hashlib, json, os, posixpath, re, shutil, subprocess, sys, tempfile, threading, time, urllib.parse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from runtime_paths import project_runtime, project_undo_history, record_failure, runtime_root, undo_snapshots
import windows_ui
import editor_slots as slots
from export_job import ExportJob, Cancelled

RUNTIME = runtime_root()
SKILL_ROOT = BASE.parent               # skill 根（本文件在 <skill>/editor/ 下，自包含）
CONV_DIR = SKILL_ROOT / "scripts" / "converter"
STATIC = BASE / "static"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
sys.path.insert(0, str(CONV_DIR))
from check_repository import editor_runtime_build
from expression_source import references as expression_references
import mcp_sync as MCP_SYNC
import export_feedback


def source_build_error():
    expected = os.environ.get("MCGS_EDITOR_BUILD")
    if expected and editor_runtime_build(SKILL_ROOT) != expected:
        return "编辑器源码已更新。请保存并关闭当前项目，从开发或本地测试入口重新打开编辑器，再核对 MCP 或导出。"
    return None


def project_changed(context):
    current = CFG.get("open_id") if SPEC is not None else None
    return "expect_open_id" in context and context["expect_open_id"] != current


def export_snapshot(target, source):
    target = target.resolve()
    state = [CFG.get("open_id"), str(SPEC), REVISION, MCP_SYNC.fingerprint(SPEC),
             str(target), MCP_SYNC.fingerprint(target),
             str(source) if source else None, MCP_SYNC.fingerprint(source) if source else None]
    return hashlib.sha256(json.dumps(state).encode("utf-8")).hexdigest()


def mcp_import_snapshot(source, spec):
    files = [str(source), MCP_SYNC.fingerprint(source), MCP_SYNC.fingerprint(spec)]
    return hashlib.sha256(json.dumps(files).encode("utf-8")).hexdigest()


def mcp_source(*, paired_only=False):
    """Prefer the current delivery, including any saves made in McgsPro."""
    if paired_only:
        path = SPEC.with_suffix(".mcp").resolve()
        try:
            path.stat()
        except FileNotFoundError:
            return None
        return path
    for value in (CFG.get("deliver"), CFG.get("baseline_mcp")):
        if value and Path(value).is_file():
            return Path(value).resolve()
    return None


def project_location(path):
    folder = Path(str(path).strip().strip('"'))
    if not folder.is_absolute() or folder.drive.startswith("\\"):
        raise ValueError("请输入或选择已存在的本机绝对目录")
    folder = folder.resolve()
    if folder.drive.startswith("\\") or not folder.is_dir():
        raise ValueError("请输入或选择已存在的本机绝对目录")
    return folder

def _ui_build() -> str:
    """前端静态指纹使用界面资源的 mtime+size。
    前端轮询发现变化会自动 reload，避免改了 JS 后浏览器还跑旧代码。"""
    try:
        parts = []
        for f in ("app.js", "realtime.js", "style.css", "index.html"):
            p = STATIC / f
            st = p.stat()
            parts.append(f"{f}:{int(st.st_mtime)}:{st.st_size}")
        return "|".join(parts)
    except Exception:
        return "0"


UI_BUILD = _ui_build()

# 系统图库（随 skill 分发；安装后与本工程无关的具体素材一律不放这里）
SKILL_SYS_LIB = SKILL_ROOT / "assets" / "system-library"

# MCGS 新建程序/默认骨架自带的 4 个系统内建数据对象（2026-11-27 既有配置约束）。
# 用途**只有一个**：新建项目时核对「JSON 骨架变量」与「默认骨架 MCP 变量」初始集合一致。
# 这 4 个在工程JSON里就是普通变量，不打 role/auto_create 之类的特殊标记；
# 后续人工增删改变量一律走现有 diff_spec_mcp / check_sync / 导出流程，不在这里特殊处理。
BUILTIN_VAR_NAMES = ("InputSTime", "InputETime", "InputUser1", "InputUser2")
SYSTEM_VARIABLE_TYPES = json.loads(
    (SKILL_ROOT / "assets/defaults/system-variables.json").read_text(encoding="utf-8")
)


def system_output_type(source):
    direct = SYSTEM_VARIABLE_TYPES.get(source.casefold())
    if direct:
        return direct
    quoted = r"\x22[^\x22]*\x22|\x27[^\x27]*\x27"
    parts = re.findall(quoted + r"|\$[A-Za-z_][A-Za-z_0-9]*|\+|\S", source)

    def is_system_string(part):
        return SYSTEM_VARIABLE_TYPES.get(part.casefold()) == "string"

    if len(parts) > 1 and len(parts) % 2 and any(map(is_system_string, parts)):
        if all(part == "+" if i % 2 else
               is_system_string(part) or re.fullmatch(quoted, part)
               for i, part in enumerate(parts)):
            return "string"
    return None



def asset_dirs():
    """素材查找顺序：user > ai > 根（平铺兼容）> 系统图库。返回 [(dir, source)]。
    目录命名 2026-11-21 设计要求：统一不带数字/下划线前缀（"素材/user"、"素材/ai"）；
    兼容旧 _user/_ai（存在时仍读取，新写入一律用无前缀名）。"""
    base = Path(CFG.get("assets") or "")
    out = []
    # 注意：Path("") 的 str() 是 "."，必须显式排除，否则会拼出相对路径 ai/user 并可能命中同名文件
    if base and str(base) not in ("", "."):
        out.append((base / "user", "user"))
        out.append((base / "ai", "ai"))
        out.append((base / "_user", "user"))
        out.append((base / "_ai", "ai"))
        out.append((base, "flat"))
    if SKILL_SYS_LIB.exists():
        for sub in ("icons", "frames", "buttons"):
            d = SKILL_SYS_LIB / sub
            if d.exists():
                out.append((d, "system"))
        out.append((SKILL_SYS_LIB, "system"))
    return out


def resolve_asset(name: str):
    """按优先级找素材文件，返回 (Path, source) 或 (None, None)。
    支持 @sys: 前缀（系统图库，随 skill 分发），如 @sys:标准按钮_默认图片.png。
    隐藏槽 _default\（标准按钮默认图片专用）不进素材列表，但 @sys: 解析可达（2026-11-21 设计要求：
    系统图库对用户留空，标准按钮默认图片（仅新建默认使用，不允许用户选择））。"""
    name = str(name or "").replace("\\", "/").split("/")[-1]
    if name.startswith("@sys:"):
        name = name[5:]
    for d, src in asset_dirs():
        p = d / name
        if p.is_file():
            return p, src
    p = SKILL_SYS_LIB / "_default" / name
    if p.is_file():
        return p, "system-default"
    return None, None

HISTORY = (RUNTIME or BASE) / "history"
WORK = (RUNTIME or BASE) / "work"
MAX_HISTORY = 200
LAST_EDIT_GROUP = None

SPEC = None          # 工程JSON spec 路径
REVISION = 0
STATE = None         # 当前 spec 内存对象
LOCK = threading.Lock()
PROJECT_DIALOG_LOCK = threading.Lock()
_SPEC_STAMP = None   # 上次装载/写入时的 (mtime_ns, size)，用于识别外部脚本改工程JSON


def _spec_stamp():
    if not SPEC:
        return None
    try:
        st = Path(SPEC).stat()
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None


def comparison_state():
    path = HISTORY / "mcp-comparison-v1.json"
    if path.is_file():
        try:
            value = load_spec(path)
            if isinstance(value, dict):
                return value
        except (OSError, ValueError):
            pass
    return {}


def save_comparison(state):
    HISTORY.mkdir(parents=True, exist_ok=True)
    atomic_write(HISTORY / "mcp-comparison-v1.json", state)


def comparison_structure(spec):
    keys = []
    for window in spec.get("windows", []):
        keys.append(MCP_SYNC.row_key(["window", window["name"], "windowObject"]))
        keys.extend(MCP_SYNC.row_key(["control", window["name"], control["name"], "controlObject"])
                    for control in window.get("controls", []))
    keys.extend(MCP_SYNC.row_key(["variable", variable["name"], "variable"])
                for variable in spec.get("variables", []))
    return keys


def mcp_pending():
    state = comparison_state()
    saved_json = state.get("json_sha") or state.get("review_json_sha") or CFG.get("opened_json_sha")
    return (not SPEC.with_suffix(".mcp").is_file() or bool(state.get("pending"))
            or bool(saved_json and saved_json != MCP_SYNC.fingerprint(SPEC)))


def window_display_order():
    path = HISTORY / "window-display-v1.json"
    try:
        data = load_spec(path)
        if data.get("mode") in ("asc", "desc"):
            return {"mode": data["mode"]}
    except (OSError, ValueError, AttributeError):
        pass
    return {"mode": "default"}


def save_window_display_order(data):
    HISTORY.mkdir(parents=True, exist_ok=True)
    atomic_write(HISTORY / "window-display-v1.json", data)


def reload_external_spec():
    """外部脚本（AI/工具）直接改了工程 JSON 时，自动重载内存 STATE。

    2026-11-27 两次踩坑：① 浏览器看的是启动时的旧 STATE，外部补的菜单状态显示为空；
    ② 浏览器下一次 PATCH 用旧 STATE 整份覆盖回磁盘，外部加的按钮 actions 丢失。
    每次 API 请求前比对文件 stamp，变了就重新 load_spec 并提升 revision。
    """
    global STATE, REVISION, _SPEC_STAMP
    stamp = _spec_stamp()
    if stamp is None or stamp == _SPEC_STAMP:
        return False
    with LOCK:
        # Recheck after waiting so a project switch cannot change the file being reloaded.
        stamp = _spec_stamp()
        if stamp is None or stamp == _SPEC_STAMP:
            return False
        if _SPEC_STAMP is None:
            _SPEC_STAMP = stamp
            return False
        try:
            new = load_project_file(SPEC)
        except (OSError, ValueError) as error:
            print("外部工程 JSON 重载失败：%s" % error, file=sys.stderr)
            return False
        if new != STATE:
            save_editor_change(new, previous_renames=VAR_RENAMES.copy(), externally_saved=True)
        _SPEC_STAMP = stamp
    return True
# 2026-11-24 设计要求：导出分阶段真实进度——export_mcp 在各阶段打点，前端轮询 /api/export/progress
EXPORT_JOB = ExportJob()
EXPORT_PROGRESS = {"active": False, "stage": "", "msg": "", "pct": 0}

# 2026-11-25 设计要求：AI 生成状态条——AI 逐窗写工程JSON时置 busy，前端轮询 /api/version 拿状态显示
AI_BUSY = {"busy": False, "text": "", "ts": 0.0}
BUSY_TTL = 90.0      # 秒：超时自动失效，避免 AI 中断后状态条一直挂着


def ai_busy_snapshot():
    """返回当前 AI 状态；超过 TTL 未更新视为已结束。"""
    import time as _t
    if AI_BUSY["busy"] and _t.time() - float(AI_BUSY["ts"] or 0) > BUSY_TTL:
        return {"busy": False, "text": ""}
    return {"busy": bool(AI_BUSY["busy"]), "text": AI_BUSY["text"]}


def _export_progress(stage, msg, pct):
    EXPORT_PROGRESS.update(active=stage != "done", stage=stage, msg=msg, pct=int(pct), failed=False)
CFG = {}             # 骨架/交付/转换器路径
# 2026-11-24：变量改名映射（new_name → MCP 里的旧名）。仅内存、导出时随 spec_tmp 传给
# converter 的 variables_patch 生成 rename op，导出成功后清空；不写工程JSON、不污染工程JSON schema。
VAR_RENAMES = {}


def _fixed_text_policy(obj):
    if isinstance(obj,dict) and isinstance(obj.get('windows'),list):
        import sys
        sys.path.insert(0,str(SKILL_ROOT/'scripts'))
        from text_policy import normalize
        normalize(obj)
    return obj

def load_spec(path: Path):
    sys.path.insert(0,str(SKILL_ROOT/'scripts'))
    from source_contract import loads
    result = loads(path.read_text(encoding="utf-8-sig"))
    from source_contract import normalize_animation
    for window in result.get("windows", []):
        for control in window.get("controls", []):
            if control.get("kind") in ("动画按钮", "动画显示"):
                normalize_animation(control)
    return _fixed_text_policy(result)

def load_project_file(path: Path):
    # Comparison metadata, native baselines and project JSON use different schemas.
    project = load_spec(path)
    from source_contract import require_project
    return require_project(project)


def atomic_write(path: Path, obj):
    _fixed_text_policy(obj)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def history_state():
    index = HISTORY / "timeline.json"
    if index.is_file():
        return json.loads(index.read_text(encoding="utf-8"))
    existing = sorted(int(path.stem) for path in undo_snapshots(HISTORY))
    older = existing[-MAX_HISTORY:]
    if older and SPEC is not None and SPEC.is_file():
        current = SPEC.read_bytes()
        # Older editors left snapshots beyond the current document when undoing.
        # The legacy undo cursor can be recovered when a saved snapshot matches the document exactly.
        for offset in range(len(older)-1, -1, -1):
            candidate = HISTORY / f"{older[offset]:06d}.json"
            if candidate.stat().st_size == len(current) and candidate.read_bytes() == current:
                while offset > 0 and (HISTORY / f"{older[offset-1]:06d}.json").read_bytes() == current:
                    offset -= 1
                older = older[:offset]
                break
    return {"undo": older, "redo": [], "renames": {}, "revision": (existing[-1] + 1) if existing else 0}


def write_timeline(timeline, revision):
    timeline["undo"] = timeline["undo"][-MAX_HISTORY:]
    retained = set(timeline["undo"] + timeline["redo"])
    timeline["renames"] = {key: value for key, value in timeline["renames"].items() if int(key) in retained}
    timeline["revision"] = revision
    atomic_write(HISTORY / "timeline.json", timeline)
    for path in undo_snapshots(HISTORY):
        if int(path.stem) not in retained:
            try:
                path.unlink()
            except OSError:
                pass


def capture_history(timeline, direction, renames):
    HISTORY.mkdir(parents=True, exist_ok=True)
    atomic_write(HISTORY / f"{REVISION:06d}.json", STATE)
    timeline[direction].append(REVISION)
    if renames:
        timeline["renames"][str(REVISION)] = renames


def persist_editor_state(new, timeline, *, externally_saved=False):
    global STATE, REVISION, _SPEC_STAMP
    if not externally_saved:
        atomic_write(SPEC, new)
    try:
        write_timeline(timeline, REVISION + 1)
    except OSError:
        if not externally_saved:
            atomic_write(SPEC, STATE)
        raise
    STATE = new
    REVISION += 1
    _SPEC_STAMP = _spec_stamp()


def save_editor_change(new, *, previous_renames, group=None, externally_saved=False):
    global LAST_EDIT_GROUP
    timeline = history_state()
    now = time.monotonic()
    consecutive = group and LAST_EDIT_GROUP and LAST_EDIT_GROUP[:2] == (SPEC, group) and now - LAST_EDIT_GROUP[2] <= 0.8
    if not consecutive or not timeline["undo"] or timeline["redo"]:
        capture_history(timeline, "undo", previous_renames)
    timeline["redo"] = []
    persist_editor_state(new, timeline, externally_saved=externally_saved)
    LAST_EDIT_GROUP = (SPEC, group, now) if group else None


def move_history(direction):
    global LAST_EDIT_GROUP
    timeline = history_state()
    if not timeline[direction]:
        raise ValueError("没有可撤销的操作" if direction == "undo" else "没有可重做的操作")
    key = timeline[direction].pop()
    new = load_project_file(HISTORY / f"{key:06d}.json")
    renames = timeline["renames"].get(str(key), {})
    capture_history(timeline, "redo" if direction == "undo" else "undo", VAR_RENAMES.copy())
    persist_editor_state(new, timeline)
    VAR_RENAMES.clear()
    VAR_RENAMES.update(renames)
    LAST_EDIT_GROUP = None


def find_by_path(spec, win, ctl):
    """按窗口名+控件名定位 (win_obj, ctl_obj)。ctl=None 返回窗口。"""
    for w in spec.get("windows", []):
        if w.get("name") != win:
            continue
        if ctl is None:
            return w, None
        for c in w.get("controls", []):
            if c.get("name") == ctl:
                return w, c
    raise KeyError(f"not found: {win}/{ctl}")


_DEFAULTS_CACHE = None


def component_defaults():
    """构件新建默认参数（来源：随包构件默认值模板）。

    返回 {ok, source, kinds:{kind:{type_id,size,defaults:{...},template:bool}}}
      size      → 新建控件的默认宽高
      defaults  → 工程JSON字段默认值（fill/border/borderWidth/fontSize/align/valign/text/states/radius）
      template  → true 表示该构件靠模板 payload 克隆（复杂构件）
    """
    global _DEFAULTS_CACHE
    if _DEFAULTS_CACHE is not None:
        return _DEFAULTS_CACHE
    out = {"ok": True, "source": "", "kinds": {}, "notes": [],
           "system_variables": SYSTEM_VARIABLE_TYPES}
    ddir = SKILL_ROOT / "assets" / "defaults"
    cj = ddir / "component_defaults.json"
    tj = ddir / "templates336" / "templates.json"
    if not cj.exists():
        out["ok"] = False
        out["error"] = "缺少内置构件参考参数，请恢复完整的 Skill 文件"
        _DEFAULTS_CACHE = out
        return out
    try:
        cd = json.loads(cj.read_text(encoding="utf-8"))
        out["source"] = cd.get("source", "")
        tpl = {}
        if tj.exists():
            tpl = (json.loads(tj.read_text(encoding="utf-8")).get("templates") or {})
        for kind, rec in (cd.get("kinds") or {}).items():
            r = rec.get("rect") or [0, 0, 100, 60]
            col = rec.get("color") or {}
            font = rec.get("font") or {}
            al = rec.get("align") or {}
            defaults = {}
            if col.get("fill") is not None:
                defaults["fill"] = col["fill"]
            if col.get("border") is not None:
                defaults["border"] = col["border"]
            if col.get("text") is not None:
                defaults["color"] = col["text"]
            if rec.get("border_width") is not None:
                defaults["borderWidth"] = rec["border_width"]
            if rec.get("border_type") is not None:
                defaults["borderType"] = rec["border_type"]   # 输入框边界类型（0无/1普通/2三维）
            # 字号：优先用默认参数里直接量的 |lfHeight|（准确）；
            # 没有才按 height 近似反推（MCGS 字号单位是 pt，lfHeight = round(pt*4/3)）
            if rec.get("fontSize"):
                defaults["fontSize"] = int(rec["fontSize"])
            elif font.get("lfHeight"):
                defaults["fontSize"] = abs(int(font["lfHeight"]))
            elif font.get("height"):
                import math as _math
                defaults["fontSize"] = max(8, min(128, _math.ceil(font["height"] / 0.82)))
            if font.get("family"):
                defaults["fontFamily"] = font["family"]
            if (font.get("weight") or 0) >= 600:
                defaults["bold"] = True
            if al.get("h") is not None:
                defaults["align"] = al["h"]
            if al.get("v") is not None:
                defaults["valign"] = al["v"]
            if rec.get("radius"):
                defaults["radius"] = rec["radius"]
            if rec.get("text") is not None:
                defaults["text"] = rec["text"]
            ms = rec.get("multistate") or {}
            if kind in ("动画按钮", "动画显示") and ms.get("states"):
                texts = ms.get("texts") or []
                defaults["states"] = [{"text": texts[i] if i < len(texts) else ""}
                                      for i in range(int(ms["states"]))]
            ti = tpl.get(kind) or {}
            out["kinds"][kind] = {
                "type_id": rec.get("type_id") or ti.get("type_id") or "",
                "size": [r[2], r[3]],
                "defaults": defaults,
                "template": bool(ti),
                "sample": rec.get("sample") or ti.get("sample") or "",
            }
        # 只有模板没有默认参数表的（回退构件）：从模板 payload 解析默认尺寸
        for kind, ti in tpl.items():
            if kind in out["kinds"]:
                continue
            size = None
            try:
                sys.path.insert(0, str(SKILL_ROOT / "scripts"))
                import path_resolve as _PR2
                _sk = _PR2.find_offline_skill()
                sys.path.insert(0, str(_sk / "scripts" / "native"))
                import importlib as _il
                _mwa = _il.import_module("mcs_window_archive")
                _style = _il.import_module("原生界面样式")
                payload = (ddir / "templates336" / (kind + ".bin")).read_bytes()
                rec = _mwa.ControlRecord(int(ti["type_id"], 16), payload,
                                          _mwa.write_count(len(payload)), 0)
                r = _style.CommonEnvelope.parse(rec).rect
                size = [r[2] - r[0], r[3] - r[1]]
            except Exception as e:
                out["notes"].append("%s 尺寸解析失败: %s" % (kind, e))
            out["kinds"][kind] = {"type_id": ti.get("type_id", ""), "size": size,
                                   "defaults": {}, "template": True,
                                   "from": ti.get("from", "")}
    except Exception as e:
        out["ok"] = False
        out["error"] = "%s: %s" % (type(e).__name__, e)
    if out['ok']:
        for kind,policy in editor_creation_defaults().items():
            if kind in out['kinds']:
                if kind in ('报警浏览','存盘浏览','实时曲线','历史曲线','配方'):
                    out['kinds'][kind]['defaults']={}
                if kind=='位图':
                    for field in ('fill','border','borderWidth','color','fontSize','fontFamily','bold','align','valign'):
                        out['kinds'][kind]['defaults'].pop(field,None)
                out['kinds'][kind]['defaults'].update(copy.deepcopy(policy))
    _DEFAULTS_CACHE = out
    return out


def editor_creation_defaults():
    """The packaged creation policy; binary extraction data is a separate layer."""
    sys.path.insert(0,str(SKILL_ROOT/"scripts"))
    from editor_defaults import load
    return load(SKILL_ROOT)

SERVER_DEFAULTS = editor_creation_defaults()

# 变量名以中文或字母开头，后接中文、字母、数字和下划线。
_VAR_NAME_RE = re.compile(r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9_]*")
_VAR_KEYWORDS = frozenset("IF THEN ELSE ENDIF WHILE ENDWHILE FUNCTION SUB RETURN DIM AS INTEGER FLOAT STRING BOOL AND OR NOT TRUE FALSE MOD DIV SHL SHR EXIT FOR NEXT DO LOOP CASE SELECT".split())


def variable_name_error(name, kind=None):
    if not isinstance(name, str) or not name:
        return "变量名不能为空"
    if name[0] in "!$":
        return "变量名不能以 ! 或 $ 开头"
    if name[0] in "0123456789_":
        return "变量名不能以数字或下划线开头"
    if not _VAR_NAME_RE.fullmatch(name):
        return "变量名只能由中文、字母、数字和下划线构成"
    if name.upper() in _VAR_KEYWORDS:
        return "变量名不能与脚本关键字相同"
    if kind == MCP_SYNC.C.GROUP_KIND and len(name.encode("utf-8")) > 63:
        return "组对象名称长度不能超过 21 个汉字或 63 个英文字母"
    return ""


VARIABLE_EDIT_FIELDS = {"name", "type", "init", "note", "unit", "power_hold", "members", "save", "pointer", "alarms"}


def apply_variable_editor(spec, body):
    from source_contract import VARIABLE_TYPES
    from variable_properties import check_alarm_duplicates, check_group_save, check_initial, check_pointer, normalize

    variables = spec.setdefault("variables", [])
    by_name = {v["name"]: v for v in variables}
    editing = body["op"] == "edit_variable"
    original = by_name[body["name"]] if editing else {}
    drafts = [body.get("value")] if editing else body.get("variables")
    if not isinstance(drafts, list) or not drafts:
        raise ValueError("请选择要保存的变量")
    result = []
    names = by_name.keys() - {original.get("name")}
    for draft in drafts:
        if not isinstance(draft, dict) or draft.keys() - VARIABLE_EDIT_FIELDS:
            raise ValueError("变量属性无效")
        value = {**original, **draft}
        label = value.get("type", "整数")
        if not isinstance(label, str) or label not in VARIABLE_TYPES:
            raise ValueError("请选择有效的数据对象类型")
        label = value["type"] = VARIABLE_TYPES[label]
        kind = MCP_SYNC.C._TYPE_KIND[label]
        name = value.get("name")
        if not editing or name != original["name"] or label != original.get("type"):
            if error := variable_name_error(name, kind):
                raise ValueError(error)
        if name in names:
            raise ValueError(f"变量已存在：{name}")
        names.add(name)
        value.setdefault("origin", "ui")
        if kind == MCP_SYNC.C.GROUP_KIND:
            for key in ("init", "power_hold", "pointer", "alarms"):
                value.pop(key, None)
            if "save" in draft:
                value["save"] = check_group_save(draft["save"])
            value.setdefault("members", [])
        else:
            for key in ("members", "save"):
                value.pop(key, None)
            if not editing or "init" in draft or label != original.get("type"):
                value["init"] = check_initial(kind, value.get("init", "" if kind == 3 else "0"))
            if kind == 3:
                value.pop("alarms", None)
            prior_rules = (original.get("alarms") or []) if original.get("type") == label else []
            values = normalize(value, numeric=kind in (1, 2), scalar=True)
            rules = values.get("alarms") or []
            if rules != prior_rules:
                check_alarm_duplicates(rules)
                allowed = set(range(12, 18)) | (set(range(6, 12)) if kind == 1 else set(range(6)))
                prior_native_types = Counter(rule["type"] for rule in prior_rules if rule["type"] not in allowed)
                edited_native_types = Counter(rule["type"] for rule in rules if rule["type"] not in allowed)
                if edited_native_types - prior_native_types:
                    raise ValueError(f"{name} 的报警类型与变量类型不匹配")
            value.update(values)
        result.append(value)

    updated = {**by_name, **{v["name"]: v for v in result}}
    if editing and original["name"] != result[0]["name"]:
        updated.pop(original["name"], None)
    kinds = {name: MCP_SYNC.C._TYPE_KIND.get(v.get("type")) for name, v in updated.items()}
    for value in result:
        name, kind = value["name"], kinds[value["name"]]
        members = value.get("members", [])
        if (not isinstance(members, list) or any(not isinstance(member, str) or
                kinds.get(member) not in (1, 2, 3) for member in members) or len(set(members)) != len(members)):
            if not editing or members != original.get("members"):
                raise ValueError("组成员须为互不重复的现有标量变量")
        pointer = value.get("pointer")
        if pointer and (not editing or pointer != original.get("pointer") or kind != MCP_SYNC.C._TYPE_KIND.get(original.get("type"))):
            check_pointer(name, kind, pointer, kinds)
        if editing and value["type"] != original.get("type"):
            for other in by_name.values():
                old = original["name"]
                if kind == MCP_SYNC.C.GROUP_KIND and old in (other.get("members") or []):
                    raise ValueError(f"{old} 仍是组对象 {other['name']} 的成员")
                if ref := other.get("pointer"):
                    if old == ref["index"] and (kind == MCP_SYNC.C.GROUP_KIND or bool(ref["targets"]) == (kind == 3)):
                        raise ValueError(f"{old} 仍被 {other['name']} 用作索引变量")
                    if old in ref["targets"] and kind != kinds.get(other["name"]):
                        raise ValueError(f"{old} 仍被 {other['name']} 用作同类型的指针目标")

    if editing:
        value = result[0]
        if original["name"] != value["name"]:
            apply_patch(spec, dict(op="rename_var", name=original["name"], new_name=value["name"]))
        original.clear()
        original.update(value)
    else:
        after = body.get("after")
        position = next((i + 1 for i, v in enumerate(variables) if v["name"] == after), len(variables))
        variables[position:position] = result


def variable_reference_rows(spec, names):
    """Find explicit variable references in editable project fields."""
    rows = []

    def add(value, location, usage, *, expression=False, owner=None):
        if not isinstance(value, str) or not value:
            return
        targets = expression_references(value) if expression else [value.strip()]
        for name in targets:
            if name in names:
                rows.append(dict(variable=name, location=location, usage=usage, owner=owner))

    for variable in spec.get("variables", []):
        owner = variable["name"]
        for member in variable.get("members") or []:
            add(member, owner, "组成员", owner=owner)
        pointer = variable.get("pointer") or {}
        add(pointer.get("index"), owner, "指针索引变量", owner=owner)
        for index, target in enumerate(pointer.get("targets") or []):
            add(target, owner, f"指针引用对象 · 索引点 {index}", owner=owner)
    for window in spec.get("windows", []):
        for control in window.get("controls", []):
            location = f'{window["name"]} / {control["name"]}'
            fields = (
                ("inputVar", "输入框变量"), ("displayVar", "显示变量"), ("setVar", "设置变量"),
                ("outputVar", "输出变量"), ("binding", "动画绑定"), ("output_binding", "设置变量"),
                ("alarmObject", "报警对象"),
            )
            for key, label in fields:
                add(control.get(key), location, label)
            visibility = control.get("visibility")
            add(visibility.get("expression") if isinstance(visibility, dict) else visibility, location, "可见度", expression=True)
            add(control.get("enabledExpression"), location, "使能表达式", expression=True)
            output = control.get("output")
            if isinstance(output, dict):
                if output.get("enabled"):
                    add(output.get("expression", output.get("var")), location, "显示输出", expression=True)
            elif control.get("showOutput") is not False:
                add(control.get("expression"), location, "显示输出", expression=True)
            for action in control.get("actions") or []:
                if isinstance(action, dict) and (action.get("var") or action.get("action", action.get("type")) in (
                    "data", "set1", "set0", "invert", "press_release_1_0", "press_release_0_1", "press1_release0", "press0_release1",
                )):
                    add(action.get("var") or action.get("target"), location, "变量操作目标")
    return rows


def prune_editor_groups(window):
    names = {control["name"] for control in window.get("controls", [])}
    groups = [[name for name in group if name in names] for group in window.get("editorGroups", [])]
    groups = [group for group in groups if len(group) > 1]
    if groups:
        window["editorGroups"] = groups
    else:
        window.pop("editorGroups", None)


def group_member(control, path):
    if not control or not isinstance(path, list) or not path or any(type(i) is not int or i < 0 for i in path):
        raise ValueError("组合成员路径无效")
    for index in path:
        children = control.get("nativeChildren", [])
        if index >= len(children):
            raise ValueError("组合成员已变化，请重新选择")
        control = children[index]
    return control


def group_leaf_previews(children, parent):
    px, py, width, height = parent
    for child in children:
        x, y, w, h = child["rect"]
        left = px + (x * width + 5000) // 10000
        top = py + (y * height + 5000) // 10000
        rect = [left, top, px + ((x+w)*width+5000)//10000-left,
                py + ((y+h)*height+5000)//10000-top]
        if child.get("nativeChildren") is not None:
            yield from group_leaf_previews(child["nativeChildren"], rect)
        else:
            yield dict(child, rect=rect)


def apply_patch(spec, body):
    """应用一条 PATCH 命令。op: set/del/add_control/add_window/del_control/rename。"""
    op = body.get("op")
    win = body.get("window")
    ctl = body.get("control")
    if op == "batch":
        operations = body.get("operations")
        if not isinstance(operations, list) or not operations or any(
            not isinstance(item, dict) or item.get("op") not in
            ("set", "add_control", "del_control", "set_lock", "reorder_controls", "merge_editor_group", "split_unit") for item in operations
        ):
            raise ValueError("批量构件操作无效")
        for item in operations:
            apply_patch(spec, item)
    elif op == "reorder_controls":
        window, _ = find_by_path(spec, win, None)
        controls = {item["name"]: item for item in window["controls"]}
        order = body.get("order")
        if not isinstance(order, list) or len(order) != len(controls) or set(order) != controls.keys():
            raise ValueError("构件层级名单与窗口不一致")
        window["controls"] = [controls[name] for name in order]
        for z, control in enumerate(window["controls"]):
            control["z"] = z
    elif op in ("merge_editor_group", "ungroup_editor_group"):
        window, _ = find_by_path(spec, win, None)
        members = body.get("members")
        if (not isinstance(members, list) or any(not isinstance(name, str) for name in members)
                or len(set(members)) != len(members) or len(members) < 2):
            raise ValueError("请选择至少两个构件")
        controls = {control["name"]: control for control in window["controls"]}
        names = set(members)
        if any(name not in controls or controls[name].get("locked") or controls[name]["kind"] == "外挂构件"
               for name in names):
            raise ValueError("请确认构件仍在窗口内且均已解锁")
        groups = window.get("editorGroups", [])
        touching = [group for group in groups if names.intersection(group)]
        if any(not names.issuperset(group) for group in touching):
            raise ValueError("请选择完整的组合")
        if op == "ungroup_editor_group":
            if len(touching) != 1 or set(touching[0]) != names:
                raise ValueError("请选择一个组合")
        elif len(touching) == 1 and set(touching[0]) == names:
            raise ValueError("请选择至少两个独立构件或组合")
        remaining = [group for group in groups if group not in touching]
        if op == "merge_editor_group":
            remaining.append([name for name in controls if name in names])
        if remaining:
            window["editorGroups"] = remaining
        else:
            window.pop("editorGroups", None)
    elif op == "split_native_group":
        from group_split import load_window, named, prepare
        from 原生界面样式 import CommonEnvelope, split_static_group
        window, group = find_by_path(spec, win, ctl)
        if not group or group.get("locked") or not group.get("nativeChildren"):
            raise ValueError("请先解锁并选中已识别子件的原生组合")
        source = mcp_source(paired_only=True)
        if source is None:
            raise ValueError("拆散原生组合需要同名 MCP")
        inspected = MCP_SYNC.inspect(source, WORK)
        _, _, index = MCP_SYNC.C.index_meta(inspected)
        row, _, archive = load_window(inspected, index, win)
        record, leaves = prepare(inspected, index, row, archive, ctl,
                                 occupied_extra=(control["name"] for control in window["controls"]))
        previews = list(group_leaf_previews(group["nativeChildren"], group["rect"]))
        before = list(group_leaf_previews(group.get("_nativeMemberBaseline", group["nativeChildren"]), group["rect"]))
        originals = [named(leaf) for leaf in split_static_group(record)]
        names = [named(leaf) for leaf in leaves]
        if originals != [preview["name"] for preview in previews]:
            raise ValueError("组合子件名单与预览不一致，请刷新后重试")
        x, y, right, bottom = CommonEnvelope.parse(record).rect
        if group["rect"] != [x, y, right-x, bottom-y]:
            raise ValueError("请先将组合的位置与尺寸同步到 MCP")
        original_children = []
        for leaf, preview, name in zip(leaves, before, names):
            x, y, right, bottom = CommonEnvelope.parse(leaf).rect
            original_children.append(dict(preview, name=name, rect=[x, y, right-x, bottom-y]))
        children = [dict(preview, name=name) for preview, name in zip(previews, names)]
        position = window["controls"].index(group)
        window["controls"][position:position+1] = children
        prune_editor_groups(window)
        if body.get("keep_group") is True and len(children) > 1:
            window.setdefault("editorGroups", []).append(names)
        for z, control in enumerate(window["controls"]):
            control["z"] = z
        window.setdefault("_nativeGroupSplits", []).append(
            {"group": ctl, "sha256": MCP_SYNC.C.sha(record.payload), "children": original_children})
    elif op == "set_lock":
        window, control = find_by_path(spec, win, ctl)
        locked = body.get("locked")
        if control is None or type(locked) is not bool or control.get("kind") == "外挂构件":
            raise ValueError("无法设置此构件的锁定状态")
        if locked and any(ctl in group for group in window.get("editorGroups", [])):
            raise ValueError("请先拆解组合，再锁定构件")
        if locked:
            control["locked"] = True
        else:
            control.pop("locked", None)
    elif op == "split_unit":
        from text_preview import split_unit
        w, c = find_by_path(spec, win, ctl)
        if c is None or body.get("member_path"):
            raise ValueError("原生组合内的单位需要保留，请选择窗口中的独立构件")
        split_unit(w, c, {v["name"]: v for v in spec.get("variables", [])})
    elif op in ("set", "set_group_member"):
        w, c = find_by_path(spec, win, ctl)
        member_path = body.get("member_path")
        if op == "set_group_member":
            owner = c
            c = group_member(owner, member_path)
            if owner.get("locked") or c.get("nativeChildren") is not None or c.get("kind") not in MCP_SYNC.C.NK:
                raise ValueError("此组合成员的属性暂不可编辑")
            if str(body.get("path", "")).split(".")[0] in {
                    "name", "kind", "locked", "z", "nativeChildren", "nativeCommon", "nativeBrush"}:
                raise ValueError("此组合成员字段由原生记录管理")
            if "_nativeMemberBaseline" not in owner:
                owner["_nativeMemberBaseline"] = copy.deepcopy(owner["nativeChildren"])
        target = c if ctl is not None else w
        if target is None:
            target = w
        if c is not None and c.get("kind") == "外挂构件":
            raise ValueError("未知外挂构件只允许保留原记录")
        if c is not None and c.get("locked"):
            raise ValueError("请先解锁构件")
        dotted = body.get("path", "")
        value = body.get("value")
        if c is not None and dotted == "name":
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError("构件名称不能为空或包含空字符")
            value = value.strip()
            if any(other is not c and other["name"] == value for other in w["controls"]):
                raise ValueError("同一窗口内构件名称不能重复")
            if c.setdefault("_nativeControlName", ctl) == value:
                c.pop("_nativeControlName")
        if c is not None and dotted == "text":
            from text_preview import dynamic_label
            if c.get("kind") == "输入框" or dynamic_label(c):
                if dynamic_label(c):
                    c.setdefault("nativeCaption", c.get("text") or "")
                c["previewMode"] = "manual" if value else "auto"
                c["previewSample"] = value
        parts = [p for p in dotted.split(".") if p != ""]
        if not parts:
            raise ValueError("path 为空")
        if c is not None and parts[0] in {"unit", "showUnit", "nativeInputUnit", "nativeOutputUnit"}:
            from text_preview import string_control
            if string_control(c, {v["name"]: v for v in spec.get("variables", [])}):
                raise ValueError("字符串标签和字符串输入框不能设置单位")
        cur = target
        for p in parts[:-1]:
            if isinstance(cur, list):
                cur = cur[int(p)]
            else:
                cur = cur.setdefault(p, {})
        last = parts[-1]
        if isinstance(cur, list):
            cur[int(last)] = value
        else:
            cur[last] = value
        if c is not None and c.get("kind") in ("动画按钮", "动画显示") and parts[0] in (
            "states", "levels", "bit_display", "display_mode", "bit", "display_bit"
        ):
            from source_contract import normalize_animation
            normalize_animation(c)
        if c is not None and parts == ["name"]:
            for control in w["controls"]:
                if control.get("unitLabel") == ctl:
                    control["unitLabel"] = value
            for group in w.get("editorGroups", []):
                if ctl in group:
                    group[group.index(ctl)] = value
    elif op == "add_control":
        obj = dict(body.get("control_obj") or {})
        obj.pop("_nativeControlName", None)
        kind = str(obj.get("kind") or "")
        # Fill missing creation attributes from the shared policy; retain explicit caller values.
        for k, v in SERVER_DEFAULTS.get(kind, {}).items():
            if k not in obj:
                obj[k] = json.loads(json.dumps(v))   # 深拷贝，避免多控件共享引用
        w, _ = find_by_path(spec, win, None)
        if not obj.get("name") or any(c["name"] == obj["name"] for c in w.get("controls", [])):
            raise ValueError("构件名称为空或已存在")
        obj["z"] = len(w.get("controls", []))
        if kind in ("动画按钮", "动画显示"):
            from source_contract import normalize_animation
            normalize_animation(obj)
        w.setdefault("controls", []).append(obj)
    elif op == "del_control":
        w, control = find_by_path(spec, win, ctl)
        if control is not None and control.get("kind") == "外挂构件":
            raise ValueError("未知外挂构件只允许保留原记录")
        if control is not None and control.get("locked"):
            raise ValueError("请先解锁构件")
        w["controls"] = [c for c in w.get("controls", []) if c.get("name") != ctl]
        for item in w["controls"]:
            if item.get("unitLabel") == ctl:
                item.pop("unitLabel")
        prune_editor_groups(w)
    elif op == "add_window":
        window = body.get("window_obj") or {}
        windows = spec.setdefault("windows", [])
        if not windows and window.get("name") and not (window.get("public") or window.get("child")):
            project = spec.setdefault("project", {})
            if not project.get("startWindow"):
                project["startWindow"] = window["name"]
        windows.append(window)
    elif op in ("edit_variable", "add_variables"):
        apply_variable_editor(spec, body)
    elif op == "set_var":
        from source_contract import VARIABLE_TYPES
        from variable_properties import check_initial
        name = body.get("name")
        if body.get("path") == "name":
            raise ValueError("请使用变量改名操作，以便同步引用")
        for v in spec.get("variables", []):
            if v.get("name") == name:
                key, value = body.get("path", "init"), body.get("value")
                if key == "init":
                    value = check_initial(MCP_SYNC.C._TYPE_KIND.get(v.get("type", "整数")), value)
                elif key == "type":
                    if not isinstance(value, str) or value not in VARIABLE_TYPES:
                        raise ValueError("请选择有效的数据对象类型")
                    value = VARIABLE_TYPES[value]
                    kind = MCP_SYNC.C._TYPE_KIND[value]
                    if error := variable_name_error(name, kind):
                        raise ValueError(error)
                    if value == "组对象":
                        v.setdefault("members", [])
                        v.setdefault("save", {})
                    elif v.get("init") is not None:
                        check_initial(kind, v["init"])
                v[key] = value
                break
        else:
            raise KeyError(f"var not found: {name}")
    elif op == "set_var_properties":
        from variable_properties import SETTINGS, check_alarm_duplicates, check_pointer, normalize
        variables = {v["name"]: v for v in spec.get("variables", [])}
        name = body["name"]
        v = variables[name]
        fields = body.get("value")
        if not isinstance(fields, dict) or not fields or fields.keys() - set(SETTINGS):
            raise ValueError("变量扩展属性无效")
        kinds = {key: MCP_SYNC.C._TYPE_KIND.get(item.get("type", "整数")) for key, item in variables.items()}
        values = normalize({**v, **fields}, numeric=kinds[name] in (1, 2), scalar=kinds[name] in (1, 2, 3))
        if "alarms" in fields:
            check_alarm_duplicates(values["alarms"])
        if values.get("pointer"):
            check_pointer(name, kinds[name], values["pointer"], kinds)
        v.update(values)
    elif op == "set_var_group":
        from variable_properties import check_group_save
        variables = {v["name"]: v for v in spec.get("variables", [])}
        v = variables[body["name"]]
        if v.get("type") != "组对象":
            raise ValueError("历史数据存盘仅适用于组对象")
        members = body.get("members")
        if (not isinstance(members, list) or any(not isinstance(name, str) or
                name not in variables or variables[name].get("type") == "组对象" for name in members)
                or len(set(members)) != len(members)):
            raise ValueError("组成员须为互不重复的现有标量变量")
        v.update(members=members, save=check_group_save(body.get("save")))
    elif op == "add_var":
        from source_contract import VARIABLE_TYPES
        from variable_properties import check_initial
        v = body.get("var_obj") or {}
        nm = str(v.get("name") or "").strip()
        selected = v.get("type", "整数")
        if not isinstance(selected, str) or selected not in VARIABLE_TYPES:
            raise ValueError("请选择有效的数据对象类型")
        v["type"] = VARIABLE_TYPES[selected]
        kind = MCP_SYNC.C._TYPE_KIND[v["type"]]
        if error := variable_name_error(nm, kind):
            raise ValueError(error)
        variables = spec.setdefault("variables", [])
        if any(x.get("name") == nm for x in variables):
            raise ValueError(f"变量已存在：{nm}")
        v["name"] = nm
        v.setdefault("origin", "ui")          # 2026-11-24：MCGS 无来源概念，一律内部变量（保留字段兼容旧数据，不再有 plc）
        if kind != MCP_SYNC.C.GROUP_KIND:
            v["init"] = check_initial(kind, v.get("init", "" if kind == 3 else "0"))
        after = body.get("after")
        position = next((i + 1 for i, x in enumerate(variables) if x["name"] == after), len(variables))
        variables.insert(position, v)
    elif op == "rename_var":
        # 2026-11-24 设计要求：实时数据工作区支持改名，同时同步全工程引用（精确值 + 表达式词边界）
        old = body.get("name")
        new = str(body.get("new_name") or "").strip()
        if error := variable_name_error(new):
            raise ValueError(error)
        vs = spec.setdefault("variables", [])
        if any(x.get("name") == new for x in vs):
            raise ValueError("变量已存在：%s" % new)
        tgt = next((x for x in vs if x.get("name") == old), None)
        if tgt is None:
            raise KeyError("var not found: %s" % old)
        if error := variable_name_error(new, MCP_SYNC.C._TYPE_KIND.get(tgt.get("type"))):
            raise ValueError(error)
        tgt["name"] = new
        # 记录改名映射供导出时 variables_patch 对位（链式改名保留最初 MCP 名）
        VAR_RENAMES[new] = VAR_RENAMES.pop(old, old)
        import re as _re
        _pat = _re.compile(r"(?<![A-Za-z0-9_\u3400-\u9fff])"
                           + _re.escape(str(old))
                           + r"(?![A-Za-z0-9_\u3400-\u9fff])")
        def _walk(node):
            if isinstance(node, dict):
                for k, val in list(node.items()):
                    if isinstance(val, str):
                        node[k] = new if val == old else _pat.sub(new, val)
                    else:
                        _walk(val)
            elif isinstance(node, list):
                for i, val in enumerate(node):
                    if isinstance(val, str):
                        node[i] = new if val == old else _pat.sub(new, val)
                    else:
                        _walk(val)
        for w in spec.get("windows", []):
            _walk(w.get("controls") or [])   # 只动控件引用，不碰窗口名/页属性
        for variable in vs:
            if isinstance(variable.get("members"), list):
                variable["members"] = [new if value == old else value for value in variable["members"]]
            pointer = variable.get("pointer")
            if pointer:
                if pointer["index"] == old:
                    pointer["index"] = new
                pointer["targets"] = [new if value == old else value for value in pointer["targets"]]
    elif op == "delete_variables":
        names = body.get("names")
        if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
            raise ValueError("请选择要删除的变量")
        selected = set(names)
        variables = spec.get("variables", [])
        if selected - {item["name"] for item in variables}:
            raise ValueError("所选变量已变化，请重新选择")
        refs = [row for row in variable_reference_rows(spec, selected) if row["owner"] not in selected]
        if refs:
            locations = list(dict.fromkeys(row["location"] for row in refs))
            raise ValueError("请先解除以下位置的引用：" + "、".join(locations[:5]) +
                             (f" 等 {len(locations)} 处" if len(locations) > 5 else ""))
        spec["variables"] = [item for item in variables if item["name"] not in selected]
    elif op == "del_var":
        name = body.get("name")
        dependents = [v["name"] for v in spec.get("variables", [])
                      if name in (v.get("members") or []) or
                      (v.get("pointer") and (name == v["pointer"]["index"] or name in v["pointer"]["targets"]))]
        if dependents:
            raise ValueError("变量仍被以下组对象或指针引用：" + "、".join(dependents))
        refs = []
        for w in spec.get("windows", []):
            for c in w.get("controls", []):
                for k in ("displayVar", "setVar", "binding", "outputVar"):
                    if c.get(k) == name:
                        refs.append("%s/%s" % (w.get("name"), c.get("name")))
        if refs and not body.get("force"):
            raise ValueError("变量被 %d 个控件引用（%s），先解除绑定或强制删除"
                             % (len(refs), "、".join(refs[:3])))
        before = len(spec.get("variables", []))
        spec["variables"] = [v for v in spec.get("variables", []) if v.get("name") != name]
        if len(spec["variables"]) == before:
            raise KeyError(f"var not found: {name}")
    elif op == "del_window":
        w, _ = find_by_path(spec, win, None)
        ws = spec.get("windows", [])
        if len(ws) <= 1:
            raise ValueError("最后一个窗口不能删除")
        if (spec.get("project") or {}).get("startWindow") == win:
            raise ValueError("「%s」是启动窗口，不能删除；请先把其他窗口设为启动窗口" % win)
        users = [x.get("name") for x in ws if x.get("refWindow") == win]
        if users:
            raise ValueError("窗口被这些窗口的公共框架引用，不能删除：%s" % "、".join(users))
        spec["windows"] = [x for x in ws if x.get("name") != win]
    elif op == "set_start_window":
        # 启动窗口（2026-11-21 设计要求）：工程JSON记在 project.startWindow，
        # native 写入文件 = WndControl/1 归档里的「窗口名 CString + 窗口号 u32」成对值。
        # name 为空 = 清除设置（导出时默认取第一个窗口）。
        nm = str(body.get("name") or body.get("window") or "").strip()
        if nm and not any(x.get("name") == nm for x in spec.get("windows", [])):
            raise ValueError("窗口不存在：%s" % nm)
        if nm:
            spec.setdefault("project", {})["startWindow"] = nm
        else:
            (spec.get("project") or {}).pop("startWindow", None)
    elif op == "rename_window":
        w, _ = find_by_path(spec, win, None)
        new = str(body.get("new_name") or "").strip()
        if not new:
            raise ValueError("新窗口名为空")
        if any(x.get("name") == new for x in spec.get("windows", [])):
            raise ValueError(f"窗口名已存在：{new}")
        w["name"] = new
        for x in spec.get("windows", []):
            if x.get("refWindow") == win:
                x["refWindow"] = new
            for control in x.get("controls", []):
                MCP_SYNC.rename_targets(control, {win: new})
        if (spec.get("project") or {}).get("startWindow") == win:
            spec["project"]["startWindow"] = new
    else:
        raise ValueError(f"unknown op: {op}")
    return spec


# One idle event stream per interactive document. A frozen tab does not need
# a JavaScript heartbeat. Closing the document closes its socket.
PAGE_LOCK = threading.Lock()
PAGES = set()


class Handler(BaseHTTPRequestHandler):
    def editor_page(self):
        if (self.headers.get("Sec-Fetch-Site") != "same-origin"
                or self.headers.get("Accept") != "text/event-stream"
                or "Headless" in self.headers.get("User-Agent", "")):
            return self.send_error(403)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        directory = (RUNTIME or SKILL_ROOT / "local-artifacts") / "editor-service"
        live = directory / f"page-{self.server.server_port}.live"
        with PAGE_LOCK:
            PAGES.add(self.connection)
            try:
                directory.mkdir(parents=True, exist_ok=True)
                live.touch()
            except OSError:
                pass
        try:
            self.wfile.write(b"retry: 500\n\n")
            while not select.select([self.connection], [], [], 15)[0]:
                self.wfile.write(b": live\n\n")
        except OSError:
            pass
        finally:
            with PAGE_LOCK:
                PAGES.discard(self.connection)
                if not PAGES:
                    try:
                        live.unlink(missing_ok=True)
                    except OSError:
                        pass

    export_operations = {"/api/export", "/api/update_mcp", "/api/export_as"}
    monitored_operations = export_operations | {
        "/api/check_mcp", "/api/sync_from_mcp",
        "/api/project/open", "/api/project/create", "/api/pick_json", "/api/pick_dir", "/api/open_json",
    }

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        operation = urllib.parse.urlsplit(self.path).path
        if self.command == "POST" and operation in self.monitored_operations:
            error = obj.get("error") if obj.get("ok") is False else None
            if obj.get("need_confirm") or obj.get("conflict") or error in ("已取消", "cancelled"):
                error = None
            diff = obj.get("diff") if operation == "/api/check_mcp" else obj.get("mcp_diff")
            if isinstance(diff, dict) and diff.get("has_mcp") and diff.get("comparison_ok") is False:
                error = error or diff.get("summary")
            if operation == "/api/check_mcp":
                error = error or obj.get("sync", {}).get("error")
            if error:
                context = getattr(self, "_operation_context", {})
                diagnostic = getattr(self, "_export_diagnostic", "")
                failure = obj.get("failure") or (obj.get("sync") or {}).get("failure") or {}
                try:
                    record_failure(diagnostic or error, source="editor", operation=operation, status=code,
                                   project=context.get("path") or CFG.get("project") or "",
                                   mode=obj.get("mode") or context.get("mode") or "",
                                   deliver=context.get("deliver") or obj.get("deliver") or CFG.get("deliver") or "",
                                   stage=failure.get("stage") or "",
                                   **getattr(self, "_export_context", {}))
                except OSError as log_error:
                    print("无法写入操作错误日志：", log_error, file=sys.stderr)
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _file(self, path: Path, ctype=None):
        if not path.is_file():
            self.send_error(404); return
        data = path.read_bytes()
        if not ctype:
            ctype = "text/plain; charset=utf-8"
            for ext, ct in ((".html", "text/html"), (".js", "application/javascript"),
                            (".css", "text/css"), (".png", "image/png"), (".svg", "image/svg+xml")):
                if path.suffix.lower() == ext:
                    ctype = ct + ("; charset=utf-8" if ext in (".html", ".js", ".css") else "")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # 编辑器前端禁缓存（2026-11-21）：index.html/app.js 改动后 F5 必拿最新，
        # 避免浏览器缓存旧 JS 导致"改了没反应"
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        global STATE, REVISION
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        if path == "/api/editor-page":
            return self.editor_page()
        if path == "/api/page-status":
            with PAGE_LOCK:
                connected = bool(PAGES)
            return self._json({"connected": connected})
        reload_external_spec()   # 外部脚本改工程JSON → 浏览器刷新即可看到新值
        if path == "/api/health":
            return self._json({"ok": True, "revision": REVISION, "spec": str(SPEC), "ui_build": _ui_build(),
                               "runtime": str(RUNTIME) if RUNTIME else "",
                               "source_build": os.environ.get("MCGS_EDITOR_BUILD", ""),
                               "pid": os.getpid(), "slots": list(slots.PORTS),
                               "busy": PROJECT_DIALOG_LOCK.locked() or ai_busy_snapshot()["busy"] or (
                                   EXPORT_PROGRESS["active"] and EXPORT_PROGRESS["stage"] != "done")})
        if path == "/api/version":
            return self._json({"revision": REVISION, "open_id": CFG.get("open_id"), "ui_build": _ui_build(), "ai": ai_busy_snapshot()})
        if path == "/api/project":
            with LOCK:
                if STATE is None:
                    return self._json({"loaded": False, "revision": 0, "spec": None})
                return self._json({"loaded": True, "revision": REVISION, "open_id": CFG.get("open_id"), "spec": STATE,
                                   "group_member_edit": True, "auto_mcp_pending": CFG.get("auto_mcp_pending", False),
                                   "mcp_pending": mcp_pending(), "window_display": window_display_order()})
        if path == "/api/variable_ids":
            with LOCK:
                source = mcp_source()
                open_id = CFG.get("open_id")
                revision = REVISION
                renames = VAR_RENAMES.copy()
            ids = {}
            if source is not None:
                import pyodbc
                try:
                    native = {row["name"]: row["id"] for row in MCP_SYNC.C.read_mcp_variables(source)}
                    ids = {**native, **{new: native[old] for new, old in renames.items() if old in native}}
                except (OSError, ValueError, RuntimeError, pyodbc.Error):
                    return self._json({"ok": False, "open_id": open_id, "error": "无法读取 MCP 数据对象编号"})
            return self._json({"ok": True, "open_id": open_id, "revision": revision, "ids": ids})
        if path == "/api/defaults":
            return self._json(component_defaults())
        if path == "/api/templates":
            return self._json({"kinds": ["矩形", "圆角矩形", "椭圆", "直线", "三角形", "箭头", "标签", "位图",
                                         "输入框", "标准按钮", "动画按钮", "动画显示", "组合框", "百分比填充"]})
        if path == "/api/config":
            # 导出目标路径等信息（前端导出弹窗要显示目录）
            return self._json({"ok": True,
                               "deliver": str(CFG.get("deliver") or ""),
                               "spec": str(SPEC),
                               "mode": "增量导出（基于现有 MCP）" if CFG.get("baseline_mcp") else "全新导出",
                               "assets": str(CFG.get("assets") or ""),
                               "sync": CFG.get("sync") or {}})
        if path == "/api/export/progress":
            # 2026-11-24 设计要求：导出分阶段真实进度（前端 300ms 轮询）
            return self._json({"ok": True, **EXPORT_PROGRESS})
        if path == "/api/projects":
            pd = load_projects()
            return self._json({"ok": True,
                               "current": str(SPEC.parent) if SPEC else "",
                               "current_spec": str(SPEC) if SPEC else "",
                               "editor_version": (SKILL_ROOT / "VERSION.txt").read_text(encoding="utf-8-sig").split()[2],
                               "project_name": CFG.get("project_name") or "",
                               "last": pd.get("last", ""), "list": pd.get("list", [])})
        if path == "/api/assets":
            # 多目录合并：_user > _ai > 平铺 > 系统图库；同名只保留优先级最高的一条
            seen, items = set(), []
            for d, src in asset_dirs():
                if not d.is_dir():          # is_dir 而非 exists：同名文件存在时不抛 NotADirectoryError
                    continue
                for f in sorted(d.iterdir()):
                    if not f.is_file() or f.suffix.lower() != ".png":
                        continue
                    if f.name in seen:
                        continue
                    seen.add(f.name)
                    items.append({"file": f.name, "source": src, "dir": str(d)})
            base = Path(CFG.get("assets") or "")
            return self._json({"ok": True,
                               "files": [it["file"] for it in items],
                               "items": items,
                               "dir": str(base)})
        if path.startswith("/assets/"):
            from urllib.parse import unquote as _unq
            # 2026-11-22：必须 URL 解码——@sys: 会被前端编码成 %40sys%3A，不解码就 404
            name = posixpath.basename(_unq(path[len("/assets/"):]))
            fp, _src = resolve_asset(name)
            if fp is None:
                return self.send_error(404, "asset not found")
            return self._file(fp)
        if path in ("/", "/index.html"):
            return self._file(STATIC / "index.html", "text/html; charset=utf-8")
        if path.startswith("/static/"):
            rel = posixpath.normpath(path[len("/static/"):]).lstrip("/")
            return self._file(STATIC / rel)
        self.send_error(404)

    def do_POST(self):
        try:
            return self._post()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
            return
        except Exception as error:
            route = urllib.parse.urlsplit(self.path).path
            if route in self.export_operations:
                return self._json(self._export_failed("check", error), 500)
            if route == "/api/check_mcp":
                self._export_diagnostic = f"diff: {type(error).__name__}: {error}"
                return self._json(export_feedback.from_exception("diff", error), 500)
            return self._json({"ok": False, "error": f"{type(error).__name__}: {error}"}, 500)

    def _post(self):
        self._operation_context = {}
        self._export_context = {}
        self._export_diagnostic = ""
        global STATE, REVISION, SPEC, CFG, HISTORY, WORK, _SPEC_STAMP, VAR_RENAMES
        u = urllib.parse.urlparse(self.path)
        if u.path != "/api/export/cancel":
            reload_external_spec()   # 防止旧 STATE 的 PATCH 整份覆盖外部改动
        try:
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}") if ln else {}
        except Exception:
            return self._json({"ok": False, "error": "bad json"}, 400)
        if u.path in self.monitored_operations and isinstance(body, dict):
            self._operation_context = {k: body[k] for k in ("path", "mode", "deliver")
                                       if isinstance(body.get(k), str)}
        if not isinstance(body, dict):
            return self._json({"ok": False, "error": "请求内容必须是 JSON 对象"}, 400)
        if u.path == "/api/export/cancel":
            # 导出持有工程锁，取消必须从独立通道送达。
            return self._json(EXPORT_JOB.cancel(body.get("job_id"), body.get("expect_open_id")))
        if u.path in self.export_operations:
            self._job_id = body.get("job_id")
        if u.path in ("/api/pick_json", "/api/pick_dir"):
            return self.pick_project_path(folders=u.path == "/api/pick_dir", context=body)
        if u.path == "/api/ai/busy":
            # 2026-11-25 设计要求：AI 生成状态条。锁外处理——状态与项目无关，
            # 且空载时应答（未打开项目也要能显示"正在新建项目"）。
            import time as _t
            busy = bool(body.get("busy"))
            text = str(body.get("text") or "").strip()[:80]
            AI_BUSY.update(busy=busy, text=text if busy else "", ts=_t.time())
            return self._json({"ok": True, "ai": ai_busy_snapshot()})
        if u.path == "/api/project/route":
            if project_changed(body):
                return self._json({"ok": False, "error": "工程已切换，请重新操作"}, 409)
            if slots.PORT not in slots.PORTS:
                return self._json({"ok": True, "local": True})
            endpoint = body.get("endpoint")
            data = body.get("data")
            if endpoint not in ("project/open", "project/create") or not isinstance(data, dict):
                return self._json({"ok": False, "error": "无效的工程操作"}, 400)
            target = data.get("path") if endpoint == "project/open" else None
            states = {port: ({"spec": str(SPEC)} if port == slots.PORT else slots.status(port))
                      for port in slots.PORTS}
            try:
                port = slots.choose(target, states)
            except ValueError as exc:
                duplicate = any(slots.same_project(target, v.get("spec")) for v in states.values())
                return self._json({"ok": True, "blocked": str(exc), "full": not duplicate,
                                   "projects": {} if duplicate else {k: v["spec"] for k, v in states.items() if v.get("spec") not in ("None", None, "")}})
            if port == slots.PORT:
                return self._json({"ok": True, "local": True})
            if body.get("confirm") != port:
                return self._json({"ok": True, "offer": port})
            try:
                return self._json(slots.forward(port, endpoint, data))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                return self._json({"ok": False, "error": str(exc)}, 409)
        if u.path == "/api/open_json":
            if slots.PORT:
                return self._json({"ok": False, "error": "请使用打开已有项目选择原文件"}, 409)
            # 设计要求用浏览器文件选择框选工程 JSON（和选图片同款体验）：
            # 前端传文件名+内容 → 服务端存到统一项目根 <项目名>/<项目名>.json → 装载
            name = str(body.get("name") or "").strip()
            content_b64 = str(body.get("content_b64") or "")
            if not name.lower().endswith(".json"):
                return self._json({"ok": False, "error": "请选择 .json 文件"}, 400)
            import base64 as _b64
            try:
                content = _b64.b64decode(content_b64).decode("utf-8-sig")
                parsed = json.loads(content)
            except Exception as e:
                return self._json({"ok": False, "error": f"JSON 解析失败: {e}"}, 400)
            proj_name = name[:-5].strip() or "未命名项目"
            # 统一项目根：editor/projects_data/<项目名>/（可在 projects.json 里配 projects_root）
            root = Path(load_projects().get("projects_root") or str((RUNTIME or BASE) / "projects_data"))
            proj_dir = root / proj_name
            proj_dir.mkdir(parents=True, exist_ok=True)
            _target = proj_dir / name
            # 冲突保护（2026-11-21 设计要求问"再打开这里的 json 会怎样"）：
            # 目标工程JSON已存在且内容与所选文件不同 → 不覆盖，返回冲突让确认；
            # 内容相同（重复打开同一文件）或 force=true → 直接装载。
            _incoming = json.dumps(parsed, ensure_ascii=False, indent=1, sort_keys=True)
            _existing_same = False
            _conflict = False
            if _target.exists():
                try:
                    _cur = json.loads(_target.read_text(encoding="utf-8-sig"))
                    _existing_same = (json.dumps(_cur, ensure_ascii=False, indent=1, sort_keys=True) == _incoming)
                except Exception:
                    _existing_same = False
                _conflict = (not _existing_same) and not body.get("force")
            if _conflict:
                return self._json({"ok": False, "conflict": True,
                                   "msg": f"项目「{proj_name}」已存在，且与所选文件内容不同",
                                   "existing": str(_target),
                                   "hint": "force=true 覆盖，或换一个文件名/目录"})
            atomic_write(_target, parsed)               # 先写入文件再装载（open_project 会读它）
            with LOCK:
                info = open_project(proj_dir, spec_override=_target)
            if info.get("ok"):
                info["spec"] = str(Path(info["spec"]))
                info["imported_from"] = name
                info["reopened"] = _existing_same       # true = 同内容重复打开，未改动
            return self._json(info)
        with LOCK:
            if project_changed(body):
                if u.path in self.export_operations:
                    result = export_feedback.failure("check", "工程已切换。",
                        "回到当前工程，重新打开导出预览。", project_changed=True)
                    return self._json(result, 409)
                response = {"ok": False, "error": "工程已切换，请在当前工程重新操作",
                            "project_changed": True}
                if u.path == "/api/patch":
                    response["revision"] = REVISION
                return self._json(response, 409)
            if u.path == "/api/projects/clear_recent":
                path = body.get("path") if isinstance(body, dict) else None
                if not isinstance(body, dict) or ("path" in body and (not isinstance(path, str) or not path)):
                    return self._json({"ok": False, "error": "最近项目路径无效"}, 400)
                with slots.history_lock():
                    projects = load_projects()
                    projects["list"] = [entry for entry in projects.get("list", []) if entry != path] if path else []
                    if not path or projects.get("last") == path:
                        projects["last"] = ""
                    save_projects(projects)
                    return self._json({"ok": True, "list": projects["list"]})
            # 2026-11-24 空载体防护：未打开项目时，除装载/新建外的写操作一律拒绝
            if u.path not in ("/api/project/open", "/api/project/create", "/api/project/close") and SPEC is None:
                return self._json({"ok": False, "no_project": True,
                                   "error": "未打开项目——请先「新建项目」或「打开项目」"}, 400)
            if u.path in {"/api/check_mcp", "/api/sync_from_mcp", "/api/export", "/api/update_mcp", "/api/export_as"}:
                if error := source_build_error():
                    if u.path in self.export_operations or u.path == "/api/check_mcp":
                        return self._json(export_feedback.from_exception("check", ValueError(error)), 409)
                    return self._json({"ok": False, "error": error}, 409)
            if u.path == "/api/variable_references":
                names = body.get("names")
                if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                    return self._json({"ok": False, "error": "请选择要查询的变量"}, 400)
                return self._json({"ok": True, "open_id": CFG.get("open_id"), "revision": REVISION,
                                   "references": variable_reference_rows(STATE, set(names))})
            if u.path == "/api/window_display_order":
                mode = body.get("mode")
                if mode not in ("default", "asc", "desc"):
                    return self._json({"ok": False, "error": "请选择有效的窗口排序方式"}, 400)
                saved = {"mode": mode}
                save_window_display_order(saved)
                return self._json({"ok": True, "window_display": saved})
            if u.path == "/api/patch":
                expect = body.get("expect_revision")
                if expect is not None and int(expect) != REVISION:
                    # 2026-11-24：错误响应带 revision，前端 api() 不再 throw（此前静默失败，
                    # 表现为"创建不成功/勾选丢失"且无任何提示），走正常 toast 分支。
                    return self._json({"ok": False, "error": "revision 冲突（页面已过期，请重试）",
                                       "revision": REVISION, "expect": expect, "actual": REVISION}, 409)
                previous_renames = VAR_RENAMES.copy()
                try:
                    new = copy.deepcopy(STATE)
                    if body.get("op") == "rename_window" and (source := mcp_source()):
                        export = MCP_SYNC.inspect(source, WORK)
                        windows = MCP_SYNC.C.index_meta(export)[1]
                        window, _ = find_by_path(new, body.get("window"), None)
                        if window.get("wid") is not None and windows.get(window["name"], window["wid"]) != window["wid"]:
                            raise ValueError(f"窗口 {window['name']} 的 ID 与 MCP 不一致，请先核对")
                        if window["name"] in windows:
                            window["wid"] = windows[window["name"]]
                    apply_patch(new, body)
                    _fixed_text_policy(new)
                    if new != STATE:
                        if body.get("op") in ("set", "set_group_member"):
                            grouping = (body.get("window"), body.get("control"), tuple(body.get("member_path") or ()), body.get("path"))
                        else:
                            grouping = body.get("merge") if body.get("op") == "batch" else None
                        save_editor_change(new, previous_renames=previous_renames, group=grouping)
                except Exception as e:
                    VAR_RENAMES.clear()
                    VAR_RENAMES.update(previous_renames)
                    return self._json({"ok": False, "error": str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}",
                                       "revision": REVISION}, 400)
                return self._json({"ok": True, "revision": REVISION})
            if u.path in ("/api/undo", "/api/redo"):
                if body.get("expect_revision", REVISION) != REVISION:
                    return self._json({"ok": False, "error": "工程已变化，请重试"}, 409)
                try:
                    move_history(u.path.removeprefix("/api/"))
                except (ValueError, OSError) as error:
                    return self._json({"ok": False, "error": str(error)}, 400)
                return self._json({"ok": True, "revision": REVISION})
            if u.path == "/api/export":
                return self._json(self.export_mcp(body.pop("mode", None) or None,
                                                  bool(body.get("confirmed")),
                                                  body.get("deliver") or None, body.get("sync")))
            if u.path == "/api/check_mcp":
                bulk = body.get("bulk") is True
                automatic = bulk and body.get("automatic") is True
                if automatic and not CFG.get("auto_mcp_pending"):
                    return self._json({"ok": True, "skipped": True})
                if automatic:
                    CFG["auto_mcp_pending"] = False
                _d = SPEC.with_suffix(".mcp") if bulk else Path(CFG.get("deliver") or (WORK / "exported.mcp"))
                try:
                    source = mcp_source(paired_only=bulk)
                    preview = None if bulk else export_snapshot(_d, source)
                    plan = self._mcp_plan(source, bulk=bulk)[0] if source else {"rows": []}
                    renames = plan.get("renames", {})
                    old_names = {new: old for old, new in renames.items()}
                    paired_view = dict(STATE, windows=[dict(w, name=old_names.get(w["name"], w["name"]))
                                                       for w in STATE.get("windows", [])])
                    diff = diff_spec_mcp(paired_view, source or _d)
                    if bulk and (MCP_SYNC.fingerprint(_d) != plan.get("sha256")
                                 or source and MCP_SYNC.fingerprint(SPEC) != plan["json_sha256"]):
                        raise ValueError("核对期间工程 JSON 或 MCP 已变化，请刷新后重试")
                except (OSError, ValueError, RuntimeError) as error:
                    failure = export_feedback.from_exception("diff", error)["failure"]
                    return self._json({"ok": True, "sync": {"rows": [], "error": str(error), "failure": failure}})
                failure = plan.get("failure")
                if not failure and diff.get("comparison_ok") is False and diff.get("has_mcp"):
                    failure = export_feedback.from_exception("diff", ValueError(diff["summary"]))["failure"]
                baseline = Path(CFG["baseline_spec"])
                review = MCP_SYNC.incremental_review(
                    STATE, load_spec(baseline) if baseline.is_file() else STATE,
                    diff, renames, VAR_RENAMES, plan.get("agreed", {}),
                ) if source and not plan.get("error") and body.get("bulk") is not True else []
                if not bulk:
                    for item in plan.get("child_repairs", []):
                        review.append(dict(path=[item["window"], "主控窗口", "子窗口名单"],
                                           before="未登记" if item["child"] else "已登记",
                                           after="已登记" if item["child"] else "未登记"))
                    for item in plan.get("replacements", []):
                        review.append(dict(path=[item["window"], "构件", item["control"],
                                                 f"删除{item['before']}并重建为{item['after']}"],
                                           before=item["before"], after=item["after"]))
                unknown = json_pending = False
                if bulk and source and diff["comparison_ok"]:
                    # Inspect unfiltered rows, including differences hidden by the automatic dialog.
                    json_pending = bool(self._reconcile_pair(source, plan, diff))
                    state = comparison_state()
                    sha = plan["sha256"]
                    known = state.get("mcp_sha") == sha
                    seen = state.get("review_sha") == sha
                    unknown_rows = any(row["state"] == "review" for row in plan["rows"])
                    hidden = set(plan.get("json_only", [])) | set(state.get("structure") or [])
                    if automatic and (known or seen):
                        hidden.update(row["id"] for row in plan["rows"] if row["state"] == "review")
                        plan["rows"] = [row for row in plan["rows"] if row["state"] != "review"]
                        unknown_rows = False
                    row_key = MCP_SYNC.row_key
                    diff["windows"]["only_mcp"] = [name for name in diff["windows"]["only_mcp"]
                                                    if row_key(["window", name, "windowObject"]) not in hidden]
                    visible_windows = {window["name"] for window in paired_view["windows"]} | set(diff["windows"]["only_mcp"])
                    diff["controls"]["only_mcp"] = [item for item in diff["controls"]["only_mcp"]
                        if item["window"] in visible_windows
                        and row_key(["control", item["window"], item["control"], "controlObject"]) not in hidden]
                    extra = any(diff[key]["only_mcp"] for key in ("windows", "controls", "variables"))
                    if automatic and (known or seen) and not state.get("structure") and not plan["rows"]:
                        diff["windows"]["only_mcp"] = []
                        diff["controls"]["only_mcp"] = []
                    unknown = unknown_rows or (extra and not state.get("structure") and not (automatic and (known or seen)))
                    published = dict(state)
                    if automatic and unknown:
                        published["review_sha"] = sha
                        published.setdefault("review_json_sha", plan["json_sha256"])
                    if published != state:
                        save_comparison(published)
                return self._json({"ok": True, "diff": diff, "json_pending": json_pending,
                                   "mcp_pending": mcp_pending(), "unknown_source": unknown,
                                   "source": str(source) if source else None, "deliver": str(_d),
                                   "sync": {"rows": plan["rows"], "token": plan.get("token"),
                                            "renames": renames,
                                            "review": review,
                                            "error": plan.get("error"),
                                            "failure": failure,
                                            "preview_token": preview,
                                            "target_sha256": None if bulk else MCP_SYNC.fingerprint(_d)},
                                   "has_baseline": source is not None})
            if u.path == "/api/sync_from_mcp":
                try:
                    return self._json(self.sync_from_mcp(body))
                except (OSError, ValueError, RuntimeError) as error:
                    return self._json({"ok": False, "error": str(error)}, 409)
            if u.path == "/api/update_mcp":
                # 更新 MCP：写回项目内 <项目名>.mcp（mode=fast/full，full 需 confirmed）
                sync = body.get("sync")
                if sync is None and "expect_open_id" in body:
                    sync = {}
                return self._json(self.export_mcp(body.get("mode") or None,
                                                  bool(body.get("confirmed")), None, sync))
            if u.path == "/api/export_as":
                # 导出 MCP…：另存到用户选择的位置（服务端文件对话框）
                _dst = _ask_save_mcp_path(Path(CFG.get("deliver") or (WORK / "exported.mcp")))
                if not _dst:
                    return self._json({"ok": False, "error": "已取消"})
                return self._json(self.export_mcp(body.get("mode") or None,
                                                  bool(body.get("confirmed")), _dst, body.get("sync")))
            if u.path == "/api/project/open":
                # 热切换项目（2026-11-21 设计要求：单端口、一次一个 JSON、切换不重启服务）
                # 2026-11-24：默认只打开已有项目（目录下有 <项目名>.json）；带 create=true 才自动建。
                pd = str(body.get("path") or "").strip()
                if not pd:
                    return self._json({"ok": False, "error": "缺少 path（项目目录）"}, 400)
                if body.get("picker") and Path(pd).suffix.lower() == ".mcp" and not body.get("mcp_import"):
                    return self._json(open_mcp_selection(Path(pd)))
                choice = body.get("mcp_import")
                if choice is not None:
                    if choice not in ("replace", "existing"):
                        return self._json({"ok": False, "error": "无效的 MCP 导入选项"}, 400)
                    return self._json(open_mcp_selection(Path(pd), choice=choice, token=body.get("import_token")))
                info = open_project(Path(pd), create=bool(body.get("create")))
                return self._json(info)
            if u.path == "/api/project/close":
                # 2026-11-24 设计要求：关闭当前项目 → 回到空载体（欢迎页），服务不重启。
                STATE = None; SPEC = None; REVISION = 0
                slots.release()
                VAR_RENAMES = {}
                HISTORY = (RUNTIME or BASE) / "history"; WORK = (RUNTIME or BASE) / "work"
                CFG = {
                       "deliver": "", "baseline_spec": "", "baseline_mcp": "", "baseline_export": "",
                       "assets": "", "project": "", "project_name": "", "sync": {}}
                try:
                    with slots.history_lock():
                        pd = load_projects()
                        save_projects(dict(pd, last=""))
                except Exception:
                    pass
                return self._json({"ok": True, "loaded": False})
            if u.path == "/api/project/create":
                if SPEC is not None and "expect_open_id" not in body:
                    return self._json({"ok": False, "error": "请先关闭当前项目"}, 409)
                return self.create_project(body.get("parent"), body.get("name"), body.get("resolution"))
            if u.path == "/api/reveal":
                return self._json(self.reveal_output())
            if u.path == "/api/upload_image":
                return self._json(self.upload_image(body))
            if u.path == "/api/validate":
                return self._json(self.validate_spec())
        self.send_error(404)

    def validate_spec(self, spec=None):
        """导出前校验工程JSON：错误=必须修，警告=可继续但要确认。
        2026-11-22 按 MCGS 原生「组态结果检查」扩展：扫描全工程所有变量/表达式引用，
        返回结构化 missing_vars（含窗口/控件/字段），前端可就地一键创建。"""
        import re as _re
        from variable_properties import check_initial
        if spec is None:
            spec = STATE
        errors, warns, suggestions = [], [], []
        missing_vars = []          # [{name,window,control,field,kind}]
        vars_ = {v.get("name") for v in spec.get("variables", [])}
        for variable in spec.get("variables", []):
            name = variable.get("name")
            if variable.get("auto_create", True) and variable.get("role") in (None, "menu_state"):
                kind = MCP_SYNC.C._TYPE_KIND.get(variable.get("type"))
                if error := variable_name_error(name, kind):
                    errors.append(f"实时数据 / {name or '未命名'}：{error}")
                initial = variable.get("init")
                if kind in (1, 2, 3) and initial is not None and initial != "":
                    try:
                        check_initial(kind, initial)
                    except ValueError as error:
                        errors.append(f"实时数据 / {name or '未命名'}：{error}")
        # 变量类型映射（1 整数 / 2 浮点 / 3 字符串）——「显示输出类型匹配」校验要用
        group_kind = MCP_SYNC.C.GROUP_KIND
        labels = {1: "整数", 2: "浮点数", 3: "字符串", group_kind: "组对象"}
        _vkind = {}
        for variable in spec.get("variables", []):
            declared = str(variable.get("type") or "").strip()
            _vkind[variable.get("name")] = int(declared) if declared.isdigit() else MCP_SYNC.C._TYPE_KIND.get(declared, 1)
        # 表达式里可能出现的 MCGS 系统变量/函数关键字，不算未定义
        _sys = {"AND","OR","NOT","TRUE","FALSE","MOD","DIV","SHL","SHR",
                "and","or","not","true","false","mod","div",
                "$Date","$Time","$CurWindow","$UserName","$OwnerWindow"}
        # 字段 → 是否表达式（表达式要提取标识符，变量字段是整串一个名字）
        _ref_fields = {
            "inputVar": 0, "displayVar": 0, "setVar": 0, "outputVar": 0,
            "binding": 0, "output_binding": 0, "alarmObject": 0,
            "expression": 1, "enabledExpression": 1, "visibility.expression": 1,
        }
        sys.path.insert(0,str(SKILL_ROOT/"scripts"))
        def scan_ref(win, ctl, field, expr, is_expr, allowed=()):
            if not expr: return
            if isinstance(expr, str) and expr.startswith("!"): return
            vals = expression_references(expr) if is_expr else [str(expr).strip()]
            for nm in vals:
                if nm.startswith("$"):
                    if field in ("inputVar", "setVar", "outputVar", "output_binding", "actions.var"):
                        errors.append(f"系统变量仅供显示，不能作为写入目标：{win} / {ctl} / {nm}")
                    continue
                if not nm or nm in _sys:
                    continue
                applies = allowed if not is_expr or nm == str(expr).strip() else ()
                if nm in vars_:
                    kind = _vkind[nm]
                    if applies and kind not in applies:
                        required = "或".join(labels[value] for value in applies)
                        errors.append(f"{win} / {ctl} / {field}：{nm} 是{labels.get(kind, '未知类型')}，此处需要{required}变量")
                    continue
                missing_vars.append({"name": nm, "window": win, "control": ctl,
                                     "field": field, "kind": "表达式" if is_expr else "变量",
                                     "allowed_types": [labels[value] for value in applies] if applies else None})
        wins = spec.get("windows", [])
        wnames = {w.get("name") for w in wins}
        if not wins:
            errors.append("没有任何窗口")
        # 启动窗口（2026-11-21）：必须指向存在的窗口；未设置时导出取第一个窗口
        from source_contract import check_public_windows, ContractError
        try:
            check_public_windows(wins)
        except ContractError as error:
            errors.append(str(error))
        for w in wins:
            sz = w.get("size") or [1024, 600]
            if len(sz) < 2 or sz[0] <= 0 or sz[1] <= 0:
                errors.append("窗口尺寸非法：%s size=%s" % (w.get("name"), sz))
            cm = w.get("childMode")
            if w.get("child") and cm is not None and int(cm) not in (0, 1, 2):
                warns.append("窗口「%s」子窗口模式取值异常：%s" % (w.get("name"), cm))
        _start = (spec.get("project") or {}).get("startWindow") or ""
        if _start and _start not in wnames:
            errors.append("启动窗口不存在：%s" % _start)
        if any(not _re.match(r"^[A-Za-z]\d{2,3}_.+", w.get("name") or "") for w in wins):
            suggestions.append("建议窗口使用统一命名格式，如 A00_业务名称，便于管理。")
        for w in wins:
            wn = w.get("name") or ""
            size = w.get("size") or [1024, 600]
            seen = set()
            outside, missing_assets = [], {}
            for c in w.get("controls", []):
                cn = c.get("name") or "?"
                if cn in seen:
                    errors.append("控件重名：%s / %s" % (wn, cn))
                seen.add(cn)
                if c.get("kind") == "外挂构件":
                    continue
                r = c.get("rect") or [0, 0, 0, 0]
                # 工程JSON rect 是 [x, y, 宽, 高]（convert 里 x,y,w,h → bounds l,t,r,b）
                # 直线（2026-11-21 定案）：MCGS 逻辑参数——横线 高=0、竖线 宽=0、负值=反向，合法
                line = c.get("kind") == "直线"
                coordinate_types = (int,) if line else (int, float)
                if len(r) != 4 or any(type(x) not in coordinate_types for x in r) or (not line and min(r[2:]) <= 0):
                    errors.append("控件尺寸非法：%s / %s rect=%s" % (wn, cn, r))
                elif len(size) >= 2:
                    x, y, width, height = r
                    if min(x, x + width) < 0 or min(y, y + height) < 0 or max(x, x + width) > size[0] or max(y, y + height) > size[1]:
                        outside.append(cn)
                # 变量/表达式引用全工程检查（2026-11-22 按 MCGS 组态结果检查）
                mode = c.get("display_mode") if c.get("kind") == "动画按钮" else c.get("bit_display")
                bit_display = str(mode) in ("bit", "位", "位显示", "1")
                bit_output = c.get("output_category") == "bit"
                allowed_for_field = {
                    "inputVar": (1, 2, 3), "alarmObject": (1, 2, group_kind),
                    "visibility.expression": (1, 2), "enabledExpression": (1, 2),
                    "binding": (1,) if bit_display or bit_output and c.get("same_variable") else (1, 2),
                    "output_binding": (1,) if bit_output else (1, 2),
                }
                for k, is_expr in _ref_fields.items():
                    if "." in k:
                        head, sub = k.split(".", 1)
                        obj = c.get(head)
                        val = obj.get(sub) if isinstance(obj, dict) else None
                    else:
                        val = c.get(k)
                    if val is not None:
                        # 2026-11-22 设计要求：字符串常量引号必须成对。`"你好"` 是合法常量，
                        # `"你好` 是语法错误 —— 导出前必须明确报错，不能当变量名混过去。
                        if isinstance(val, str) and val.count('"') % 2 != 0:
                            errors.append("字符串常量的双引号未闭合：%s / %s 的 %s = %s"
                                          % (wn, cn, k, val))
                        allowed = allowed_for_field.get(k, ())
                        if k == "binding" and c.get("kind") not in ("动画按钮", "动画显示", "百分比填充"):
                            allowed = ()
                        if k != "expression" or c.get("kind") != "标签":
                            scan_ref(wn, cn, k, val, is_expr, allowed)
                for a in (c.get("actions") or []):
                    if not isinstance(a, dict):
                        continue
                    target = a.get("var") or a.get("target")
                    action = a.get("action", a.get("type"))
                    if a.get("var") or action in (
                        "data", "set1", "set0", "invert", "press_release_1_0", "press_release_0_1",
                        "press1_release0", "press0_release1",
                    ):
                        bit = a.get("bit")
                        scan_ref(wn, cn, "actions.var", target, 0, (1,) if bit is not None else (1, 2))
                        if bit is not None and (type(bit) is not int or not 0 <= bit <= 31):
                            errors.append(f"{wn} / {cn} / 指定位须为 0–31 的整数")
                # 显示输出类型匹配（2026-11-24 设计要求）：面板已有红字提示，但「检查」按钮和
                # 导出前校验也必须报——之前只在浏览器面板提示，导出照样执行。
                # 规则与前端 outputTypeIssues 一致：字符串常量→类型必须字符串；数值常量→不能是字符串；
                # 变量→按变量类型判定（字符串变量不能做数值/开关显示，整数变量不能做字符串显示）。
                if c.get("kind") == "标签":
                    _o = c.get("output") if isinstance(c.get("output"), dict) else None
                    _on = bool(_o.get("enabled")) if _o else bool(c.get("showOutput"))
                    if _on:
                        _expr = ((_o.get("expression") or _o.get("var")) if _o
                                 else (c.get("expression") or c.get("displayVar"))) or ""
                        _ot = ((_o.get("type") if _o else c.get("outputType")) or "number")
                        _ot = {"int": "number", "float": "number"}.get(str(_ot), str(_ot))
                        _otname = {"switch": "开关", "number": "数值", "string": "字符串"}.get(_ot, "数值")
                        _raw = str(_expr).strip()
                        _iss = []
                        _system_type = system_output_type(_raw)
                        if _system_type == "string":
                            if _ot != "string":
                                _iss.append("系统变量表达式是字符串，请选择字符串输出")
                        elif _system_type == "number":
                            if _ot == "string":
                                _iss.append("系统变量是数值，请选择数值或开关输出")
                        elif _re.match(r'^"[^"]*"$', _raw) or _re.match(r"^'[^']*'$", _raw):
                            if _ot != "string":
                                _iss.append("字符串常量与「%s」类型不匹配（类型应选字符串）" % _otname)
                        elif _re.match(r'^[+-]?(\d+(\.\d*)?|\.\d+)$', _raw):
                            if _ot == "string":
                                _iss.append("数值常量与「字符串」类型不匹配（类型应选数值）")
                        else:
                            for _nm in ([_raw] if _raw in _vkind else []):
                                if _nm in _sys or _nm not in _vkind:
                                    continue
                                _k = _vkind[_nm]
                                _kt = labels.get(_k, "未知类型")
                                if _ot == "string" and _k != 3:
                                    _iss.append("「%s」是%s，字符串显示需字符串变量" % (_nm, _kt))
                                elif _ot == "switch" and _k not in (1,2):
                                    _iss.append("「%s」是%s，开关显示需整数或浮点变量" % (_nm, _kt))
                                elif _ot == "number" and _k not in (1, 2):
                                    _iss.append("「%s」是%s，数值显示需整数或浮点变量" % (_nm, _kt))
                        if _raw not in vars_:
                            scan_ref(wn, cn, "expression", _raw, True, (3,) if _ot == "string" else (1, 2))
                        if _iss:
                            errors.append("显示输出类型不匹配：%s / %s 表达式=%s —— %s"
                                          % (wn, cn, _raw, "；".join(_iss)))
                img = c.get("image")
                names = img if isinstance(img, list) else ([img] if img else [])
                for nm in names:
                    if nm and resolve_asset(nm)[0] is None:
                        missing_assets.setdefault(cn, set()).add(nm)
            for names, message in ((outside, "超出窗口范围"), (list(missing_assets), "有素材缺失")):
                if names:
                    examples = "、".join(names[:3])
                    if len(names) > 3:
                        examples += f"等 {len(names)} 个构件"
                    detail = ""
                    if message == "有素材缺失" and len(names) == 1 and len(missing_assets[names[0]]) == 1:
                        detail = f"（{next(iter(missing_assets[names[0]]))}）"
                    warns.append(f"{wn} / {examples}{message}{detail}")
        # 2026-11-24 设计要求：MCGS 无"来源"概念，所有变量默认内部变量；
        # 设备动作由驱动模块把内部变量关联到寄存器，故不再有"设备变量需确认"警告。
        # missing_vars 去重（同名变量在多处引用只报一次，但保留所有位置）
        merged = {}
        for x in missing_vars:
            k = x["name"]
            current = merged.setdefault(k, {**x, "places": []})
            current["places"].append(f'{x["window"]} / {x["control"]} / {x["field"]}')
            if x["allowed_types"] is not None:
                previous = current["allowed_types"]
                current["allowed_types"] = x["allowed_types"] if previous is None else [
                    label for label in previous if label in x["allowed_types"]
                ]
        return {"ok": True, "errors": errors, "warnings": warns, "suggestions": suggestions,
                "missing_vars": list(merged.values()),
                "summary": {"errors": len(errors), "warnings": len(warns), "suggestions": len(suggestions),
                            "missing_vars": len(merged)}}

    def upload_image(self, body):
        """接收用户上传的图片 → 按控件 rect 适配成规整 PNG → 存进项目素材 _user/。

        用户零规则：不改名、不压尺寸。产物规格与 AI 切图一致（RGBA PNG、尺寸=rect）。
        """
        try:
            import base64
            from io import BytesIO
            from PIL import Image
        except Exception as e:
            return {"ok": False, "error": f"缺少图片库 Pillow: {e}"}

        win_name = body.get("window") or ""
        ctl_name = body.get("control") or ""
        # 默认 stretch：MCGS 显示时就是「缩放到控件区域」（native png_container 注释确认），
        # 拉伸铺满才和原厂一致；contain 仅用于图标类（保留比例、留透明边）
        mode = (body.get("mode") or "stretch").lower()
        raw_b64 = body.get("file_b64") or ""
        orig = str(body.get("orig_name") or "upload")
        if not (win_name and ctl_name and raw_b64):
            return {"ok": False, "error": "缺少 window/control/file_b64"}

        # 目标控件 rect
        target = None
        for w in STATE.get("windows", []):
            if w.get("name") != win_name:
                continue
            for c in w.get("controls", []):
                if c.get("name") == ctl_name:
                    target = c
                    break
        if target is None:
            return {"ok": False, "error": f"找不到控件 {win_name}/{ctl_name}"}
        rect = target.get("rect") or [0, 0, 100, 60]
        if (path := body.get("member_path")) is not None:
            try:
                group_member(target, path)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            for index in path:
                target = target["nativeChildren"][index]
                _, _, width, height = target["rect"]
                rect = [0, 0, round(width * rect[2] / 10000), round(height * rect[3] / 10000)]
        tw, th = max(1, int(rect[2])), max(1, int(rect[3]))

        # 解码
        try:
            data = base64.b64decode(raw_b64.split(",")[-1])
            im = Image.open(BytesIO(data))
            if im.format == "SVG" or str(im.format).lower() == "svg":
                return {"ok": False, "error": "SVG 请走系统图库流程，控件图片只收位图"}
            im.load()
        except Exception as e:
            return {"ok": False, "error": f"图片解码失败: {type(e).__name__}: {e}"}
        if max(im.size) > 4096 or len(data) > 5 * 1024 * 1024:
            return {"ok": False, "error": "图片过大（最大边 4096px / 5MB）"}

        im = im.convert("RGBA")

        # 适配到 rect
        if mode == "fill":  # 等比放大后居中裁切（无留白、不变形但会裁边）
            scale = max(tw / im.width, th / im.height)
            nw, nh = max(1, round(im.width * scale)), max(1, round(im.height * scale))
            im2 = im.resize((nw, nh), Image.LANCZOS)
            left, top = (nw - tw) // 2, (nh - th) // 2
            canvas = im2.crop((left, top, left + tw, top + th))
        elif mode == "contain":  # 等比缩进 rect，居中补透明（图标类）
            scale = min(tw / im.width, th / im.height)
            nw, nh = max(1, round(im.width * scale)), max(1, round(im.height * scale))
            im2 = im.resize((nw, nh), Image.LANCZOS)
            canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
            canvas.paste(im2, ((tw - nw) // 2, (th - nh) // 2), im2)
        else:  # stretch（默认）：直接拉伸到 rect —— 与 MCGS「缩放到控件区域」一致
            canvas = im.resize((tw, th), Image.LANCZOS)

        # 写入文件：项目素材 user/（2026-11-21 统一无前缀命名），系统命名，绝不覆盖
        base = Path(CFG.get("assets") or "")
        if not str(base):
            return {"ok": False, "error": "未配置素材目录"}
        out_dir = base / "user"
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{ctl_name}_用户图"
        n = 1
        while (out_dir / f"{stem}_{n}.png").exists():
            n += 1
        fname = f"{stem}_{n}.png"
        canvas.save(out_dir / fname, "PNG")

        return {"ok": True, "file": fname, "w": tw, "h": th,
                "source": "user", "orig_name": orig, "path": str(out_dir / fname)}

    def pick_project_path(self, *, folders, context):
        if not PROJECT_DIALOG_LOCK.acquire(blocking=False):
            return self._json({"ok": False, "error": "请先完成已打开的系统选择窗口"}, 409)
        try:
            title = "选择项目文件夹" if folders else "选择项目 JSON 或 MCP"
            chosen = windows_ui.pick_path(title, folders=folders)
            if chosen is None:
                return self._json({"ok": True, "cancelled": True})
            if folders:
                try:
                    folder = project_location(chosen)
                except (ValueError, OSError) as error:
                    return self._json({"ok": False, "error": str(error)}, 400)
                return self._json({"ok": True, "folder": str(folder)})
            if chosen.suffix.lower() not in (".json", ".mcp"):
                return self._json({"ok": False, "error": "请选择 .json 或 .mcp 工程文件"}, 400)
            self._operation_context["path"] = str(chosen)
            with LOCK:
                if project_changed(context):
                    return self._json({"ok": False, "error": "选择文件期间工程已切换，请重新打开"}, 409)
                if context.get("select_only"):
                    return self._json({"ok": True, "path": str(chosen)})
                if chosen.suffix.lower() == ".mcp":
                    return self._json(open_mcp_selection(chosen))
                return self._json(open_project(chosen, create=False))
        finally:
            PROJECT_DIALOG_LOCK.release()

    def create_project(self, parent, name, resolution=None):
        """Validate the destination and create/open the project while LOCK is held."""
        if resolution is None:
            resolution = [800, 480]
        sizes = ([480, 272], [800, 480], [1024, 600], [1024, 768], [1920, 1080])
        if resolution not in sizes or any(type(value) is not int for value in resolution):
            return self._json({"ok": False, "error": "请选择支持的项目分辨率"}, 400)
        parent = str(parent or "").strip().strip('"')
        name = str(name or "").strip()
        if not parent:
            return self._json({"ok": False, "error": "请先选择项目目录"}, 400)
        if not name:
            return self._json({"ok": False, "error": "请输入项目名称"}, 400)
        if re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name != name.strip(".") or PureWindowsPath(name).is_reserved():
            return self._json({"ok": False, "error": "项目名称含非法字符（不得使用 \\ / : * ? \" < > |）"}, 400)
        try:
            location = project_location(parent)
        except (ValueError, OSError) as error:
            return self._json({"ok": False, "error": str(error)}, 400)
        try:
            if any(p.is_file() and p.suffix.lower() in (".json", ".mcp") for p in location.iterdir()):
                return self._json({"ok": False, "error": f"目标目录已有工程文件，请使用「打开已有项目」：{location}"}, 400)
            info = open_project(location, name_for_create=name, resolution=resolution)
        except OSError as error:
            return self._json({"ok": False, "error": f"无法创建项目：{error}"}, 400)
        if info.get("ok"):
            info["created"] = True
            info["project_dir"] = str(location)
            try:
                info["builtin_vars_check"] = check_new_project_vars(STATE)
            except Exception as error:
                info["builtin_vars_check"] = {"ok": False, "error": str(error)[:120]}
        return self._json(info)

    def reveal_output(self):
        deliver = CFG.get("last_export") or CFG.get("deliver")
        if not deliver:
            return {"ok": False, "error": "未配置输出路径"}
        path = Path(deliver).resolve()
        if not path.parent.is_dir():
            return {"ok": False, "error": f"目录不存在：{path.parent}"}
        selected, front = windows_ui.open_in_explorer(path)
        return {"ok": True, "folder": str(path.parent), "file": str(path),
                "selected": selected, "front": front, "opened_path": str(path.parent)}

    def _baseline_full_spec(self):
        """Read the optional native baseline through the bundled parser, with content/schema cache invalidation."""
        exp = CFG.get("baseline_export") or ""
        if not exp or not Path(exp).exists():
            return None
        tool = SKILL_ROOT / "scripts" / "pipeline" / "ctrl_fields.py"
        if not tool.exists():
            return None
        cache = WORK / "baseline_full_spec.json"
        stamp = WORK / "baseline_full_spec.stamp"
        try:
            cur = hashlib.sha256((Path(exp) / "index.json").read_bytes()).hexdigest() + ":" + str(tool.stat().st_mtime_ns)
            if cache.exists() and stamp.exists() and stamp.read_text(encoding="utf-8").strip() == cur:
                return cache
            r = subprocess.run([sys.executable, "-B", "-X", "utf8", str(tool),
                                "--export", str(exp), "--out", str(cache)],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if r.returncode != 0 or not cache.exists():
                return None
            stamp.write_text(cur, encoding="utf-8")
            return cache
        except Exception:
            return None

    def _mcp_plan(self, source, *, bulk=False):
        json_sha = MCP_SYNC.fingerprint(SPEC)
        if _spec_stamp() != _SPEC_STAMP:
            raise ValueError("工程 JSON 已变化，请重新核对")
        if bulk:
            on_disk = load_project_file(SPEC)
            if MCP_SYNC.fingerprint(SPEC) != json_sha:
                raise ValueError("工程 JSON 已变化，请重新核对")
            if on_disk != STATE:
                save_editor_change(on_disk, previous_renames=VAR_RENAMES.copy(), externally_saved=True)
        export = MCP_SYNC.inspect(source, WORK)
        spec = dict(STATE, _var_renames=VAR_RENAMES)
        base_path = WORK / "mcp-agreed-v1.json"
        state = comparison_state()
        agreed = load_spec(base_path) if base_path.exists() else state.get("agreed", {})
        plan = MCP_SYNC.scan(spec, source, export, agreed, bulk=bulk, structure_base=state.get("structure"),
                             pending_names=not bulk)
        if MCP_SYNC.fingerprint(source) != plan["sha256"] or MCP_SYNC.fingerprint(SPEC) != json_sha:
            raise ValueError("工程 JSON 或 MCP 已变化，请重新核对")
        plan["json_sha256"] = json_sha
        token = [CFG.get("open_id"), str(SPEC), str(source), REVISION,
                 plan["json_sha256"], plan["sha256"], bulk, plan["rows"]]
        plan["token"] = hashlib.sha256(json.dumps(token, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        verified = {**agreed, **plan["agreed"]}
        if verified != agreed:
            atomic_write(base_path, verified)
            save_comparison({**state, "agreed": verified})
            agreed = verified
        return plan, export, agreed

    def _reconcile_pair(self, source, plan, diff):
        """Advance the export snapshot only after a complete, current bulk comparison."""
        if plan.get("error") or not diff["comparison_ok"] or source != mcp_source(paired_only=True):
            return False
        state = comparison_state()
        pending = bool(plan["json_changed"] or plan["renames"] or VAR_RENAMES)
        different = bool(plan["rows"] or any(diff[k]["only_json"] or diff[k]["only_mcp"]
                                             for k in ("windows", "controls", "variables")))
        snapshot = Path(CFG["baseline_spec"])
        previous = load_spec(snapshot) if snapshot.is_file() else None
        if not pending and not different and previous is not None:
            pending = bool(MCP_SYNC.incremental_review(
                STATE, previous, diff, {}, {}, plan["agreed"], verified_only=True))
        if MCP_SYNC.fingerprint(source) != plan["sha256"] or MCP_SYNC.fingerprint(SPEC) != plan["json_sha256"]:
            raise ValueError("核对期间工程 JSON 或 MCP 已变化，请刷新后重试")
        if pending or different:
            if pending and not state.get("pending"):
                save_comparison({**state, "pending": True})
            return pending and not plan["rows"]
        fresh = dict(json_sha=plan["json_sha256"], mcp_sha=plan["sha256"], pending=False,
                     structure=comparison_structure(STATE), agreed=plan["agreed"])
        if previous != STATE:
            atomic_write(snapshot, STATE)
        if state.get("agreed") != fresh["agreed"] or not (WORK / "mcp-agreed-v1.json").is_file():
            atomic_write(WORK / "mcp-agreed-v1.json", fresh["agreed"])
        if state != fresh:
            save_comparison(fresh)
        return False

    def _remember_mcp(self, agreed, *, replace=False):
        path = WORK / "mcp-agreed-v1.json"
        state = comparison_state()
        previous = {} if replace else load_spec(path) if path.exists() else state.get("agreed", {})
        current = {**previous, **agreed}
        atomic_write(path, current)
        save_comparison({**state, "agreed": current})

    def sync_from_mcp(self, body):
        global STATE, REVISION, _SPEC_STAMP
        bulk = "sections" in body
        source = mcp_source(paired_only=bulk)
        if source is None:
            raise ValueError("没有可同步的 MCP")
        sections = body.get("sections")
        if bulk and (not isinstance(sections, list) or not sections or
                     any(section not in ("windows", "variables") for section in sections)):
            raise ValueError("请选择用户窗口或实时数据库")
        plan, export, agreed = self._mcp_plan(source, bulk=bulk)
        if body.get("token") != plan["token"]:
            raise ValueError("工程 JSON 或 MCP 已变化，请刷新差异")
        available = {r["id"]: r for r in plan["rows"] if r["can_import"]}
        if bulk:
            ids = {key for key, row in available.items() if
                   ("variables" if row["path"][0] == "variable" else "windows") in sections}
            if "items" in body:
                if not isinstance(body["items"], list) or not all(isinstance(item, str) for item in body["items"]):
                    raise ValueError("无效的同步项目")
                requested = set(body["items"])
                if not requested <= ids:
                    raise ValueError("工程差异已变化，请重新核对")
                ids = requested
        else:
            ids = set(body.get("items") or [])
        if not ids or not ids <= available.keys():
            raise ValueError("请选择可以同步到 JSON 的项目")
        rows = [r for r in plan["rows"] if r["id"] in ids]
        new = MCP_SYNC.apply_to_json(STATE, rows, bulk=bulk)
        for window in new["windows"]:
            prune_editor_groups(window)
            if bulk and "windows" in sections and window.get("_nativeGroupSplits"):
                names = {control["name"] for control in window["controls"]}
                kept = [split for split in window["_nativeGroupSplits"]
                        if split["group"] not in names and any(child["name"] in names for child in split["children"])]
                if kept:
                    window["_nativeGroupSplits"] = kept
                else:
                    window.pop("_nativeGroupSplits")
        _fixed_text_policy(new)
        after = self.validate_spec(new)
        before = self.validate_spec()
        new_missing = {x["name"] for x in after["missing_vars"]} - {x["name"] for x in before["missing_vars"]}
        if bulk:
            new_missing |= MCP_SYNC.variable_dependencies(new) - MCP_SYNC.variable_dependencies(STATE)
        if new_missing:
            raise ValueError("所选同步会导致变量引用缺失：" + "、".join(sorted(new_missing)) +
                             ("。请核对依赖，或同时选择用户窗口和实时数据库。" if bulk else ""))
        if bulk:
            new_errors = set(after["errors"]) - set(before["errors"])
            if new_errors:
                raise ValueError("同步后的工程检查未通过：" + "；".join(sorted(new_errors)[:4]))
        check = MCP_SYNC.scan(dict(new, _var_renames=VAR_RENAMES), source, export, agreed)
        if MCP_SYNC.fingerprint(source) != plan["sha256"] or MCP_SYNC.fingerprint(SPEC) != plan["json_sha256"]:
            raise ValueError("工程 JSON 或 MCP 已变化，请刷新差异")
        previous_renames = VAR_RENAMES.copy()
        save_editor_change(new, previous_renames=previous_renames)
        if bulk and "variables" in sections:
            for row in rows:
                if row["path"][0] == "variable" and row["path"][-1] == "variable":
                    VAR_RENAMES.pop(row["path"][1], None)
        result = {"ok": True, "revision": REVISION, "count": len(rows)}
        try:
            self._remember_mcp(check["agreed"])
            # Re-read all sections, even when the user selected only a subset.
            remaining, _, _ = self._mcp_plan(source, bulk=True)
            if remaining["sha256"] != plan["sha256"]:
                raise ValueError("同步后 MCP 已变化，请重新核对")
            self._reconcile_pair(source, remaining, diff_spec_mcp(STATE, source))
        except (OSError, ValueError, RuntimeError) as error:
            result["warning"] = "JSON 已同步，保存比较基线失败：" + str(error)
        return result

    def _export_failed(self, stage, error):
        self._export_diagnostic = f"{stage}: {type(error).__name__}: {error}"
        result = export_feedback.from_exception(stage, error)
        EXPORT_PROGRESS.update(active=False, stage=stage, msg=result["error"], failed=True)
        return result

    def export_mcp(self, mode=None, confirmed=False, deliver_override=None, sync=None):
        deliver = Path(deliver_override or CFG.get("deliver") or (WORK / "exported.mcp")).resolve()
        handles = []
        EXPORT_JOB.begin(getattr(self, "_job_id", None), CFG.get("open_id"))
        try:
            slots.check_root(deliver)
            if SPEC and deliver != SPEC.with_suffix(".mcp"):
                if deliver.suffix.lower() != ".mcp":
                    return export_feedback.failure("check", "目标文件须为 MCP。", "请选择 MCP 文件。")
                slots.claim(deliver.with_suffix(".json"), handles)
            return self._export_locked(mode, confirmed, deliver_override, sync)
        except ValueError as exc:
            return export_feedback.failure("check", str(exc), "请核对工程和目标文件。")
        finally:
            EXPORT_JOB.finish()
            slots.release(handles)

    def _export_locked(self, mode, confirmed, deliver_override, sync):
        global STATE, REVISION, _SPEC_STAMP
        source = mcp_source()
        mode = mode or ("fast" if source else "full")
        if mode not in ("fast", "full"):
            return export_feedback.failure("check", "未选择导出方式。", "选择增量更新或完整重建。")
        if mode == "fast" and source is None:
            return export_feedback.failure("check", "没有可用的基础 MCP。", "请选择完整重建。", need_mode="full")
        if mode == "full" and not confirmed:
            return export_feedback.failure("check", "完整重建需要确认。", "核对拟删除的内容后再确认。", need_confirm=True)

        checked = self.validate_spec()
        issues = checked["errors"] + [f'{item["window"]} / {item["control"]}：缺少变量 {item["name"]}'
                                     for item in checked["missing_vars"]]
        if issues:
            return export_feedback.failure("check", "工程检查未通过。", "修正下列问题后重新导出。", issues=issues[:20])
        deliver = Path(deliver_override or CFG.get("deliver") or (WORK / "exported.mcp")).resolve()
        current_project = deliver == Path(CFG.get("deliver") or (WORK / "exported.mcp")).resolve()
        target_sha = MCP_SYNC.fingerprint(deliver)
        json_sha = MCP_SYNC.fingerprint(SPEC)
        source_sha = MCP_SYNC.fingerprint(source) if source else None
        self._export_context = {
            "revision": REVISION, "json_path": str(SPEC), "json_sha256": json_sha,
            "source_mcp": str(source) if source else None, "source_sha256": source_sha,
            "export_target": str(deliver), "target_sha256": target_sha,
        }
        if current_project and sync is not None:
            if sync.get("target_sha256") != target_sha:
                return export_feedback.failure("diff", "目标 MCP 已变化。", "重新打开导出预览。")
            if mode == "full" and sync.get("preview_token") != export_snapshot(deliver, source):
                return export_feedback.failure("diff", "工程或导出预览已变化。", "重新核对后再确认完整重建。")
        out = WORK / f"export_{time.time_ns()}"
        out.mkdir(parents=True)
        staged = out / "deliver.mcp"
        spec_path = out / "source.json"
        atomic_write(spec_path, dict(STATE, **({"_var_renames": VAR_RENAMES} if VAR_RENAMES else {})))
        agreed = {}
        try:
            stage = "diff"
            _export_progress(stage, "正在核对 MCP…", 20)
            if mode == "fast":
                plan, export, agreed = self._mcp_plan(source)
                EXPORT_JOB.check()
                choices = (sync or {}).get("items") or []
                if sync is not None and sync.get("token") != plan["token"]:
                    raise ValueError("工程 JSON 或 MCP 已变化，请刷新差异")
                if (plan["deletions"] or plan["replacements"]) and (not confirmed or sync is None):
                    EXPORT_PROGRESS.update(active=False)
                    return export_feedback.failure(stage, "本次增量会删除多余构件或重建同名异型构件。",
                                                   "核对删除清单后再确认。", need_confirm=True)
                MCP_SYNC.choose(plan, set(choices))
                stage = "spec"
                _export_progress(stage, "正在准备变更…", 35)
                options = out / "sync.json"
                atomic_write(options, dict(sha256=plan["sha256"], target_sha256=None,
                                           choices=choices, agreed=agreed))
                cmd = [str(CONV_DIR / "convert_incremental.py"), "--spec", str(spec_path),
                       "--mcp", str(source), "--export", str(export), "--out", str(out / "work"),
                       "--deliver", str(staged), "--plan", str(options)]
                base = Path(CFG["baseline_spec"])
                if base.exists():
                    cmd += ["--baseline", str(base)]
                label = "增量更新"
            else:
                stage = "spec"
                _export_progress(stage, "正在准备重建…", 35)
                cmd = [str(CONV_DIR / "convert_create.py"), "--spec", str(spec_path),
                       "--out", str(out / "work"), "--deliver", str(staged)]
                original = self._baseline_full_spec() if source else None
                if original:
                    cmd += ["--baseline-spec", str(original)]
                label = "完整重建"
            if CFG.get("assets"):
                cmd += ["--assets", CFG["assets"]]
            stage = "write"
            _export_progress(stage, "正在生成 MCP…", 45)
            process = EXPORT_JOB.run([sys.executable, "-B", "-X", "utf8", *cmd])
            if process.returncode:
                raise RuntimeError((process.stderr or process.stdout)[-12000:])
            EXPORT_JOB.check()
            stage = "verify"
            _export_progress(stage, "正在回读核验 MCP…", 85)
            report = json.loads(process.stdout[process.stdout.find("{"):])
            export = Path(report["final_export"]) if report.get("final_export") else MCP_SYNC.inspect(staged, out)
            verified_ids = MCP_SYNC.C.index_meta(export)[1]
            paired = copy.deepcopy(STATE)
            for window in paired.get("windows", []):
                window["wid"] = verified_ids[window["name"]]
                window.pop("_nativeGroupSplits", None)
            if groups := report.get("edited_native_groups"):
                from group_split import remember_group_digests
                remember_group_digests(paired, export, groups)
            for window in paired["windows"]:
                for control in window["controls"]:
                    control.pop("_nativeMemberBaseline", None)
                    control.pop("_nativeControlName", None)
            if mode == "full":
                if source:
                    existing = {row["name"] for row in MCP_SYNC.C.read_mcp_variables(source)
                                if not row["name"].startswith("$")}
                    declared = {variable["name"] for variable in STATE.get("variables", [])}
                    removed = sorted(existing - declared)
                    template_only = {row["name"] for row in MCP_SYNC.C.read_mcp_variables(staged)}
                    extra = sorted(template_only.intersection(removed))
                    if extra:
                        trimmed = MCP_SYNC.C.delete_variables_by_name(staged, extra, out, report)
                        if not trimmed:
                            raise ValueError("无法删除完整重建中剩余的 MCP 独有变量")
                        os.replace(trimmed, staged)
                        export = MCP_SYNC.inspect(staged, out)
                        MCP_SYNC.C.verify_control_names(paired, export)
                        if set(removed) & {row["name"] for row in MCP_SYNC.C.read_mcp_variables(staged)}:
                            raise ValueError("完整重建反读发现仍有 MCP 独有变量")
                        report["final_export"] = str(export)
                    report["removed_mcp_only_variables"] = removed
                report["agreed"] = MCP_SYNC.scan(paired, staged, export)["agreed"]
            if source and MCP_SYNC.fingerprint(source) != source_sha:
                raise ValueError("转换期间基础 MCP 已变化，请重新核对")
            if MCP_SYNC.fingerprint(SPEC) != json_sha or _SPEC_STAMP != _spec_stamp():
                raise ValueError("转换期间工程 JSON 已变化，请重新核对")
            if error := source_build_error():
                raise ValueError(error)
            EXPORT_JOB.publish()
            stage = "publish"
            _export_progress(stage, "正在保存目标 MCP…", 95)
            backup_project = SPEC.parent if mode == "full" else None
            source_archive = None
            if backup_project is not None and source != deliver and source_sha is not None:
                source_archive = MCP_SYNC.backup_mcp(source, backup_project, source_sha)
            archive = MCP_SYNC.promote(staged, deliver, target_sha, backup_project=backup_project)
            report["deliver"] = str(deliver)
            if archive or source_archive:
                report["previous_mcp"] = (archive or source_archive)["path"]
                report["mcp_backups"] = [backup for backup in (source_archive, archive) if backup]
            if current_project:
                try:
                    if paired != STATE:
                        atomic_write(SPEC, paired)
                        STATE = paired
                        REVISION += 1
                        _SPEC_STAMP = _spec_stamp()
                    atomic_write(Path(CFG["baseline_spec"]), STATE)
                    self._remember_mcp(report["agreed"], replace=mode == "full")
                    save_comparison({**comparison_state(), "json_sha": MCP_SYNC.fingerprint(SPEC),
                                     "mcp_sha": MCP_SYNC.fingerprint(deliver), "pending": False,
                                     "structure": comparison_structure(STATE)})
                    VAR_RENAMES.clear()
                    CFG["baseline_mcp"] = str(deliver)
                    CFG["baseline_export"] = report.get("final_export", "")
                except OSError as error:
                    report.setdefault("warnings", []).append("MCP 已交付，保存比较基线失败：" + str(error))
            _export_progress("done", "导出完成", 100)
            CFG["last_export"] = str(deliver)
            return {"ok": True, "mode": label, "deliver": str(deliver), "report": report}
        except Cancelled:
            EXPORT_PROGRESS.update(active=False, stage="cancelled", msg="已取消导出", failed=False)
            return {"ok": False, "cancelled": True, "error": "已取消"}
        except Exception as error:
            return self._export_failed(stage, error)




PROJECTS_FILE = (RUNTIME or BASE) / "projects.json"   # 最近项目记忆（{last, list}）
DEFAULT_PORT = 8888


def load_projects():
    try:
        return json.loads(PROJECTS_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"last": "", "list": []}


def save_projects(d):
    atomic_write(PROJECTS_FILE, d)


def check_new_project_vars(spec):
    """Compare new JSON variables to the native seed before any database is created."""
    sys.path.insert(0, str(SKILL_ROOT / "assets/native-cli/scripts"))
    import mcgs_file
    import native_tool

    names = [v["name"] for v in spec.get("variables", []) if v.get("name")]
    row = mcgs_file.table_row(mcgs_file.template_data(), "ObjData")
    raw = mcgs_file.nf.binary(row["lbContext"])
    native = [v["name"] for v in native_tool.pro_format().variables(native_tool.unwrapped(raw))]
    return {
        "ok": set(names) == set(native) and len(names) == len(set(names)),
        "source": "template", "json": names, "mcp": native,
        "only_json": sorted(set(names) - set(native)),
        "only_mcp": sorted(set(native) - set(names)),
        "builtin_all": all(n in names for n in BUILTIN_VAR_NAMES),
        "error": "",
    }


def uses_spec_name(document):
    metadata = document.get("_meta") if isinstance(document, dict) else None
    return isinstance(metadata, dict) and metadata.get("projectNameFromFile") is True


def named_specs(project_dir):
    for path in project_dir.glob("*.json"):
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if uses_spec_name(document):
            yield path


def import_project_mcp(source, spec_path, *, replace_token=None):
    from project_resolution import read_resolution
    from spec2_to_source import convert
    from sync_properties import startup_window

    if error := source_build_error():
        raise ValueError(error)
    sha = MCP_SYNC.fingerprint(source)
    MCP_SYNC.backup_mcp(source, source.parent, sha)
    work = project_runtime(source.parent, spec_path) / "work"
    work.mkdir(parents=True, exist_ok=True)
    export = MCP_SYNC.inspect(source, work)
    inspected_sha, windows, index = MCP_SYNC.C.index_meta(export)
    if inspected_sha != sha:
        raise ValueError("备份后 MCP 已变化，请重新选择导入文件")
    with tempfile.TemporaryDirectory(prefix=".mcgs-import-", dir=source.parent) as folder:
        stage = Path(folder)
        parsed = stage / "fields.json"
        result = subprocess.run([sys.executable, "-B", "-X", "utf8",
                                 str(SKILL_ROOT / "scripts" / "pipeline" / "ctrl_fields.py"),
                                 "--export", str(export), "--out", str(parsed)],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=180,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise ValueError("无法读取 MCP 窗口：" + (result.stderr or result.stdout)[-1000:])
        fields = json.loads(parsed.read_text(encoding="utf-8"))
        spec, notes = convert(fields, export, stage / "assets")
        native_count = next((table["rows"] for table in index.get("tables", [])
                             if table["table"] == "WndUser"), None)
        if (native_count != len(windows) or len(spec["windows"]) != native_count
                or {window["name"] for window in spec["windows"]} != set(windows)):
            raise ValueError("MCP 窗口清单无法完整识别，未生成工程 JSON")
        native_variables = MCP_SYNC.C.read_mcp_variables(source)
        imported_variables = {v["name"] for v in spec["variables"]}
        if not set(MCP_SYNC.variable_native(native_variables)) <= imported_variables:
            raise ValueError("MCP 实时数据库未能完整读取，未生成工程 JSON")
        width, height, *_ = read_resolution(export)
        resolution = [width, height]
        spec["project"].update(name=source.stem, resolution=resolution)
        spec["project"]["nativeProject"]["resolution"] = resolution
        if start := startup_window(export, index, windows, notes=notes):
            spec["project"]["startWindow"] = start
        spec["_meta"]["projectNameFromFile"] = True
        assets = (source.parent / "素材" / "user").resolve()
        if not assets.is_relative_to(source.parent):
            raise ValueError("工程素材目录必须位于选中的 MCP 所在目录内")
        images = sorted((stage / "assets" / "_baseline").glob("*.png"))
        additions = []
        renamed_images = {}
        for image in images:
            target = assets / image.name
            if target.exists():
                if target.is_file() and target.read_bytes() == image.read_bytes():
                    continue
                # Reimport can encounter old assets with the same native control name.
                # Preserve the old file and point the new JSON at distinct content.
                stem = image.stem[:138]
                digest = MCP_SYNC.fingerprint(image)
                target = assets / f"{stem}_{digest[:16]}.png"
                renamed_images[image.name] = target.name
                if target.exists() and (not target.is_file() or MCP_SYNC.fingerprint(target) != digest):
                    raise ValueError(f"项目素材已存在且内容不同：{target.name}")
            if not target.exists():
                additions.append((image, target))

        def remap_images(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key == "image":
                        if isinstance(item, str):
                            value[key] = renamed_images.get(item, item)
                        elif isinstance(item, list):
                            value[key] = [renamed_images.get(name, name) if isinstance(name, str) else name for name in item]
                    elif key == "comboImages" and isinstance(item, dict):
                        value[key] = {side: renamed_images.get(name, name) for side, name in item.items()}
                    else:
                        remap_images(item)
            elif isinstance(value, list):
                for item in value:
                    remap_images(item)

        if renamed_images:
            remap_images(spec["windows"])
        staged_json = stage / "project.json"
        atomic_write(staged_json, spec)
        load_spec(staged_json)
        agreed = MCP_SYNC.scan(spec, source, export, bulk=True)["agreed"]
        if MCP_SYNC.fingerprint(source) != sha:
            raise ValueError("反读期间 MCP 已变化，请重新打开")
        project_undo_history(spec_path).mkdir(parents=True, exist_ok=True)

        written = []
        try:
            if additions:
                assets.mkdir(parents=True, exist_ok=True)
            for image, target in additions:
                with target.open("xb") as stream:
                    written.append(target)
                    stream.write(image.read_bytes())
            if MCP_SYNC.fingerprint(source) != sha:
                raise ValueError("导入期间 MCP 已变化，请重新选择导入文件")
            if replace_token:
                if mcp_import_snapshot(source, spec_path) != replace_token:
                    raise ValueError("工程 JSON 或 MCP 已变化，请重新选择导入文件")
                os.replace(staged_json, spec_path)
            elif os.name == "nt":
                staged_json.rename(spec_path)
            else:
                os.link(staged_json, spec_path)
        except (OSError, ValueError):
            for target in written:
                target.unlink(missing_ok=True)
            raise
    return notes, {"mcp_sha": sha, "agreed": agreed, "structure": comparison_structure(spec)}


def open_mcp_selection(source, *, choice=None, token=None):
    source = source.resolve()
    if source.suffix.lower() != ".mcp" or not source.is_file():
        return {"ok": False, "error": "请选择存在的 MCP 工程文件"}
    spec = source.with_suffix(".json")
    if choice is None and spec.is_file():
        return {"ok": True, "confirm_mcp_import": True, "path": str(source), "existing": str(spec),
                "import_token": mcp_import_snapshot(source, spec)}
    if choice is not None and (not spec.is_file() or token != mcp_import_snapshot(source, spec)):
        return {"ok": False, "error": "工程 JSON 或 MCP 已变化，请重新选择导入文件"}
    return open_project(source, create=False, replace_token=token if choice == "replace" else None)


def open_project(project_dir, spec_override=None, create=True, **options):
    if slots.PORT and SPEC is not None:
        reason = ("工程已打开，禁止重复打开" if slots.same_project(spec_override or project_dir, SPEC)
                  else "当前端口已有工程，请先关闭或使用另一空闲端口")
        return {"ok": False, "error": reason}
    try:
        slots.check_root(spec_override or project_dir)
        return _load_project(project_dir, spec_override, create, **options)
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if SPEC is None:
            slots.release()


def _load_project(project_dir: Path, spec_override: Path | None = None, create: bool = True,
                 *, name_for_create: str | None = None, resolution=(800, 480), replace_token=None):
    """Load a project from a directory or an explicit JSON or MCP path."""
    global SPEC, STATE, REVISION, CFG, HISTORY, WORK, _SPEC_STAMP, LAST_EDIT_GROUP
    project_dir = Path(project_dir).resolve()
    native_source = None
    import_notes = None
    if spec_override is None and project_dir.is_file():
        suffix = project_dir.suffix.lower()
        if suffix == ".json":
            spec_override, project_dir = project_dir, project_dir.parent
        elif suffix == ".mcp":
            native_source = project_dir
            spec_override, project_dir = native_source.with_suffix(".json"), native_source.parent
    if spec_override is not None:
        slots.claim(Path(spec_override))
    previous = None
    if native_source and (replace_token or not spec_override.exists()):
        try:
            if replace_token:
                try:
                    previous = load_spec(spec_override)
                except (ValueError, UnicodeError, OSError):
                    pass
            import_notes, imported_comparison = import_project_mcp(native_source, spec_override, replace_token=replace_token)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            return {"ok": False, "error": f"MCP 导入失败：{error}"}
    if not project_dir.is_dir():
        if not create:
            return {"ok": False, "error": "项目目录不存在: %s" % project_dir}
        try:
            project_dir.mkdir(parents=True, exist_ok=True)   # 新项目：允许直接指定未建目录
        except Exception as e:
            return {"ok": False, "error": "项目目录无法创建: %s（%s）" % (project_dir, e)}
    name = name_for_create or project_dir.name
    if spec_override is not None:
        spec_path = Path(spec_override).resolve()
        if not spec_path.exists():
            return {"ok": False, "error": "工程JSON不存在: %s" % spec_path}
    else:
        spec_path = project_dir / ("%s.json" % name)
        if not spec_path.exists() and name_for_create is None:
            matches = list(named_specs(project_dir))
            if len(matches) > 1:
                return {"ok": False, "error": "目录有多个工程，请选择要打开的工程 JSON"}
            if matches:
                spec_path = matches[0]
        if not spec_path.exists() and name_for_create is None:
            candidates = [p for p in project_dir.iterdir() if p.is_file() and p.suffix.lower() == ".mcp"]
            if len(candidates) == 1:
                return _load_project(candidates[0], create=False)
            if len(candidates) > 1:
                return {"ok": False, "error": "目录有多个 MCP，请明确选择要导入的文件"}
        slots.claim(spec_path)
        if not spec_path.exists():
            if create:
                # 新项目：给一份**完整骨架**工程JSON（2026-11-25 修复）
                # 之前只写 windows+variables，缺 schema/project 与窗口的 type/bg/public，
                # 导致公共窗口标记无从存在、分辨率只能靠窗口尺寸兜底、工程JSON结构校验过不了。
                # 2026-11-27：MCGS 新建程序自带 4 个系统内建数据对象（骨架 MCP 的
                # System.ObjData 实测：InputSTime/InputETime/InputUser1/InputUser2，
                # kind=3 字符串、初值 "0"、注释「系统内建数据对象」）。
                # JSON 骨架用**普通变量**带上，保证与默认骨架 MCP 初始状态一致；
                # 不给它们打任何特殊标记（既有配置约束：新建时只核对一次，后续人工改动
                # 按现有逻辑正常处理）。导出时 build_variables_spec 照常生成
                # add_variable，native 的 add_variable 对已存在的名字会 skipped
                # (already_exists)，不会重复创建。
                metadata = {"generatedBy": "mcgs-studio", "note": "新建项目骨架"}
                if name_for_create and name_for_create != project_dir.name:
                    metadata["projectNameFromFile"] = True
                atomic_write(spec_path, {
                    "schema": "mcgs-studio/v2",
                    "project": {"name": name, "resolution": list(resolution),
                                "startWindow": "A00_主界面"},
                    "variables": [
                        {"name": n, "type": "字符串", "origin": "ui", "init": "0",
                         "note": "系统内建数据对象"}
                        for n in BUILTIN_VAR_NAMES
                    ],
                    "windows": [{
                        "name": "A00_主界面", "type": "标准窗口",
                        "size": list(resolution), "bg": [192, 192, 192],
                        "public": False, "child": False, "childMode": 1,
                        "refWindow": "", "controls": [],
                    }],
                    "_meta": metadata,
                })
            else:
                return {"ok": False,
                        "error": "目录 %s 下没有 %s（不是已有项目；请用「新建项目」创建）" % (project_dir, spec_path.name)}
    try:
        loaded = load_project_file(spec_path)
    except (ValueError, TypeError, AttributeError) as error:
        return {"ok": False, "error": str(error)}
    # 保留已有工程按目录命名的约定。直接建在所选目录的新工程以 JSON 文件名命名。
    named_file = uses_spec_name(loaded) or native_source is not None
    if named_file:
        name = spec_path.stem
    deliver = spec_path.with_suffix(".mcp")
    runtime = project_runtime(project_dir, spec_path)
    history = project_undo_history(spec_path)
    work = runtime / "work"
    work.mkdir(parents=True, exist_ok=True)

    if SPEC != spec_path:
        VAR_RENAMES.clear()
    SPEC = spec_path
    HISTORY = history
    WORK = work
    STATE = loaded
    REVISION = history_state()["revision"]
    LAST_EDIT_GROUP = None
    _SPEC_STAMP = _spec_stamp()   # 装载基准：之后外部改 JSON 才能被识别并自动重载

    # 快档基线：项目 work 里已有 baseline_spec 就沿用（首次为空 → 全档）
    baseline_spec = work / "baseline_spec.json"
    if import_notes is not None:
        (work / "mcp-agreed-v1.json").unlink(missing_ok=True)
        if previous is not None and previous != loaded:
            STATE = previous
            save_editor_change(loaded, previous_renames=VAR_RENAMES.copy(), externally_saved=True)
        VAR_RENAMES.clear()
        imported_comparison["json_sha"] = MCP_SYNC.fingerprint(SPEC)
        save_comparison(imported_comparison)
        atomic_write(work / "mcp-agreed-v1.json", imported_comparison["agreed"])
    if import_notes is not None or not baseline_spec.exists():
        atomic_write(baseline_spec, STATE)

    # Use the paired project file for normal exports. A different MCP in the
    # same directory is not a replacement for a deleted paired file.
    candidate = native_source or (deliver if deliver.is_file() else None)
    native_index = MCP_SYNC.inspect_path(work, MCP_SYNC.fingerprint(candidate)) if candidate else None
    CFG = {
           "deliver": str(deliver), "baseline_spec": str(baseline_spec),
           "baseline_mcp": (str(candidate) if candidate else ""),
           "baseline_export": (str(native_index) if native_index else ""),
           "assets": str(project_dir / "素材"),
           "project": str(project_dir), "project_name": name, "open_id": str(time.time_ns()),
           "sync": {}, "auto_mcp_pending": True, "opened_json_sha": MCP_SYNC.fingerprint(SPEC)}
    # 记忆最近项目
    try:
        with slots.history_lock():
            pd = load_projects()
            recent = str(spec_path if named_file else project_dir)
            pl = [p for p in pd.get("list", []) if p != recent]
            pl.insert(0, recent)
            save_projects(dict(pd, last=recent, list=pl[:20]))
    except Exception:
        pass
    return {"ok": True, "project": str(project_dir), "name": name,
            "imported_mcp": import_notes is not None, "import_notes": import_notes or [],
            "spec": str(SPEC), "revision": REVISION, "controls":
            sum(len(w.get("controls", [])) for w in STATE.get("windows", [])),
            "has_baseline": bool(CFG.get("baseline_mcp"))}


def _ask_save_path(title, file_filter, extension, *, default_path=None, flags=0):
    """Return the path selected in the Windows Save As dialog, or None on cancel."""
    import ctypes
    from ctypes import wintypes
    with windows_ui.shell_apartment(), windows_ui.raise_dialog(title):
        GetSaveFileNameW = ctypes.windll.comdlg32.GetSaveFileNameW

        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND),
                        ("hInstance", wintypes.HINSTANCE), ("lpstrFilter", wintypes.LPCWSTR),
                        ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD),
                        ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR),
                        ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR),
                        ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
                        ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
                        ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD),
                        ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", wintypes.LPARAM),
                        ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR),
                        ("pvReserved", ctypes.c_void_p), ("dwReserved", wintypes.DWORD),
                        ("FlagsEx", wintypes.DWORD)]
        buf = ctypes.create_unicode_buffer(str(default_path) if default_path else "", 1024)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = windows_ui.foreground_editor_window()
        ofn.lpstrFilter = file_filter
        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
        ofn.nMaxFile = 1024
        ofn.lpstrTitle = title
        ofn.lpstrDefExt = extension
        ofn.Flags = 0x00080000 | flags  # OFN_EXPLORER
        if not GetSaveFileNameW(ctypes.byref(ofn)):
            code = ctypes.windll.comdlg32.CommDlgExtendedError()
            if code:
                raise OSError(f"无法打开 Windows 文件窗口（错误 0x{code:04X}）")
            return None
        return Path(buf.value)


def _ask_save_mcp_path(default_path: Path):
    """弹系统「另存为」对话框选输出 MCP 路径（导出 MCP… 用）。取消返回 None。"""
    path = _ask_save_path("导出 MCP 到…", "MCGS 工程 (*.mcp)\0*.mcp\0所有文件 (*.*)\0*.*\0",
                          "mcp", default_path=default_path, flags=0x00000002)  # OFN_OVERWRITEPROMPT
    return path.resolve().with_suffix(".mcp") if path is not None else None


def diff_spec_mcp(spec: dict, mcp_path: Path) -> dict:
    """结构级对比「JSON 工程JSON ↔ 现有 MCP」（2026-11-23 设计要求）。

    只比 JSON 的能力范围：用户窗口（窗口/控件）与实时数据（变量）。
    MCP 里有、JSON 里没有的东西不报错——那是 JSON 描述不了的功能，默认保留并列出。
    """
    out = {"has_mcp": mcp_path.exists(), "same": False,
           "windows": {"only_json": [], "only_mcp": [], "count_json": 0, "count_mcp": 0},
           "controls": {"only_json": [], "only_mcp": [], "count_json": 0, "count_mcp": 0},
           "variables": {"count_json": 0, "count_mcp": 0, "only_json": [], "only_mcp": []},
           "summary": "", "comparison_ok": False}
    want_wins = {str(w.get("name")): w for w in (spec.get("windows") or []) if w.get("name")}
    out["windows"]["count_json"] = len(want_wins)
    out["variables"]["count_json"] = len(spec.get("variables") or [])
    if not out["has_mcp"]:
        out["summary"] = "项目里还没有 MCP，首次导出请选择完整重建。"
        out["mode_hint"] = "full_only"
        return out

    _st = SKILL_ROOT / "scripts"
    sys.path.insert(0, str(CONV_DIR))
    sys.path.insert(0, str(_st))
    sys.path.insert(0, str(_st / "native"))
    try:
        import mcgs_native_zip as NZ
        from mcs_window_archive import WindowArchive
        import pyodbc
    except Exception as e:
        out["summary"] = "无法加载 native 解析器：%s" % e
        return out

    have = {}
    native_types = {}
    from default_control_params import controls as native_control_defaults
    types_by_id = {int(item["key"], 16): item["name"] for item in native_control_defaults() if ":" not in item["key"]}
    try:
        cn = pyodbc.connect("DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=%s;"
                            % str(mcp_path), autocommit=True)
        cur = cn.cursor()
        cur.execute("SELECT iID,strName,lbObjects FROM WndUser ORDER BY iID")
        rows = cur.fetchall()
        cn.close()
    except Exception as e:
        out["summary"] = "MCP 无法打开：%s" % e
        return out

    for _rid, nm, blob in rows:
        nm = str(nm)
        raw = bytes(blob or b"")
        try:
            u = NZ.unpack(raw)
            plain = u[0] if isinstance(u, tuple) else u
        except Exception:
            plain = raw
        try:
            wa = WindowArchive.parse(plain)
        except Exception:
            have[nm] = None
            continue
        names = []
        kinds = native_types.setdefault(nm, {})
        for c in wa.controls:
            try:
                from 原生界面样式 import CommonEnvelope
                name = CommonEnvelope.parse(c).name.value
                names.append(name)
                if c.type_id == 0x503d:
                    from mcs_plugin_controls import PluginControl
                    try:
                        plugin = PluginControl.parse(c)
                        kinds[name] = plugin.path.partition("#")[2].split("[", 1)[0] if plugin.kind else "外挂构件"
                    except (ValueError, UnicodeError):
                        kinds[name] = "外挂构件"
                else:
                    kinds[name] = types_by_id.get(c.type_id, f"原生类型 0x{c.type_id:04X}")
            except Exception:
                names.append(None)
        have[nm] = names

    out["windows"]["count_mcp"] = len(have)
    out["windows"]["only_json"] = sorted(set(want_wins) - set(have))
    out["windows"]["only_mcp"] = sorted(set(have) - set(want_wins))

    for wn, w in want_wins.items():
        want_ctls = {str(c.get("name")) for c in (w.get("controls") or []) if c.get("name")}
        out["controls"]["count_json"] += len(want_ctls)
        if wn not in have:
            out["controls"]["only_json"] += [{"window": wn, "control": n} for n in sorted(want_ctls)]
            continue
        got = set(x for x in (have.get(wn) or []) if x)
        out["controls"]["only_json"] += [{"window": wn, "control": n} for n in sorted(want_ctls - got)]
        out["controls"]["only_mcp"] += [{"window": wn, "control": n} for n in sorted(got - want_ctls)]
    for wn in out["windows"]["only_mcp"]:
        out["controls"]["only_mcp"] += [{"window": wn, "control": n} for n in (have.get(wn) or [])]
    out["controls"]["count_mcp"] = sum(len([x for x in (v or []) if x]) for v in have.values())
    out["controls"]["types"] = {"mcp": native_types, "json": {
        name: {c["name"]: c["kind"] for c in w.get("controls", []) if c.get("name") and c.get("kind")}
        for name, w in want_wins.items()}}

    # 变量：读 MCP 的 System.ObjData
    try:
        import native_tool as _nt
        cn = pyodbc.connect("DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=%s;"
                            % str(mcp_path), autocommit=True)
        cur = cn.cursor()
        cur.execute("SELECT lbContext FROM System WHERE strName='ObjData'")
        r = cur.fetchone()
        cn.close()
        if not r:
            raise ValueError("MCP 缺少变量数据")
        if r:
            pf = _nt.pro_format()
            plain = _nt.unwrapped(bytes(r[0]))
            names = {v["name"] for v in pf.variables(plain)}
            out["variables"]["count_mcp"] = len(names)
            want_v = {str(v.get("name")) for v in (spec.get("variables") or []) if v.get("name")}
            out["variables"]["only_json"] = sorted(want_v - names)
            out["variables"]["only_mcp"] = sorted(names - want_v)
    except Exception as e:
        out["variables"]["error"] = str(e)[:120]
        out["summary"] = "无法读取 MCP 变量：" + out["variables"]["error"]
        return out

    same = (not out["windows"]["only_json"] and not out["windows"]["only_mcp"]
            and not out["controls"]["only_json"] and not out["controls"]["only_mcp"])
    out["comparison_ok"] = True
    out["same"] = same
    out["mode_hint"] = "fast_ok" if same else "diff"
    if same:
        out["summary"] = ("一致：窗口 %d、构件 %d、变量 JSON %d / MCP %d"
                          % (out["windows"]["count_json"], out["controls"]["count_json"],
                             out["variables"]["count_json"], out["variables"]["count_mcp"]))
    else:
        parts = []
        if out["windows"]["only_json"]:
            parts.append("JSON 多出窗口 %d 个" % len(out["windows"]["only_json"]))
        if out["windows"]["only_mcp"]:
            parts.append("MCP 多出窗口 %d 个" % len(out["windows"]["only_mcp"]))
        if out["controls"]["only_json"]:
            parts.append("JSON 多出构件 %d 个" % len(out["controls"]["only_json"]))
        if out["controls"]["only_mcp"]:
            parts.append("MCP 多出构件 %d 个" % len(out["controls"]["only_mcp"]))
        if not parts:
            parts.append("结构一致，仅字段有差异")
        out["summary"] = "；".join(parts)
    return out


def main():
    global SPEC, STATE, REVISION, CFG, HISTORY, WORK, _SPEC_STAMP
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default="", help="项目目录或工程 JSON 路径")
    ap.add_argument("--json", default="", help="显式工程JSON文件名或路径（项目目录下工程JSON名≠目录名时用）")
    ap.add_argument("--spec", default="", help="（兼容旧参数）显式工程JSON路径——与 --project 二选一")
    ap.add_argument("--deliver", default="")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--assets", default="", help="图片素材目录（工程JSON image 文件名在此目录下）")
    # 快档模式（基于成品 MCP）
    ap.add_argument("--baseline-mcp", default="", help="既有成品 MCP；配了则走快档 edit")
    ap.add_argument("--baseline-export", default="", help="成品 MCP 的离线导出目录")
    args = ap.parse_args()
    slots.PORT = args.port
    if args.project:
        _proj = Path(args.project)
        _spec_override = None
        if getattr(args, "json", ""):
            _j = Path(args.json)
            _spec_override = _j if _j.is_absolute() else (_proj / _j.name if (_proj / _j.name).exists() else _j)
        info = open_project(_proj, spec_override=_spec_override)
        if not info.get("ok"):
            print("项目装载失败: " + info.get("error", ""), file=sys.stderr)
            sys.exit(2)
        # 骨架缺省已在 open_project 里固化；deliver/assets 若显式传入则覆盖
        if args.deliver:
            CFG["deliver"] = args.deliver
        if args.assets:
            CFG["assets"] = args.assets
        SPEC = Path(info["spec"]); STATE = load_project_file(SPEC); REVISION = info["revision"]
        _SPEC_STAMP = _spec_stamp()
    elif args.spec:
        # 兼容旧 --spec 参数
        SPEC = Path(args.spec).resolve()
        slots.claim(SPEC)
        STATE = load_project_file(SPEC)
        runtime = project_runtime(SPEC.parent, SPEC)
        HISTORY = project_undo_history(SPEC)
        WORK = runtime / "work"
        _SPEC_STAMP = _spec_stamp()
        if not args.deliver:
            args.deliver = str(WORK / "exported.mcp")
        WORK.mkdir(parents=True, exist_ok=True)
        baseline_spec = WORK / "baseline_spec.json"
        if not baseline_spec.exists():
            atomic_write(baseline_spec, STATE)
        CFG = {"open_id": str(time.time_ns()),
               "deliver": args.deliver, "baseline_spec": str(baseline_spec),
               "baseline_mcp": args.baseline_mcp, "baseline_export": args.baseline_export,
               "assets": args.assets}
        if not (CFG.get("assets") or "").strip():
            CFG["assets"] = str(SPEC.parent / "素材")
        REVISION = history_state()["revision"]
    else:
        # 2026-11-24 设计要求：打开载体是空的——无 --project/--spec 时空载启动，
        # 前端显示「新建项目 / 打开项目」欢迎页，人工选择后再装载。
        CFG = {
               "deliver": "", "baseline_spec": "", "baseline_mcp": "", "baseline_export": "",
               "assets": "", "project": "", "project_name": "", "sync": {}}
    # 每个监听端口由一个编辑器独占。8888 是默认入口。
    # Windows 下默认 SO_REUSEADDR 允许两个进程绑同一端口，必须关掉以独占端口。
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        print(f"端口 {args.port} 已被占用（{e}）。请检查对应工作入口的编辑器服务。",
              file=sys.stderr)
        sys.exit(3)
    if SPEC is None:
        mode = "空载体（未打开项目，人工新建/打开）"
    else:
        mode = "增量导出(基于现有MCP)" if CFG.get("baseline_mcp") else "全新导出"
    print(f"mcgs-studio editor [{mode}]: http://127.0.0.1:{args.port}/  "
          f"project={CFG.get('project_name') or ''} spec={SPEC} rev={REVISION}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
