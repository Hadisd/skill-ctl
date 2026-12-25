"""Resolve preset names for commands that read or modify their directories."""

import sys
from pathlib import Path

from skill_ctl.core.config import valid_preset_name
from skill_ctl.core.constants import PRESETS_DIR
from skill_ctl.ui import print_error


def preset_path(preset_name: str, root: Path = PRESETS_DIR) -> Path:
    """Resolve one directory name under the preset root."""
    name = str(preset_name)
    if not valid_preset_name(name):
        print_error(f"Invalid preset name '{name}': must be a single directory name.")
        sys.exit(1)
    path = root / name
    if path.parent != root or path.name != name:
        print_error(f"Invalid preset name '{name}': must be a single directory name.")
        sys.exit(1)
    return path
