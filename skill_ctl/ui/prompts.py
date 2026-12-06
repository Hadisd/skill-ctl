import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from rich.prompt import Prompt

from skill_ctl.config import load_config
from skill_ctl.constants import ALL_PRESETS, PREVIEW_TOGGLE_BIND, preview_window_options
from skill_ctl.registry import load_applied
from skill_ctl.skillscan import get_preset_skills
from skill_ctl.theme import THEMES, canonical_theme_name, fzf_color_arg, is_valid_theme
from skill_ctl.ui import console, print_error, print_warn

ALL_SKILLS = "0"

from skill_ctl.picker import preview_markdown_command as _preview_markdown_command


def _ask(label: str, **kwargs: object) -> str:
    try:
        return Prompt.ask(label, console=console, **kwargs).strip()
    except (EOFError, KeyboardInterrupt):
        console.print()
        raise SystemExit(0)


def _use_preset_picker(count: int, config: dict) -> bool:
    picker_mode = str(config.get("prompts", {}).get("picker", "auto")).lower()
    try:
        threshold = max(0, int(config.get("prompts", {}).get("preset_picker_threshold", 10)))
    except (TypeError, ValueError):
        threshold = 10
    return (
        count > threshold
        and shutil.which("fzf")
        and picker_mode not in ("numbers", "number", "none", "false")
        and (picker_mode == "fzf" or sys.stdin.isatty())
    )


def _browse_preset_choices(
    choices: list[str],
    config: dict,
    presets_dir: Optional[Path],
    extra: tuple[str, str],
    default_preset: Optional[str] = None,
    allow_back: bool = False,
) -> Optional[int]:
    with tempfile.TemporaryDirectory(prefix="skctl-preset-picker-") as temporary:
        previews = Path(temporary)
        rows = []
        if allow_back:
            back_preview = previews / "back"
            back_preview.write_text("# Back\n\nReturn to previous menu.\n", encoding="utf-8")
            rows.append(f"-1\tBack (return to previous menu)\t{back_preview}")

        extra_preview = previews / "extra"
        extra_text = extra[1]
        if not extra_text.startswith("#"):
            extra_text = f"# {extra[0]}\n\n{extra_text}"
        extra_preview.write_text(extra_text.strip() + "\n", encoding="utf-8")
        rows.append(f"0\t{extra[0]}\t{extra_preview}")
        applied_map = load_applied()
        for index, name in enumerate(choices, 1):
            preset_dir = presets_dir / name if presets_dir else None
            skills = sorted(get_preset_skills(preset_dir).keys()) if preset_dir else []
            projects = sorted(path for path, presets in applied_map.items() if name in presets)
            preview = previews / str(index)
            md = [
                f"# {name}",
                "",
                f"**Location:** `{preset_dir}`" if preset_dir else "",
                "",
            ]
            if projects:
                md.append(f"### Applied Projects ({len(projects)})")
                for project in projects:
                    md.append(f"- `{project}`")
                md.append("")
            else:
                md.append("### Applied Projects\n*(none)*\n")

            if skills:
                md.append(f"### Skills ({len(skills)})")
                for skill in skills:
                    md.append(f"- **{skill}**")
                md.append("")
            else:
                md.append("### Skills\n*(none)*\n")

            preview.write_text("\n".join(md).strip() + "\n", encoding="utf-8")
            marker = " *" if name == default_preset else ""
            rows.append(f"{index}\t{name}{marker}\t{preview}")
        preview_command = _preview_markdown_command("{3}")
        fzf_bin = shutil.which("fzf") or "fzf"
        is_cmd = sys.platform == "win32" and fzf_bin.lower().endswith((".cmd", ".bat"))
        try:
            result = subprocess.run(
                [
                    fzf_bin,
                    "--delimiter",
                    "\t",
                    "--with-nth",
                    "2",
                    "--header",
                    "↵ choose · Esc cancel · ^/ view",
                    "--color",
                    fzf_color_arg(config.get("theme")),
                    "--bind",
                    PREVIEW_TOGGLE_BIND,
                    "--preview",
                    preview_command,
                    "--preview-window",
                    preview_window_options(),
                ],
                input="\n".join(rows),
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=is_cmd,
            )
        except OSError:
            return -1 if allow_back else None
        if result.returncode != 0:
            return -1 if allow_back else None
        val = result.stdout.partition("\t")[0]
        return int(val) if (val.isdigit() or (val.startswith("-") and val[1:].isdigit())) else None


