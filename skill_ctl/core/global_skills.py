"""Snapshot and restore standalone global skills for backup and sync."""

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from typing import Optional

from skill_ctl.core.archive import copy_skill_tree, link_escapes
from skill_ctl.core.backup_repo import git, has_repo
from skill_ctl.core.config import load_config
from skill_ctl.core.constants import BASE_DIR
from skill_ctl.core.linker import (
    is_pristine_copy,
    links_into_preset,
    prune_empty_dirs,
    prune_lockfile,
)
from skill_ctl.core.registry import (
    forget_global_placements,
    load_applied,
    recorded_digests,
    recorded_placements,
)
from skill_ctl.core.skillscan import get_preset_skills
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


def _preset_copies() -> dict[Path, tuple[str, str]]:
    """Global skills `apply -g` copied from a preset: real path to (preset, recorded path).

    The preset is what gets backed up, so sync treats these like links into it.
    """
    home = Path.home()
    copies = {}
    for preset, entry in load_applied().get(str(home), {}).items():
        for rel_path in entry.get("copies", []):
            path = home / rel_path
            if path.is_dir() and not path.is_symlink():
                copies[path.resolve()] = (preset, rel_path)
    return copies


def _edited_preset_copies() -> dict[Path, str]:
    """Global preset copies that no longer match what was applied, with their preset."""
    if not (copies := _preset_copies()):
        return {}
    recorded = load_applied().get(str(Path.home()), {})
    sources = {
        preset: get_preset_skills(BASE_DIR / "presets" / preset)
        for preset in {preset for preset, _ in copies.values()}
        if (BASE_DIR / "presets" / preset).is_dir()
    }
    return {
        path: preset
        for path, (preset, rel_path) in sorted(copies.items())
        if not is_pristine_copy(
            path,
            sources.get(preset, {}).get(path.name),
            recorded_digests(recorded[preset]).get(rel_path),
        )
    }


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
    preset_copies = _preset_copies()
    by_dir: dict[str, dict[str, Path]] = {}

    for rel_dir in _global_rel_dirs(config):
        directory = home / rel_dir
        if not directory.is_dir():
            continue
        skills: dict[str, Path] = {}
        real_directory = directory.resolve()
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
                    if preset_copies and entry_path.resolve() in preset_copies:
                        continue
                    if (entry_path / "SKILL.md").is_file():
                        skills[entry.name] = (
                            entry_path.resolve()
                            if entry.is_symlink()
                            else real_directory / entry.name
                        )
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
    # Ask for the file instead of matching names, which some filesystems store in another case.
    skill_dirs: list[Path] = []
    for directory, dirs, _ in os.walk(global_root):
        current = Path(directory)
        if current != global_root and os.path.isfile(os.path.join(directory, "SKILL.md")):
            skill_dirs.append(current)
            dirs[:] = []
            continue
    for skill_dir in sorted(skill_dirs):
        if skill_dir.name.startswith(".") or global_root in (skill_dir, skill_dir.parent):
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


def global_entries(paths: list[str]) -> set[tuple[str, str]]:
    """The (agent folder, skill name) pairs among backup repository paths."""
    entries = set()
    for path in paths:
        if path.startswith("global/") and path.lower().endswith("/skill.md"):
            skill_path = path[len("global/") : -len("/SKILL.md")]
            directory, _, name = skill_path.rpartition("/")
            if directory and name and not name.startswith("."):
                entries.add((directory, name))
    return entries


def ever_backed_up_global_entries() -> set[tuple[str, str]]:
    """Every global skill in the backup's history, including ones deleted since."""
    if not has_repo():
        return set()
    log = ["log", "--all", "--full-history", "--no-renames", "--format=", "--name-only", "-z"]
    result = git([*log, "--", "global"], capture=True)
    if result.returncode != 0:
        console.print((result.stderr or result.stdout).rstrip(), markup=False)
        raise SystemExit(1)
    return global_entries(result.stdout.split("\0"))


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


def _path_order(rel: str) -> list[str]:
    """Sort relative path strings the way Path objects sort on every platform."""
    return (rel.lower() if os.name == "nt" else rel).split(os.sep)


