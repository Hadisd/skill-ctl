"""Apply, refresh, and remove the skills installed from presets."""

import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Iterable, Optional

import typer
from rich.prompt import Confirm

from skill_ctl.commands.preset_paths import preset_path as resolve_preset_path
from skill_ctl.core.archive import replace_directory_atomically
from skill_ctl.core.config import get_agent_dir_map, load_config, project_skill_dirs
from skill_ctl.core.constants import ALL_PRESETS, DEFAULT_TARGETS, PRESETS_DIR, SELECT_INTERACTIVELY
from skill_ctl.core.linker import (
    apply_skills,
    copy_digest,
    is_pristine_copy,
    links_into_preset,
    ordered_targets,
    prune_empty_dirs,
    prune_lockfile,
    skill_destination_is_safe,
    skill_kinds,
)
from skill_ctl.core.registry import (
    PROJECT_FILE,
    forget_apply,
    keep_only,
    load_applied,
    owned_copies,
    placement_mode,
    presets_for,
    promote_internal_copy,
    read_project_file,
    record_apply,
    recorded_digests,
    recorded_placements,
)
from skill_ctl.core.runner import run_npx_skills
from skill_ctl.core.skillscan import get_preset_skills
from skill_ctl.ui import console, print_error, print_header, print_success, print_warn
from skill_ctl.ui.picker import DEFAULT_HEADER, pick, rows_for, wants_picker
from skill_ctl.ui.prompts import (
    pick_from_labels,
    prompt_apply_destination,
    prompt_apply_type,
    prompt_preset,
    prompt_skills,
)

LIST_LIMIT = 25


def preset_path(preset_name: str) -> Path:
    return resolve_preset_path(preset_name, PRESETS_DIR)


def preview_apply(
    target_project: Path,
    target_preset: str,
    skills: dict[str, Path],
    dest_rel_dirs: list[str],
    use_copy: bool,
    force: bool,
    owned: set[str],
    edited: Optional[dict[str, str]] = None,
) -> None:
    """Print apply's filesystem decisions without changing the project."""
    ordered = ordered_targets(dest_rel_dirs, use_copy)
    print_header(f"Dry run: applying preset '{target_preset}' to {target_project}")
    for skill_name in sorted(skills):
        canonical_target: Optional[str] = None
        for rel_dir in ordered:
            destination = target_project / rel_dir / skill_name
            label = f"{rel_dir}/{skill_name}"
            if not skill_destination_is_safe(target_project, rel_dir, skill_name):
                console.print(f"  Would skip {label}: escapes project boundary.")
                continue
            if edited and label in edited:
                console.print(f"  Would keep {label}: {edited[label]} (use --force to replace)")
                canonical_target = canonical_target or rel_dir
                continue
            is_secondary_link = use_copy and canonical_target is not None
            verb = "link" if (not use_copy or is_secondary_link) else "copy"
            if destination.is_symlink():
                console.print(f"  Would replace link {label} with {verb}")
                if use_copy and canonical_target is None:
                    canonical_target = rel_dir
            elif destination.exists():
                if not (force or label in owned):
                    console.print(f"  Would keep existing {label} (use --force to replace)")
                else:
                    console.print(f"  Would replace {label} with {verb}")
                    if use_copy and canonical_target is None:
                        canonical_target = rel_dir
            else:
                console.print(f"  Would {verb} {label}")
                if use_copy and canonical_target is None:
                    canonical_target = rel_dir


