"""Direct skill commands wrapping npx skills (add, list, remove, update)."""

import re
import shutil
import sys
from pathlib import Path
from typing import Annotated, Optional, Union

import typer
from rich.markup import escape
from rich.prompt import Confirm

from skill_ctl.backup import maybe_auto_push
from skill_ctl.config import (
    all_target_dirs,
    global_skill_dirs,
    load_config,
    project_skill_dirs,
    valid_preset_name,
)
from skill_ctl.constants import PRESETS_DIR
from skill_ctl.core.linker import prune_empty_dirs, prune_lockfile, skill_destination_is_safe
from skill_ctl.picker import DEFAULT_HEADER, pick, rows_for, wants_picker
from skill_ctl.presets import (
    ensure_preset_dir,
    get_preset_skills,
    preset_path,
    remove_skills_from_preset,
)
from skill_ctl.prompts import prompt_destination, prompt_skills
from skill_ctl.runner import get_detected_global_agents, run_npx_skills
from skill_ctl.ui import console, print_error, print_header, print_success, print_warn


def add(
    package: Annotated[
        Optional[str],
        typer.Argument(
            help="Package name or GitHub repo from skills.sh (e.g. owner/repo). Omit to search skills.sh interactively."
        ),
    ] = None,
    preset: Annotated[
        Optional[str],
        typer.Option(
            "--preset", "-P", help="Preset to install into (~/.skill-ctl/presets/<name>/)."
        ),
    ] = None,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project",
            "-p",
            help="Project path to install directly into (default: current directory).",
        ),
    ] = None,
    global_install: Annotated[
        bool, typer.Option("--global", "-g", help="Install globally instead of project-level.")
    ] = False,
    skill: Annotated[
        Optional[str], typer.Option("--skill", "-s", help="Specific skill name to install.")
    ] = None,
    agent: Annotated[
        Optional[str],
        typer.Option(
            "--agent",
            "-a",
            help="Target agent for project/global installs; presets always use shared storage.",
        ),
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompts.")] = False,
    copy: Annotated[
        bool, typer.Option("--copy", "-c", help="Copy files instead of symlinking.")
    ] = False,
    all_skills: Annotated[
        bool,
        typer.Option(
            "--all", help="Install all skills; project/global installs also target all agents."
        ),
    ] = False,
    full_depth: Annotated[
        bool, typer.Option("--full-depth", help="Search all subdirectories for SKILL.md.")
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output machine-readable JSON.")
    ] = False,
) -> None:
    """Add a skill package from skills.sh (or Git repo). Can target a preset, project, or global."""
    if package is None and not sys.stdin.isatty():
        print_error("Adding a skill requires a terminal or a package name.")
        sys.exit(1)

    config = load_config()
    default_dest = config.get("default_destination", "prompt")
    ask_dest = config.get("prompts", {}).get("ask_destination", True)
    default_preset_name = config.get("default_preset", "default")

    if package is None and sys.stdin.isatty():
        console.print("[dim]No skill package specified. Find and install from skills.sh:[/dim]")

    # If no destination flag was provided, determine target from config or prompt
    if preset is None and not global_install and project is None:
        if default_dest == "global":
            global_install = True
        elif default_dest == "project":
            project = "."
        elif default_dest == "preset":
            preset = default_preset_name
        elif ask_dest and sys.stdin.isatty() and not yes:
            preset, project_flag, global_install = prompt_destination(
                PRESETS_DIR, default_preset=default_preset_name, target_project=Path.cwd()
            )
            if project_flag:
                project = "."
            elif preset is None and not global_install:
                return
        else:
            preset = default_preset_name

    if package is None:
        from skill_ctl.search import search

        search(preset=preset, project=project, global_only=global_install, remote_only=True)
        return

    if agent and agent not in ("*", "all"):
        if (
            "/" in agent
            or "\\" in agent
            or ".." in agent
            or not re.match(r"^[a-zA-Z0-9_.-]+$", agent)
        ):
            print_error(f"Invalid agent name '{agent}': must be an alphanumeric identifier.")
            sys.exit(1)

    # Smart Headless Driver: Pre-resolve skills and agents when not explicitly provided
    resolved_skills = [skill] if skill else []
    resolved_agents = [agent] if agent else []

    if not skill and not all_skills and "@" not in package and sys.stdin.isatty() and not yes:
        from skill_ctl.catalog import choose_repo_skills, fetch_repo_skills

        try:
            repo_skills = fetch_repo_skills(package)
            if len(repo_skills) == 1:
                console.print(
                    f"[dim]Found 1 skill in {package}: [bold]{repo_skills[0]}[/bold][/dim]"
                )
                resolved_skills = [repo_skills[0]]
            elif len(repo_skills) > 1:
                picked = choose_repo_skills(package, repo_skills)
                if not picked:
                    console.print("[dim]No skills selected. Aborted.[/dim]")
                    return
                resolved_skills = picked
        except Exception:
            pass

    if preset:
        resolved_agents = ["universal"]
    elif not agent and not config.get("default_agents"):
        if global_install:
            resolved_agents = get_detected_global_agents()
        else:
            target_path = Path(project).expanduser().resolve() if project else Path.cwd()
            detected_project_agents = []
            if (target_path / ".agents").is_dir():
                detected_project_agents.append("universal")
            if (target_path / ".claude").is_dir():
                detected_project_agents.append("claude-code")
            if (target_path / ".cursor").is_dir():
                detected_project_agents.append("cursor")
            if (target_path / ".codex").is_dir():
                detected_project_agents.append("codex")
            if (target_path / ".windsurf").is_dir() or (
                target_path / ".codeium" / "windsurf"
            ).is_dir():
                detected_project_agents.append("windsurf")
            if (target_path / ".hermes").is_dir():
                detected_project_agents.append("hermes")
            if (target_path / ".github").is_dir():
                detected_project_agents.append("github-copilot")
            resolved_agents = detected_project_agents if detected_project_agents else ["universal"]
    elif not agent and config.get("default_agents"):
        resolved_agents = list(config["default_agents"])

    npx_args = [package]
    for s in resolved_skills:
        npx_args.extend(["--skill", s])
    for a in resolved_agents:
        npx_args.extend(["--agent", a])

    # If both skills and agents were pre-resolved, drive npx skills headlessly (-y)
    drive_headless = (bool(resolved_skills) or all_skills or "@" in package) and bool(
        resolved_agents
    )

    # Pass -y if requested or if driving headlessly
    if yes or drive_headless:
        npx_args.append("-y")

    if copy:
        npx_args.append("--copy")
    if all_skills:
        if preset:
            npx_args.extend(["--skill", "*"])
        else:
            npx_args.append("--all")
    if full_depth:
        npx_args.append("--full-depth")
    if json_output:
        npx_args.append("--json")

    if preset:
        preset_dir = ensure_preset_dir(preset)
        print_header(f"Adding skill to preset '{preset}' (~/.skill-ctl/presets/{preset})")
        code = run_npx_skills(["add"] + npx_args, cwd=str(preset_dir))
        if code == 0:
            maybe_auto_push(f"add {package} to {preset}")
    else:
        if global_install:
            npx_args.append("-g")
            target_cwd = Path.cwd()
        else:
            target_path = Path(project).expanduser().resolve() if project else Path.cwd()
            target_path.mkdir(parents=True, exist_ok=True)
            target_cwd = target_path
            if str(target_cwd) != str(Path.cwd()):
                print_header(f"Adding skill to project at {target_cwd}")
        code = run_npx_skills(["add"] + npx_args, cwd=str(target_cwd))

    if code != 0:
        sys.exit(code)


