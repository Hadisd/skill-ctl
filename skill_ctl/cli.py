#!/usr/bin/env python3
"""
skill-ctl (skctl) - AI Agent Skill & Preset Manager powered by npx skills (skills.sh).
Uses typer for typed CLI parsing.
"""

import os
import shlex
import shutil
import sys
from pathlib import Path

# Ensure package directory is in sys.path when executed directly as a script
if __package__ is None or __package__ == "":
    parent = Path(__file__).resolve().parent.parent
    if str(parent) not in sys.path:
        sys.path.insert(0, str(parent))

from skill_ctl.config import ensure_config, load_config
from skill_ctl.constants import BASE_DIR, PRESETS_DIR, SELECT_INTERACTIVELY
from skill_ctl.theme import install_typer_styling
from skill_ctl.ui import console, set_theme

SUBCOMMAND_LOADERS = {
    "add": ("skill_ctl.commands.skills", "add"),
    "apply": ("skill_ctl.commands.preset_apply", "apply"),
    "unapply": ("skill_ctl.commands.preset_apply", "unapply"),
    "diff": ("skill_ctl.commands.diff", "diff_cmd"),
    "presets": ("skill_ctl.commands.presets", "presets"),
    "status": ("skill_ctl.commands.status", "status"),
    "list": ("skill_ctl.commands.skills", "list_skills"),
    "info": ("skill_ctl.commands.skills", "info"),
    "remove": ("skill_ctl.commands.skills", "remove"),
    "update": ("skill_ctl.commands.skills", "update"),
    "search": ("skill_ctl.commands.search", "search"),
    "config": ("skill_ctl.commands.config_commands", "config_cmd"),
    "theme": ("skill_ctl.commands.config_commands", "theme_cmd"),
    "backup": ("skill_ctl.commands.backup", "backup"),
    "sync": ("skill_ctl.commands.sync", "sync"),
    "doctor": ("skill_ctl.commands.doctor", "doctor"),
    "completion": ("skill_ctl.commands.completion", "completion"),
    "self-update": ("skill_ctl.commands.self_update", "self_update"),
}


_LAZY_EXPORTS = {
    **{func_name: (mod_name, func_name) for mod_name, func_name in SUBCOMMAND_LOADERS.values()},
    **{cmd.replace("-", "_"): loader for cmd, loader in SUBCOMMAND_LOADERS.items()},
    "edit_preset": ("skill_ctl.presets", "edit_preset"),
    "get_preset_skills": ("skill_ctl.presets", "get_preset_skills"),
}


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        mod_name, func_name = _LAZY_EXPORTS[name]
        module = __import__(mod_name, fromlist=[func_name])
        val = getattr(module, func_name)
        globals()[name] = val
        return val
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def get_all_commands() -> dict:
    commands = {}
    for cmd, (mod, func_name) in SUBCOMMAND_LOADERS.items():
        module = __import__(mod, fromlist=[func_name])
        commands[cmd] = getattr(module, func_name)
    return commands


SUBCOMMAND_ALIASES = {"preset": "presets", "rm": "remove"}

# Aliases that also imply the action, so `skctl restore` never means `backup push`.
SUBCOMMAND_EXPANSIONS = {"restore": ["backup", "pull"]}

PASTE_NOISE = ("npx", "skills", "add")

ROOT_COMMAND_GROUPS = (
    (
        "Preset workflow",
        (
            ("add", "Install a skill into a preset, project, or global folders"),
            ("apply", "Link a preset into the current project"),
            ("unapply", "Remove a preset's links from the current project"),
            ("diff", "Show differences between project skills and a preset"),
            ("presets", "Browse and manage presets"),
        ),
    ),
    (
        "Skills",
        (
            ("search", "Search and install skills locally or from skills.sh"),
            ("list", "List installed skills"),
            ("info", "Show details and installation status of a skill"),
            ("remove", "Remove an installed skill"),
            ("update", "Update installed skills"),
        ),
    ),
    (
        "Setup",
        (
            ("status", "Show presets applied to a project"),
            ("config", "View and edit configuration"),
            ("theme", "View or change the color theme"),
            ("backup", "Back up or restore presets"),
            ("sync", "Sync presets between devices"),
            ("doctor", "Find broken skill links"),
            ("completion", "Print shell completion code"),
            ("self-update", "Check for and install a new skctl release"),
            ("version", "Print the installed skctl version"),
        ),
    ),
)

