"""Search skills across presets, global folders, and the remote skills.sh catalog."""

import json as jsonlib
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Optional

import typer

from skill_ctl.core.config import load_config, valid_preset_name
from skill_ctl.core.constants import PRESETS_DIR
from skill_ctl.core.registry import presets_for
from skill_ctl.core.runner import run_npx_skills
from skill_ctl.core.skillscan import get_preset_skill_paths
from skill_ctl.core.skillscan import get_preset_skills as get_preset_skills
from skill_ctl.ui import console, print_error, print_header, print_success, print_warn
from skill_ctl.ui.picker import DEFAULT_HEADER, get_global_skills, pick, rows_for

if TYPE_CHECKING:
    from skill_ctl.commands.backup import maybe_auto_push
    from skill_ctl.commands.preset_apply import apply as apply_preset
    from skill_ctl.commands.presets import (
        add_installed_to_global,
        ensure_preset_dir,
        preset_path,
        remove_skills_from_preset,
    )

_ACTION_EXPORTS = {
    name: ("skill_ctl.commands.presets", target)
    for name, target in (
        ("add_installed_to_global", "add_installed_to_global"),
        ("ensure_preset_dir", "ensure_preset_dir"),
        ("preset_path", "preset_path"),
        ("remove_skills_from_preset", "remove_skills_from_preset"),
    )
}
_ACTION_EXPORTS["apply_preset"] = ("skill_ctl.commands.preset_apply", "apply")
_ACTION_EXPORTS["maybe_auto_push"] = ("skill_ctl.commands.backup", "maybe_auto_push")


def __getattr__(name: str):
    if name in _ACTION_EXPORTS:
        module_name, target = _ACTION_EXPORTS[name]
        module = __import__(module_name, fromlist=[target])
        value = getattr(module, target)
        globals()[name] = value
        return value
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def _load_actions() -> None:
    """Load mutations only after a selection; keep existing imported names compatible."""
    for name in _ACTION_EXPORTS:
        if name not in globals():
            __getattr__(name)


def match_span(term: str, text: str) -> Optional[int]:
    """How much of text the first greedy subsequence match spans. None if not a subsequence."""
    start = end = -1
    position = 0
    for char in term:
        position = text.find(char, position)
        if position < 0:
            return None
        if start < 0:
            start = position
        end = position
        position += 1
    return end - start + 1


def term_score(term: str, name: str, description: str) -> Optional[float]:
    """How well one query term matches, lowest first. None means it does not.

    Fuzzy matching is for the name only: `ltxpap` should find `latex-paper`, but a
    subsequence in a three-hundred-character description matches nearly everything,
    which would bury the results that count.
    """
    if term in name:
        return 0.0
    span = match_span(term, name)
    if span is not None:
        return 1.0 + span / max(len(name), 1)
    if term in description:
        return 3.0
    return None


def collect(preset: Optional[str], global_only: bool = False) -> list:
    """Skills in presets and configured global folders."""
    if preset and global_only:
        print_error("--preset and --global select different locations. Pick one.")
        sys.exit(1)
    if global_only:
        preset_dirs = []
    elif preset:
        preset_names = [p.strip() for p in preset.split(",") if p.strip()]
        preset_dirs = []
        for p_name in preset_names:
            if not valid_preset_name(p_name):
                print_error(f"Invalid preset name '{p_name}': must be a single directory name.")
                sys.exit(1)
            directory = PRESETS_DIR / p_name
            if not directory.is_dir():
                print_error(f"Preset '{p_name}' not found at {directory}")
                sys.exit(1)
            preset_dirs.append(directory)
    elif PRESETS_DIR.is_dir():
        try:
            with os.scandir(PRESETS_DIR) as entries:
                preset_dirs = sorted(
                    [Path(e.path) for e in entries if e.is_dir() and not e.name.startswith(".")],
                    key=lambda p: p.name,
                )
        except OSError:
            preset_dirs = []
    else:
        preset_dirs = []

    rows = []
    for directory in preset_dirs:
        rows.extend(rows_for(directory.name, get_preset_skill_paths(directory)))
    if not preset:
        rows.extend(get_global_skills(load_config()))
    return rows