def _dir_digest(root: Path) -> str:
    """Fingerprint the files copied into a global skill backup.

    The result is compared with ones saved on disk by earlier versions, so neither the
    order nor the bytes hashed may change. Plain strings keep this fast: a sync
    fingerprints every file of every global skill.
    """
    ignored = {".git", "node_modules", "__pycache__", ".DS_Store"}
    digest = hashlib.sha256()
    resolved_root = root.resolve()
    prefix = os.path.join(root, "")
    found: list[str] = []
    for directory, dirs, names in os.walk(root):
        # Prune ignored folders before descending; node_modules alone can hold thousands of files.
        dirs[:] = [name for name in dirs if name not in ignored and not name.endswith(".pyc")]
        parent = os.path.join(directory, "")[len(prefix) :]
        found += [parent + name for name in dirs if os.path.islink(os.path.join(directory, name))]
        found += [
            parent + name for name in names if name not in ignored and not name.endswith(".pyc")
        ]
    for rel in sorted(found, key=_path_order):
        path = prefix + rel
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            continue
        name = rel.replace(os.sep, "/").encode("utf-8")
        if stat.S_ISLNK(mode):
            if not link_escapes(Path(path), resolved_root):
                digest.update(name + b"\0symlink\0" + os.fsencode(os.readlink(path)) + b"\0")
        elif stat.S_ISREG(mode):
            content = hashlib.sha256()
            try:
                with open(path, "rb", buffering=0) as source:
                    while chunk := source.read(1 << 18):
                        content.update(chunk)
            except OSError:
                continue
            digest.update(name + b"\0" + content.digest())
    return digest.hexdigest()


def _copy_skill(source: Path, destination: Path, ignore=None) -> None:
    """Copy one skill folder, never following links that leave it, and say what was dropped."""
    for link in copy_skill_tree(source, destination, ignore):
        print_warn(
            f"Skipped symlink leaving the skill folder: {destination.name}/{link.as_posix()}"
        )


def _digest_once(path: Path, seen: dict[Path, str]) -> str:
    """Digest *path*, reusing *seen* when several agent folders link to the same skill."""
    if path not in seen:
        seen[path] = _dir_digest(path)
    return seen[path]


def _matches_backup(src: Path, dst: Path, digests: dict[Path, str]) -> bool:
    """Whether installed skill *dst* equals backed-up *src*, noting its digest if it does."""
    digest = _dir_digest(dst)
    if digest == _dir_digest(src):
        digests[dst.resolve()] = digest
        return True
    digests.pop(dst.resolve(), None)  # The caller is about to replace it.
    return False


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


def _names_by_real_dir(
    entries: set[tuple[str, str]], config: Optional[dict] = None
) -> dict[Path, set[str]]:
    """Skill names per real folder: agent folders that link to one another share their skills."""
    home = Path.home()
    configured = set(_global_rel_dirs(config))
    names: dict[Path, set[str]] = {}
    for directory, name in entries:
        if directory in configured:
            names.setdefault((home / directory).resolve(), set()).add(name)
    return names


def _remember_global_skills(
    config: Optional[dict] = None,
    keep_removed: bool = False,
    digests: Optional[dict[Path, str]] = None,
) -> None:
    """Record the installed copies of backed-up skills as this device's sync baseline.

    Sync deletes a recorded skill once the backup no longer has it, so a skill that
    exists only on this device must stay out of the record. *keep_removed* retains
    the records of installed skills the backup deleted, for the next sync to remove.
    *digests* holds fingerprints the caller just took of installed skills.
    """
    state = _global_sync_state()
    local_by_dir = collect_local_global_skills_by_dir(config)
    home = Path.home()
    backed_up = _names_by_real_dir(backed_up_global_entries(), config)
    digests = {} if digests is None else digests
    for directory in _global_rel_dirs(config):
        names = backed_up.get((home / directory).resolve(), set())
        local = local_by_dir.get(directory, {})
        removed = {
            name: digest
            for name, digest in state.get(directory, {}).items()
            if keep_removed and name in local and name not in names
        }
        state[directory] = removed | {
            name: _digest_once(path, digests) for name, path in local.items() if name in names
        }
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    path = BASE_DIR / "global-sync.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _global_skill_changes(
    config: Optional[dict] = None, digests: Optional[dict[Path, str]] = None
) -> list[tuple[str, str, str, Optional[Path]]]:
    """Changes made on this device since it last installed or uploaded global skills.

    A skill that only differs because the backup moved on is not a change. "C" marks
    one changed on both sides. Fingerprints of installed skills are left in *digests*.
    """
    home = Path.home()
    local_by_dir = collect_local_global_skills_by_dir(config)
    staged_by_dir = backed_up_global_skills_by_dir()
    baseline = _global_sync_state()
    staged_names = _names_by_real_dir(
        {(directory, name) for directory, skills in staged_by_dir.items() for name in skills},
        config,
    )
    ever_backed_up: Optional[dict[Path, set[str]]] = None
    preset_copies = _preset_copies()
    changes = []
    digests = {} if digests is None else digests
    for directory in sorted(_global_rel_dirs(config)):
        local = local_by_dir.get(directory, {})
        staged = staged_by_dir.get(directory, {})
        previous = baseline.get(directory, {})
        real_dir = (home / directory).resolve()
        for name in sorted(set(local) | set(staged) | set(previous)):
            if name not in staged and name in staged_names.get(real_dir, ()):
                continue  # Backed up under the agent folder this one links to.
            if preset_copies and (real_dir / name).resolve() in preset_copies:
                continue  # A preset's skill here says nothing about the backed-up one.
            local_digest = _digest_once(local[name], digests) if name in local else None
            staged_digest = _dir_digest(staged[name]) if name in staged else None
            previous_digest = previous.get(name)
            if previous_digest and name in local and name not in staged:
                # Versions up to 0.2.10 also recorded skills the backup never held.
                if ever_backed_up is None:
                    ever_backed_up = _names_by_real_dir(ever_backed_up_global_entries(), config)
                if name not in ever_backed_up.get(real_dir, ()):
                    previous_digest = None
            if local_digest == previous_digest:
                continue
            if staged_digest not in (previous_digest, local_digest):
                changes.append(("C", directory, name, local.get(name)))
                continue
            if local_digest != staged_digest:
                action = "D" if name not in local else ("A" if name not in staged else "M")
                changes.append((action, directory, name, local.get(name)))
    return changes


