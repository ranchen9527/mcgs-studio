# -*- coding: utf-8 -*-
"""Resolve paths from the package and explicit project configuration.

The current layout uses <project>.json, <project>.mcp and 素材/.
Legacy workspace configuration remains an explicit compatibility input.
MCGS_STUDIO/MCGS_PROJECT and explicit adapter overrides are optional.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

SKILL_ROOT = Path(os.environ.get("MCGS_STUDIO") or Path(__file__).resolve().parent.parent)
EDITOR_DIR = SKILL_ROOT / "editor"
SCRIPTS_DIR = SKILL_ROOT / "scripts"
SYS_LIB = SKILL_ROOT / "assets" / "system-library"



def find_offline_skill() -> Path:
    """Use the bundled adapter unless an explicit valid override is provided."""
    env = os.environ.get("MCGS_OFFLINE_SKILL")
    if env:
        candidate=Path(env).resolve()
        if not (candidate/'scripts').is_dir():raise ValueError('Invalid MCGS_OFFLINE_SKILL directory')
        return candidate
    return SKILL_ROOT


def find_ui_skill() -> Path:
    """定位设计层工具（明细/预览）。发布版内置 scripts/pipeline，因此返回本 skill 根。"""
    env = os.environ.get("MCGS_UI_SKILL")
    if env:
        candidate=Path(env).resolve()
        if not ((candidate/'scripts').is_dir() or (candidate/'tools').is_dir()):raise ValueError('Invalid MCGS_UI_SKILL directory')
        return candidate
    return SKILL_ROOT


def find_project(start: str | Path | None = None) -> Path:
    """定位项目根：显式参数 > MCGS_PROJECT > 从 start/cwd 向上找项目特征文件。"""
    if start:
        return Path(start).resolve()
    env = os.environ.get("MCGS_PROJECT")
    if env:
        return Path(env).resolve()
    cur = Path.cwd().resolve()
    for p in [cur, *cur.parents]:
        if (p / (p.name+'.json')).is_file() or (p / '工作区' / '项目配置.json').is_file():
            return p
        if any(p.glob('真源*.json')) and (p / '03_素材').is_dir():
            return p
    return cur



def load_project_config(project: Path) -> dict:
    """读项目配置（工作区/项目配置.json），不存在返回空字典。"""
    cfg = project / "工作区" / "项目配置.json"
    if not cfg.exists():
        return {}
    try:
        return json.loads(cfg.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def resolve_in_project(project: Path, value: str, default: str = "") -> Path:
    """把配置里的相对路径按项目根解析（已绝对则原样返回）。"""
    v = value or default
    if not v:
        return project
    p = Path(v)
    return p if p.is_absolute() else (project / p)


def project_paths(project: Path, cfg: dict | None = None) -> dict:
    """项目常用路径集合（供 server / converter / 工具共用）。

    配置字段（都可省，省了按约定目录找）：
      spec / assets / deliver / baseline_mcp / baseline_export
    """
    cfg = cfg if cfg is not None else load_project_config(project)
    spec = resolve_in_project(project, cfg.get("spec", ""), project.name + ".json")
    if not spec.exists():
        cands = sorted(project.glob("真源*.json"))
        if cands:
            spec = cands[0]
    assets = resolve_in_project(project, cfg.get("assets", ""), "素材")
    if not cfg.get('assets') and not assets.exists() and (project/'03_素材').is_dir():assets=project/'03_素材' 
    deliver = resolve_in_project(project, cfg.get("deliver", ""), project.name + ".mcp")
    b = cfg.get("baseline") or {}
    if not isinstance(b,dict):raise ValueError('baseline configuration must be an object')
    base_mcp=resolve_in_project(project,b['mcp']) if b.get('mcp') else (deliver if deliver.is_file() else None)
    base_exp=resolve_in_project(project,b['export']) if b.get('export') else None
    return {"spec":spec,"assets":assets,"deliver":deliver,
            "baseline_mcp":base_mcp,"baseline_export":base_exp}



if __name__ == "__main__":
    print("SKILL_ROOT :", SKILL_ROOT)
    try:
        print("offline    :", find_offline_skill())
    except (RuntimeError,ValueError) as e:
        print("offline    : ✗", str(e).splitlines()[0])
    try:
        print("设计层工具 :", find_ui_skill())
    except (RuntimeError,ValueError) as e:
        print("设计层工具 : ✗", str(e).splitlines()[0])
    pr = find_project()
    print("project    :", pr)
    for k, v in project_paths(pr).items():
        print("  %-14s %s%s" % (k, v, "" if v is not None and Path(v).exists() else "  (不存在)"))