def apply(
    preset: Annotated[Optional[str], typer.Argument()] = None,
    agent: Annotated[
        Optional[str],
        typer.Option(
            "--agent", "-a", help="Target specific agent (e.g. universal, claude, cursor, all)."
        ),
    ] = None,
    copy: Annotated[
        bool,
        typer.Option(
            "--copy",
            "-c",
            help="Copy skill files into the project (default; secondary agent dirs symlink internally).",
        ),
    ] = False,
    symlink: Annotated[
        bool,
        typer.Option(
            "--symlink",
            help="Symlink directly into ~/.skill-ctl/presets instead of copying.",
        ),
    ] = False,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project", "-p", help="Target project directory (default: current directory)."
        ),
    ] = None,
    global_apply: Annotated[
        bool,
        typer.Option(
            "--global",
            "-g",
            help="Apply skills globally to user agent directories (~/.agents/skills, ~/.claude/skills, ...).",
        ),
    ] = False,
    skill: Annotated[
        Optional[str],
        typer.Option(
            "--skill",
            "-s",
            help="Only apply these skills (comma-separated). Omit it to pick from a list.",
        ),
    ] = None,
    npx: Annotated[
        bool,
        typer.Option(
            "--npx",
            help="Install through `npx skills`, which copies files, writes skills-lock.json, and picks the skills.",
        ),
    ] = False,
    resync: Annotated[
        bool,
        typer.Option("--resync", help="Re-apply what this project already has, asking nothing."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help="Replace real directories in the way, not only this preset's links.",
        ),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Preview the changes without writing files.")
    ] = False,
    pick_skills: Annotated[
        bool,
        typer.Option(
            "--pick", "-i", help="Choose the skills in fzf, with SKILL.md in a preview pane."
        ),
    ] = False,
    all_presets: Annotated[
        bool, typer.Option("--all-presets", "-A", help="Choose from every preset's skills at once.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt.")] = False,
) -> None:
    """Install preset skills into the project's agent directories or globally.

    Copies once into .agents/skills and symlinks other agent folders inside the
    project by default so workspace-sandboxed agents (such as Antigravity) see
    them. Pass --symlink (or set apply_mode: symlink in config.yaml) to link
    directly into ~/.skill-ctl/presets instead. A skill directory that is
    neither a link nor a copy this preset made is left alone.

    Naming a preset applies all of its skills without asking. A bare `skctl
    apply` asks which ones, in fzf if it is installed, otherwise a numbered
    list. `prompts.picker` in config.yaml fixes that choice.
    """
    if copy and symlink:
        print_error("--copy and --symlink cannot be used together.")
        sys.exit(1)

    config = load_config()
    target_preset = preset or config.get("default_preset", "default")
    if symlink:
        use_copy = False
    elif copy:
        use_copy = True
    else:
        use_copy = config.get("apply_mode", "copy") != "symlink"

    if global_apply:
        target_project = Path.home()
        is_global = True
    elif project:
        target_project = Path(project).expanduser().resolve()
        is_global = False
    else:
        target_project = Path.cwd()
        is_global = False

    recorded = (
        read_project_file(target_project) or load_applied().get(str(target_project), {})
        if dry_run
        else presets_for(target_project)
    )

    if resync:
        resync_project(target_project, recorded, dry_run=dry_run, force=force)
        return

    interactive = sys.stdin.isatty() and config.get("prompts", {}).get("ask_apply", True)

    if not project and not global_apply and interactive and preset is None and not resync:
        dest_choice = prompt_apply_destination(target_project)
        if dest_choice == "2":
            target_project = Path.home()
            is_global = True
            global_apply = True
            recorded = (
                load_applied().get(str(target_project), {})
                if dry_run
                else presets_for(target_project)
            )

    if all_presets and preset is None:
        apply_across_presets(
            target_project,
            config,
            agent,
            use_copy,
            force,
            explicit_pick=pick_skills or skill == SELECT_INTERACTIVELY,
            dry_run=dry_run,
            skill=None if skill == SELECT_INTERACTIVELY else skill,
            global_apply=is_global,
            yes=yes,
        )
        return

    applied_entire_preset = False
    # Which preset is always ours to ask; npx has no concept of them.
    if preset is None and interactive:
        available = (
            sorted(d.name for d in PRESETS_DIR.iterdir() if d.is_dir())
            if PRESETS_DIR.is_dir()
            else []
        )
        if not available:
            print_warn("No presets found.")
            console.print("Create one with: [header]skctl add <package> --preset <name>[/header]")
            return

        if skill is None and not all_presets and not pick_skills:
            apply_type = prompt_apply_type()
            if apply_type == "1":
                apply_across_presets(
                    target_project,
                    config,
                    agent,
                    use_copy,
                    force,
                    explicit_pick=True,
                    dry_run=dry_run,
                    global_apply=is_global,
                    yes=yes,
                )
                return
            applied_entire_preset = True
            default_choice = (
                next(iter(recorded))
                if len(recorded) == 1 and next(iter(recorded)) in available
                else None
            )
            if len(available) == 1:
                target_preset = available[0]
            else:
                target_preset = prompt_preset(
                    available,
                    target_project,
                    PRESETS_DIR,
                    include_all=False,
                    default_name=default_choice,
                )
        else:
            # What this project already uses is the likeliest answer, so offer it first.
            if len(recorded) == 1:
                target_preset = next(iter(recorded))
            if len(available) == 1:
                target_preset = available[0]
            elif len(available) > 1:
                default_choice = target_preset if target_preset in available else None
                target_preset = prompt_preset(
                    available, target_project, PRESETS_DIR, default_name=default_choice
                )

    # "All of them", from the preset prompt or --all-presets: the question becomes
    # which skills, across every preset at once, and each preset's share is applied
    # by an ordinary apply.
    if target_preset == ALL_PRESETS or (all_presets and preset is None):
        apply_across_presets(
            target_project,
            config,
            agent,
            use_copy,
            force,
            explicit_pick=pick_skills or skill == SELECT_INTERACTIVELY,
            dry_run=dry_run,
            skill=None if skill == SELECT_INTERACTIVELY else skill,
            global_apply=is_global,
            yes=yes,
        )
        return

    # Which skills is ours only for the symlink path. With --npx the selection is
    # left to `npx skills`, so don't ask here and don't send it a --skill filter.
    # Naming the preset on the command line is itself a choice: it applies every
    # skill in it with no further question, exactly like `-s` with nothing typed.
    # Only a bare `apply` (no preset named) or an explicit --pick still asks.
    if (
        skill is None
        and not npx
        and (pick_skills or (preset is None and interactive and not applied_entire_preset))
    ):
        skill = SELECT_INTERACTIVELY

    preset_dir = preset_path(target_preset)
    if not preset_dir.exists():
        if preset is not None:
            print_error(f"Preset '{target_preset}' not found at {preset_dir}")
            print_warn(
                f"You can create it by adding a skill: skctl add <package> --preset {target_preset}"
            )
            sys.exit(1)
        # Nobody named a preset, so this is the default one on a machine that has
        # never used it: an empty preset, not a failure.
        if dry_run:
            print_warn(f"Preset '{target_preset}' does not exist; nothing to apply.")
            return
        preset_dir.mkdir(parents=True, exist_ok=True)

    skills = get_preset_skills(preset_dir)
    if not skills:
        print_warn(f"Preset '{target_preset}' has no installed skills.")
        return

    if skill == SELECT_INTERACTIVELY:
        chosen = choose_skills(target_preset, skills, config, pick_skills, target_project)
        if not chosen:
            print_warn("Nothing picked.")
            return
    elif skill:
        chosen = [s.strip() for s in skill.split(",") if s.strip()]
    else:
        chosen = list(skills)

    unknown = [s for s in chosen if s not in skills]
    if unknown:
        print_error(f"Not in preset '{target_preset}': {', '.join(unknown)}")
        sys.exit(1)
    skills = {name: skills[name] for name in chosen}

    if not yes and sys.stdin.isatty() and not dry_run:
        is_home = is_global or target_project == Path.home()
        dest_label = "Global (~/)" if is_home else str(target_project)
        skill_count = len(skills)
        if skill_count <= 4:
            names_str = ", ".join(sorted(skills.keys()))
            prompt_msg = f"Apply preset '{target_preset}' ({names_str}) to {dest_label}?"
        else:
            prompt_msg = f"Apply preset '{target_preset}' ({skill_count} skills) to {dest_label}?"
        try:
            confirmed = Confirm.ask(prompt_msg, default=True, console=console)
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not confirmed:
            return

    if npx:
        filter_skills = skill is not None  # no -s means "let npx ask"
        if dry_run:
            print_header(f"Dry run: installing from '{target_preset}' via npx skills")
            for source in sorted({skills[name].parent for name in chosen}):
                args = ["add", str(source)]
                for name in chosen if filter_skills else []:
                    if skills[name].parent == source:
                        args.extend(["--skill", name])
                if agent:
                    args.extend(["--agent", "*" if agent == "all" else agent])
                if is_global:
                    args.append("-g")
                if use_copy:
                    args.append("--copy")
                console.print(
                    f"  Would run: npx skills {' '.join(shlex.quote(arg) for arg in args)}"
                )
            return
        target_project.mkdir(parents=True, exist_ok=True)
        before = skill_kinds(target_project, project_skill_dirs(target_project, config), skills)
        code = 0
        for source in sorted({skills[name].parent for name in chosen}):
            args = ["add", str(source)]
            for name in chosen if filter_skills else []:
                if skills[name].parent == source:
                    args.extend(["--skill", name])
            if agent:
                args.extend(["--agent", "*" if agent == "all" else agent])
            if is_global:
                args.append("-g")
            if use_copy:
                args.append("--copy")
            print_header(f"Installing from '{target_preset}' via npx skills ({source})")
            code = run_npx_skills(args, cwd=str(target_project)) or code
        record_npx_result(target_project, target_preset, preset_dir, skills, before, config)
        sys.exit(code)

    if agent and agent not in ("*", "all"):
        if (
            "/" in agent
            or "\\" in agent
            or ".." in agent
            or not re.match(r"^[a-zA-Z0-9_.-]+$", agent)
        ):
            print_error(f"Invalid agent name '{agent}': must be an alphanumeric identifier.")
            sys.exit(1)

    agent_map = get_agent_dir_map(config)
    if is_global or target_project == Path.home():
        if agent in ("*", "all"):
            dest_rel_dirs = list(dict.fromkeys(agent_map.values()))
        elif agent:
            dest_rel_dirs = [agent_map.get(agent, f".{agent}/skills")]
        elif config.get("default_agents"):
            dest_rel_dirs = list(
                dict.fromkeys(agent_map.get(a, f".{a}/skills") for a in config["default_agents"])
            )
        else:
            from skill_ctl.runner import get_detected_global_agents

            dest_rel_dirs = list(
                dict.fromkeys(
                    agent_map.get(a, f".{a}/skills") for a in get_detected_global_agents()
                )
            )
    else:
        if agent in ("*", "all"):
            dest_rel_dirs = list(dict.fromkeys(agent_map.values()))
        elif agent:
            dest_rel_dirs = [agent_map.get(agent, f".{agent}/skills")]
        else:
            dest_rel_dirs = config.get("apply_targets", DEFAULT_TARGETS)

    owned = _replaceable_copies(target_project, recorded, target_preset, skills, dest_rel_dirs)
    edited = {} if force else _edited_copies(target_project, recorded, target_preset, skills)
    owned -= set(edited)
    if dry_run:
        preview_apply(
            target_project, target_preset, skills, dest_rel_dirs, use_copy, force, owned, edited
        )
        return
    _promote_surviving_internal_links(
        target_project, recorded, skills, dest_rel_dirs, use_copy, force, owned
    )
    link_skills(
        target_project,
        target_preset,
        skills,
        dest_rel_dirs,
        use_copy,
        force=force,
        owned=owned,
        edited=edited,
    )