PRESET_ACTION_USAGE = {
    "create": "skctl presets create <name> [--from PATH]",
    "edit": "skctl presets edit <name> [--add SKILL] [--remove SKILL]",
    "clone": "skctl presets clone <source> <new-name> [--replace]",
    "combine": "skctl presets combine <new-name> <preset> <preset> [...] [--replace] [--dry-run]",
    "history": "skctl presets history <name>",
    "rename": "skctl presets rename <old-name> <new-name>",
    "delete": "skctl presets delete <name>",
    "export": "skctl presets export <name> [--output ARCHIVE]",
    "import": "skctl presets import <archive|owner/repo> [--preset NAME] [--rename NAME] [--replace] [--dry-run]",
    "diff": "skctl presets diff <preset1> <preset2>",
}


def print_usage(line: str) -> None:
    """Print a usage line the way typer prints its own.

    Wrapped with a hanging indent, so a long one stays readable. Text() takes
    the line literally, so the square brackets in a usage string are safe.
    """
    import textwrap

    from rich.text import Text

    wrapped = textwrap.wrap(
        f"Usage: {line}",
        width=max(console.width - 2, 20),
        initial_indent=" ",
        subsequent_indent=" " * 8,
        break_long_words=False,
        break_on_hyphens=False,
    )
    text = Text("\n".join(wrapped))
    text.stylize("bold", 1, 7)
    console.print(text)


def print_help_panel(title: str, lines: list[str]) -> None:
    """Render a help section in the rounded panel typer uses for its own.

    Lines are rich markup; a caller passing text with square brackets (usage
    strings do) has to escape it first.
    """
    from rich.box import ROUNDED
    from rich.panel import Panel

    console.print(
        Panel(
            "\n".join(lines),
            title=title,
            title_align="left",
            border_style="header",
            box=ROUNDED,
            padding=(0, 1),
        )
    )


def print_preset_help(action: str = "") -> None:
    from rich.markup import escape

    if action:
        usage = PRESET_ACTION_USAGE.get(action)
        if usage:
            print_usage(usage)
            return
    print_usage("skctl presets <action> [arguments]")
    console.print()
    actions = [
        escape(usage.removeprefix("skctl presets ")) for usage in PRESET_ACTION_USAGE.values()
    ]
    print_help_panel("Actions", actions + ["list | applied | browse"])


def split_pasted_command(command: str) -> list[str]:
    """Split a pasted command without treating Windows path separators as escapes."""
    if os.name != "nt":
        return shlex.split(command)
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    import builtins

    return builtins.list(lexer)


