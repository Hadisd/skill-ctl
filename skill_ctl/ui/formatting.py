"""Small formatting helpers shared by local and remote pickers."""

import os
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def shell_quote(value: str) -> str:
    """Quote a token for the shell fzf runs its reload/preview commands in."""
    if os.name == "nt":
        return '"' + value.replace('"', '""') + '"'
    return shlex.quote(value)


def format_relative_time(value: object, short: bool = False) -> Optional[str]:
    """Format an ISO timestamp string or Unix timestamp into a relative human-readable string."""
    if not value:
        return None
    dt = None
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts > 1e11:
                ts /= 1000.0
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    elif isinstance(value, str):
        val = value.strip()
        if not val:
            return None
        if val.isdigit():
            return format_relative_time(int(val), short=short)
        try:
            if "." in val and val.replace(".", "", 1).isdigit():
                return format_relative_time(float(val), short=short)
        except Exception:
            pass
        try:
            val = val.replace("Z", "+00:00")
            dt = datetime.fromisoformat(val)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    if not dt:
        return None

    now = datetime.now(timezone.utc)
    diff = now - dt
    total_seconds = int(diff.total_seconds())

    date_str = dt.strftime("%Y-%m-%d")
    if total_seconds < 0:
        return date_str
    if total_seconds < 60:
        rel = "just now"
    elif total_seconds < 3600:
        mins = total_seconds // 60
        rel = f"{mins}m ago" if mins > 1 else "1m ago"
    elif total_seconds < 86400:
        hours = total_seconds // 3600
        rel = f"{hours}h ago" if hours > 1 else "1h ago"
    elif total_seconds < 86400 * 30:
        days = total_seconds // 86400
        rel = f"{days}d ago" if days > 1 else "1d ago"
    elif total_seconds < 86400 * 365:
        months = total_seconds // (86400 * 30)
        rel = f"{months}mo ago" if months > 1 else "1mo ago"
    else:
        years = total_seconds // (86400 * 365)
        rel = f"{years}y ago" if years > 1 else "1y ago"

    if short:
        return rel
    return f"{rel} ({date_str})"


def skills_section(skills: list[str]) -> list[str]:
    """Markdown lines listing a preset's skills in a picker preview."""
    if not skills:
        return ["### Skills\n*(none)*\n"]
    return [f"### Skills ({len(skills)})", *(f"- **{skill}**" for skill in skills), ""]


def preset_overview(
    name: str, preset_dir: Optional[Path], projects: list[str], skills: list[str]
) -> list[str]:
    """Markdown lines introducing a preset in a picker preview."""
    lines = [f"# {name}", "", f"**Location:** `{preset_dir}`" if preset_dir else "", ""]
    if projects:
        lines += [
            f"### Applied Projects ({len(projects)})",
            *(f"- `{project}`" for project in projects),
            "",
        ]
    else:
        lines.append("### Applied Projects\n*(none)*\n")
    return lines + skills_section(skills)
