"""Which presets are applied to which projects.

`apply` records what it linked twice over. The project's own skills-applied.json
is the truth, small enough to commit, so a clone of the project knows what it
uses. ~/.skill-ctl/applied.json indexes the same thing by path, which is what lets
`doctor --all` and `presets delete` see across projects without hunting for them.

It sits beside skills-lock.json rather than in it: that file is upstream's record
of where a skill came from, rewritten wholesale on every `npx skills` write, and
keyed by skill name, so it has no room for which preset, which agent directories,
or symlink versus copy.
"""

import json
import warnings
from pathlib import Path
from typing import Iterable, Optional

from skill_ctl.core.constants import BASE_DIR

APPLIED_FILE = BASE_DIR / "applied.json"
PROJECT_FILE = "skills-applied.json"

# What the file was called before it had a name that says what it holds. Read for
# as long as projects carry one; the next write replaces it.
LEGACY_PROJECT_FILES = (".skctl",)


def project_file_path(project: Path) -> Path:
    """Where this project's record is, preferring the current name."""
    path = project / PROJECT_FILE
    if path.exists():
        return path
    for legacy in LEGACY_PROJECT_FILES:
        if (project / legacy).exists():
            return project / legacy
    return path


def read_project_file(project: Path) -> dict:
    """The presets recorded in the project itself, if it has a record."""
    try:
        data = json.loads(project_file_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    presets = data.get("presets") if isinstance(data, dict) else None
    return presets if isinstance(presets, dict) else {}


def write_project_file(project: Path, presets: dict) -> None:
    """Rewrite the project's record, deleting it once nothing is applied.

    Always under the current name, so a project carrying the old one is migrated
    by the first command that changes anything.
    """
    if project == Path.home():
        return
    path = project / PROJECT_FILE
    try:
        if presets:
            path.write_text(
                json.dumps({"version": 1, "presets": presets}, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        elif path.exists():
            path.unlink()
        for legacy in LEGACY_PROJECT_FILES:
            if (project / legacy).exists():
                (project / legacy).unlink()
    except OSError as e:
        warnings.warn(f"Could not update {path}: {e}", RuntimeWarning)


def load_applied() -> dict:
    """Every recorded project, keyed by absolute path. Unreadable file means none."""
    try:
        data = json.loads(APPLIED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    projects = data.get("projects") if isinstance(data, dict) else None
    return projects if isinstance(projects, dict) else {}


def save_applied(projects: dict) -> None:
    try:
        if projects:
            APPLIED_FILE.parent.mkdir(parents=True, exist_ok=True)
            APPLIED_FILE.write_text(
                json.dumps({"version": 1, "projects": projects}, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        elif APPLIED_FILE.exists():
            APPLIED_FILE.unlink()
    except OSError as e:
        warnings.warn(f"Could not update {APPLIED_FILE.name}: {e}", RuntimeWarning)


def recorded_placements(entry: dict, default_targets: Iterable[str] = ()) -> list[str]:
    if "placements" in entry:
        return entry["placements"]
    return [
        f"{target}/{name}"
        for target in (entry.get("targets") or default_targets)
        for name in entry.get("skills", [])
    ]


def placement_mode(entry: dict, target: str, name: str) -> Optional[str]:
    """Return the recorded mode for one destination, with a fallback for legacy records."""
    path = f"{target}/{name}"
    if "placements" in entry:
        if path not in entry["placements"]:
            return None
    elif name not in entry.get("skills", []) or (
        entry.get("targets") and target not in entry["targets"]
    ):
        return None
    if "copies" in entry:
        if path in entry["copies"] or path in entry.get("internal_links", []):
            return "copy"
        return "symlink"
    return entry.get("mode", "symlink")


def has_recorded_copies(entry: dict) -> bool:
    return bool(entry["copies"]) if "copies" in entry else entry.get("mode") == "copy"


def owned_copies(recorded: dict, preset: str) -> set[str]:
    """Only exact recorded copy paths authorize overwriting a real directory."""
    return set((recorded.get(preset) or {}).get("copies", []))


def recorded_digests(entry: dict) -> dict[str, str]:
    """Fingerprints of the copies as `apply` wrote them, by path; older records have none."""
    digests = entry.get("digests")
    return digests if isinstance(digests, dict) else {}


def _set_digests(entry: dict, digests: dict[str, str]) -> None:
    kept = {path: digests[path] for path in entry.get("copies", []) if path in digests}
    if kept:
        entry["digests"] = kept
    else:
        entry.pop("digests", None)


def _drop_placements(in_project: dict, paths: set[str], keep: Optional[str] = None) -> None:
    """Take *paths* away from every preset but *keep*, forgetting presets left with none."""
    for other_name, other_entry in list(in_project.items()):
        if other_name == keep:
            continue
        other_paths = set(recorded_placements(other_entry))
        if not other_paths & paths:
            continue
        remaining_paths = other_paths - paths
        if not remaining_paths:
            in_project.pop(other_name)
            continue
        other_entry["placements"] = sorted(remaining_paths)
        names = {Path(path).name for path in remaining_paths}
        targets_left = {Path(path).parent.as_posix() for path in remaining_paths}
        other_entry["skills"] = [name for name in other_entry.get("skills", []) if name in names]
        other_entry["targets"] = [
            target for target in other_entry.get("targets", []) if target in targets_left
        ]
        if "copies" in other_entry:
            other_entry["copies"] = sorted(set(other_entry["copies"]) & remaining_paths)
            _set_digests(other_entry, recorded_digests(other_entry))
        if "internal_links" in other_entry:
            kept_internal = sorted(set(other_entry["internal_links"]) & remaining_paths)
            if kept_internal:
                other_entry["internal_links"] = kept_internal
            else:
                other_entry.pop("internal_links", None)


def forget_global_placements(paths: set[str]) -> None:
    """Stop treating global skills as a preset's once something else has replaced them."""
    projects = load_applied()
    home = str(Path.home())
    in_home = projects.get(home, {})
    _drop_placements(in_home, paths)
    if not in_home:
        projects.pop(home, None)
    save_applied(projects)


def record_apply(
    project: Path,
    preset: str,
    skills: Iterable[str],
    targets: Iterable[str],
    mode: str,
    placed: Optional[Iterable[str]] = None,
    copies: Optional[Iterable[str]] = None,
    internal_links: Optional[Iterable[str]] = None,
    digests: Optional[dict[str, str]] = None,
) -> None:
    """Add to what this project has applied from `preset`.

    The record is the union of every apply, because the links are: applying with
    `-s a` and then `-s b` leaves both on disk, and an entry naming only `b` would
    hide `a` from `unapply` and `--resync` for good. Only one mode fits an entry,
    so the newest wins; a project that mixes symlinks and copies from one preset
    needs `unapply --force` to clear the copies.
    """
    if project == Path.home():
        projects = load_applied()
        in_project = projects.get(str(project), {})
    else:
        in_project = read_project_file(project)
    previous = in_project.get(preset) or {}
    entry = {
        "skills": sorted(set(previous.get("skills", [])) | set(skills)),
        "targets": list(dict.fromkeys(list(previous.get("targets", [])) + list(targets))),
        "mode": mode,
    }
    if placed is not None:
        placed = set(placed)
        entry["placements"] = sorted(set(recorded_placements(previous)) | placed)
        entry["copies"] = sorted((set(previous.get("copies", [])) - placed) | set(copies or []))
        updated_internal = sorted(
            (set(previous.get("internal_links", [])) - placed) | set(internal_links or [])
        )
        if updated_internal:
            entry["internal_links"] = updated_internal
        kept_digests = {
            path: digest
            for path, digest in recorded_digests(previous).items()
            if path not in placed
        }
        _set_digests(entry, kept_digests | (digests or {}))
        _drop_placements(in_project, placed, keep=preset)
    else:
        if "copies" in previous:
            entry["copies"] = previous["copies"]
        if "internal_links" in previous:
            entry["internal_links"] = previous["internal_links"]
        _set_digests(entry, recorded_digests(previous))

    in_project[preset] = entry
    write_project_file(project, in_project)

    projects = load_applied()
    projects[str(project)] = in_project
    save_applied(projects)


def forget_apply(project: Path, preset: str) -> None:
    if project == Path.home():
        projects = load_applied()
        in_project = projects.get(str(project), {})
        in_project.pop(preset, None)
    else:
        in_project = read_project_file(project)
        in_project.pop(preset, None)
        write_project_file(project, in_project)
        projects = load_applied()

    if in_project:
        projects[str(project)] = in_project
    else:
        projects.pop(str(project), None)
    save_applied(projects)


def promote_internal_copy(
    project: Path, preset: str, path: str, digest: Optional[str] = None
) -> None:
    """Record that an internal symlink has been promoted to an owned real copy.

    *digest* is the one recorded for the copy it linked to, so edits made there still show.
    """
    if project == Path.home():
        projects = load_applied()
        in_project = projects.get(str(project), {})
    else:
        in_project = read_project_file(project)
    entry = in_project.get(preset)
    if not entry:
        return
    entry["copies"] = sorted(set(entry.get("copies", [])) | {path})
    digests = {key: value for key, value in recorded_digests(entry).items() if key != path}
    _set_digests(entry, digests | ({path: digest} if digest else {}))
    if "internal_links" in entry:
        kept = [p for p in entry["internal_links"] if p != path]
        if kept:
            entry["internal_links"] = kept
        else:
            entry.pop("internal_links", None)
    in_project[preset] = entry
    write_project_file(project, in_project)

    projects = load_applied()
    projects[str(project)] = in_project
    save_applied(projects)


def keep_only(
    project: Path,
    preset: str,
    skills: Iterable[str],
    placements: Optional[Iterable[str]] = None,
    promoted_copies: Optional[dict[str, str]] = None,
) -> None:
    """Narrow a recorded entry to the skills still applied, forgetting it if none are.

    A partial `unapply` leaves things behind - a copy, or a skill installed by
    hand - and the record is what `unapply --force` uses to find them again, so it
    must survive that run while naming only what is actually still there.
    *promoted_copies* maps each link that became a copy to the path it took over.
    """
    if project == Path.home():
        projects = load_applied()
        in_project = projects.get(str(project), {})
    else:
        in_project = read_project_file(project)
    entry = in_project.get(preset)
    if not entry:
        return
    remaining = sorted(set(entry.get("skills", [])) & set(skills))
    if remaining:
        entry["skills"] = remaining
        if placements is not None:
            entry["placements"] = sorted(
                path for path in placements if Path(path).name in remaining
            )
            remaining_targets = {Path(path).parent.as_posix() for path in entry["placements"]}
            entry["targets"] = [
                target for target in entry.get("targets", []) if target in remaining_targets
            ]
            entry["targets"] += sorted(remaining_targets - set(entry["targets"]))
        promoted = promoted_copies or {}
        digests = recorded_digests(entry)
        moved = {path: digests[old] for path, old in promoted.items() if old in digests}
        if "copies" in entry or promoted:
            entry["copies"] = sorted(
                {
                    path
                    for path in (set(entry.get("copies", [])) | set(promoted))
                    if Path(path).name in remaining
                    and (placements is None or path in entry["placements"])
                }
            )
        _set_digests(entry, digests | moved)
        if "internal_links" in entry:
            kept_internal = [
                path
                for path in entry["internal_links"]
                if path not in promoted
                and Path(path).name in remaining
                and (placements is None or path in entry["placements"])
            ]
            if kept_internal:
                entry["internal_links"] = kept_internal
            else:
                entry.pop("internal_links", None)
        in_project[preset] = entry
    else:
        in_project.pop(preset, None)

    write_project_file(project, in_project)

    projects = load_applied()
    if in_project:
        projects[str(project)] = in_project
    else:
        projects.pop(str(project), None)
    save_applied(projects)


def presets_for(project: Path) -> dict:
    """What this project has applied, according to the project itself.

    A project cloned from elsewhere carries the record but is missing from this
    machine's index, so reading one re-indexes it and `doctor --all` finds it.
    """
    in_project = read_project_file(project)
    if in_project:
        projects = load_applied()
        if projects.get(str(project)) != in_project:
            projects[str(project)] = in_project
            save_applied(projects)
        return in_project
    return load_applied().get(str(project), {})


def projects_using(preset: str) -> list[str]:
    return sorted(path for path, presets in load_applied().items() if preset in presets)