def prompt_apply_destination(target_project: Path) -> str:
    """Ask whether to apply skills to the current project or globally."""
    console.print()
    console.print("[dim]Where would you like to apply?[/dim]")
    try:
        proj_label = (
            "~/" + target_project.relative_to(Path.home()).as_posix()
            if target_project.is_relative_to(Path.home())
            else str(target_project)
        )
    except Exception:
        proj_label = str(target_project)
    console.print(f"  [choice]1)[/choice] Current project [dim]({proj_label}; default)[/dim]")
    console.print(
        "  [choice]2)[/choice] Global [dim](~/.agents/skills, ~/.claude/skills, ...)[/dim]"
    )
    return _ask("[bold]Choose destination[/bold]", choices=["1", "2"], default="1")


def prompt_apply_type() -> str:
    console.print()
    console.print("[dim]What would you like to apply?[/dim]")
    console.print(
        "  [choice]1)[/choice] Specific skill(s) [dim](search & pick across all presets; default)[/dim]"
    )
    console.print(
        "  [choice]2)[/choice] An entire preset [dim](apply all skills from a preset)[/dim]"
    )
    return _ask("[bold]Choose an option[/bold]", choices=["1", "2"], default="1")


def prompt_preset(
    names: list[str],
    target_project: Optional[Path] = None,
    presets_dir: Optional[Path] = None,
    include_all: bool = True,
    default_name: Optional[str] = None,
) -> str:
    config = load_config()
    default_choice = "0" if include_all else "1"
    if default_name and default_name in names and not include_all:
        default_choice = str(names.index(default_name) + 1)

    if _use_preset_picker(len(names), config):
        extra = (
            ("all presets", "Search every skill across all presets.")
            if include_all
            else ("cancel", "Cancel selection.")
        )
        selected = _browse_preset_choices(
            names,
            config,
            presets_dir,
            extra,
            default_name,
        )
        if selected is None:
            raise SystemExit(0)
        if selected == 0:
            if include_all:
                return ALL_PRESETS
            raise SystemExit(0)
        return names[selected - 1]

    if include_all:
        console.print(
            "  [header]0)[/header] [header]all presets[/header] [dim](search every skill; default)[/dim]"
        )
    for index, name in enumerate(names, 1):
        marker = " [dim]*[/dim]" if name == default_name else ""
        console.print(f"  [choice]{index})[/choice] {name}{marker}")
    if target_project is not None:
        console.print(f"[dim]Applying to[/dim] [path]{target_project}[/path]")
    while True:
        picked = _ask("[bold]Preset to apply[/bold]", default=default_choice)
        if picked == "0" and include_all:
            return ALL_PRESETS
        if picked.isdigit() and 1 <= int(picked) <= len(names):
            return names[int(picked) - 1]
        if picked in names:
            return picked
        valid = (
            f"0, a number from 1 to {len(names)}"
            if include_all
            else f"a number from 1 to {len(names)}"
        )
        print_warn(f"No preset '{picked}'. Pick {valid}, or a name.")


def prompt_skills(names: list[str], action: str = "apply") -> list[str]:
    console.print(
        f"  [header]{ALL_SKILLS})[/header] [header]all skills[/header]"
        f" [dim]({len(names)})[/dim] [dim](default)[/dim]"
    )
    for index, name in enumerate(names, 1):
        console.print(f"  [choice]{index})[/choice] {name}")
    tokens = _ask(f"[bold]Skills to {action}[/bold]", default=ALL_SKILLS).replace(",", " ").split()
    if not tokens or ALL_SKILLS in tokens:
        return names
    chosen = [
        names[int(token) - 1] if token.isdigit() and 1 <= int(token) <= len(names) else token
        for token in tokens
    ]
    chosen = [name for name in chosen if name in names]
    if not chosen:
        print_error("No known skills selected; nothing to do.")
        raise SystemExit(1)
    return chosen


def prompt_preset_or_new(
    names: list[str],
    default_preset: str = "default",
    presets_dir: Optional[Path] = None,
    allow_back: bool = False,
) -> Optional[str]:
    choices = [default_preset] + [name for name in names if name != default_preset]
    config = load_config()
    if _use_preset_picker(len(choices), config):
        selected = _browse_preset_choices(
            choices,
            config,
            presets_dir,
            extra=("Create new preset", "Create an empty preset, then name it."),
            default_preset=default_preset,
            allow_back=allow_back,
        )
        if selected == -1 or (selected is None and allow_back):
            return "back"
        if selected is None:
            return None
        if selected == 0:
            return prompt_new_preset_name()
        return choices[selected - 1]

    console.print("  [header]0)[/header] [path]Create new preset[/path]")
    for index, name in enumerate(choices, 1):
        if name == default_preset:
            console.print(f"  [choice]{index})[/choice] {name} [dim]*[/dim]")
        else:
            console.print(f"  [choice]{index})[/choice] {name}")
    if allow_back:
        console.print("  [choice]b)[/choice] Back")
    default_index = "1"
    while True:
        picked = _ask("[bold]Preset (number or name)[/bold]", default=default_index)
        if allow_back and picked.lower() in ("b", "back"):
            return "back"
        if not picked.isdigit():
            if picked:
                return picked
            continue
        index = int(picked)
        if index == 0:
            return prompt_new_preset_name()
        if 1 <= index <= len(choices):
            return choices[index - 1]
        print_warn(f"Pick a number from 0 to {len(choices)}, or a name.")