def uncommitted_global_changes(config: Optional[dict] = None) -> list[str]:
    """List this device's global skill changes to back up, without modifying disk."""
    return [
        f"{action}\tglobal/{directory}/{name}"
        for action, directory, name, _ in _global_skill_changes(config)
    ]


def unsaved_global_paths(
    removed_entries: set[tuple[str, str]],
    config: Optional[dict] = None,
    force: bool = False,
) -> list[Path]:
    """Local global skills a restore would replace or delete without any backup of them."""
    entries = backed_up_global_entries() | removed_entries
    home = Path.home()
    edited = [
        home / directory / name
        for _, directory, name, local in _global_skill_changes(config)
        if local is not None and (directory, name) in entries
    ]
    if force:  # Only --force replaces a preset's copies.
        targets = {(home / directory / name).resolve() for directory, name in entries}
        edited += [path for path in _edited_preset_copies() if path in targets]
    return sorted({*edited, *global_path_conflicts(entries)})


def stage_global_skills(
    config: Optional[dict] = None, sync: bool = False, force: bool = False
) -> None:
    """Copy this device's global skill changes into ~/.skill-ctl/global.

    Only folders listed in this device's global_skill_dirs are touched, so a device
    with a narrower config never deletes another device's backed-up folders. Skills
    another device added or edited stay as they are until this device installs them.
    *force* settles conflicts with the local copy. *sync* leaves recording the
    baseline to the restore that follows.
    """
    digests: dict[Path, str] = {}
    changes = _global_skill_changes(config, digests)
    if force:
        changes = [
            ("D" if local is None else "M", directory, name, local)
            if action == "C"
            else (action, directory, name, local)
            for action, directory, name, local in changes
        ]
    conflicts = [
        f"global/{directory}/{name}" for action, directory, name, _ in changes if action == "C"
    ]
    if conflicts:
        print_error("Global skills changed both locally and in the backup; nothing was uploaded.")
        for path in conflicts:
            console.print(f"  {path}", markup=False)
        print_warn(
            f"Reconcile the copies in your global skill folders and {BASE_DIR / 'global'}, then retry."
        )
        raise SystemExit(1)
    for path, preset in _edited_preset_copies().items():
        print_warn(
            f"Not backed up: {path} differs from preset '{preset}'. "
            "Copy any edits you want to keep into the preset."
        )
    global_root = BASE_DIR / "global"
    ignore_patterns = shutil.ignore_patterns(
        ".git", "node_modules", "__pycache__", ".DS_Store", "*.pyc"
    )
    for action, directory, name, src_path in changes:
        dst_path = global_root / directory / name
        if dst_path.is_symlink():
            dst_path.unlink()
        elif dst_path.exists():
            shutil.rmtree(dst_path)
        if action == "D":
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
                    if lock_path == home_lock:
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
        _remember_global_skills(config, keep_removed=True, digests=digests)


def _is_matching_link(
    dst: Path,
    src: Path,
    presets_dir: Path,
    digests: dict[Path, str],
    managed_targets: Optional[dict[Path, list[Path]]] = None,
) -> bool:
    """Whether *dst* links to a skill kept elsewhere that already matches the backup."""
    if not (dst.is_dir() and not _links_into_presets(dst, presets_dir)):
        return False
    src_digest = _digest_once(src, digests)
    if managed_targets:
        resolved = dst.resolve()
        if any(
            _digest_once(other_src, digests) != src_digest
            for other_src in managed_targets.get(resolved, ())
        ):
            return False
    return _matches_backup(src, dst, digests)


