"""Remove redundant agent views while preserving the shared preset skills."""

import os
import shutil
import stat
import warnings
from pathlib import Path
from typing import Iterable

from skill_ctl.core.archive import file_digest
from skill_ctl.core.config import all_target_dirs, load_config
from skill_ctl.core.linker import _clean_path_str, prune_empty_dirs
from skill_ctl.core.registry import load_applied


def _same_tree(left: Path, right: Path) -> bool:
    """Require matching files, links, directories, and permissions before deleting a copy."""
    try:
        if left.is_symlink() or right.is_symlink():
            # Matching relative link text can still point at different agent-specific files.
            return (
                left.is_symlink()
                and right.is_symlink()
                and left.readlink() == right.readlink()
                and left.resolve() == right.resolve()
            )
        if left.stat().st_mode != right.stat().st_mode:
            return False
        if left.is_dir() and right.is_dir():
            names = {path.name for path in left.iterdir()}
            return names == {path.name for path in right.iterdir()} and all(
                _same_tree(left / name, right / name) for name in names
            )
        if stat.S_ISREG(left.stat().st_mode) and right.is_file():
            return left.stat().st_size == right.stat().st_size and file_digest(left) == file_digest(
                right
            )
    except OSError:
        pass
    return False


def _referenced_paths(presets: list[Path]) -> set[Path]:
    """Find dependencies in recorded projects, global agents, and the presets themselves."""
    config = load_config()
    # Preserve the configured paths so directory symlinks remain visible as dependencies.
    directories = {
        Path(path).expanduser().absolute() for path in config.get("global_skill_dirs", [])
    }
    projects = load_applied()
    projects.setdefault(str(Path.home()), {})
    projects.setdefault(str(Path.cwd()), {})
    for project, entries in projects.items():
        root = Path(project)
        if not root.is_dir():
            continue
        targets = set(all_target_dirs(config))
        if isinstance(entries, dict):
            for entry in entries.values():
                if isinstance(entry, dict):
                    targets.update(entry.get("targets", []))
        directories.update(root / target for target in targets)
    links = set()
    for directory in directories:
        if directory.is_symlink():
            links.add(directory)
        if directory.is_dir():
            links.update(path for path in directory.iterdir() if path.is_symlink())
    for preset in presets:
        for directory, dirs, files in os.walk(preset):
            links.update(
                Path(directory) / name
                for name in (*dirs, *files)
                if (Path(directory) / name).is_symlink()
            )
    roots = {preset.parent for preset in presets}
    targets = set()
    for link in links:
        target = Path(os.path.abspath(link.parent / _clean_path_str(link.readlink())))
        for root in roots:
            if target.is_relative_to(root):
                target = root.resolve() / target.relative_to(root)
                break
        targets.add(target)
    return targets


def remove_redundant_agent_folders(preset_dirs: Iterable[Path]) -> list[Path]:
    """Drop only proven duplicates; unique content and referenced legacy paths stay intact."""
    presets = [path.absolute() for path in preset_dirs if path.is_dir() and not path.is_symlink()]
    references = _referenced_paths(presets)
    ancestors = {parent for path in references for parent in (path, *path.parents)}
    removed = []
    for preset in presets:
        root = preset.resolve()
        shared = preset / ".agents/skills"
        if not shared.is_dir() or not shared.resolve().is_relative_to(root):
            continue
        directories = set(preset.glob(".*/skills")) | set(preset.glob(".*/*/skills"))
        for directory in sorted(directories):
            if directory.is_relative_to(shared):
                continue
            try:
                if not directory.parent.resolve().is_relative_to(root):
                    continue
                resolved_directory = directory.resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if directory.is_symlink():
                candidates = [(directory, shared)]
            elif directory.is_dir() and not resolved_directory.is_relative_to(shared.resolve()):
                candidates = [(path, shared / path.name) for path in sorted(directory.iterdir())]
            else:
                continue
            for source, target in candidates:
                if not target.is_dir():
                    continue
                try:
                    redundant = (
                        source.resolve() == target.resolve()
                        if source.is_symlink()
                        else source.is_dir() and _same_tree(source, target)
                    )
                except (OSError, RuntimeError, ValueError):
                    continue
                if not redundant:
                    continue
                physical = source.parent.resolve() / source.name
                if physical in ancestors or any(
                    parent in references for parent in physical.parents
                ):
                    warnings.warn(
                        f"Kept referenced preset path {source}; reapply its project skills before removing it.",
                        RuntimeWarning,
                    )
                    continue
                if source.is_symlink():
                    source.unlink()
                else:
                    shutil.rmtree(source)
                removed.append(source)
                prune_empty_dirs(source.parent, preset)
    return removed
