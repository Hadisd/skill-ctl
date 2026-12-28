"""Choosing skills from a list, in fzf when it can run (picker).

Both `search` and the skill question in `apply` end up here. It knows nothing
about presets beyond the rows handed to it, which is what lets `presets` use it
without the two modules importing each other.
"""

import atexit
import functools
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Optional

from skill_ctl.core.config import global_skill_dirs, load_config
from skill_ctl.core.constants import (
    BASE_DIR,
    PREVIEW_TOGGLE_BIND,
    preview_window_options,
)
from skill_ctl.ui import print_warn
from skill_ctl.ui.formatting import format_relative_time, shell_quote
from skill_ctl.ui.picker_filter import prioritize_names
from skill_ctl.ui.theme import bat_theme, fzf_color_arg, picker_ansi

# Descriptions are truncated for fzf, whose lines cannot wrap. The preview pane
# shows the whole SKILL.md anyway.
PICK_DESC_LIMIT = 160
PICK_NAME_WIDTH = 22
PICK_LOCATION_WIDTH = 12
PICK_UPDATED_WIDTH = 10

# Keys worth knowing, spelled out rather than left to be discovered.
DEFAULT_HEADER = (
    f"{'Skill':<{PICK_NAME_WIDTH}}  {'Location':<{PICK_LOCATION_WIDTH}}  {'Updated':<{PICK_UPDATED_WIDTH}}  Description\n"
    "Tab sel · ^A all / ^D none · ↵ apply · A-A dest · A-P preset · A-G global · A-X del"
)


def truncate(value: object, width: int) -> str:
    text = str(value or "").replace("\t", " ")
    return text if len(text) <= width else text[: width - 1] + "…"


def preview_markdown_command(field_placeholder: str = "{5}") -> str:
    """Render markdown preview using bat or glow when available, falling back to cat/type."""
    width = '"%FZF_PREVIEW_COLUMNS%"' if os.name == "nt" else '"$FZF_PREVIEW_COLUMNS"'
    theme = shell_quote(bat_theme(load_config().get("theme")))
    bat_options = (
        f"--color=always --paging=never --style=plain --language=md --theme={theme} "
        f"--squeeze-blank --wrap=character --terminal-width={width}"
    )
    if shutil.which("bat"):
        return f"bat {bat_options} {field_placeholder}"
    if shutil.which("batcat"):
        return f"batcat {bat_options} {field_placeholder}"
    if shutil.which("glow"):
        return f"glow --style dark {field_placeholder}"
    command = "type" if os.name == "nt" else "cat"
    return f"{command} {field_placeholder}"


def preview_command() -> str:
    """Use an installed Markdown renderer, with plain text as the fallback."""
    skill_file = r"{5}\SKILL.md" if os.name == "nt" else "{5}/SKILL.md"
    return preview_markdown_command(skill_file)


_METADATA_CACHE: Optional[dict] = None
_METADATA_CACHE_DIRTY = False
METADATA_CACHE_FILE = BASE_DIR / ".metadata_cache.json"
MAX_METADATA_CACHE_ENTRIES = 5000
MAX_METADATA_CACHE_BYTES = 8 * 1024 * 1024


def _prune_metadata_cache(cache: dict) -> bool:
    before = len(cache)
    for path in list(cache):
        if not isinstance(cache[path], dict) or not os.path.isfile(path):
            del cache[path]
    while len(cache) > MAX_METADATA_CACHE_ENTRIES:
        del cache[next(iter(cache))]
    return len(cache) != before


def _load_metadata_cache() -> dict:
    global _METADATA_CACHE, _METADATA_CACHE_DIRTY
    if _METADATA_CACHE is not None:
        return _METADATA_CACHE
    if METADATA_CACHE_FILE.is_file():
        try:
            with METADATA_CACHE_FILE.open("rb") as source:
                raw = source.read(MAX_METADATA_CACHE_BYTES + 1)
            data = json.loads(raw) if len(raw) <= MAX_METADATA_CACHE_BYTES else None
            if isinstance(data, dict):
                _METADATA_CACHE = data
                _METADATA_CACHE_DIRTY = _prune_metadata_cache(data)
                return _METADATA_CACHE
        except Exception:
            pass
    _METADATA_CACHE = {}
    return _METADATA_CACHE


