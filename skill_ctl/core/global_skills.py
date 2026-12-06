"""Snapshot and restore standalone global skills for backup and sync."""

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Optional

from skill_ctl.core.archive import copy_skill_tree, file_digest, link_escapes
from skill_ctl.core.config import load_config
from skill_ctl.core.constants import BASE_DIR
from skill_ctl.core.linker import links_into_preset, prune_empty_dirs, prune_lockfile
from skill_ctl.ui import console, print_error, print_success, print_warn

DEFAULT_GLOBAL_REL_DIRS = (
    ".agents/skills",
    ".claude/skills",
    ".cursor/skills",
    ".codex/skills",
    ".hermes/skills",
    ".gemini/skills",
    ".codeium/windsurf/skills",
    ".windsurf/skills",
)


def _links_into_presets(path: Path, presets_dir: Path) -> bool:
    if not path.is_symlink() or not presets_dir.is_dir():
        return False
    if links_into_preset(path, presets_dir):
        return True
    return any(
        preset.is_dir() and links_into_preset(path, preset) for preset in presets_dir.iterdir()
    )


def _global_rel_dirs(config: Optional[dict] = None) -> list[str]:
    """Relative home paths for configured global skill directories (preserving symlinked dirs)."""
    cfg = config or load_config()
    home = Path.home()
    rel_dirs: list[str] = []
    configured = cfg.get("global_skill_dirs", [])
    if isinstance(configured, list):
        for value in configured:
            if not isinstance(value, str) or not value.strip():
                continue
            expanded = Path(value).expanduser()
            try:
                rel = expanded.relative_to(home).as_posix()
            except ValueError:
                continue
            if rel and rel not in rel_dirs:
                rel_dirs.append(rel)
    return rel_dirs or list(DEFAULT_GLOBAL_REL_DIRS)


def collect_local_global_skills_by_dir(
    config: Optional[dict] = None,
) -> dict[str, dict[str, Path]]:
    """Return standalone global skills grouped by relative agent dir (e.g. '.cursor/skills')."""
    presets_dir = BASE_DIR / "presets"
    home = Path.home()
    by_dir: dict[str, dict[str, Path]] = {}

    for rel_dir in _global_rel_dirs(config):
        directory = home / rel_dir
        if not directory.is_dir():
            continue
        skills: dict[str, Path] = {}
        try:
            with os.scandir(directory) as entries:
                for entry in sorted(entries, key=lambda e: e.name):
                    if entry.name.startswith("."):
                        continue
                    entry_path = Path(entry.path)
                    if _links_into_presets(entry_path, presets_dir):
                        continue
                    if not entry_path.is_dir():
                        continue
                    if (entry_path / "SKILL.md").is_file():
                        skills[entry.name] = entry_path.resolve()
        except OSError:
            pass
        if skills:
            by_dir[rel_dir] = skills
    return by_dir


def backed_up_global_skills_by_dir() -> dict[str, dict[str, Path]]:
    """Return global skills currently staged in ~/.skill-ctl/global grouped by relative agent dir."""
    global_root = BASE_DIR / "global"
    if not global_root.is_dir():
        return {}
    by_dir: dict[str, dict[str, Path]] = {}
    for skill_md in sorted(global_root.rglob("SKILL.md")):
        skill_dir = skill_md.parent
        if skill_dir.name.startswith(".") or skill_dir.parent == global_root:
            continue
        rel_dir = skill_dir.parent.relative_to(global_root).as_posix()
        by_dir.setdefault(rel_dir, {})[skill_dir.name] = skill_dir
    return by_dir


def backed_up_global_entries() -> set[tuple[str, str]]:
    """Return (rel_dir, skill_name) pairs currently staged in ~/.skill-ctl/global."""
    return {
        (rel_dir, name)
        for rel_dir, skills in backed_up_global_skills_by_dir().items()
        for name in skills
    }


def global_path_conflicts(entries: set[tuple[str, str]]) -> list[Path]:
    """Find occupied destinations the global skill scan cannot back up."""
    configured = set(_global_rel_dirs())
    home = Path.home()
    presets_dir = BASE_DIR / "presets"
    conflicts = []
    for directory, name in sorted(entries):
        if directory not in configured:
            continue
        path = home / directory / name
        if (
            (path.exists() or path.is_symlink())
            and not (path / "SKILL.md").is_file()
            and not _links_into_presets(path, presets_dir)
        ):
            conflicts.append(path)
    return conflicts