def _edited_copies(
    target_project: Path, recorded: dict, target_preset: str, skills: dict[str, Path]
) -> dict[str, str]:
    """This preset's copies that replacing could lose local edits from, and why."""
    entry = recorded.get(target_preset) or {}
    digests = recorded_digests(entry)
    edited = {}
    for rel_path in owned_copies(recorded, target_preset):
        rel_dir, name = Path(rel_path).parent.as_posix(), Path(rel_path).name
        if name not in skills or not skill_destination_is_safe(target_project, rel_dir, name):
            continue
        copy = target_project / rel_dir / name
        if copy.is_symlink() or not copy.exists():
            continue
        if not is_pristine_copy(copy, skills[name], digests.get(rel_path)):
            edited[rel_path] = (
                "it has local changes"
                if rel_path in digests
                else "it differs from the preset and may have local changes"
            )
    return edited


def _replaceable_copies(
    target_project: Path,
    recorded: dict,
    target_preset: str,
    skills: dict[str, Path],
    dest_rel_dirs: list[str],
) -> set[str]:
    """Copies this apply may overwrite: this preset's copies plus unmodified copies from other presets."""
    owned = owned_copies(recorded, target_preset)
    planned = {f"{rel_dir}/{name}" for rel_dir in dest_rel_dirs for name in skills}
    for other_name, other_entry in recorded.items():
        if other_name == target_preset:
            continue
        overlap = set(other_entry.get("copies", [])) & planned
        if not overlap:
            continue
        other_dir = preset_path(other_name)
        other_skills = get_preset_skills(other_dir) if other_dir.exists() else {}
        digests = recorded_digests(other_entry)
        for rel_path in overlap:
            rel_dir = Path(rel_path).parent.as_posix()
            skill_name = Path(rel_path).name
            if not skill_destination_is_safe(target_project, rel_dir, skill_name):
                continue
            if is_pristine_copy(
                target_project / rel_dir / skill_name,
                other_skills.get(skill_name),
                digests.get(rel_path),
            ):
                owned.add(rel_path)
    return owned


