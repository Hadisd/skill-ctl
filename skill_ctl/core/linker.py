"""Filesystem operations used when applying and removing preset skills."""

import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Iterable, Optional

from skill_ctl.core.archive import replace_directory_atomically
from skill_ctl.core.config import valid_preset_name
from skill_ctl.core.registry import owned_copies as owned_copies


def _clean_path_str(p: object) -> str:
    s = str(p)
    if s.startswith(("\\\\?\\", "\\??\\")):
        s = s[4:]
    return s


def links_into_preset(path: Path, preset_dir: Path) -> bool:
    """Whether a symlink points into a preset without resolving its source."""
    if not path.is_symlink():
        return False
    target = Path(os.path.normpath(os.path.join(path.parent, _clean_path_str(os.readlink(path)))))
    bases = {preset_dir, preset_dir.resolve()}
    return any(
        _is_subpath_of(target, base)[0] or _is_subpath_of(path.resolve(), base)[0] for base in bases
    )


def _is_subpath_of(child: Path, parent: Path) -> tuple[bool, Path]:
    """Check if child is subpath of parent (case-insensitive and symlink-resilient)."""
    try:
        return True, child.relative_to(parent)
    except Exception:
        pass
    try:
        c_str = os.path.normcase(os.path.abspath(_clean_path_str(child)))
        p_str = os.path.normcase(os.path.abspath(_clean_path_str(parent))).rstrip("\\/") + os.sep
        if c_str == p_str.rstrip(os.sep):
            return True, Path()
        if c_str.startswith(p_str):
            rel = os.path.abspath(_clean_path_str(child))[len(p_str) :]
            return True, Path(rel)
    except Exception:
        pass
    return False, Path()


def rename_preset_directory(old_dir: Path, new_dir: Path, projects: dict[Path, list[str]]) -> None:
    """Move a preset and retarget its links, rolling back on replacement failure."""
    links = {path for path in old_dir.rglob("*") if path.is_symlink()}
    for project, targets in projects.items():
        for target in targets:
            directory = project / target
            if directory.is_symlink():
                links.add(directory)
            if directory.is_dir():
                links.update(path for path in directory.iterdir() if path.is_symlink())
    links = {path.parent.resolve() / path.name for path in links}
    bases = {
        old_dir.absolute(): new_dir.absolute(),
        old_dir.parent.resolve() / old_dir.name: new_dir.parent.resolve() / new_dir.name,
    }
    with ExitStack() as cleanup:
        replacements = []
        for link in sorted(links):
            original = _clean_path_str(os.readlink(link))
            target = Path(os.path.normpath(os.path.join(link.parent, original)))
            for old_base, new_base in bases.items():
                is_sub, rel_to_old = _is_subpath_of(target, old_base)
                if not is_sub:
                    continue
                new_target = new_base / rel_to_old
                is_int, rel_link = _is_subpath_of(link, old_base)
                moved_link = new_base / rel_link if is_int else link
                replacement = (
                    str(new_target)
                    if os.path.isabs(original)
                    else os.path.relpath(new_target, moved_link.parent)
                )
                temporary_parent = old_dir.parent if is_int else link.parent
                temporary = Path(
                    cleanup.enter_context(
                        tempfile.TemporaryDirectory(
                            prefix=".skctl-rename-",
                            dir=temporary_parent,
                        )
                    )
                )
                updated = temporary / "updated"
                backup = temporary / "original"
                updated.symlink_to(replacement, target_is_directory=link.is_dir())
                backup.symlink_to(original, target_is_directory=link.is_dir())
                replacements.append((moved_link, updated, backup))
                break
        old_dir.rename(new_dir)
        replaced = []
        try:
            for link, updated, backup in replacements:
                if sys.platform == "win32" and (link.is_symlink() or link.exists()):
                    link.unlink()
                    replaced.append((link, backup))
                    updated.replace(link)
                else:
                    updated.replace(link)
                    replaced.append((link, backup))
        except OSError:
            for link, backup in reversed(replaced):
                try:
                    if sys.platform == "win32" and (link.is_symlink() or link.exists()):
                        link.unlink()
                    backup.replace(link)
                except OSError:
                    pass
            new_dir.rename(old_dir)
            raise


def prune_lockfile(project: Path, removed_names: set[str]) -> int:
    """Remove deleted skills from a project's skills.sh lockfile."""
    lock = project / "skills-lock.json"
    if not lock.is_file():
        for alt in (project / ".skill-lock.json", project / ".agents" / ".skill-lock.json"):
            if alt.is_file():
                lock = alt
                break
    if not removed_names or not lock.is_file():
        return 0
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    entries = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return 0
    stale = [name for name in entries if name in removed_names]
    if not stale:
        return 0
    for name in stale:
        del entries[name]
    if not entries and set(data) <= {"version", "skills"}:
        lock.unlink()
    else:
        lock.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return len(stale)


