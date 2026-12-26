"""Rename the config directory openfisca-survey-manager to openfisca-data-manager, by copy or symbolic link.

Dry run by default: nothing is written without ``--apply``. The legacy directory is never moved, modified or
deleted, and an existing target is never overwritten. The file format is not changed (INI files stay INI; see
``migrate-survey-manager-config`` to convert them to YAML).
"""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from openfisca_data_manager.config.directory import (
    LEGACY_CONFIG_DIR_NAME,
    legacy_config_directory,
    new_config_directory,
)

COPY = "copy"
SYMLINK = "symlink"
TEXT_SUFFIXES = {".ini", ".json", ".yaml", ".yml", ".txt", ".cfg"}


@dataclass(frozen=True)
class DirectoryMigration:
    source: Path
    target: Path
    mode: str
    applied: bool
    files: tuple = ()
    # Files whose content still names the legacy directory (absolute paths into it keep working as long as it
    # is kept; rewrite them with `migrate-survey-manager-config --rewrite-paths` to make the new one standalone).
    legacy_references: tuple = field(default=())


def migrate_config_directory(
    *,
    source: Optional[Path | str] = None,
    target: Optional[Path | str] = None,
    mode: str = COPY,
    apply: bool = False,
) -> DirectoryMigration:
    if mode not in {COPY, SYMLINK}:
        raise ValueError(f"mode must be {COPY!r} or {SYMLINK!r}")
    source_dir = Path(source).expanduser() if source is not None else legacy_config_directory()
    target_dir = Path(target).expanduser() if target is not None else new_config_directory()

    if not source_dir.is_dir():
        raise FileNotFoundError(f"Legacy config directory does not exist: {source_dir}")
    if target_dir.exists() or target_dir.is_symlink():
        raise FileExistsError(
            f"Target already exists, nothing done: {target_dir}. It is used in priority over {source_dir}."
        )
    if source_dir.resolve() == target_dir.resolve():
        raise ValueError("Source and target directories must be different")

    files = tuple(sorted(path.relative_to(source_dir) for path in source_dir.rglob("*") if path.is_file()))
    references = tuple(relative for relative in files if _names_legacy_directory(source_dir / relative))

    if apply:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        if mode == SYMLINK:
            target_dir.symlink_to(source_dir.resolve(), target_is_directory=True)
        else:
            shutil.copytree(source_dir, target_dir, symlinks=True)
    return DirectoryMigration(source_dir, target_dir, mode, apply, files, references)


def _names_legacy_directory(path: Path) -> bool:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return False
    try:
        return LEGACY_CONFIG_DIR_NAME in path.read_text(errors="ignore")
    except OSError:
        return False


def format_result(result: DirectoryMigration) -> Iterable[str]:
    verb = {COPY: "copy", SYMLINK: "link"}[result.mode]
    if result.applied:
        yield f"Done ({verb}): {result.source} -> {result.target}"
    else:
        yield f"Dry run, nothing written. Would {verb}: {result.source} -> {result.target}"
    if result.mode == COPY:
        yield f"{len(result.files)} file(s)"
    for relative in result.legacy_references:
        yield (
            f"Note: {relative} still names {LEGACY_CONFIG_DIR_NAME}; those paths keep working while the legacy "
            "directory is kept (rewrite them with `migrate-survey-manager-config --rewrite-paths` if needed)."
        )
    yield f"The legacy directory {result.source} is left untouched."
    if not result.applied:
        yield "Run again with --apply to do it."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, default=None, help="legacy directory (default: <XDG>/openfisca-survey-manager)"
    )
    parser.add_argument(
        "--target", type=Path, default=None, help="new directory (default: <XDG>/openfisca-data-manager)"
    )
    parser.add_argument(
        "--symlink",
        action="store_true",
        help="create the new directory as a symbolic link to the legacy one instead of a copy",
    )
    parser.add_argument("--apply", action="store_true", help="write (dry run without it)")
    return parser


def main(argv: Optional[list] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = migrate_config_directory(
            source=args.source,
            target=args.target,
            mode=SYMLINK if args.symlink else COPY,
            apply=args.apply,
        )
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        sys.stderr.write(f"{error}\n")
        return 1
    for line in format_result(result):
        sys.stdout.write(f"{line}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