def apply_picked(chosen: list, project: Optional[str]) -> None:
    """Apply what was picked, one `apply` per preset it came from."""
    by_preset = {}
    global_rows = [row for row in chosen if row.get("scope") == "global"]
    for row in chosen:
        if row.get("scope") == "global":
            continue
        by_preset.setdefault(row["preset"], []).append(row["skill"])

    if global_rows:
        print_warn(
            f"Skipped {len(global_rows)} global skill{'s' if len(global_rows) != 1 else ''}; "
            "they are already available globally."
        )

    if by_preset:
        _load_actions()
    for preset, names in sorted(by_preset.items()):
        print_header(f"Applying {len(names)} skill{'s' if len(names) != 1 else ''} from '{preset}'")
        apply_preset(preset=preset, skill=",".join(sorted(names)), project=project)


def search(
    query: Annotated[
        Optional[str], typer.Argument(help="Search term (skill name, keyword, or description).")
    ] = None,
    preset: Annotated[
        Optional[str],
        typer.Option(
            "--preset", "-P", help="Filter by preset, or install picked skills into this preset."
        ),
    ] = None,
    project: Annotated[
        Optional[str],
        typer.Option(
            "--project",
            "-p",
            help="Project to check against for what is applied (default: current directory).",
        ),
    ] = None,
    applied: Annotated[
        bool, typer.Option("--applied", help="Only skills already applied to the project.")
    ] = False,
    global_only: Annotated[
        bool,
        typer.Option(
            "--global",
            "-g",
            help="Search only configured global skill folders (or install globally).",
        ),
    ] = False,
    local_only: Annotated[
        bool, typer.Option("--local", "-l", help="Only search local presets and global folders.")
    ] = False,
    remote: Annotated[
        Optional[str],
        typer.Option(
            "--remote", "-r", help="Search remote catalogs (e.g. skills.sh, skillsmp, or all)."
        ),
    ] = None,
    limit: Annotated[
        Optional[int],
        typer.Option(
            "--limit",
            "-L",
            help="Maximum remote search results to fetch (default: search_limit in config, or 50).",
        ),
    ] = None,
    owner: Annotated[
        Optional[str],
        typer.Option(
            "--owner", help="Search only repositories from a GitHub owner (remote catalog)."
        ),
    ] = None,
    npx: Annotated[
        bool, typer.Option("--npx", help="Use npx skills' own interactive finder.")
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output as JSON, with descriptions in full.")
    ] = False,
    pick_and_apply: Annotated[
        bool, typer.Option("--pick", "-i", help="Deprecated; search is already interactive.")
    ] = False,
    remote_only: Annotated[Optional[bool], typer.Option(hidden=True)] = None,
) -> None:
    """Search installed preset, global, and remote skills (skills.sh, skillsmp.com).

    Opens an interactive picker showing matching local and remote skills.
    Applying or installing what you select routes to the target project, preset,
    or global folders.
    """
    if npx:
        args = ["find"]
        if query:
            args.append(query)
        sys.exit(run_npx_skills(args))

    is_remote = bool(remote) or bool(remote_only)

    if local_only and is_remote:
        print_error("--local and --remote select different sources. Pick one.")
        sys.exit(1)

    if is_remote:
        remotes_filter = None
        if remote and str(remote).lower() not in ("default", "true", "1"):
            remotes_filter = [r.strip() for r in remote.split(",") if r.strip()]

        catalog_kwargs = {"limit": limit} if limit is not None else {}
        if json_output:
            from skill_ctl.commands.catalog import search as catalog_search

            results = catalog_search(
                query or "", owner=owner, remotes=remotes_filter, **catalog_kwargs
            )
            print(jsonlib.dumps(results, indent=2))
            return

        if not sys.stdin.isatty():
            print_error("skctl search is interactive; run it in a terminal or use --json.")
            sys.exit(1)

        from skill_ctl.commands.catalog import choose as choose_catalog_skill
        from skill_ctl.commands.catalog import inspect as inspect_catalog_skill

        cart: list[dict] = []
        current_query = query or ""

        while True:
            if not cart:
                selected = choose_catalog_skill(
                    current_query, owner, remotes=remotes_filter, **catalog_kwargs
                )
                if not selected or not inspect_catalog_skill(selected):
                    return
                for item in selected:
                    key = (item.get("source") or item.get("id"), item.get("name"))
                    if not any(
                        (c.get("source") or c.get("id"), c.get("name")) == key for c in cart
                    ):
                        cart.append(item)

            action = cart[0].get("_action") if cart else None
            target_preset = preset
            is_global = global_only or (action == "alt-g")
            is_project = bool(project)

            names_list = [c.get("name", "") for c in cart if c.get("name")]
            summary_str = (
                ", ".join(names_list)
                if len(names_list) <= 3
                else f"{len(names_list)} skills ({', '.join(names_list[:3])}...)"
            )

            if action == "alt-p" and not target_preset:
                from skill_ctl.core.constants import PRESETS_DIR
                from skill_ctl.ui.prompts import prompt_preset_or_new

                names = (
                    sorted(p.name for p in PRESETS_DIR.iterdir() if p.is_dir())
                    if PRESETS_DIR.is_dir()
                    else []
                )
                config = load_config()
                default_p = config.get("default_preset", "default")
                target_preset = prompt_preset_or_new(names, default_p, PRESETS_DIR, allow_back=True)
                if target_preset == "back":
                    cart.clear()
                    continue
                if not target_preset:
                    print_warn("No preset selected; installation cancelled.")
                    return
            elif not target_preset and not is_global and not is_project:
                config = load_config()
                default_dest = config.get("default_destination", "prompt")
                ask_dest = config.get("prompts", {}).get("ask_destination", True)
                default_p = config.get("default_preset", "default")

                should_prompt = (action == "alt-a") or (ask_dest and default_dest == "prompt")
                if should_prompt and sys.stdin.isatty():
                    from skill_ctl.core.constants import PRESETS_DIR
                    from skill_ctl.ui.prompts import prompt_destination

                    dest_res = prompt_destination(
                        PRESETS_DIR,
                        default_preset=default_p,
                        target_project=Path.cwd(),
                        allow_back=True,
                        allow_add_more=True,
                        selected_summary=summary_str,
                    )
                    target_preset, is_project, is_global = dest_res
                    if target_preset == "back":
                        cart.clear()
                        continue
                    if target_preset == "add_more":
                        from rich.prompt import Prompt

                        try:
                            more_q = Prompt.ask(
                                "[bold]Enter search term to add more skills[/bold] (leave blank to browse)",
                                console=console,
                            ).strip()
                        except (EOFError, KeyboardInterrupt):
                            console.print()
                            return
                        current_query = more_q
                        more_selected = choose_catalog_skill(
                            current_query, owner, remotes=remotes_filter, **catalog_kwargs
                        )
                        if more_selected and inspect_catalog_skill(more_selected):
                            for item in more_selected:
                                key = (item.get("source") or item.get("id"), item.get("name"))
                                if not any(
                                    (c.get("source") or c.get("id"), c.get("name")) == key
                                    for c in cart
                                ):
                                    cart.append(item)
                        continue
                    if not is_project and not target_preset and not is_global:
                        print_warn("Installation cancelled.")
                        return
                elif not should_prompt:
                    if default_dest == "global":
                        is_global = True
                    elif default_dest == "preset":
                        target_preset = default_p

            break

        selected = cart

        by_source: dict[str, list[str]] = {}
        for skill in selected:
            source = str(skill.get("source") or skill.get("id", ""))
            name = str(skill.get("name", ""))
            if source:
                by_source.setdefault(source, []).append(
                    "*" if skill.get("_all_from_source") else name
                )
        if not by_source:
            print_error("The selected remote results have no installable source.")
            sys.exit(1)

        if is_global and sys.stdin.isatty():
            from rich.prompt import Confirm

            all_names = [n for names in by_source.values() for n in names if n != "*"] or [
                s.get("name", "") for s in selected
            ]
            names_str = ", ".join(all_names)
            prompt_msg = f"Install {len(all_names)} remote skill{'s' if len(all_names) != 1 else ''} ({names_str}) globally (~/)?"
            try:
                if not Confirm.ask(prompt_msg, default=True, console=console):
                    print_warn("Installation cancelled.")
                    return
            except (EOFError, KeyboardInterrupt):
                console.print()
                return

        _load_actions()
        target = (
            ensure_preset_dir(target_preset)
            if target_preset
            else (
                Path.home()
                if is_global
                else (Path(project).expanduser().resolve() if project else Path.cwd())
            )
        )
        installed: list[str] = []
        exit_code = 0
        for source, names in by_source.items():
            args = ["add", source]
            if "*" not in names:
                for name in names:
                    args.extend(["--skill", name])
            if is_global:
                args.append("-g")
            elif target_preset:
                args.extend(["--agent", "universal", "-y"])
            code = run_npx_skills(args, cwd=str(target))
            if code == 0:
                installed.extend(names)
            else:
                exit_code = code
        if installed and target_preset:
            maybe_auto_push(f"add {', '.join(installed)} to {target_preset}")
            print_success(
                f"Added {len(installed)} skill{'s' if len(installed) != 1 else ''} to preset '{target_preset}'."
            )
        elif installed and is_global:
            print_success(
                f"Installed {len(installed)} skill{'s' if len(installed) != 1 else ''} globally."
            )
        if exit_code != 0:
            sys.exit(exit_code)
        return

    terms = (query or "").lower().split()
    target_project = Path(project).expanduser().resolve() if project else Path.cwd()

    local_rows = collect(preset, global_only)
    if terms:
        scored = []
        for row in local_rows:
            name = f"{row['skill']} {row['name']}".lower()
            description = row.get("description", "").lower()
            scores = [term_score(term, name, description) for term in terms]
            if all(score is not None for score in scores):
                row["score"] = sum(scores)
                scored.append(row)
        local_rows = scored

    here = presets_for(target_project)
    for row in local_rows:
        entry = here.get(row["preset"]) or {} if row.get("scope") == "preset" else {}
        row["applied"] = row.get("scope") == "global" or row["skill"] in entry.get("skills", [])
        row["source_type"] = "local"
    if applied:
        local_rows = [row for row in local_rows if row.get("applied")]

    local_rows.sort(key=lambda row: (row.get("score", 0.0), row["skill"], row["preset"]))

    if json_output:
        print(jsonlib.dumps(local_rows, indent=2))
        return

    if not local_rows:
        where = (
            "global folders"
            if global_only
            else (f"preset '{preset}'" if preset else "your presets and global folders")
        )
        print_warn(
            f"Nothing in {where} matches {query!r}." if terms else f"No skills in {where} yet."
        )
        console.print(
            "Search skills.sh for new ones with: [header]skctl search --remote <query>[/header]"
        )
        return

    if not sys.stdin.isatty() and not pick_and_apply:
        print_error("skctl search is interactive; run it in a terminal or use --json.")
        sys.exit(1)

    scope_desc = f" ({preset})" if preset else ""
    header = (
        f"\x1b[1;36mSearch skills\x1b[0m{scope_desc}  →  \x1b[2;32m{target_project}\x1b[0m\n"
        f"{DEFAULT_HEADER}"
    )
    chosen = pick(local_rows, header=header, query=query or "")
    if not chosen:
        print_warn("Nothing picked.")
        return

    _load_actions()
    action = chosen[0].get("_action") if chosen else None

    if action == "alt-x":
        from rich.prompt import Confirm

        names = [r["skill"] for r in chosen]
        names_str = ", ".join(names)
        prompt_msg = f"Delete {len(chosen)} skill{'s' if len(chosen) != 1 else ''} ({names_str})?"
        try:
            if sys.stdin.isatty() and not Confirm.ask(prompt_msg, default=False, console=console):
                print_warn("Deletion cancelled.")
                return
        except (EOFError, KeyboardInterrupt):
            console.print()
            return

        deleted_count = 0
        presets_affected: set[str] = set()
        by_preset_del: dict[str, list[str]] = {}
        other_rows: list[dict] = []
        for row in chosen:
            if row.get("scope") == "preset" and row.get("preset"):
                by_preset_del.setdefault(row["preset"], []).append(row["skill"])
            else:
                other_rows.append(row)

        for p_name, skill_names in by_preset_del.items():
            removed = remove_skills_from_preset(preset_path(p_name), skill_names)
            if removed:
                deleted_count += len(removed)
                presets_affected.add(p_name)

        for row in other_rows:
            path = Path(row["path"])
            if path.is_symlink():
                try:
                    path.unlink()
                    deleted_count += 1
                except OSError as e:
                    print_error(f"Could not remove link {path}: {e}")
            elif path.is_dir():
                try:
                    shutil.rmtree(path)
                    deleted_count += 1
                except OSError as e:
                    print_error(f"Could not remove directory {path}: {e}")
            elif path.exists():
                try:
                    path.unlink()
                    deleted_count += 1
                except OSError as e:
                    print_error(f"Could not remove {path}: {e}")

        if deleted_count:
            print_success(f"Deleted {deleted_count} skill{'s' if deleted_count != 1 else ''}.")
        if presets_affected:
            maybe_auto_push(f"delete skills from {', '.join(sorted(presets_affected))}")
        return

    if action == "alt-p":
        from skill_ctl.commands.presets import install_skills_into_preset
        from skill_ctl.core.constants import PRESETS_DIR
        from skill_ctl.ui.prompts import prompt_preset_or_new

        names = (
            sorted(p.name for p in PRESETS_DIR.iterdir() if p.is_dir())
            if PRESETS_DIR.is_dir()
            else []
        )
        config = load_config()
        default_p = config.get("default_preset", "default")
        target_preset = prompt_preset_or_new(names, default_p, PRESETS_DIR)
        if not target_preset:
            print_warn("No preset selected; cancelled.")
            return

        target_dir = ensure_preset_dir(target_preset)
        added = install_skills_into_preset(target_preset, target_dir, chosen)
        if added:
            maybe_auto_push(f"add {', '.join(r['skill'] for r in chosen)} to {target_preset}")
    elif action == "alt-g":
        add_installed_to_global(load_config(), skill=",".join(r["skill"] for r in chosen))
    elif action == "alt-a":
        from skill_ctl.core.constants import PRESETS_DIR
        from skill_ctl.ui.prompts import prompt_destination

        config = load_config()
        default_p = config.get("default_preset", "default")
        dest_preset, is_project, is_global_dest = prompt_destination(
            PRESETS_DIR, default_preset=default_p, target_project=target_project
        )
        if is_project:
            apply_picked(chosen, project=str(target_project))
        elif is_global_dest:
            add_installed_to_global(config, skill=",".join(r["skill"] for r in chosen))
        elif dest_preset:
            from skill_ctl.commands.presets import install_skills_into_preset

            target_dir = ensure_preset_dir(dest_preset)
            added = install_skills_into_preset(dest_preset, target_dir, chosen)
            if added:
                maybe_auto_push(f"add {', '.join(r['skill'] for r in chosen)} to {dest_preset}")
        else:
            print_warn("Action cancelled.")
    else:
        apply_picked(chosen, project=str(target_project))