def preprocess_args(args: list[str]) -> list[str]:
    """Cleans up args if someone pasted a raw 'npx skills add ...' command from skills.sh."""
    # 1. skctl npx skills ... / skctl skills ... -> skctl ...
    while args and args[0] in ("npx", "skills"):
        args = args[1:]

    # 2. The same paste after the subcommand, whether the shell split it
    # (skctl add npx skills add y) or it arrived as one quoted argument
    # (skctl add "npx skills add y --skill foo").
    if len(args) >= 2 and args[0] == "add":
        rest = args[1:]
        if rest[0].startswith(tuple(word + " " for word in PASTE_NOISE)):
            rest = split_pasted_command(rest[0]) + rest[1:]
        while rest and rest[0] in PASTE_NOISE:
            rest = rest[1:]
        args = ["add"] + rest

    # 3. Subcommand aliases.
    if args[:1] == ["sync"] and args[1:2] in (["push"], ["pull"], ["init"]):
        # Preserve explicit actions from when sync was an alias for backup.
        args = ["backup"] + args[1:]
    elif args and args[0] in SUBCOMMAND_ALIASES:
        args = [SUBCOMMAND_ALIASES[args[0]]] + args[1:]
    elif args and args[0] in SUBCOMMAND_EXPANSIONS:
        args = SUBCOMMAND_EXPANSIONS[args[0]] + args[1:]

    # 4. Expand valueless flags: bare -p/--project means the current directory,
    # and bare -P/--preset means the configured default preset.
    result = []
    for i, arg in enumerate(args):
        result.append(arg)
        bare = i + 1 >= len(args) or args[i + 1].startswith("-")
        if arg in ("-p", "--project") and bare:
            result.append(".")
        elif arg in ("-P", "--preset") and bare:
            result.append(load_config().get("default_preset", "default"))
        elif arg in ("-s", "--skill") and bare and args[0] == "apply":
            result.append(SELECT_INTERACTIVELY)
        elif arg in ("-r", "--remote") and bare and args[0] == "search":
            result.append("default")

    return result


def print_project_context() -> None:
    """Print project context: project directory, detected agents, and applied presets."""
    cwd = Path.cwd()
    home = Path.home()
    try:
        if cwd == home:
            project_path = "~"
        elif cwd.is_relative_to(home):
            project_path = f"~/{cwd.relative_to(home)}"
        else:
            project_path = str(cwd)
    except (ValueError, AttributeError):
        project_path = str(cwd)

    from skill_ctl.registry import read_project_file

    applied = read_project_file(cwd)
    console.print()
    console.print(f"  [bold]Project:[/bold] {project_path}")
    if applied:
        preset_summaries = []
        for name, data in applied.items():
            skills = data.get("skills", []) if isinstance(data, dict) else []
            count = len(skills)
            preset_summaries.append(f"{name} ({count} skill{'s' if count != 1 else ''})")
        console.print(f"  [bold]Applied presets:[/bold] {', '.join(preset_summaries)}")


def print_status_summary() -> None:
    """Print the detected agents, skill store location, and its preset and skill counts."""
    cwd = Path.cwd()
    known_agents = [
        ("Claude Code (.claude)", [cwd / ".claude"]),
        ("Antigravity (.agents)", [cwd / ".agents"]),
        ("Cursor (.cursor)", [cwd / ".cursor"]),
        ("Windsurf (.windsurf)", [cwd / ".codeium" / "windsurf", cwd / ".windsurf"]),
        ("Codex (.codex)", [cwd / ".codex"]),
        ("Cline (.cline)", [cwd / ".cline"]),
        ("Gemini (.gemini)", [cwd / ".gemini"]),
        (
            "GitHub Copilot (.github)",
            [cwd / ".github" / "copilot", cwd / ".github" / "copilot-instructions.md"],
        ),
        ("Goose (.goose)", [cwd / ".goose"]),
    ]

    detected = []
    seen = set()
    for name, paths in known_agents:
        if any(p.exists() for p in paths):
            detected.append(name)
            seen.add(name)

    try:
        for item in sorted(cwd.iterdir()):
            if item.is_dir() and item.name.startswith(".") and (item / "skills").is_dir():
                label = f"{item.name.lstrip('.').title()} ({item.name})"
                if not any(item.name in s for s in seen):
                    detected.append(label)
                    seen.add(label)
    except OSError:
        pass

    from skill_ctl.skillscan import get_preset_skills

    preset_dirs = (
        sorted(d for d in PRESETS_DIR.iterdir() if d.is_dir()) if PRESETS_DIR.is_dir() else []
    )
    skill_count = sum(len(get_preset_skills(d)) for d in preset_dirs)

    console.print()
    if detected:
        agents_display = ", ".join(detected)
        console.print(f"[dim]Detected agents: {agents_display}[/dim]")
    console.print(
        f"[dim]{BASE_DIR} · {len(preset_dirs)} preset{'s' if len(preset_dirs) != 1 else ''}, "
        f"{skill_count} skill{'s' if skill_count != 1 else ''}[/dim]"
    )