def _promote_surviving_internal_links(
    target_project: Path,
    recorded: dict,
    skills: dict[str, Path],
    dest_rel_dirs: list[str],
    use_copy: bool,
    force: bool,
    owned: set[str],
) -> None:
    """Promote any internal symlink that would be broken or hijacked by replacing its target."""
    planned = {f"{rel_dir}/{name}" for rel_dir in dest_rel_dirs for name in skills}
    for skill_name in sorted(skills):
        for rel_dir in ordered_targets(dest_rel_dirs, use_copy):
            rel_path = f"{rel_dir}/{skill_name}"
            if not (force or rel_path in owned):
                continue
            if not skill_destination_is_safe(target_project, rel_dir, skill_name):
                continue
            destination = target_project / rel_dir / skill_name
            if not (destination.is_dir() and not destination.is_symlink()):
                continue
            try:
                dest_resolved = destination.resolve()
            except OSError:
                continue
            by_preset: dict[str, list[tuple[str, Path]]] = {}
            for p_name, p_entry in recorded.items():
                for il_path in p_entry.get("internal_links", []):
                    if il_path in planned:
                        continue
                    il_dir = Path(il_path).parent.as_posix()
                    il_name = Path(il_path).name
                    if not skill_destination_is_safe(target_project, il_dir, il_name):
                        continue
                    link_path = target_project / il_dir / il_name
                    try:
                        if link_path.is_symlink() and link_path.resolve() == dest_resolved:
                            by_preset.setdefault(p_name, []).append((il_path, link_path))
                    except OSError:
                        continue
            digest = next(
                (
                    recorded_digests(entry)[rel_path]
                    for entry in recorded.values()
                    if rel_path in recorded_digests(entry)
                ),
                None,
            )
            for p_name, survivors in by_preset.items():
                promoted_rel, promoted_path = survivors[0]
                try:
                    with tempfile.TemporaryDirectory(
                        prefix=".skctl-promote-",
                        dir=promoted_path.parent,
                        ignore_cleanup_errors=True,
                    ) as temporary:
                        staged = Path(temporary) / promoted_path.name
                        shutil.copytree(destination, staged)
                        replace_directory_atomically(staged, promoted_path)
                    for _, extra_link in survivors[1:]:
                        extra_link.unlink()
                        extra_link.symlink_to(
                            os.path.relpath(promoted_path, extra_link.parent),
                            target_is_directory=True,
                        )
                    promote_internal_copy(target_project, p_name, promoted_rel, digest)
                except OSError:
                    continue


def apply_across_presets(
    target_project: Path,
    config: dict,
    agent: Optional[str] = None,
    use_copy: bool = False,
    force: bool = False,
    explicit_pick: bool = True,
    dry_run: bool = False,
    skill: Optional[str] = None,
    global_apply: bool = False,
    yes: bool = False,
) -> None:
    """Choose skills from every preset at once, then apply each preset's share.

    The preset a skill lives in is filing, not something you should have to remember
    before you can ask for it. Applying goes back through `apply` per preset, so
    every guard and the record behave exactly as they do otherwise.
    """
    rows = []
    for directory in (
        sorted(d for d in PRESETS_DIR.iterdir() if d.is_dir()) if PRESETS_DIR.is_dir() else []
    ):
        rows.extend(rows_for(directory.name, get_preset_skills(directory)))
    if not rows:
        print_warn("No skills in any preset yet.")
        console.print("Add one with: [header]skctl add <package> --preset <name>[/header]")
        return

    is_home = global_apply or target_project == Path.home()
    dest_label = "Global (~/)" if is_home else str(target_project)

    if skill:
        wanted = {s.strip() for s in skill.split(",") if s.strip()}
        matched_rows = [row for row in rows if row["skill"] in wanted]
        if not matched_rows:
            print_warn(f"Skill '{skill}' not found in any preset.")
            return
        if len(matched_rows) == len(wanted):
            chosen = matched_rows
        elif sys.stdin.isatty() and wants_picker(config, explicit_pick):
            header = (
                f"\x1b[1;36mAll presets\x1b[0m\n"
                f"\x1b[2mApplying to\x1b[0m  \x1b[2;32m{dest_label}\x1b[0m\n"
                f"{DEFAULT_HEADER}"
            )
            chosen = pick(matched_rows, header=header)
        elif sys.stdin.isatty():
            chosen = pick_from_labels(matched_rows)
        else:
            seen = set()
            chosen = []
            for row in matched_rows:
                if row["skill"] not in seen:
                    seen.add(row["skill"])
                    chosen.append(row)
    else:
        print_header(f"{len(rows)} skills across {len({row['preset'] for row in rows})} presets")
        header = (
            f"\x1b[1;36mAll presets\x1b[0m\n"
            f"\x1b[2mApplying to\x1b[0m  \x1b[2;32m{dest_label}\x1b[0m\n"
            f"{DEFAULT_HEADER}"
        )
        chosen = (
            pick(rows, header=header)
            if wants_picker(config, explicit_pick)
            else pick_from_labels(rows)
        )
    if not chosen:
        print_warn("Nothing picked.")
        return

    by_preset = {}
    for row in chosen:
        by_preset.setdefault(row["preset"], []).append(row["skill"])

    if not yes and sys.stdin.isatty() and not dry_run:
        prompt_msg = f"Apply {len(chosen)} skill{'s' if len(chosen) != 1 else ''} across {len(by_preset)} preset{'s' if len(by_preset) != 1 else ''} to {dest_label}?"
        try:
            confirmed = Confirm.ask(prompt_msg, default=True, console=console)
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not confirmed:
            return

    for preset, names in sorted(by_preset.items()):
        apply(
            preset=preset,
            skill=",".join(sorted(names)),
            project=str(target_project) if not is_home else None,
            global_apply=is_home,
            agent=agent,
            copy=use_copy,
            symlink=not use_copy,
            force=force,
            dry_run=dry_run,
            yes=True,
        )


