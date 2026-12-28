"""Finding and clearing skill links that no longer point anywhere (doctor)."""

from pathlib import Path
from typing import Annotated, Optional

import typer

from skill_ctl.commands.preset_paths import preset_path
from skill_ctl.core.config import all_target_dirs, load_config
from skill_ctl.core.linker import prune_empty_dirs, skill_destination_is_safe
from skill_ctl.core.registry import (
    has_recorded_copies,
    load_applied,
    presets_for,
    save_applied,
    write_project_file,
)
from skill_ctl.ui import console, print_header, print_success, print_warn


def broken_links(project: Path, rel_dirs: list) -> list[Path]:
    """Symlinks under the project's agent directories whose target is gone.

    `exists()` follows the link, so a link into a deleted preset reads as missing
    while the link itself is still there.
    """
    found = []
    seen_dirs: set[Path] = set()
    try:
        project_root = project.resolve()
    except OSError:
        return found
    for rel_dir in rel_dirs:
        directory = project / rel_dir
        try:
            if not directory.is_dir():
                continue
            resolved_dir = directory.resolve()
            if resolved_dir == project_root or not resolved_dir.is_relative_to(project_root):
                continue
            if resolved_dir in seen_dirs:
                continue
            seen_dirs.add(resolved_dir)
            entries = sorted(directory.iterdir())
        except (OSError, RuntimeError, ValueError):
            continue
        for entry in entries:
            # The boundary check resolves several paths, so only broken links pay for it.
            if (
                entry.is_symlink()
                and not entry.exists()
                and skill_destination_is_safe(project, rel_dir, entry.name)
            ):
                found.append(entry)
    return found


def doctor(
    project: Annotated[
        Optional[str],
        typer.Option("--project", "-p", help="Project to check (default: current directory)."),
    ] = None,
    global_check: Annotated[
        bool,
        typer.Option(
            "--global", "-g", help="Check global skills (~/.agents/skills, ~/.claude/skills, ...)."
        ),
    ] = False,
    all_projects: Annotated[
        bool, typer.Option("--all", help="Check every project that `apply` has recorded.")
    ] = False,
    fix: Annotated[
        bool, typer.Option("--fix", help="Delete the broken links and drop stale records.")
    ] = False,
) -> None:
    """Check applied projects or global scope for skill links that lead nowhere.

    Deleting a preset leaves dangling symlinks in every project that used it.
    This finds them. --fix deletes them and the directories they empty.
    """
    rel_dirs = all_target_dirs(load_config())
    applied = load_applied()

    if global_check:
        projects = [Path.home()]
    elif all_projects:
        projects = [Path(p) for p in sorted(applied)]
        if not projects:
            print_warn("No projects recorded yet; `apply` records them from now on.")
            return
    else:
        projects = [Path(project).expanduser().resolve() if project else Path.cwd()]

    total_broken = 0
    gone = []
    updated_applied: dict[str, dict] = {}
    removed_applied: set[str] = set()

    for target in projects:
        target_label = "~ (global)" if target == Path.home() else str(target)
        if not target.is_dir():
            gone.append(str(target))
            print_warn(f"{target_label} no longer exists (recorded as applied)")
            continue

        # Read through the project's own record, so a clone that carries one is
        # checked even though this machine's index has never seen it.
        recorded = presets_for(target)
        dangling = broken_links(target, rel_dirs)
        missing_presets = [name for name in recorded if not preset_path(name).exists()]
        if not dangling and not missing_presets:
            if not all_projects:
                print_success(f"{target_label} looks fine.")
            continue

        print_header(target_label)

        # A deleted preset leaves dangling links, which --fix can just delete. Its
        # copies are real directories, which only `unapply --force` should remove,
        # so the record of them has to stay until it does.
        stranded_copies = [
            name for name in missing_presets if has_recorded_copies(recorded.get(name) or {})
        ]
        for name in missing_presets:
            if name in stranded_copies:
                print_warn(f"Preset '{name}' is gone, but its copied skills are still here.")
                console.print(
                    f"    Remove them with: [header]skctl unapply {name} --force[/header]"
                )
            else:
                print_warn(f"Preset '{name}' is recorded here but no longer exists.")
        for link in dangling:
            try:
                link_target = link.readlink()
            except OSError:
                continue
            total_broken += 1
            console.print(f"    broken: {link.relative_to(target)} -> {link_target}")
            if fix:
                try:
                    link.unlink()
                except FileNotFoundError:
                    pass

        if fix:
            for link in dangling:
                pruned = prune_empty_dirs(link.parent, target)
                if pruned:
                    print_success(f"Removed empty {pruned.relative_to(target)}/")
            for name in missing_presets:
                if name not in stranded_copies:
                    recorded.pop(name, None)
            write_project_file(target, recorded)
            if recorded:
                updated_applied[str(target)] = recorded
            else:
                removed_applied.add(str(target))

    if fix and (updated_applied or removed_applied or gone):
        fresh_applied = load_applied()
        fresh_applied.update(updated_applied)
        for path in removed_applied | set(gone):
            fresh_applied.pop(path, None)
        fresh_applied = {path: presets for path, presets in fresh_applied.items() if presets}
        save_applied(fresh_applied)

    if total_broken:
        if fix:
            print_success(f"Removed {total_broken} broken link(s).")
        else:
            print_warn(f"{total_broken} broken link(s). Remove them with: skctl doctor --fix")
    elif all_projects:
        print_success(f"Checked {len(projects)} project(s); nothing broken.")