def prune_empty_dirs(path: Path, stop: Path) -> Optional[Path]:
    """Delete empty parents below *stop*, returning the outermost deleted path."""
    removed = None
    try:
        stop_resolved = stop.resolve()
    except OSError:
        return None
    while path != stop and stop in path.parents and not path.is_symlink():
        try:
            rel_parts = path.relative_to(stop).parts
            probe = stop
            escaped = False
            for part in rel_parts:
                probe = probe / part
                if not probe.resolve().is_relative_to(stop_resolved):
                    escaped = True
                    break
            resolved = path.resolve()
        except (OSError, RuntimeError, ValueError):
            break
        if escaped or resolved == stop_resolved or not resolved.is_relative_to(stop_resolved):
            break
        if not path.is_dir() or any(path.iterdir()):
            break
        path.rmdir()
        removed = path
        path = path.parent
    return removed


def skill_kinds(
    project: Path, rel_dirs: list[str], names: Iterable[str]
) -> dict[tuple[str, str], str]:
    """Classify existing skill paths as links or real files."""
    kinds = {}
    for rel_dir in rel_dirs:
        for name in names:
            path = project / rel_dir / name
            if path.is_symlink():
                kinds[(rel_dir, name)] = "link"
            elif path.exists():
                kinds[(rel_dir, name)] = "real"
    return kinds


@dataclass
class LinkResult:
    applied: dict[str, Path]
    copied: bool
    kept: list[str]
    placed: set[str]
    copies: set[str]
    failure: Optional[tuple[str, OSError]] = None


def skill_destination_is_safe(project: Path, relative_dir: str, name: str) -> bool:
    """Check the project boundary while allowing the leaf itself to be a symlink."""
    if not isinstance(relative_dir, str) or not isinstance(name, str):
        return False
    if not valid_preset_name(name) or name.startswith("."):
        return False
    if (
        not relative_dir
        or "\0" in relative_dir
        or ":" in relative_dir
        or relative_dir.startswith(("/", "\\"))
        or Path(relative_dir).is_absolute()
        or PureWindowsPath(relative_dir).is_absolute()
        or bool(PureWindowsPath(relative_dir).drive)
    ):
        return False
    rel_parts = re.split(r"[/\\]", relative_dir.rstrip("/\\"))
    if not rel_parts or any(
        part in ("", ".", "..") or part.lower() == ".git" for part in rel_parts
    ):
        return False
    try:
        root = project.resolve()
        probe = project
        for part in rel_parts:
            probe = probe / part
            resolved_probe = probe.resolve()
            if resolved_probe == root or not resolved_probe.is_relative_to(root):
                return False
        parent = (project / relative_dir).resolve()
        normalized = Path(os.path.normpath(parent / name))
        return (
            parent != root
            and parent.is_relative_to(root)
            and normalized.parent == parent
            and normalized.name == name
            and normalized.is_relative_to(root)
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _install_skill(source: Path, destination: Path, copy: bool, overwrite: bool) -> Optional[bool]:
    """Stage the replacement on the destination filesystem before publishing it."""

    def keep_existing() -> bool:
        return not overwrite and not destination.is_symlink() and destination.exists()

    if keep_existing():
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".skctl-apply-", dir=destination.parent, ignore_cleanup_errors=True
    ) as temporary:
        staged = Path(temporary) / destination.name
        if not copy:
            try:
                staged.symlink_to(source.absolute(), target_is_directory=source.is_dir())
            except OSError:
                copy = True
        if copy:
            if staged.parent.resolve().is_relative_to(source.resolve()):
                raise OSError(f"Cannot copy {source} into itself.")
            shutil.copytree(source, staged)
        if keep_existing():
            return None
        replace_directory_atomically(staged, destination)
    return copy


def apply_skills(
    project: Path,
    skills: dict[str, Path],
    target_dirs: list[str],
    copy: bool,
    force: bool = False,
    owned: Optional[set[str]] = None,
) -> LinkResult:
    """Link or copy skills into target directories without presentation or registry work."""
    owned = owned or set()
    result = LinkResult(applied={}, copied=copy, kept=[], placed=set(), copies=set())
    for name, source in sorted(skills.items()):
        for relative_dir in target_dirs:
            relative_path = f"{relative_dir}/{name}"
            if not skill_destination_is_safe(project, relative_dir, name):
                result.kept.append(relative_path)
                continue
            destination = project / relative_dir / name
            try:
                copied = _install_skill(
                    source, destination, result.copied, overwrite=force or relative_path in owned
                )
            except OSError as error:
                result.failure = (relative_path, error)
                return result
            if copied is None:
                result.kept.append(relative_path)
                continue
            result.copied = copied
            result.applied[name] = source
            result.placed.add(relative_path)
            if copied:
                result.copies.add(relative_path)
    return result