def choose_skills(
    preset: str,
    skills: dict,
    config: dict,
    explicit_pick: bool,
    target_project: Path,
) -> list:
    """Ask which of a preset's skills to apply.

    fzf when it can run, so you can read a SKILL.md in the preview pane before
    taking it; the numbered list otherwise, which is all a pipe or a bare terminal
    can offer.
    """
    if wants_picker(config, explicit_pick):
        header = (
            f"\x1b[1;36m{preset}\x1b[0m\n"
            f"\x1b[2mApplying to\x1b[0m  \x1b[2;32m{target_project}\x1b[0m\n"
            f"{DEFAULT_HEADER}"
        )
        return [row["skill"] for row in pick(rows_for(preset, skills), header)]
    return prompt_skills(sorted(skills))


def record_npx_result(
    project: Path,
    preset: str,
    preset_dir: Path,
    skills: dict[str, Path],
    before: dict,
    config: dict,
) -> None:
    """Record what `npx skills` installed, by comparing the project with `before`.

    npx picks the skills and the agent directories itself and may link or copy, so
    there is nothing to write down until it has run. Anything that appeared, or
    changed from a link to a directory or back, came from this run; a skill that was
    already sitting there untouched is not this preset's to claim.

    The directories are looked up again here, because the one npx chose may not have
    existed when the run started.
    """
    after = skill_kinds(project, project_skill_dirs(project, config), skills)
    landed = {}
    targets = []
    copies = False
    placed = set()
    copied_paths = set()
    for (rel_dir, name), kind in sorted(after.items()):
        path = project / rel_dir / name
        unchanged = before.get((rel_dir, name)) == kind
        if unchanged and not links_into_preset(path, preset_dir):
            continue
        landed[name] = skills[name]
        if rel_dir not in targets:
            targets.append(rel_dir)
        copies = copies or kind != "link"
        relative_path = f"{rel_dir}/{name}"
        placed.add(relative_path)
        if kind != "link":
            copied_paths.add(relative_path)

    if not landed:
        return
    # `unapply` reads this to find them again, and a copy still needs --force,
    # exactly as one made by `apply --copy` does.
    record_apply(
        project,
        preset,
        landed,
        targets,
        "copy" if copies else "symlink",
        placed=placed,
        copies=copied_paths,
        digests={path: digest for path in copied_paths if (digest := copy_digest(project / path))},
    )
    print_success(
        f"Recorded {len(landed)} skill{'s' if len(landed) != 1 else ''} from '{preset}' in {PROJECT_FILE}"
    )


def exit_on_apply_failure(failure: Optional[tuple[str, OSError]]) -> None:
    if failure is not None:
        path, error = failure
        print_error(f"Could not install {path}.")
        console.print(str(error), markup=False)
        sys.exit(1)


def link_skills(
    target_project: Path,
    target_preset: str,
    skills: dict[str, Path],
    dest_rel_dirs: list,
    use_copy: bool,
    force: bool = False,
    owned: Optional[set] = None,
    edited: Optional[dict[str, str]] = None,
) -> None:
    """Present and record the result of the filesystem linker."""
    is_home = target_project == Path.home()
    target_label = "globally" if is_home else f"to {target_project}"
    print_header(f"Applying preset '{target_preset}' ({len(skills)} skills) {target_label}")
    edited = edited or {}
    result = apply_skills(target_project, skills, dest_rel_dirs, use_copy, force, owned, edited)
    prefix = "~/" if is_home else ""
    for path in result.edited:
        print_warn(f"Kept {prefix}{path}: {edited[path]} (--force replaces it)")
    for path in result.kept:
        if not skill_destination_is_safe(
            target_project, Path(path).parent.as_posix(), Path(path).name
        ):
            print_warn(f"Skipped {prefix}{path}: escapes project boundary.")
        else:
            print_warn(f"Kept existing {prefix}{path} (not a link; --force replaces it)")
    verb = "Copied" if result.copied else "Linked"
    dest_labels = [f"~/{d}" for d in dest_rel_dirs] if is_home else dest_rel_dirs
    refreshed = len(set(result.applied) - {Path(path).name for path in result.edited})
    if refreshed or (result.failure is None and not result.edited):
        print_success(
            f"{verb} {refreshed} skill{'s' if refreshed != 1 else ''} into {', '.join(dest_labels)}"
        )
    if result.applied:
        record_apply(
            target_project,
            target_preset,
            result.applied,
            dest_rel_dirs,
            "copy" if result.copied else "symlink",
            placed=result.placed,
            copies=result.copies,
            internal_links=result.internal_links,
            digests=result.digests,
        )
    exit_on_apply_failure(result.failure)