from skill_ctl.scanner import (  # noqa: F401
    AGENT_NAME_EXPANSIONS,
    _display_path,
    _format_agents_summary,
    scan_installed_skills,
)


def list_skills(
    preset: Annotated[
        Optional[str], typer.Option("--preset", "-P", help="Preset to inspect skills for.")
    ] = None,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project",
            "-p",
            help="Inspect skills for a specific project directory (default: current directory).",
        ),
    ] = None,
    global_list: Annotated[
        bool, typer.Option("--global", "-g", help="List global skills.")
    ] = False,
    agent: Annotated[
        Optional[str],
        typer.Option(
            "--agent", "-a", help="Filter by agent (e.g. universal, claude-code, cursor)."
        ),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Output as JSON.")] = False,
    npx: Annotated[
        bool, typer.Option("--npx", help="Use npx skills' original list implementation.")
    ] = False,
) -> None:
    """List installed skills in current project, a preset, or global."""
    if preset:
        p = preset_path(preset)
        if not p.exists():
            print_error(f"Preset '{preset}' not found.")
            sys.exit(1)
        skills = get_preset_skills(p)
        print_header(f"Skills in preset '{preset}':")
        for s in sorted(skills.keys()):
            console.print(f"  [choice]- {s}[/choice]")
        return

    if npx:
        args = ["list"]
        if global_list:
            args.append("-g")
        if agent:
            args.extend(["--agent", agent])
        if json_output:
            args.append("--json")
        target_cwd = Path(project).expanduser().resolve() if project else Path.cwd()
        code = run_npx_skills(args, cwd=str(target_cwd))
        if code != 0:
            sys.exit(code)
        return

    import json
    import warnings

    if shutil.which("npx") is None:
        warnings.warn("'npx' not found on PATH. Install Node.js and retry.", RuntimeWarning)
        sys.exit(1)

    target_root = (
        Path.home()
        if global_list
        else (Path(project).expanduser().resolve() if project else Path.cwd())
    )
    is_global = global_list or (target_root == Path.home())

    skills_list = scan_installed_skills(target_root, is_global=is_global, agent_filter=agent)

    if json_output:
        print(json.dumps(skills_list, indent=2))
        return

    title = "Global Skills" if is_global else "Project Skills"
    console.print(f"[header]{title}[/header]\n")
    if not skills_list:
        console.print(
            f"  [dim]No skills installed {'globally' if is_global else 'in current project'}.[/dim]"
        )
        return

    for item in skills_list:
        display_path = _display_path(item["path"])
        agents_str = _format_agents_summary(item["agents"])
        src_str = item["source"] or "local"
        console.print(f"[choice]{item['name']:<24}[/choice] [path]{display_path}[/path]")
        console.print(f"  [dim]Agents:[/dim] {agents_str}  [dim]Source:[/dim] {src_str}")