def _dir_digest(root: Path) -> str:
    """Fingerprint the files copied into a global skill backup."""
    ignored = {".git", "node_modules", "__pycache__", ".DS_Store"}
    digest = hashlib.sha256()
    resolved_root = root.resolve()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in ignored or part.endswith(".pyc") for part in rel.parts):
            continue
        if link_escapes(path, resolved_root):
            continue
        if path.is_symlink():
            digest.update(rel.as_posix().encode("utf-8"))
            digest.update(b"\0symlink\0")
            digest.update(os.fsencode(os.readlink(path)))
            digest.update(b"\0")
        elif path.is_file():
            try:
                content_digest = bytes.fromhex(file_digest(path))
            except OSError:
                continue
            digest.update(rel.as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(content_digest)
    return digest.hexdigest()


def _copy_skill(source: Path, destination: Path, ignore=None) -> None:
    """Copy one skill folder, never following links that leave it, and say what was dropped."""
    for link in copy_skill_tree(source, destination, ignore):
        print_warn(
            f"Skipped symlink leaving the skill folder: {destination.name}/{link.as_posix()}"
        )


def _dirs_differ(left: Path, right: Path) -> bool:
    """Compare two skill directories by relative file paths and contents."""
    return _dir_digest(left) != _dir_digest(right)


def _global_sync_state() -> dict[str, dict[str, str]]:
    """The last installed global snapshot on this device; never backed up."""
    try:
        data = json.loads((BASE_DIR / "global-sync.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        directory: {
            name: value
            for name, value in skills.items()
            if isinstance(value, str)
            and name
            and not name.startswith(".")
            and "/" not in name
            and "\\" not in name
        }
        for directory, skills in data.items()
        if isinstance(skills, dict)
    }


def global_sync_entries() -> set[tuple[str, str]]:
    return {
        (directory, name) for directory, skills in _global_sync_state().items() for name in skills
    }


def _remember_global_skills(config: Optional[dict] = None) -> None:
    state = _global_sync_state()
    local_by_dir = collect_local_global_skills_by_dir(config)
    for directory in _global_rel_dirs(config):
        state[directory] = {
            name: _dir_digest(path) for name, path in local_by_dir.get(directory, {}).items()
        }
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    path = BASE_DIR / "global-sync.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _global_skill_changes(
    config: Optional[dict] = None, sync: bool = False
) -> list[tuple[str, str, str, Optional[Path]]]:
    local_by_dir = collect_local_global_skills_by_dir(config)
    staged_by_dir = backed_up_global_skills_by_dir()
    baseline = _global_sync_state() if sync else {}
    changes = []
    for directory in sorted(_global_rel_dirs(config)):
        local = local_by_dir.get(directory, {})
        staged = staged_by_dir.get(directory, {})
        previous = baseline.get(directory, {})
        for name in sorted(set(local) | set(staged) | set(previous)):
            local_digest = _dir_digest(local[name]) if name in local else None
            staged_digest = _dir_digest(staged[name]) if name in staged else None
            if sync:
                previous_digest = previous.get(name)
                if local_digest == previous_digest:
                    continue
                if staged_digest not in (previous_digest, local_digest):
                    changes.append(("C", directory, name, local.get(name)))
                    continue
            if local_digest != staged_digest:
                action = "D" if name not in local else ("A" if name not in staged else "M")
                changes.append((action, directory, name, local.get(name)))
    return changes


def uncommitted_global_changes(config: Optional[dict] = None, sync: bool = False) -> list[str]:
    """Compare local global skills with ~/.skill-ctl/global without modifying disk."""
    return [
        f"{action}\tglobal/{directory}/{name}"
        for action, directory, name, _ in _global_skill_changes(config, sync)
    ]