def restore_global_skills(
    force: bool = False,
    config: Optional[dict] = None,
    removed_entries: Optional[set[tuple[str, str]]] = None,
) -> int:
    """Restore global skills from ~/.skill-ctl/global into global agent directories."""
    presets_dir = BASE_DIR / "presets"
    home = Path.home()
    configured = set(_global_rel_dirs(config))
    preset_copies = _preset_copies()

    def keeps_preset_copy(rel_dir: str, name: str, quiet: bool = False) -> bool:
        """Leave a preset's copy alone, or with *force* stop counting it as the preset's."""
        path = home / rel_dir / name
        real = path.resolve()
        if real not in preset_copies:
            return False
        if not force:
            if not quiet:
                print_warn(f"Kept existing preset copy ~/{rel_dir}/{name} (use --force to replace)")
            return True
        if not path.is_symlink():
            del preset_copies[real]
            forget_global_placements(
                {
                    placement
                    for entry in load_applied().get(str(home), {}).values()
                    for placement in recorded_placements(entry)
                    if (home / placement).resolve() == real
                }
            )
        return False

    staged_by_dir = {
        rel_dir: skills
        for rel_dir, skills in backed_up_global_skills_by_dir().items()
        if rel_dir in configured
    }

    entries_to_remove: set[tuple[str, str]] = {
        entry for entry in (removed_entries or ()) if entry[0] in configured
    }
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
            if keeps_preset_copy(rel_dir, name, quiet=True):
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
    digests: dict[Path, str] = {}
    restored_dirs: list[str] = []
    managed_targets: dict[Path, list[Path]] = {}
    for rel_dir, skills in staged_by_dir.items():
        real_dir = (home / rel_dir).resolve()
        for name, src_path in skills.items():
            managed_targets.setdefault(real_dir / name, []).append(src_path)

    # 1. Restore ~/.agents/skills first so other agent dirs can link to it when identical
    agents_skills = staged_by_dir.get(".agents/skills", {})
    agents_target_dir = home / ".agents" / "skills"
    if agents_skills:
        restored_dirs.append("~/.agents/skills")
        for name, src_path in sorted(agents_skills.items()):
            if keeps_preset_copy(".agents/skills", name):
                continue
            dst = agents_target_dir / name
            if dst.is_symlink():
                if _links_into_presets(dst, presets_dir) and not force:
                    print_warn(
                        f"Kept existing preset link ~/.agents/skills/{name} (use --force to replace)"
                    )
                    continue
                if _is_matching_link(dst, src_path, presets_dir, digests, managed_targets):
                    restored_names.add(name)
                    continue
                dst.unlink()
            elif dst.exists():
                if dst.is_dir() and _matches_backup(src_path, dst, digests):
                    restored_names.add(name)
                    continue
                digests.pop(dst.resolve(), None)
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
                if keeps_preset_copy(rel_dir, name):
                    continue
                dst = target_dir / name
                if dst.is_symlink():
                    if _links_into_presets(dst, presets_dir) and not force:
                        print_warn(
                            f"Kept existing preset link ~/{rel_dir}/{name} (use --force to replace)"
                        )
                        continue
                    if _is_matching_link(dst, src_path, presets_dir, digests, managed_targets):
                        restored_names.add(name)
                        continue
                    dst.unlink()
                elif dst.exists():
                    if dst.is_dir() and _matches_backup(src_path, dst, digests):
                        restored_names.add(name)
                        continue
                    digests.pop(dst.resolve(), None)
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
            if keeps_preset_copy(rel_dir, name):
                continue
            dst = target_dir / name
            canonical = agents_target_dir / name
            can_link = (
                canonical.is_dir()
                and not _links_into_presets(canonical, presets_dir)
                and canonical.resolve() not in preset_copies
                and _digest_once(src_path, digests) == _digest_once(canonical.resolve(), digests)
            )
            if dst.is_symlink():
                if _links_into_presets(dst, presets_dir) and not force:
                    print_warn(
                        f"Kept existing preset link ~/{rel_dir}/{name} (use --force to replace)"
                    )
                    continue
                if _is_matching_link(dst, src_path, presets_dir, digests, managed_targets):
                    restored_names.add(name)
                    continue
                dst.unlink()
            elif dst.exists():
                if not can_link and dst.is_dir() and _matches_backup(src_path, dst, digests):
                    restored_names.add(name)
                    continue
                digests.pop(dst.resolve(), None)
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()

            linked = False
            if can_link:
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

    _remember_global_skills(config, digests=digests)
    if restored_names:
        dirs_label = ", ".join(restored_dirs) if restored_dirs else "~/.agents/skills"
        print_success(
            f"Restored {len(restored_names)} global skill{'s' if len(restored_names) != 1 else ''} into {dirs_label}"
        )
    return len(restored_names)