def remove(
    skill: Annotated[Optional[str], typer.Argument()] = None,
    preset: Annotated[
        Optional[str], typer.Option("--preset", "-P", help="Remove skill from this preset.")
    ] = None,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project",
            "-p",
            help="Remove from a specific project directory (default: current directory).",
        ),
    ] = None,
    global_rm: Annotated[
        bool, typer.Option("--global", "-g", help="Remove skill from global scope.")
    ] = False,
    agent: Annotated[
        Optional[str],
        typer.Option(
            "--agent",
            "-a",
            help="Remove from specific agent only (e.g. universal, claude-code, cursor).",
        ),
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt.")] = False,
) -> None:
    """Remove an installed skill. Omit the name to pick interactively."""
    if agent and agent not in ("*", "all"):
        if (
            "/" in agent
            or "\\" in agent
            or ".." in agent
            or not re.match(r"^[a-zA-Z0-9_.-]+$", agent)
        ):
            print_error(f"Invalid agent name '{agent}': must be an alphanumeric identifier.")
            sys.exit(1)
    config = load_config()
    if preset and skill is None:
        p = preset_path(preset)
        if not p.exists():
            print_error(f"Preset '{preset}' not found.")
            sys.exit(1)
        if not sys.stdin.isatty():
            print_error("Interactive preset removal requires a terminal or a skill name.")
            sys.exit(1)
        skills = get_preset_skills(p)
        if not skills:
            print_warn(f"Preset '{preset}' has no installed skills.")
            return
        rows = rows_for(preset, skills)
        if wants_picker(config):
            chosen = pick(
                rows,
                header=f"Remove from {preset} · {DEFAULT_HEADER.replace('applies', 'selects')}",
                action="remove",
            )
            names = [row["skill"] for row in chosen]
        else:
            names = prompt_skills(sorted(skills), action="remove")
        if not names:
            print_warn("Nothing picked.")
            return
        if not yes:
            try:
                confirmed = Confirm.ask(
                    f"Remove {len(names)} skill{'s' if len(names) != 1 else ''} from '{preset}'?",
                    default=False,
                    console=console,
                )
            except (EOFError, KeyboardInterrupt):
                console.print()
                return
            if not confirmed:
                return
        rm_args = ["remove", *names]
        if agent:
            rm_args.extend(["--agent", agent])
        rm_args.append("-y")
        code = run_npx_skills(rm_args, cwd=str(p))
        if code == 0:
            maybe_auto_push(f"remove {', '.join(names)} from {preset}")
        else:
            sys.exit(code)
        return

    # npx skills prompts with a multi-select picker when given no skill name.
    args = ["remove"] + ([skill] if skill else [])
    if agent:
        args.extend(["--agent", agent])
    if yes:
        args.append("-y")

    if preset:
        p = preset_path(preset)
        if not p.exists():
            print_error(f"Preset '{preset}' not found.")
            sys.exit(1)
        code = run_npx_skills(args, cwd=str(p))
        if code == 0:
            maybe_auto_push(f"remove {skill or 'skills'} from {preset}")
    else:
        if global_rm:
            args.append("-g")
        target_cwd = Path(project).expanduser().resolve() if project else Path.cwd()
        code = run_npx_skills(args, cwd=str(target_cwd))
    if code != 0:
        sys.exit(code)


