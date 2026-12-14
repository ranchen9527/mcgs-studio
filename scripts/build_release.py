"""Build a verified portable Skill ZIP, excluding local test artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

from check_repository import MANIFEST, file_manifest, package_files


TAG = r'v[0-9]+(?:\.[0-9]+){2}(?:-[a-z0-9.-]+)?'
CHANNELS = {'测试版': 'test', '正式版': 'stable'}


def write_archive(root: Path, files: list[Path], archive_path: Path) -> None:
    with zipfile.ZipFile(archive_path, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            relative = path.relative_to(root).as_posix()
            info = zipfile.ZipInfo(f'mcgs-studio/{relative}', (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())


def verify_archive(archive_path: Path, entries: dict[str, str]) -> None:
    with zipfile.ZipFile(archive_path) as archive:
        if sorted(archive.namelist()) != sorted(f'mcgs-studio/{name}' for name in entries):
            raise ValueError('ZIP contents differ from the release manifest')
        for name, digest in entries.items():
            if hashlib.sha256(archive.read(f'mcgs-studio/{name}')).hexdigest() != digest:
                raise ValueError(f'Archived file differs: {name}')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True, help='Skill tag matching VERSION.txt')
    parser.add_argument('--channel', choices=CHANNELS.values(), help='Expected release channel')
    parser.add_argument('--private-name', action='append', default=[], help='Local project name to reject')
    parser.add_argument('--out', type=Path, required=True, help='New directory outside sources or in local-artifacts/')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = args.out.resolve()
    version = args.version.lower()
    if not re.fullmatch(TAG, version):
        parser.error('Use a valid Skill release tag')
    try:
        header = (root / 'VERSION.txt').read_text(encoding='utf-8-sig').partition('\n')[0]
    except OSError as error:
        parser.error(str(error))
    declared = re.fullmatch(rf'Mcgs Studio ({TAG}) (测试版|正式版)', header, re.IGNORECASE)
    if not declared or declared[1].lower() != version:
        parser.error('--version does not match VERSION.txt')
    if args.channel and CHANNELS[declared[2]] != args.channel:
        parser.error('Release channel does not match VERSION.txt')
    if re.fullmatch(TAG, output.name, re.IGNORECASE) and output.name.lower() != version:
        parser.error('Output directory version does not match VERSION.txt')
    if output.exists():
        parser.error('Output must be a new directory')
    if output.is_relative_to(root) and not output.is_relative_to(root / 'local-artifacts'):
        parser.error('In-repository output must stay in local-artifacts/')

    check = [sys.executable, '-B', '-X', 'utf8', str(root / 'scripts/check_repository.py')]
    for name in args.private_name:
        check.extend(['--private-name', name])
    checked = subprocess.run(check, capture_output=True, text=True, encoding='utf-8')
    if checked.returncode:
        print(checked.stdout, end='')
        print(checked.stderr, file=sys.stderr, end='')
        return checked.returncode

    files = package_files(root)
    manifest = root / MANIFEST
    raw_manifest = manifest.read_bytes()
    expected = json.loads(raw_manifest)
    if (file_manifest(root, files) != expected
            or (root / 'VERSION.txt').read_text(encoding='utf-8-sig').partition('\n')[0] != header):
        parser.error('Source files changed during validation')
    entries = {row['file']: row['sha256'] for row in expected['files']}
    entries[MANIFEST] = hashlib.sha256(raw_manifest).hexdigest()

    archive_name = f'mcgs-studio-{version}.zip'
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.mcgs-release-', dir=output.parent) as temp:
        staging = Path(temp) / 'verified'
        staging.mkdir()
        archive_path = staging / archive_name
        write_archive(root, [*files, manifest], archive_path)
        verify_archive(archive_path, entries)
        if file_manifest(root, package_files(root)) != expected or manifest.read_bytes() != raw_manifest:
            raise ValueError('Source files changed while packaging')
        digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        (staging / 'SHA256SUMS.txt').write_text(f'{digest}  {archive_name}\n', encoding='ascii')
        if output.exists():
            raise FileExistsError(output)
        staging.rename(output)

    print(json.dumps({'passed': True, 'archive': str(output / archive_name), 'sha256': digest,
                      'files': len(entries), 'root': 'mcgs-studio'}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