def stage_global_skills(
    config: Optional[dict] = None, sync: bool = False
) -> tuple[list[str], list[str]]:
    """Mirror standalone global skills across all agent directories into ~/.skill-ctl/global.

    Only folders listed in this device's global_skill_dirs are touched, so a device
    with a narrower config never deletes another device's backed-up folders.
    Sync compares local changes with this device's last installed snapshot.
    """
    changes = _global_skill_changes(config, sync)
    conflicts = [
        f"global/{directory}/{name}" for action, directory, name, _ in changes if action == "C"
    ]
    if conflicts:
        print_error("Global skills changed both locally and in the backup; sync stopped.")
        for path in conflicts:
            console.print(f"  {path}", markup=False)
        print_warn(
            f"Reconcile the copies in your global skill folders and {BASE_DIR / 'global'}, then retry."
        )
        raise SystemExit(1)
    global_root = BASE_DIR / "global"
    removed_names: set[str] = set()
    ignore_patterns = shutil.ignore_patterns(
        ".git", "node_modules", "__pycache__", ".DS_Store", "*.pyc"
    )
    all_local_names = {
        name for skills in collect_local_global_skills_by_dir(config).values() for name in skills
    }
    for action, directory, name, src_path in changes:
        dst_path = global_root / directory / name
        if dst_path.is_symlink():
            dst_path.unlink()
        elif dst_path.exists():
            shutil.rmtree(dst_path)
        if action == "D":
            removed_names.add(name)
            prune_empty_dirs(dst_path.parent, global_root)
        else:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            _copy_skill(src_path, dst_path, ignore_patterns)

    # Sync global .skill-lock.json entries for the backed-up global skills
    home_lock = Path.home() / ".agents" / ".skill-lock.json"
    staged_lock = global_root / ".agents" / ".skill-lock.json"
    merged_entries: dict = {}
    changed_names = {name for action, _, name, _ in changes if action in ("A", "M")}
    for lock_path in (staged_lock, home_lock):
        if lock_path.is_file():
            try:
                raw = json.loads(lock_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("skills"), dict):
                    entries = raw["skills"]
                    if sync and lock_path == home_lock:
                        entries = {
                            name: value
                            for name, value in entries.items()
                            if name in changed_names or name not in merged_entries
                        }
                    merged_entries.update(entries)
            except (OSError, ValueError):
                pass
    still_staged = {name for skills in backed_up_global_skills_by_dir().values() for name in skills}
    kept_entries = {k: v for k, v in merged_entries.items() if k in still_staged}
    if kept_entries:
        staged_lock.parent.mkdir(parents=True, exist_ok=True)
        staged_lock.write_text(
            json.dumps({"version": 1, "skills": kept_entries}, indent=2) + "\n",
            encoding="utf-8",
        )
    elif staged_lock.exists():
        staged_lock.unlink()
        prune_empty_dirs(staged_lock.parent, global_root)

    if not still_staged and global_root.exists():
        shutil.rmtree(global_root, ignore_errors=True)

    if not sync:
        _remember_global_skills(config)
    return sorted(all_local_names), sorted(removed_names - all_local_names)