def parse_deleted_upstream_skills(output: str) -> list[str]:
    """Parse skill names flagged as deleted upstream from npx skills output."""
    clean = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", output)
    skills = []
    for match in re.finditer(
        r"appear to have been deleted upstream:\s*\n((?:\s*[•\-\*\u2022\u25cf\u00b7]\s*[\w\-\.]+\s*\n)+)",
        clean,
    ):
        for line in match.group(1).strip().splitlines():
            s = re.sub(r"^[•\-\*\s\u2022\u25cf\u00b7]+", "", line).strip()
            if s and not s.startswith(".") and valid_preset_name(s) and s not in skills:
                skills.append(s)
    return skills


def _prune_agent_skills(target_dir: Path, skill_names: list[str], is_global: bool) -> list[str]:
    """Remove pruned skills strictly inside known agent skill folders, never bare project/home paths."""
    config = load_config()
    removed: set[str] = set()
    valid_names = [
        name
        for name in skill_names
        if name and not name.startswith(".") and valid_preset_name(name)
    ]
    if not valid_names:
        return []

    rel_dirs = all_target_dirs(config) if is_global else project_skill_dirs(target_dir, config)
    for name in valid_names:
        for rel_dir in rel_dirs:
            if not skill_destination_is_safe(target_dir, rel_dir, name):
                continue
            candidate = target_dir / rel_dir / name
            if not (candidate.is_symlink() or candidate.exists()):
                continue
            if candidate.is_dir() and not candidate.is_symlink():
                shutil.rmtree(candidate)
            else:
                candidate.unlink()
            removed.add(name)
            prune_empty_dirs(candidate.parent, target_dir)

        if is_global:
            for gdir in global_skill_dirs(config):
                if not gdir.is_dir():
                    continue
                candidate = gdir / name
                try:
                    if candidate.parent.resolve() != gdir.resolve():
                        continue
                except OSError:
                    continue
                if not (candidate.is_symlink() or candidate.exists()):
                    continue
                if candidate.is_dir() and not candidate.is_symlink():
                    shutil.rmtree(candidate)
                else:
                    candidate.unlink()
                removed.add(name)

    if is_global:
        agents_dir = target_dir / ".agents"
        if (agents_dir / ".skill-lock.json").is_file():
            prune_lockfile(agents_dir, set(valid_names))
    else:
        prune_lockfile(target_dir, set(valid_names))
    return sorted(removed)


