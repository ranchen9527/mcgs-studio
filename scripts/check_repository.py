"""Read-only repository checks; --update-manifest explicitly refreshes file hashes.

No database, vendor software, credentials or device access is required.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

MANIFEST = 'references/package-files.sha256.json'
EXCLUDED_DIRS = {
    '.git', '__pycache__', '.venv', 'local-artifacts', '.pytest_cache', '.mypy_cache',
    '.ruff_cache', 'node_modules', '.cache', 'cache', 'caches', 'tmp', 'temp',
    'history', 'work', '.vscode', '.idea',
}
EXCLUDED_SUFFIXES = {
    '.pyc', '.pyo', '.log', '.tmp', '.ldb', '.laccdb', '.bak', '.old', '.swp', '.swo',
}
RUNTIME_FILES = {'editor/projects.json'}
TEXT_SUFFIXES = {'.md', '.py', '.ps1', '.js', '.html', '.css', '.txt', '.json',
                 '.cmd', '.bat', '.vbs', '.cjs'}
LOCAL_WINDOWS_PATH = re.compile(
    r'(?i)(?<![\w/])[a-z]:[\\/]+'
    r'(?!(?:Windows|Program Files(?: \(x86\))?)[\\/]+)[^\\/\s"\'<>]'
)


def public_name(value: str) -> str:
    return normalize('NFKC', unquote(value)).casefold()


PUBLIC_ASSET_FILES = frozenset({
    'assets/defaults/component_defaults.json',
    'assets/defaults/control_defaults.json',
    'assets/defaults/editor_defaults.json',
    'assets/defaults/system-variables.json',
    'assets/defaults/templates336/templates.json',
    'assets/defaults/templates336/位图.bin',
    'assets/defaults/templates336/动画按钮.bin',
    'assets/defaults/templates336/动画显示.bin',
    'assets/defaults/templates336/历史曲线.bin',
    'assets/defaults/templates336/圆角矩形.bin',
    'assets/defaults/templates336/存盘浏览.bin',
    'assets/defaults/templates336/实时曲线.bin',
    'assets/defaults/templates336/报警条.bin',
    'assets/defaults/templates336/报警浏览.bin',
    'assets/defaults/templates336/标准按钮.bin',
    'assets/defaults/templates336/标签.bin',
    'assets/defaults/templates336/椭圆.bin',
    'assets/defaults/templates336/百分比填充.bin',
    'assets/defaults/templates336/直线.bin',
    'assets/defaults/templates336/矩形.bin',
    'assets/defaults/templates336/组合框.bin',
    'assets/defaults/templates336/输入框.bin',
    'assets/defaults/templates336/配方.bin',
    'assets/defaults/window_records_336.json',
    'assets/native-cli/examples/create.json',
    'assets/native-cli/references/acceptance.md',
    'assets/native-cli/references/editing.md',
    'assets/native-cli/references/runtime.md',
    'assets/native-cli/requirements.txt',
    'assets/native-cli/run.cmd',
    'assets/native-cli/scripts/database.ps1',
    'assets/native-cli/scripts/mcgs_file.py',
    'assets/native-cli/scripts/native_format.py',
    'assets/native-cli/setup.ps1',
    'assets/skeletons/linguist_336.bin',
    'assets/skeletons/project_schema_336.json',
    'assets/skeletons/project_seed_336.json',
    'assets/system-library/README.md',
    'assets/system-library/_default/位图_新建默认图片.png',
    'assets/system-library/_default/位图_默认图片.png',
    'assets/system-library/_default/动画按钮_默认图片.png',
    'assets/system-library/_default/动画按钮_默认图片_1.png',
    'assets/system-library/_default/动画显示_默认图片.png',
    'assets/system-library/_default/动画显示_默认图片_1.png',
    'assets/system-library/_default/标准按钮_默认图片.png',
    'assets/system-library/_default/组合框_下拉框_默认.png',
    'assets/system-library/_default/组合框_显示栏_默认.png',
    'assets/system-library/buttons/.gitkeep',
    'assets/system-library/frames/.gitkeep',
    'assets/system-library/icons/.gitkeep',
    'assets/system-library/manifest.json',
})

# Search for complete path components in opaque bytes, where a random drive
# prefix followed by one punctuation character is common in compressed images.
BINARY_WINDOWS_PATH = re.compile(
    r'''(?i)(?<![\w/])[a-z]:[\\/]+(?:[^\\/:*?"<>|\x00-\x1f\uFFFD]+[\\/])+[^\\/:*?"<>|\x00-\x1f\uFFFD]{2,}'''
)
ENCODED_FIELDS = frozenset({"binary", "hex", "payload", "before", "after"})
SECRET_PATTERN = re.compile(
    r"(?i)(?:github_pat_[a-z0-9_]{25,}|gh[pousr]_[a-z0-9]{20,}|AKIA[A-Z0-9]{16}"
    r"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)"
)


def allowed_payload(rel: str, suffix: str) -> bool:
    if rel in {"SKILL.md", "README.md", "CHANGELOG.md", ".gitignore", ".gitattributes", "LICENSE", "VERSION.txt", "run.ps1"}:
        return True
    if rel.startswith("assets/"):
        return rel in PUBLIC_ASSET_FILES
    if rel == "editor/static/douyin_avatar.png":
        return True
    if suffix == ".json":
        return rel == MANIFEST
    if suffix in {".mcp", ".mdb", ".accdb"}:
        return False
    return rel.split("/")[0] in {"editor", "scripts", "references"} and suffix in TEXT_SUFFIXES


def embedded_payloads(value, field=""):
    """Decode common JSON representations so privacy checks examine the bytes."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from embedded_payloads(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from embedded_payloads(child, field)
    elif isinstance(value, str) and field.casefold() in ENCODED_FIELDS and value:
        if field.casefold() == "binary":
            try:
                yield base64.b64decode(value, validate=True)
            except (ValueError, binascii.Error):
                return
        elif len(value) >= 16 and len(value) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", value):
            yield bytes.fromhex(value)