def resync_project(
    target_project: Path, recorded: dict, dry_run: bool = False, force: bool = False
) -> None:
    """Re-apply exactly what the project already has, after the presets changed."""
    if not recorded:
        print_warn(f"No preset is recorded as applied to {target_project}.")
        console.print("Apply one first: [header]skctl apply <preset>[/header]")
        return

    for preset_name, entry in sorted(recorded.items()):
        preset_dir = preset_path(preset_name)
        if not preset_dir.exists():
            print_warn(
                f"Preset '{preset_name}' is gone; skipping. Clean up with: skctl doctor --fix"
            )
            continue
        available = get_preset_skills(preset_dir)
        # A skill dropped from the preset since is simply no longer applied; a new
        # one is not added, because the record says which skills this project chose.
        wanted = {name: available[name] for name in entry.get("skills", []) if name in available}
        missing = [name for name in entry.get("skills", []) if name not in available]
        if missing:
            print_warn(f"No longer in '{preset_name}': {', '.join(missing)}")
        if not wanted:
            continue
        edited = {} if force else _edited_copies(target_project, recorded, preset_name, wanted)
        owned = owned_copies(recorded, preset_name) - set(edited)
        per_skill_targets: dict[tuple[str, bool], list[str]] = {}
        for path in recorded_placements(entry, DEFAULT_TARGETS):
            placement = Path(path)
            name = placement.name
            if name not in wanted:
                continue
            target = placement.parent.as_posix()
            # Older records may still claim links a later apply gave to another preset.
            destination = target_project / target / name
            if not links_into_preset(destination, preset_dir) and any(
                links_into_preset(destination, preset_path(other))
                for other in recorded
                if other != preset_name
            ):
                print_warn(f"Kept {target}/{name}: linked to another preset.")
                continue
            use_copy = placement_mode(entry, target, name) == "copy"
            targets_for_skill = per_skill_targets.setdefault((name, use_copy), [])
            if target not in targets_for_skill:
                targets_for_skill.append(target)

        grouped: dict[tuple[tuple[str, ...], bool], dict[str, Path]] = {}
        for (name, use_copy), targets in per_skill_targets.items():
            key = (tuple(ordered_targets(targets, use_copy)), use_copy)
            grouped.setdefault(key, {})[name] = wanted[name]

        for (targets, use_copy), selected in grouped.items():
            if not selected:
                continue
            if dry_run:
                preview_apply(
                    target_project,
                    preset_name,
                    selected,
                    list(targets),
                    use_copy,
                    force,
                    owned,
                    edited,
                )
            else:
                link_skills(
                    target_project,
                    preset_name,
                    selected,
                    list(targets),
                    use_copy,
                    force=force,
                    owned=owned,
                    edited=edited,
                )


def unapply(
    preset: Annotated[Optional[str], typer.Argument()] = None,
    agent: Annotated[
        Optional[str],
        typer.Option(
            "--agent",
            "-a",
            help="Detach from one agent only (e.g. universal, claude, cursor, or 'all').",
        ),
    ] = None,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project", "-p", help="Target project directory (default: current directory)."
        ),
    ] = None,
    global_unapply: Annotated[
        bool,
        typer.Option(
            "--global", "-g", help="Remove preset skills from global user agent directories."
        ),
    ] = False,
    skill: Annotated[
        Optional[str],
        typer.Option("--skill", "-s", help="Only unapply these skills (comma-separated)."),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force", "-f", help="Also delete real directories, such as those --copy made."
        ),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip the confirmation prompt.")] = False,
) -> None:
    """Remove a preset's skills from the project or global agent directories.

    With no preset named, it removes what `apply` recorded for this project, or
    the default preset if there is no record. It deletes only what the preset
    put there, then removes the agent directories it emptied and its entries in
    skills-lock.json.
    """
    config = load_config()
    interactive = sys.stdin.isatty() and config.get("prompts", {}).get("ask_apply", True)

    if not project and not global_unapply and interactive:
        dest_choice = prompt_apply_destination(Path.cwd())
        if dest_choice == "2":
            global_unapply = True

    if global_unapply:
        target_project = Path.home()
    else:
        target_project = Path(project).expanduser().resolve() if project else Path.cwd()

    if preset:
        chosen_presets = [preset]
    else:
        recorded = presets_for(target_project)
        chosen_presets = sorted(recorded)
        if not chosen_presets:
            # Check if any preset has links into target_project
            detected = []
            if PRESETS_DIR.is_dir():
                target_dirs = project_skill_dirs(target_project, config)
                for p in sorted(PRESETS_DIR.iterdir()):
                    if not p.is_dir():
                        continue
                    for rel_dir in target_dirs:
                        dir_path = target_project / rel_dir
                        if dir_path.is_dir():
                            for s in dir_path.iterdir():
                                if links_into_preset(s, p):
                                    detected.append(p.name)
                                    break
            chosen_presets = sorted(set(detected))

        if not chosen_presets:
            loc_label = "Global (~/)" if target_project == Path.home() else str(target_project)
            print_warn(f"Nothing is currently applied to {loc_label}.")
            return

    skill_list = [s.strip() for s in skill.split(",") if s.strip()] if skill else None

    if not yes and sys.stdin.isatty():
        label = ", ".join(chosen_presets)
        loc_label = "Global (~/)" if target_project == Path.home() else str(target_project)
        if skill_list:
            prompt_msg = f"Remove skill{'s' if len(skill_list) != 1 else ''} ({', '.join(skill_list)}) in preset{'s' if len(chosen_presets) != 1 else ''} '{label}' from {loc_label}?"
        else:
            prompt_msg = f"Remove preset{'s' if len(chosen_presets) != 1 else ''} '{label}' from {loc_label}?"
        try:
            confirmed = Confirm.ask(
                prompt_msg,
                default=False,
                console=console,
            )
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not confirmed:
            return

    for name in chosen_presets:
        unapply_one(
            name, target_project, agent, force, config, named=bool(preset), skill_filter=skill_list
        )