def handle_upstream_deletions(
    target_dir: Path,
    output: str,
    prune: bool = False,
    keep_deleted: bool = False,
    interactive: bool = False,
    scope: str = "preset",
) -> list[str]:
    """Handle skills that were detected as deleted upstream during update."""
    deleted = parse_deleted_upstream_skills(output)
    if not deleted:
        return []

    action = None
    if prune:
        action = "prune"
    elif keep_deleted:
        action = "keep"
    elif interactive and sys.stdin.isatty():
        from rich.prompt import Prompt

        console.print(
            f"\n[yellow]Detected {len(deleted)} upstream-deleted skill(s):[/yellow] {', '.join(deleted)}"
        )
        choice = Prompt.ask(
            "How would you like to handle them? [bold](k)[/bold]eep locally, [bold](p)[/bold]rune, [bold](s)[/bold]kip",
            choices=["k", "p", "s"],
            default="k",
        )
        if choice == "p":
            action = "prune"
        elif choice == "k":
            action = "keep"

    if action == "prune":
        if scope == "preset":
            remove_skills_from_preset(target_dir, deleted)
        else:
            _prune_agent_skills(target_dir, deleted, is_global=(scope == "global"))
        print_success(f"Pruned {len(deleted)} upstream-deleted skill(s): {', '.join(deleted)}")
    elif action == "keep":
        if scope == "global" and (target_dir / ".agents" / ".skill-lock.json").is_file():
            prune_lockfile(target_dir / ".agents", set(deleted))
        else:
            prune_lockfile(target_dir, set(deleted))
        print_success(
            f"Decoupled {len(deleted)} skill(s) from skills-lock.json (kept locally): {', '.join(deleted)}"
        )
    return deleted


def _run_update_in_dir(
    args: list[str],
    cwd: Path,
    target_dir: Optional[Path] = None,
    prune: bool = False,
    keep_deleted: bool = False,
    interactive: bool = False,
    stream: bool = True,
    return_output: bool = False,
    scope: str = "preset",
) -> Union[tuple[int, list[str]], tuple[int, list[str], str]]:
    """Run npx skills update in cwd, stream output, and handle any upstream deletions."""
    target = target_dir or cwd
    try:
        res = run_npx_skills(args, cwd=str(cwd), capture=True, stream=stream)
    except TypeError:
        res = run_npx_skills(args, cwd=str(cwd))
    code, out = res if isinstance(res, tuple) else (res, "")
    deleted = handle_upstream_deletions(
        target, out, prune=prune, keep_deleted=keep_deleted, interactive=interactive, scope=scope
    )
    if return_output:
        return code, deleted, out
    return code, deleted