def contains_private_data(raw, binary_names):
    sample = raw.lower()
    if any(name.lower() in sample for name in binary_names):
        return True
    for character_set, offsets in (("utf-8", (0,)), ("gb18030", (0,)), ("utf-16-le", (0, 1))):
        for offset in offsets:
            text = raw[offset:].decode(character_set, errors="replace")
            if BINARY_WINDOWS_PATH.search(text) or SECRET_PATTERN.search(text):
                return True
    return False


def package_files(root: Path) -> list[Path]:
    files = []
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d.casefold() not in EXCLUDED_DIRS)
        for name in names:
            path = Path(current) / name
            rel = path.relative_to(root).as_posix()
            if (rel in RUNTIME_FILES or path.name.casefold() in {'.git', 'thumbs.db', 'desktop.ini', '.ds_store'}
                    or path.suffix.lower() in EXCLUDED_SUFFIXES or path.name.endswith('~')):
                continue
            if path.is_symlink():
                raise ValueError(f'Symlink is not a packaged file: {rel}')
            if rel != MANIFEST:
                files.append(path)
    return sorted(files, key=lambda p: p.relative_to(root).as_posix().casefold())


def file_manifest(root: Path, paths: list[Path]) -> dict:
    rows = []
    seen = set()
    for path in paths:
        rel = path.relative_to(root).as_posix()
        if rel.casefold() in seen:
            raise ValueError(f'Case-insensitive duplicate path: {rel}')
        seen.add(rel.casefold())
        raw = path.read_bytes()
        rows.append({'file': rel, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
    return {'schema': 1, 'self_excluded': True, 'file_count': len(rows), 'runtime_excluded': sorted(RUNTIME_FILES),
            'descriptor_sha256': descriptor_sha(rows), 'files': rows}


def descriptor_sha(rows):
    descriptor = ''.join(f"{r['file']}\0{r['sha256']}\n" for r in rows)
    return hashlib.sha256(descriptor.encode("utf-8")).hexdigest()


def runtime_file(relative):
    return relative == "run.ps1" or (
        relative.startswith(("editor/", "scripts/", "assets/"))
        and not relative.startswith(("editor/static/", "scripts/tests/"))
        and not relative.lower().endswith(".md"))


def editor_runtime_build(root: Path, paths: list[Path] | None = None) -> str:
    """Recheck live runtime files independently of any stored manifest."""
    paths = package_files(root) if paths is None else paths
    return file_manifest(root, [p for p in paths if runtime_file(p.relative_to(root).as_posix())])["descriptor_sha256"]


def session_builds(root: Path):
    """Derive both launch digests from the same fresh read of each file."""
    manifest = file_manifest(root, package_files(root))
    runtime = descriptor_sha(row for row in manifest["files"] if runtime_file(row["file"]))
    return manifest["descriptor_sha256"], runtime


def markdown_without_code(text: str) -> str:
    lines = []
    fence = None
    for line in text.splitlines():
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            value = marker.group(1)
            if fence is None:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = None
            continue
        if fence is None:
            lines.append(re.sub(r'`[^`]*`', '', line))
    return '\n'.join(lines)


def check_sources(root: Path, paths: list[Path], private_names=()) -> tuple[list[str], dict]:
    normalized_names = tuple(public_name(name) for name in private_names if name.strip())
    binary_names = tuple(name.encode(encoding) for name in private_names if name.strip()
                         for encoding in ('utf-8', 'utf-16-le', 'gb18030'))
    errors = []
    counts = {'python': 0, 'json': 0, 'markdown_link_targets': 0, 'skills': 0}
    for path in paths:
        rel = path.relative_to(root).as_posix()
        try:
            suffix = path.suffix.lower()
            if not allowed_payload(rel, suffix):
                errors.append(f'{rel}: file type or location is outside the release contents')
                continue
            raw = path.read_bytes()
            if raw.startswith((b'\x7fELF', b'MZ\x90\x00')):
                errors.append(f'{rel}: executable release payload')
            public_text = raw.decode('utf-8-sig') if suffix in TEXT_SUFFIXES or rel == 'LICENSE' else None
            searchable = public_text
            embedded = ()
            if suffix == '.json':
                from source_contract import loads
                data = loads(public_text)
                if isinstance(data, dict) and {'project', 'windows', 'variables'} <= data.keys():
                    errors.append(f'{rel}: project JSON is outside the release contents')
                searchable = json.dumps(data, ensure_ascii=False)
                embedded = embedded_payloads(data)
            searchable_name = public_name(rel)
            searchable_text = public_name(searchable) if searchable is not None else ''
            if (any(name in searchable_name or name in searchable_text for name in normalized_names)
                    or (public_text is None and contains_private_data(raw, binary_names))
                    or any(contains_private_data(blob, binary_names) for blob in embedded)):
                errors.append(f'{rel}: private project identifier')
            if public_text is not None and rel not in {'LICENSE', 'scripts/check_repository.py'}:
                private_path = LOCAL_WINDOWS_PATH.search(public_text) or SECRET_PATTERN.search(public_text)
                outside_welcome=public_text
                if rel=='editor/static/index.html':
                    begin='<!-- BEGIN WELCOME PROMOTION -->';end='<!-- END WELCOME PROMOTION -->'
                    if public_text.count(begin)==1 and public_text.count(end)==1:
                        a=public_text.index(begin);b=public_text.index(end,a)+len(end)
                        if 0 <= public_text.find('<div id="welcome">') < a and public_text.find('<script ',b)>b:
                            outside_welcome=public_text[:a]+public_text[b:]
                private_copy=re.search(r'老板|血泪|本项目|本轮',public_text)
                promotion_elsewhere=re.search(r'抖音号|douyin_avatar',outside_welcome)
                if private_path or private_copy or promotion_elsewhere:errors.append(f'{rel}: nonportable/private publication content')
            if suffix == '.py':
                compile(raw, rel, 'exec', flags=ast.PyCF_ONLY_AST)
                counts['python'] += 1
            elif suffix == '.json':
                counts['json'] += 1
            elif suffix == '.md':
                text = public_text.replace('\r\n', '\n')
                if path.name == 'SKILL.md':
                    match = re.match(r'\A---\s*\n(.*?)\n---(?:\s*\n|$)', text, re.S)
                    if not match:
                        raise ValueError('Missing SKILL.md frontmatter')
                    head = match.group(1)
                    name = re.search(r'^name:\s*([a-z0-9-]{1,64})\s*$', head, re.M)
                    description = re.search(r'^description:\s*\S.+$', head, re.M)
                    if not name or not description:
                        raise ValueError('Missing or invalid skill name/description')
                    counts['skills'] += 1
                for target in re.findall(r'\]\(([^)\n]+)\)', markdown_without_code(text)):
                    target = target.strip()
                    if target.startswith('<') and '>' in target:
                        target = target[1:target.index('>')]
                    else:
                        target = re.split(r'\s+[\"\']', target, maxsplit=1)[0]
                    link = urlsplit(target)
                    if link.scheme or link.netloc or not link.path:
                        continue
                    destination = (path.parent / unquote(link.path)).resolve()
                    if not destination.is_relative_to(root) or not destination.exists():
                        errors.append(f'{rel}: missing/escaping local link {target}')
                    counts['markdown_link_targets'] += 1
        except (ValueError, SyntaxError, UnicodeError, OSError) as exc:
            errors.append(f'{rel}: {exc}')
    if (root/'assets/defaults/editor_defaults.json').exists():
        try:
            from check_doc_vs_skill import compare
            if not compare(root)['ok']:errors.append('Generated editor/document defaults differ from shared policy')
        except (ValueError,OSError) as error:errors.append('Editor policy validation failed: '+str(error))
    return errors, counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--private-name', action='append', default=[], help='Local project name to reject')
    parser.add_argument('--update-manifest', action='store_true', help='Refresh only the file hash manifest')
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / 'SKILL.md').is_file():
        parser.error('Repository root must contain SKILL.md')
    paths = package_files(root)
    expected = file_manifest(root, paths)
    errors, counts = check_sources(root, paths, args.private_name)
    manifest_path = root / MANIFEST
    if args.update_manifest:
        if errors:
            errors.append('Manifest not updated because source checks failed')
        else:
            manifest_path.write_bytes((json.dumps(expected, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    else:
        try:
            actual = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
            if actual != expected:
                errors.append('File manifest differs; review changes and run --update-manifest')
        except (OSError, ValueError) as exc:
            errors.append(f'{MANIFEST}: {exc}')
    print(json.dumps({'passed': not errors, 'files': len(paths), 'checked': counts,
                      'manifest_updated': args.update_manifest and not errors,
                      'errors': errors, 'vendor_compile_verified': False}, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
