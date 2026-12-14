"""Keep verified MCP backups inside the current project."""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup_mcp(source, project=None, expected=None, *, destination=None):
    source_path = Path(source).absolute()
    source = source_path.resolve(strict=True)
    if source.suffix.lower() != ".mcp" or not source.is_file():
        raise ValueError("备份源必须是 MCP 文件")
    project = (Path(project) if project is not None else source_path.parent).resolve(strict=True)
    history = project / "history" / "MCP"
    if history.resolve() != history:
        raise ValueError("MCP 备份目录必须位于当前工程的 history/MCP")
    digest = sha256(source)
    if expected is not None and digest != expected:
        raise ValueError("原 MCP 已变化，请重新核对后再备份")
    archived = Path(destination).resolve() if destination else history / f"{source_path.stem}_{digest}.mcp"
    if not archived.is_relative_to(history) or archived.suffix.lower() != ".mcp" or archived == source:
        raise ValueError("备份文件必须是当前工程 history/MCP 下的独立 MCP 文件")

    if not archived.exists():
        archived.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=archived.parent, prefix=".mcgs_backup_", delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(source, temporary)
            if sha256(temporary) != digest or sha256(source) != digest:
                raise ValueError("原 MCP 在备份期间已变化，请重新核对")
            try:
                if os.name == "nt":
                    temporary.rename(archived)  # Windows rename refuses an existing destination.
                else:
                    os.link(temporary, archived)
            except FileExistsError:
                pass  # Another operation published a candidate. Verify it before use.
        finally:
            temporary.unlink(missing_ok=True)
    if archived.resolve() != archived or sha256(archived) != digest:
        raise ValueError("MCP 备份已存在且内容校验不符")
    return {"path": str(archived), "sha256": digest, "bytes": archived.stat().st_size}


def main():
    parser = argparse.ArgumentParser(description="在当前工程的 history/MCP 内备份 MCP 并核对 SHA-256")
    parser.add_argument("source", type=Path)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    try:
        report = backup_mcp(args.source, expected=args.expected_sha256, destination=args.destination)
    except (OSError, ValueError) as error:
        parser.exit(1, f"MCP 备份失败：{error}\n")
    # ASCII JSON also round-trips through non-UTF8 Windows console pipes.
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