def _save_metadata_cache() -> None:
    global _METADATA_CACHE_DIRTY
    if not _METADATA_CACHE_DIRTY or _METADATA_CACHE is None:
        return
    try:
        _prune_metadata_cache(_METADATA_CACHE)
        serialized = json.dumps(_METADATA_CACHE, separators=(",", ":"))
        while len(serialized) > MAX_METADATA_CACHE_BYTES:
            for path in list(_METADATA_CACHE)[: max(1, len(_METADATA_CACHE) // 2)]:
                del _METADATA_CACHE[path]
            serialized = json.dumps(_METADATA_CACHE, separators=(",", ":"))
        METADATA_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp_file = METADATA_CACHE_FILE.with_suffix(".tmp")
        temp_file.write_text(serialized, encoding="utf-8")
        temp_file.replace(METADATA_CACHE_FILE)
        _METADATA_CACHE_DIRTY = False
    except OSError:
        pass


atexit.register(_save_metadata_cache)


def parse_skill_meta(skill_dir: Path) -> tuple[str, str, Optional[float | str]]:
    """Parse name, description, and optional updated date from a skill's SKILL.md frontmatter."""
    name, description, updated_at = skill_dir.name, "", None
    try:
        with (skill_dir / "SKILL.md").open("r", encoding="utf-8", errors="replace") as source:
            text = source.read(8000)
    except OSError:
        return name, description, updated_at
    if not text.startswith("---"):
        return name, description, updated_at

    _, _, rest = text.partition("\n")
    block, sep, _ = rest.partition("\n---")
    if not sep:
        return name, description, updated_at

    # Search reads this metadata for every installed skill. PyYAML is much more
    # work than the scalar fields need, especially across large presets.
    values = {}
    needs_yaml = False
    lines = block.splitlines()
    for index, line in enumerate(lines):
        key, marker, value = line.partition(":")
        if not marker or key not in ("name", "description", "updated", "updated_at", "date"):
            continue
        value = value.strip()
        if value in ("|", ">", "|-", ">-", "|+", ">+"):
            continuation = []
            for next_line in lines[index + 1 :]:
                if next_line and not next_line[:1].isspace():
                    break
                continuation.append(next_line.strip())
            value = " ".join(continuation)
        elif key == "description" and value[:1] in "\"'":
            # Quoted YAML can contain escapes or span several lines. Those are
            # uncommon, so keep PyYAML as the accurate fallback.
            needs_yaml = True
        elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value

    if needs_yaml:
        try:
            import yaml

            values = yaml.load(block, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        except Exception:
            return name, description, updated_at
        if not isinstance(values, dict):
            return name, description, updated_at

    name = values.get("name") or name
    description = " ".join(str(values.get("description", "")).split())
    updated_at = values.get("updated") or values.get("updated_at") or values.get("date")
    if isinstance(updated_at, date):
        updated_at = updated_at.isoformat()
    return name, description, updated_at


def _metadata_matches(entry: object, st: os.stat_result) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get("mtime_ns") == st.st_mtime_ns
        and entry.get("size") == st.st_size
        and entry.get("ino") == st.st_ino
        and entry.get("dev") == st.st_dev
    )


@functools.lru_cache(maxsize=128)
def _resolved_metadata_root(root: str, _identity: tuple) -> str:
    """Directory stat fields in the key invalidate retargeted symlink roots."""
    return os.path.realpath(root)


def _resolve_skill_file(filename: str, file_stat: os.stat_result) -> str:
    # Windows junctions and filesystems without inode IDs need the full resolver.
    if sys.platform == "win32" or not file_stat.st_ino:
        return str(Path(filename).resolve())
    absolute = filename if os.path.isabs(filename) else os.path.join(os.getcwd(), filename)
    parent, name = os.path.split(absolute)
    root, folder = os.path.split(parent)
    if folder in ("", ".", ".."):
        return str(Path(filename).resolve())
    root_stat = os.stat(root)
    if not root_stat.st_ino:
        return str(Path(filename).resolve())
    identity = (root_stat.st_dev, root_stat.st_ino, root_stat.st_mtime_ns, root_stat.st_ctime_ns)
    resolved_parent = os.path.join(_resolved_metadata_root(root, identity), folder)
    if not os.path.islink(resolved_parent):
        candidate = os.path.join(resolved_parent, name)
        try:
            candidate_stat = os.lstat(candidate)
        except OSError:
            candidate_stat = None
        if candidate_stat is not None and stat.S_ISLNK(candidate_stat.st_mode):
            return str(Path(filename).resolve())
        if candidate_stat is not None and (candidate_stat.st_dev, candidate_stat.st_ino) == (
            file_stat.st_dev,
            file_stat.st_ino,
        ):
            return candidate
        _resolved_metadata_root.cache_clear()
    return str(Path(filename).resolve())


def skill_meta(skill_dir: Path | str) -> tuple[str, str, Optional[float | str]]:
    """The name, description, and update timestamp from a skill's SKILL.md frontmatter/mtime.

    Falls back to the directory name, no description, and file mtime.
    Uses an mtime/size-validated cache for fast repeat searches.
    """
    global _METADATA_CACHE_DIRTY
    folder_name = (
        os.path.basename(os.path.normpath(skill_dir))
        if isinstance(skill_dir, str)
        else skill_dir.name
    )
    skill_file = os.path.join(skill_dir, "SKILL.md")
    try:
        st = os.stat(skill_file)
    except OSError:
        return folder_name, "", None

    cache = _load_metadata_cache()
    # Most skills already use canonical paths. Identity checks also catch a replaced
    # file or a retargeted parent link with the same timestamp and byte length.
    resolved = skill_file if os.path.isabs(skill_file) else os.path.abspath(skill_file)
    entry = cache.get(resolved)
    matches = _metadata_matches(entry, st)
    if not st.st_ino or not matches:
        try:
            resolved = _resolve_skill_file(skill_file, st)
        except OSError:
            return folder_name, "", None
        entry = cache.get(resolved)
        matches = _metadata_matches(entry, st)
    if matches:
        return (
            entry.get("name", folder_name),
            entry.get("description", ""),
            entry.get("updated_at", st.st_mtime),
        )

    name, description, frontmatter_updated = parse_skill_meta(Path(skill_dir))
    updated_at = frontmatter_updated or st.st_mtime
    cache[resolved] = {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "ino": st.st_ino,
        "dev": st.st_dev,
        "name": name,
        "description": description,
        "updated_at": updated_at,
    }
    while len(cache) > MAX_METADATA_CACHE_ENTRIES:
        del cache[next(iter(cache))]
    _METADATA_CACHE_DIRTY = True
    return name, description, updated_at


def format_global_location(path_or_label: str) -> str:
    """Format global path as a short 'G: <agent>' label for picker and search."""
    cleaned = path_or_label.removeprefix("global:")
    parts = Path(cleaned).parts
    if len(parts) >= 2 and parts[-1] == "skills":
        agent_part = parts[-2]
    else:
        agent_part = parts[-1] if parts else cleaned
    agent_name = agent_part.lstrip(".")
    return f"G: {agent_name}" if agent_name else "G: global"


def rows_for(preset: str, skills: dict, scope: str = "preset") -> list:
    """Pickable rows for one location's skills, in name order."""
    rows = []
    for folder, path in sorted(skills.items()):
        name, description, updated_at = skill_meta(path)
        rows.append(
            {
                "skill": folder,
                "preset": preset,
                "scope": scope,
                "location": preset if scope == "preset" else format_global_location(preset),
                "name": name,
                "description": description,
                "updated_at": updated_at,
                "path": str(path),
            }
        )
    return rows


def get_global_skills(config: dict) -> list:
    """Skills in configured global folders, keeping their folder as the source."""
    rows = []
    for directory in global_skill_dirs(config):
        if not directory.is_dir():
            continue
        skills = {}
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.startswith(".") or not entry.is_dir():
                        continue
                    if os.path.isfile(os.path.join(entry.path, "SKILL.md")):
                        skills[entry.name] = entry.path
        except OSError:
            pass
        label = (
            "~/" + directory.relative_to(Path.home()).as_posix()
            if directory.is_relative_to(Path.home())
            else str(directory)
        )
        rows.extend(rows_for(label, skills, scope="global"))
    return rows


def wants_picker(config: dict, explicit: bool = False) -> bool:
    """Whether to ask with fzf rather than a numbered list.

    `prompts.picker`: "auto" (the default) uses fzf when it is installed and there
    is a terminal for it to draw on, "fzf" always tries, "numbers" never does.
    Asking for it on the command line overrides the setting.
    """
    if not shutil.which("fzf"):
        return False
    if explicit:
        return True
    mode = str(config.get("prompts", {}).get("picker", "auto")).lower()
    if mode == "fzf":
        return True
    if mode in ("numbers", "number", "none", "false"):
        return False
    return sys.stdin.isatty()


def pick(rows: list, header: Optional[str] = None, action: str = "apply", query: str = "") -> list:
    """Choose from the rows: fzf when it can run, a numbered list otherwise."""
    _save_metadata_cache()
    if shutil.which("fzf"):
        chosen, ran = pick_with_fzf(rows, header, query)
        if ran:
            return chosen
        print_warn("fzf could not run here; falling back to a numbered list.")

    from skill_ctl.ui.prompts import prompt_skills

    labels = [f"{row.get('location', row['preset'])}/{row['skill']}" for row in rows]
    chosen_labels = set(prompt_skills(labels, action=action))
    return [row for row, label in zip(rows, labels) if label in chosen_labels]


def pick_with_fzf(rows: list, header: Optional[str] = None, query: str = "") -> tuple:
    """Hand the rows to fzf, with each skill's SKILL.md in the preview pane.

    Returns what was chosen and whether fzf ran at all. fzf draws on stderr and
    reads the keyboard from /dev/tty, not from the stdin we feed the candidates
    through, so only stdout is captured. Choosing nothing exits 1 or 130 and is no
    error; only its own failure (exit 2, no terminal to draw on, say) sends the
    choice back to the numbered prompt.
    """
    colors = picker_ansi(load_config().get("theme"))
    reset = colors["reset"]
    dim = colors.get("updated", colors.get("description", "\x1b[2m"))
    lines = [
        "\t".join(
            (
                f"{colors['name']}{truncate(row['skill'], PICK_NAME_WIDTH):<{PICK_NAME_WIDTH}}{reset}",
                f"{colors['location']}{truncate(row.get('location') or row.get('preset', ''), PICK_LOCATION_WIDTH):<{PICK_LOCATION_WIDTH}}{reset}",
                f"{dim}{truncate(format_relative_time(row.get('updated_at'), short=True) or '-', PICK_UPDATED_WIDTH):<{PICK_UPDATED_WIDTH}}{reset}",
                f"{colors['description']}{truncate(row['description'], PICK_DESC_LIMIT)}{reset}",
                row["path"],
            )
        )
        for row in rows
    ]
    with tempfile.TemporaryDirectory(prefix="skctl-picker-") as temporary:
        snapshot = Path(temporary) / "rows.json"
        snapshot.write_text(json.dumps(lines), encoding="utf-8")
        helper = Path(__file__).with_name("picker_filter.py")
        # This helper uses only the standard library; skip site and package startup.
        reload_rows = (
            f"{shell_quote(sys.executable)} -S {shell_quote(str(helper))} "
            f"{shell_quote(str(snapshot))} {{q}}"
        )

        fzf_bin = shutil.which("fzf") or "fzf"
        is_cmd = sys.platform == "win32" and fzf_bin.lower().endswith((".cmd", ".bat"))
        try:
            result = subprocess.run(
                [
                    fzf_bin,
                    "--multi",
                    "--ansi",
                    "--no-sort",
                    "--no-hscroll",
                    "--tabstop",
                    "2",
                    "--query",
                    query,
                    "--delimiter",
                    "\t",
                    "--with-nth",
                    "1,2,3,4",
                    "--nth",
                    "1..4",
                    "--id-nth",
                    "5",
                    "--header",
                    header or DEFAULT_HEADER,
                    "--color",
                    fzf_color_arg(load_config().get("theme")),
                    "--expect",
                    "alt-p,alt-g,alt-x,alt-a",
                    "--bind",
                    f"ctrl-a:select-all,ctrl-d:deselect-all,{PREVIEW_TOGGLE_BIND}",
                    # Restore selected paths against every row before filtering again.
                    "--bind",
                    f"change:disable-search+reload-sync({reload_rows})",
                    "--bind",
                    "load:enable-search",
                    "--preview",
                    preview_command(),
                    "--preview-window",
                    preview_window_options(),
                ],
                input="\n".join(prioritize_names(lines, query)),
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=is_cmd,
            )
        except OSError:
            return [], False
    if result.returncode >= 2 and result.returncode != 130:
        return [], False
    output_lines = result.stdout.splitlines()
    action = (
        output_lines.pop(0)
        if output_lines and output_lines[0] in ("alt-p", "alt-g", "alt-x", "alt-a")
        else None
    )
    if output_lines and not output_lines[0]:
        output_lines.pop(0)
    picked = {
        line.split("\t")[4] for line in output_lines if line.strip() and len(line.split("\t")) >= 5
    }
    chosen = []
    for row in rows:
        if row["path"] in picked:
            row_copy = dict(row)
            row_copy["_action"] = action
            chosen.append(row_copy)
    return chosen, True