def prompt_new_preset_name() -> str:
    while True:
        name = _ask("[bold]Enter preset name[/bold]")
        if name:
            return name
        print_warn("Preset name cannot be empty.")


def prompt_destination(
    presets_dir: Path,
    default_preset: str = "default",
    target_project: Optional[Path] = None,
    allow_back: bool = False,
    allow_add_more: bool = False,
    selected_summary: Optional[str] = None,
) -> tuple[Optional[str], bool, bool]:
    presets_dir.mkdir(parents=True, exist_ok=True)
    names = sorted(path.name for path in presets_dir.iterdir() if path.is_dir())
    proj = target_project or Path.cwd()
    try:
        proj_label = (
            "~/" + proj.relative_to(Path.home()).as_posix()
            if proj.is_relative_to(Path.home())
            else str(proj)
        )
    except Exception:
        proj_label = str(proj)

    console.print()
    if selected_summary:
        console.print(f"[bold]Selected:[/bold] [header]{selected_summary}[/header]")
    console.print("[dim]Where would you like to install?[/dim]")
    console.print(f"  [choice]1)[/choice] Current project [dim]({proj_label}; default)[/dim]")
    console.print("  [choice]2)[/choice] Preset [dim](~/.skill-ctl/presets/...)[/dim]")
    console.print(
        "  [choice]3)[/choice] Global [dim](~/.agents/skills, ~/.claude/skills, ...)[/dim]"
    )
    choices = ["1", "2", "3"]
    if allow_add_more:
        console.print("  [choice]+)[/choice] Search & add another skill")
        choices.extend(["+", "add", "more"])
    if allow_back:
        console.print("  [choice]b)[/choice] Back to skill search")
        choices.extend(["b", "back"])

    choice = _ask("[bold]Choose destination[/bold]", choices=choices, default="1")
    if choice in ("b", "back"):
        return "back", False, False
    if choice in ("+", "add", "more"):
        return "add_more", False, False
    if choice == "1":
        return None, True, False
    if choice == "2":
        p_name = prompt_preset_or_new(names, default_preset, presets_dir, allow_back=allow_back)
        if p_name == "back":
            return prompt_destination(
                presets_dir,
                default_preset=default_preset,
                target_project=target_project,
                allow_back=allow_back,
                allow_add_more=allow_add_more,
                selected_summary=selected_summary,
            )
        return p_name, False, False
    return None, False, True


def prompt_theme(names: list[str], current: str) -> str:
    console.print("[dim]Select a theme:[/dim]")
    for index, name in enumerate(names, 1):
        marker = "[success]*[/success]" if name == current else " "
        palette = THEMES.get(name, {})
        if palette:
            swatch = f"[{palette['header']}]■[/] [{palette['accent']}]■[/] [{palette['choice']}]■[/] [{palette['success']}]■[/] [{palette['warn']}]■[/] [{palette['error']}]■[/]"
        else:
            swatch = ""
        console.print(f" {marker} [choice]{index})[/choice] {swatch}  [bold]{name}[/bold]")
    default = str(names.index(current) + 1) if current in names else "1"
    while True:
        picked = _ask("[bold]Theme (number or name)[/bold]", default=default)
        if picked.isdigit() and 1 <= int(picked) <= len(names):
            return names[int(picked) - 1]
        if is_valid_theme(picked):
            return canonical_theme_name(picked)
        print_warn(f"Pick a number from 1 to {len(names)}, or a name.")


def prompt_add_source() -> str:
    console.print("[dim]No skill package provided. What do you want to do?[/dim]")
    console.print("  [choice]1)[/choice] Find on skills.sh")
    console.print("  [choice]2)[/choice] Pick from presets")
    return _ask("[bold]Choose an option[/bold]", choices=["1", "2"], default="1")


def pick_from_labels(rows: list) -> list:
    """The numbered fallback when the rows span presets, so names need qualifying."""
    labels = [f"{row.get('location', row['preset'])}/{row['skill']}" for row in rows]
    chosen = set(prompt_skills(labels))
    return [row for row, label in zip(rows, labels) if label in chosen]