def unapply_one(
    target_preset: str,
    target_project: Path,
    agent: Optional[str],
    force: bool,
    config: dict,
    named: bool = True,
    skill_filter: Optional[Iterable[str]] = None,
) -> None:
    preset_dir = preset_path(target_preset)
    all_recorded = presets_for(target_project)
    entry = all_recorded.get(target_preset) or {}
    # What `apply` put here, which is not the same as what the preset holds now:
    # a skill dropped from the preset since still has a copy or a link in the
    # project, and only the record can still name it.
    recorded_names = set(entry.get("skills", []))

    if not preset_dir.exists():
        if not entry:
            # Only worth an error when the user picked this preset themselves; the
            # fallback to the default one landing on an absent preset means there
            # is simply nothing applied here.
            if named:
                print_error(f"Preset '{target_preset}' not found at {preset_dir}")
                sys.exit(1)
            print_warn(f"Nothing from preset '{target_preset}' is applied to {target_project}.")
            return
        print_warn(f"Preset '{target_preset}' is gone; removing what it left here.")

    skills = get_preset_skills(preset_dir) if preset_dir.exists() else {}
    names = sorted(set(skills) | recorded_names)
    all_names = list(names)
    if skill_filter:
        fset = set(skill_filter)
        names = [n for n in names if n in fset]
    if not names:
        if skill_filter:
            print_warn(f"None of the specified skills found in preset '{target_preset}'.")
        else:
            print_warn(f"No skills recorded in preset '{target_preset}'.")
        return

    agent_map = get_agent_dir_map(config)
    remaining_dirs = list(
        dict.fromkeys(project_skill_dirs(target_project, config) + list(entry.get("targets", [])))
    )
    if agent and agent not in ("*", "all"):
        if (
            "/" in agent
            or "\\" in agent
            or ".." in agent
            or not re.match(r"^[a-zA-Z0-9_.-]+$", agent)
        ):
            print_error(f"Invalid agent name '{agent}': must be an alphanumeric identifier.")
            sys.exit(1)
        target_dirs = [agent_map.get(agent, f".{agent}/skills")]
    else:
        # No agent, or '*'/'all' as accepted by `apply`: sweep every directory this
        # project actually has, plus any the record names that are already gone.
        target_dirs = remaining_dirs

    is_home = target_project == Path.home()
    target_label = "globally (~/)" if is_home else f"from project at {target_project}"
    print_header(f"Removing preset '{target_preset}' skills {target_label}")
    removed = 0
    skipped = 0
    emptied = set()
    removed_names = set()
    left_behind = set()
    per_skill = len(names) <= LIST_LIMIT
    entry_copies = set(entry.get("copies", []))
    internal_link_paths = set(entry.get("internal_links", []))
    entry_digests = recorded_digests(entry)
    promoted_copies: dict[str, str] = {}
    target_dir_set = set(target_dirs)
    single_agent_detach = bool(agent and agent not in ("*", "all"))

    def _is_unmodified_recorded_copy(rel_dir: str, skill_name: str, target: Path) -> bool:
        rel_path = f"{rel_dir}/{skill_name}"
        return rel_path in entry_copies and is_pristine_copy(
            target, skills.get(skill_name), entry_digests.get(rel_path)
        )

    def _is_ours_link(path: Path, skill_name: str, rel_dir: Optional[str] = None) -> bool:
        source = skills.get(skill_name)
        if links_into_preset(path, preset_dir) or (
            source is not None and path.is_symlink() and path.resolve() == source.resolve()
        ):
            return True
        if rel_dir and path.is_symlink() and f"{rel_dir}/{skill_name}" in internal_link_paths:
            if single_agent_detach or not path.exists():
                return True
            try:
                resolved = path.resolve()
                rel_target = resolved.relative_to(target_project.resolve()).as_posix()
                canonical_dir = Path(rel_target).parent.as_posix()
            except (OSError, ValueError):
                return False
            return canonical_dir in target_dir_set and _is_unmodified_recorded_copy(
                canonical_dir, skill_name, target_project / canonical_dir / skill_name
            )
        return False

    def _links_into_other_preset(path: Path, skill_name: str) -> bool:
        return (
            path.is_symlink()
            and not _is_ours_link(path, skill_name)
            and PRESETS_DIR.is_dir()
            and links_into_preset(path, PRESETS_DIR)
        )

    from rich.progress import track

    for skill_name in track(
        names,
        description="Removing skills",
        console=console,
        transient=True,
        disable=per_skill,
    ):
        gone = []
        for rel_dir in target_dirs:
            if not skill_destination_is_safe(target_project, rel_dir, skill_name):
                print_warn(f"Skipping {rel_dir}/{skill_name}: escapes project boundary.")
                skipped += 1
                continue
            target = target_project / rel_dir / skill_name
            if not (target.is_symlink() or target.exists()):
                continue

            # Only delete what this preset put here. A same-named skill installed
            # directly, or linked from another preset, is not ours to remove.
            # Recorded copies matching the preset source byte-for-byte can be
            # unapplied cleanly without --force; locally modified or orphaned
            # copies still require --force.
            ours = _is_ours_link(target, skill_name, rel_dir)
            unmodified_copy = (
                not ours
                and not target.is_symlink()
                and target.is_dir()
                and _is_unmodified_recorded_copy(rel_dir, skill_name, target)
            )
            other_preset_link = _links_into_other_preset(target, skill_name)
            owned_by_other = any(
                other_name != target_preset
                and placement_mode(other_entry, rel_dir, skill_name) is not None
                for other_name, other_entry in all_recorded.items()
            )
            recorded_mode = placement_mode(entry, rel_dir, skill_name)
            recorded_here = recorded_mode is not None
            if other_preset_link or owned_by_other:
                why = "linked to another preset" if other_preset_link else "owned by another preset"
                print_warn(f"Skipping {rel_dir}/{skill_name} ({why})")
                skipped += 1
                continue

            can_force_delete = force and recorded_here
            if not (ours or unmodified_copy or can_force_delete):
                if recorded_here:
                    if recorded_mode == "copy":
                        if (
                            target.is_dir()
                            and not target.is_symlink()
                            and skills.get(skill_name) is not None
                        ):
                            why = f"copy differs from '{target_preset}'"
                        else:
                            why = f"a copy from '{target_preset}'"
                    else:
                        why = f"not a link into '{target_preset}'"
                    print_warn(f"Skipping {rel_dir}/{skill_name} ({why}; use --force)")
                    skipped += 1
                    left_behind.add(skill_name)
                else:
                    why = (
                        f"not placed by '{target_preset}'"
                        if force
                        else f"not a link into '{target_preset}'"
                    )
                    print_warn(f"Skipping {rel_dir}/{skill_name} ({why})")
                    skipped += 1
                continue

            if target.is_dir() and not target.is_symlink():
                # If another agent folder that stays applied holds an internal symlink
                # pointing at this copy, promote it to own the real files first.
                survivors: list[tuple[str, Path]] = []
                try:
                    target_resolved = target.resolve()
                    for other_dir in remaining_dirs:
                        if other_dir in target_dir_set:
                            continue
                        if not skill_destination_is_safe(target_project, other_dir, skill_name):
                            continue
                        other_path = target_project / other_dir / skill_name
                        if other_path.is_symlink() and other_path.resolve() == target_resolved:
                            survivors.append((other_dir, other_path))
                except OSError:
                    survivors = []
                if survivors:
                    promoted_dir, promoted_path = survivors[0]
                    promoted_path.unlink()
                    shutil.move(str(target), str(promoted_path))
                    if f"{promoted_dir}/{skill_name}" in internal_link_paths:
                        promoted_copies[f"{promoted_dir}/{skill_name}"] = f"{rel_dir}/{skill_name}"
                    for _, extra_link in survivors[1:]:
                        extra_link.unlink()
                        extra_link.symlink_to(
                            os.path.relpath(promoted_path, extra_link.parent),
                            target_is_directory=True,
                        )
                else:
                    shutil.rmtree(target)
            else:
                target.unlink()
            gone.append(rel_dir)
            emptied.add(target.parent)
            removed_names.add(skill_name)
            removed += 1

        if per_skill and gone:
            print_success(f"{skill_name} removed from {', '.join(gone)}")

    # Don't leave the agent directories behind as empty shells.
    for directory in emptied:
        pruned = prune_empty_dirs(directory, target_project)
        if pruned:
            print_success(f"Removed empty {pruned.relative_to(target_project)}/")

    remaining_paths: set[str] = set()
    still_present_on_disk: set[str] = set()
    for directory in remaining_dirs:
        for name in all_names:
            candidate = target_project / directory / name
            if not (candidate.exists() or candidate.is_symlink()):
                continue
            still_present_on_disk.add(name)
            if _links_into_other_preset(candidate, name):
                continue
            if (
                _is_ours_link(candidate, name, directory)
                or placement_mode(entry, directory, name) is not None
            ):
                remaining_paths.add(f"{directory}/{name}")
    left_behind.update(Path(path).name for path in remaining_paths)
    unlocked = prune_lockfile(target_project, removed_names - still_present_on_disk)
    if unlocked:
        print_success(f"Dropped {unlocked} entries from skills-lock.json")

    if left_behind:
        # The record is the only thing that can still name what stayed - a copy of
        # a skill the preset has since dropped has nothing else pointing at it - so
        # keep the entry, naming just those, until a --force run clears them.
        keep_only(
            target_project,
            target_preset,
            left_behind,
            placements=remaining_paths,
            promoted_copies=promoted_copies,
        )
    else:
        forget_apply(target_project, target_preset)
    print_header(f"Unapplied preset '{target_preset}' ({removed} removed, {skipped} skipped).")