def update(
    skill: Annotated[Optional[str], typer.Argument()] = None,
    preset: Annotated[
        Optional[str], typer.Option("--preset", "-P", help="Update skills inside this preset.")
    ] = None,
    global_update: Annotated[
        bool, typer.Option("--global", "-g", help="Update global skills.")
    ] = False,
    all_presets: Annotated[
        bool, typer.Option("--all", help="Update every preset with a skills-lock.json.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip prompt.")] = False,
    concurrency: Annotated[
        int,
        typer.Option(
            "--concurrency", "-j", help="Number of presets to update concurrently with --all."
        ),
    ] = 4,
    prune: Annotated[
        bool,
        typer.Option(
            "--prune",
            help="Automatically remove local skills that have been deleted upstream.",
        ),
    ] = False,
    keep_deleted: Annotated[
        bool,
        typer.Option(
            "--keep-deleted",
            help="Keep local files for upstream-deleted skills and decouple them from skills-lock.json.",
        ),
    ] = False,
) -> None:
    """Update skills to latest versions via npx skills update."""
    if prune and keep_deleted:
        print_error("--prune and --keep-deleted cannot be used together.")
        sys.exit(1)

    args = ["update"]
    if skill:
        args.append(skill)
    if yes or prune or keep_deleted:
        args.append("-y")

    if all_presets and (preset or global_update):
        print_error("--all cannot be combined with --preset or --global.")
        sys.exit(1)

    if all_presets:
        preset_dirs = (
            sorted(
                (path for path in PRESETS_DIR.iterdir() if path.is_dir()),
                key=lambda path: path.name,
            )
            if PRESETS_DIR.exists()
            else []
        )
        updateable = [path for path in preset_dirs if (path / "skills-lock.json").exists()]

        for path in preset_dirs:
            if path not in updateable:
                print_warn(f"Skipping preset '{path.name}': no skills-lock.json.")
        if not updateable:
            print_warn("No presets have a skills-lock.json to update.")
            return

        failed = []
        if len(updateable) <= 1 or concurrency <= 1:
            for path in updateable:
                print_header(f"Updating preset '{path.name}'")
                code, _ = _run_update_in_dir(
                    args,
                    path,
                    prune=prune,
                    keep_deleted=keep_deleted,
                    interactive=(not yes),
                    stream=True,
                )
                if code != 0:
                    failed.append(path.name)
        else:
            from concurrent.futures import ThreadPoolExecutor, as_completed

            workers = min(len(updateable), max(1, concurrency))
            print_header(f"Updating {len(updateable)} presets concurrently ({workers} workers)")

            def update_one(p: Path) -> tuple[Path, str, int, list[str], str]:
                res = _run_update_in_dir(
                    args,
                    p,
                    prune=prune,
                    keep_deleted=keep_deleted,
                    interactive=False,
                    stream=False,
                    return_output=True,
                )
                code = res[0]
                deleted = res[1]
                out = res[2] if len(res) > 2 else ""
                return p, p.name, code, deleted, out

            deleted_by_preset: list[tuple[Path, str, list[str], str]] = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(update_one, path): path for path in updateable}
                completed = 0
                total = len(updateable)
                for fut in as_completed(futures):
                    completed += 1
                    p, p_name, code, deleted, out = fut.result()
                    if deleted:
                        deleted_by_preset.append((p, p_name, deleted, out))
                    if code != 0:
                        failed.append(p_name)
                        print_error(f"[{completed}/{total}] Preset '{p_name}' failed to update.")
                        if out:
                            for err_line in out.strip().splitlines()[-6:]:
                                print_warn(f"    {err_line}")
                    else:
                        print_success(f"[{completed}/{total}] Preset '{p_name}' updated.")

            if deleted_by_preset and not prune and not keep_deleted:
                for p, p_name, deleted, out in sorted(deleted_by_preset, key=lambda x: x[1]):
                    if not yes and sys.stdin.isatty():
                        print_header(f"Upstream deletions in preset '{p_name}'")
                        handle_upstream_deletions(
                            p, out, prune=False, keep_deleted=False, interactive=True
                        )
                    else:
                        print_warn(
                            f"Preset '{p_name}' has upstream-deleted skill(s): {', '.join(deleted)} (pass --prune or --keep-deleted)"
                        )

        if len(failed) != len(updateable):
            maybe_auto_push("update all presets")
        if failed:
            print_error(
                f"Could not update preset{'s' if len(failed) != 1 else ''}: {', '.join(failed)}."
            )
            sys.exit(1)
        return

    if preset:
        p = preset_path(preset)
        if not p.exists():
            print_error(f"Preset '{preset}' not found.")
            sys.exit(1)
        # `npx skills update` scopes itself by the skills-lock.json in its cwd and
        # silently updates *global* skills when there is none. Presets built before
        # skctl wrote a lockfile have no such file, so refuse rather than let the
        # update drift somewhere the user never asked for.
        if not (p / "skills-lock.json").exists():
            print_error(
                f"Preset '{preset}' has no skills-lock.json, so there is nothing to "
                f"update against. Re-add its skills with "
                f"`skctl add <pkg> --preset {preset}` to record their sources."
            )
            sys.exit(1)
        code, _ = _run_update_in_dir(
            args,
            p,
            prune=prune,
            keep_deleted=keep_deleted,
            interactive=(not yes),
            stream=True,
        )
        if code == 0:
            maybe_auto_push(f"update {preset}")
    else:
        target_dir = Path.home() if global_update else Path.cwd()
        if global_update:
            args.append("-g")
        code, _ = _run_update_in_dir(
            args,
            cwd=Path.cwd(),
            target_dir=target_dir,
            prune=prune,
            keep_deleted=keep_deleted,
            interactive=(not yes),
            stream=True,
            scope="global" if global_update else "project",
        )
    if code != 0:
        sys.exit(code)