def print_root_help() -> None:
    print_project_context()
    console.print()
    print_usage("skctl <COMMAND>")
    console.print()
    for group, commands in ROOT_COMMAND_GROUPS:
        print_help_panel(
            group, [f"[header]{name:<12}[/header] {description}" for name, description in commands]
        )
    print_help_panel(
        "Examples",
        [
            "skctl add owner/repo --preset writing",
            "skctl apply writing",
        ],
    )
    console.print("[dim]Run `skctl <command> --help` for command options.[/dim]")
    if not shutil.which("fzf"):
        console.print("[dim]Tip: install fzf for interactive selection.[/dim]")
    if not (shutil.which("bat") or shutil.which("batcat")):
        console.print("[dim]Tip: install bat for richer previews.[/dim]")
    print_status_summary()


def run_app(app, args: list[str], prog_name: str) -> None:
    """Invoke a Typer app, returning on success instead of exiting.

    Click ends a successful command with `sys.exit(0)`, but main() is expected
    to return so its callers keep going. A non-zero exit is a real failure (or
    a usage error Click has already reported), so it is left to propagate.

    Theming typer's help renderer is armed here rather than in main(), because
    this is the only path that lets typer render anything. It is armed, not
    applied: typer imports its renderer only for help and errors, so the
    styling waits for that import and a command that just runs pays nothing.
    """
    import typer

    install_typer_styling(load_config().get("theme"))
    try:
        typer.main.get_command(app)(args=args, prog_name=prog_name)
    except SystemExit as exit_signal:
        if exit_signal.code not in (0, None):
            raise


def main() -> None:
    cleaned_args = preprocess_args(sys.argv[1:])
    if cleaned_args and cleaned_args[0] in ("version", "--version", "-V"):
        # Answered locally, before config or theme setup: it must work in a
        # broken install, and it is what a bug report asks for first.
        from skill_ctl import __version__

        print(f"skctl {__version__}")
        return
    dry_run = cleaned_args[:1] in (["apply"], ["sync"]) and "--dry-run" in cleaned_args
    dry_run = dry_run or (
        cleaned_args[:1] == ["backup"] and "pull" in cleaned_args and "--dry-run" in cleaned_args
    )
    sync_status = cleaned_args[:1] == ["sync"] and "status" in cleaned_args
    update_check = cleaned_args[:1] == ["self-update"] and "--check" in cleaned_args
    # Dry runs and update checks must not create or migrate config.yaml.
    if not (dry_run or update_check or sync_status):
        ensure_config()
    set_theme(load_config().get("theme"))

    # Fast path: targeted command execution without loading the other 14 modules
    if cleaned_args and cleaned_args[0] in SUBCOMMAND_LOADERS:
        cmd_name = cleaned_args[0]
        if cmd_name == "presets" and (
            cleaned_args[1:] == ["--help"]
            or (len(cleaned_args) == 3 and cleaned_args[2] == "--help")
        ):
            print_preset_help(cleaned_args[1] if len(cleaned_args) == 3 else None)
            return
        mod_name, func_name = SUBCOMMAND_LOADERS[cmd_name]
        module = __import__(mod_name, fromlist=[func_name])
        func = getattr(module, func_name)
        import typer

        app = typer.Typer(add_completion=False)
        app.command(cmd_name)(func)
        run_app(app, cleaned_args[1:], f"skctl {cmd_name}")
        return

    if not cleaned_args:
        print_root_help()
        return

    import typer

    app = typer.Typer(
        add_completion=False,
        help="AI Agent Skill & Preset Manager powered by npx skills (skills.sh)",
    )
    for cmd_name, func in get_all_commands().items():
        app.command(cmd_name)(func)
    run_app(app, cleaned_args, "skctl")


if __name__ == "__main__":
    main()