def restore_global_skills(
    removed_names: Optional[set[str]] = None,
    force: bool = False,
    config: Optional[dict] = None,
    removed_entries: Optional[set[tuple[str, str]]] = None,
) -> int:
    """Restore global skills from ~/.skill-ctl/global into global agent directories."""
    presets_dir = BASE_DIR / "presets"
    home = Path.home()
    configured = set(_global_rel_dirs(config))
    staged_by_dir = {
        rel_dir: skills
        for rel_dir, skills in backed_up_global_skills_by_dir().items()
        if rel_dir in configured
    }

    # Handle explicit per-directory or skill-name removals
    entries_to_remove: set[tuple[str, str]] = {
        entry for entry in (removed_entries or ()) if entry[0] in configured
    }
    if removed_names:
        for rel_dir in _global_rel_dirs(config):
            for name in removed_names:
                entries_to_remove.add((rel_dir, name))

    if entries_to_remove:
        agents_root_resolved = (home / ".agents" / "skills").resolve()
        for rel_dir, name in sorted(entries_to_remove):
            gdir = home / rel_dir
            if not gdir.is_dir():
                continue
            # If gdir (e.g. ~/.claude/skills) is a directory symlink to ~/.agents/skills,
            # do not delete the target skill unless it was also removed from .agents/skills.
            if (
                rel_dir != ".agents/skills"
                and gdir.resolve() == agents_root_resolved
                and (".agents/skills", name) not in entries_to_remove
                and name in staged_by_dir.get(".agents/skills", {})
            ):
                continue
            candidate = gdir / name
            if not (candidate.is_symlink() or candidate.exists()):
                continue
            if _links_into_presets(candidate, presets_dir) and not force:
                continue
            if candidate.is_symlink() or candidate.is_file():
                candidate.unlink()
            else:
                shutil.rmtree(candidate)
        still_present = {name for skills in staged_by_dir.values() for name in skills}
        completely_removed = {name for _, name in entries_to_remove} - still_present
        if completely_removed:
            prune_lockfile(home, completely_removed)

    restored_names: set[str] = set()
    restored_dirs: list[str] = []

    # 1. Restore ~/.agents/skills first so other agent dirs can link to it when identical
    agents_skills = staged_by_dir.get(".agents/skills", {})
    agents_target_dir = home / ".agents" / "skills"
    if agents_skills:
        restored_dirs.append("~/.agents/skills")
        for name, src_path in sorted(agents_skills.items()):
            dst = agents_target_dir / name
            if dst.is_symlink():
                if _links_into_presets(dst, presets_dir) and not force:
                    print_warn(
                        f"Kept existing preset link ~/.agents/skills/{name} (use --force to replace)"
                    )
                    continue
                dst.unlink()
            elif dst.exists():
                if dst.is_dir() and not _dirs_differ(src_path, dst):
                    restored_names.add(name)
                    continue
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()
            dst.parent.mkdir(parents=True, exist_ok=True)
            _copy_skill(src_path, dst)
            restored_names.add(name)

    # 2. Restore all other agent directories (.claude/skills, .cursor/skills, .hermes/skills, etc.)
    agents_resolved = agents_target_dir.resolve() if agents_target_dir.exists() else None
    for rel_dir, skills in sorted(staged_by_dir.items()):
        if rel_dir == ".agents/skills" or not skills:
            continue
        target_dir = home / rel_dir
        restored_dirs.append(f"~/{rel_dir}")
        # If the agent dir itself is a symlink to ~/.agents/skills, only copy skills not in .agents/skills
        if agents_resolved and target_dir.exists() and target_dir.resolve() == agents_resolved:
            for name, src_path in sorted(skills.items()):
                if name in agents_skills:
                    restored_names.add(name)
                    continue
                dst = target_dir / name
                if dst.is_symlink():
                    if _links_into_presets(dst, presets_dir) and not force:
                        print_warn(
                            f"Kept existing preset link ~/{rel_dir}/{name} (use --force to replace)"
                        )
                        continue
                    dst.unlink()
                elif dst.exists():
                    if dst.is_dir() and not _dirs_differ(src_path, dst):
                        restored_names.add(name)
                        continue
                    if dst.is_dir():
                        shutil.rmtree(dst)
                    else:
                        dst.unlink()
                dst.parent.mkdir(parents=True, exist_ok=True)
                _copy_skill(src_path, dst)
                restored_names.add(name)
            continue

        target_dir.mkdir(parents=True, exist_ok=True)
        for name, src_path in sorted(skills.items()):
            dst = target_dir / name
            if dst.is_symlink():
                if _links_into_presets(dst, presets_dir) and not force:
                    print_warn(
                        f"Kept existing preset link ~/{rel_dir}/{name} (use --force to replace)"
                    )
                    continue
                dst.unlink()
            elif dst.exists():
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()

            canonical = agents_target_dir / name
            linked = False
            if canonical.is_dir() and not _dirs_differ(src_path, canonical):
                rel_target = os.path.relpath(canonical, target_dir)
                try:
                    dst.symlink_to(rel_target, target_is_directory=True)
                    linked = True
                except OSError:
                    linked = False
            if not linked:
                _copy_skill(src_path, dst)
            restored_names.add(name)

    staged_lock = BASE_DIR / "global" / ".agents" / ".skill-lock.json"
    if staged_lock.is_file():
        try:
            staged_data = json.loads(staged_lock.read_text(encoding="utf-8"))
            staged_skills = staged_data.get("skills", {}) if isinstance(staged_data, dict) else {}
            if isinstance(staged_skills, dict) and staged_skills:
                home_lock = home / ".agents" / ".skill-lock.json"
                home_data: dict = {"version": 1, "skills": {}}
                if home_lock.is_file():
                    try:
                        loaded = json.loads(home_lock.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict) and isinstance(loaded.get("skills"), dict):
                            home_data = loaded
                    except (OSError, ValueError):
                        pass
                home_data["skills"].update(staged_skills)
                home_lock.parent.mkdir(parents=True, exist_ok=True)
                home_lock.write_text(json.dumps(home_data, indent=2) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass

    _remember_global_skills(config)
    if restored_names:
        dirs_label = ", ".join(restored_dirs) if restored_dirs else "~/.agents/skills"
        print_success(
            f"Restored {len(restored_names)} global skill{'s' if len(restored_names) != 1 else ''} into {dirs_label}"
        )
    return len(restored_names)