def info(
    skill: Annotated[str, typer.Argument(help="Name of the skill to inspect.")],
    preset: Annotated[
        Optional[str], typer.Option("--preset", "-P", help="Inspect skill in a specific preset.")
    ] = None,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project",
            "-p",
            help="Inspect skill for a specific project directory (default: current directory).",
        ),
    ] = None,
    global_scope: Annotated[
        bool, typer.Option("--global", "-g", help="Inspect global installation.")
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output machine-readable JSON.")
    ] = False,
) -> None:
    """Show details, description, and installation status of a skill."""
    import json
    import os

    from skill_ctl.catalog import format_relative_time
    from skill_ctl.picker import parse_skill_meta

    presets_found: list[dict] = []
    if preset:
        p = preset_path(preset)
        if not p.exists():
            print_error(f"Preset '{preset}' not found.")
            sys.exit(1)
        preset_skills = get_preset_skills(p)
        if skill not in preset_skills:
            print_error(f"Skill '{skill}' not found in preset '{preset}'.")
            sys.exit(1)
        presets_found.append({"name": preset, "path": str(preset_skills[skill])})
    elif not global_scope:
        if PRESETS_DIR.is_dir():
            try:
                for entry in sorted(PRESETS_DIR.iterdir()):
                    if entry.is_dir() and not entry.name.startswith("."):
                        ps = get_preset_skills(entry)
                        if skill in ps:
                            presets_found.append({"name": entry.name, "path": str(ps[skill])})
            except OSError:
                pass

    project_data = None
    target_root = Path(project).expanduser().resolve() if project else Path.cwd()
    if not preset and not global_scope:
        project_skills = scan_installed_skills(target_root, is_global=False)
        matching = [s for s in project_skills if s["name"] == skill]
        if matching:
            match = matching[0]
            p_path = Path(match["path"])
            is_sym = p_path.is_symlink()
            target_sym = str(p_path.resolve()) if is_sym else None
            project_data = {
                "root": str(target_root),
                "path": str(p_path),
                "is_symlink": is_sym,
                "target": target_sym,
                "agents": sorted(match["agents"])
                if isinstance(match["agents"], (set, list))
                else match["agents"],
                "source": match.get("source"),
            }

    global_data = None
    if not preset:
        global_skills = scan_installed_skills(Path.home(), is_global=True)
        matching = [s for s in global_skills if s["name"] == skill]
        if matching:
            match = matching[0]
            g_path = Path(match["path"])
            is_sym = g_path.is_symlink()
            target_sym = str(g_path.resolve()) if is_sym else None
            global_data = {
                "path": str(g_path),
                "is_symlink": is_sym,
                "target": target_sym,
                "agents": sorted(match["agents"])
                if isinstance(match["agents"], (set, list))
                else match["agents"],
                "source": match.get("source"),
            }

    if global_scope and not global_data:
        print_error(f"Skill '{skill}' not found in global scope.")
        sys.exit(1)

    if not preset and not presets_found and not project_data and not global_data:
        print_error(f"Skill '{skill}' not found in presets, current project, or global scope.")
        sys.exit(1)

    # Determine canonical directory to read files and metadata
    if presets_found:
        canonical_dir = Path(presets_found[0]["path"])
    elif project_data:
        canonical_dir = Path(project_data["path"]).resolve()
    else:
        canonical_dir = Path(global_data["path"]).resolve()

    _, description, updated_at = parse_skill_meta(canonical_dir)
    if not description and (canonical_dir / "SKILL.md").is_file():
        try:
            content = (canonical_dir / "SKILL.md").read_text(encoding="utf-8", errors="replace")
            for line in content.splitlines():
                line = line.strip()
                if line and not line.startswith("#") and not line.startswith("---"):
                    description = line[:120]
                    break
        except OSError:
            pass

    updated_str = None
    if updated_at:
        try:
            updated_str = format_relative_time(updated_at)
        except Exception:
            updated_str = str(updated_at)

    file_list = []
    total_size = 0
    if canonical_dir.is_dir():
        try:
            for root, _, files in os.walk(canonical_dir):
                for f in sorted(files):
                    full = Path(root) / f
                    try:
                        rel = full.relative_to(canonical_dir).as_posix()
                        if not rel.startswith(".git"):
                            file_list.append(rel)
                            total_size += full.stat().st_size
                    except (OSError, ValueError):
                        pass
        except OSError:
            pass

    if total_size < 1024:
        size_str = f"{total_size} B"
    elif total_size < 1024 * 1024:
        size_str = f"{total_size / 1024:.1f} KB"
    else:
        size_str = f"{total_size / (1024 * 1024):.1f} MB"

    source = None
    if project_data and project_data.get("source"):
        source = project_data["source"]
    elif presets_found:
        source = f"preset ({presets_found[0]['name']})"
    elif global_data and global_data.get("source"):
        source = global_data["source"]
    else:
        source = "local"

    if json_output:
        info_payload = {
            "name": skill,
            "description": description or None,
            "updated": updated_str,
            "source": source,
            "canonical_path": str(canonical_dir),
            "files": file_list,
            "total_bytes": total_size,
            "presets": presets_found,
            "project": project_data,
            "global": global_data,
        }
        print(json.dumps(info_payload, indent=2))
        return

    print_header(f"Skill: {skill}")
    if description:
        console.print(f"  [dim]Description:[/dim]  {escape(description)}")
    if updated_str:
        console.print(f"  [dim]Updated:[/dim]      {updated_str}")
    if source:
        console.print(f"  [dim]Source:[/dim]       {escape(str(source))}")
    console.print(f"  [dim]Files:[/dim]        {len(file_list)} files ({size_str})")
    console.print(f"  [dim]Path:[/dim]         [path]{_display_path(canonical_dir)}[/path]")

    console.print("")
    console.print("[bold]Installation Status:[/bold]")

    if presets_found:
        p_names = ", ".join(f"[choice]{escape(p['name'])}[/choice]" for p in presets_found)
        console.print(f"  [dim]Presets:[/dim]  {p_names}")
    else:
        console.print("  [dim]Presets:[/dim]  [dim](none)[/dim]")

    if project_data:
        agents_str = _format_agents_summary(project_data["agents"])
        loc_str = _display_path(project_data["path"])
        if project_data.get("is_symlink") and project_data.get("target"):
            loc_str += f" -> [dim]{_display_path(project_data['target'])}[/dim]"
        console.print(f"  [dim]Project:[/dim]  [path]{_display_path(project_data['root'])}[/path]")
        console.print(f"    • Agents: {agents_str}")
        console.print(f"    • Link:   [path]{loc_str}[/path]")
    else:
        console.print("  [dim]Project:[/dim]  [dim](not installed in current project)[/dim]")

    if global_data:
        agents_str = _format_agents_summary(global_data["agents"])
        loc_str = _display_path(global_data["path"])
        if global_data.get("is_symlink") and global_data.get("target"):
            loc_str += f" -> [dim]{_display_path(global_data['target'])}[/dim]"
        console.print("  [dim]Global:[/dim]")
        console.print(f"    • Agents: {agents_str}")
        console.print(f"    • Link:   [path]{loc_str}[/path]")
    else:
        console.print("  [dim]Global:[/dim]   [dim](not installed globally)[/dim]")
