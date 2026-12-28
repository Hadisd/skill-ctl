"""Turn --agent values into the skill folders a command works on."""

import re
import sys
from typing import Optional

from skill_ctl.core.config import get_agent_dir_map
from skill_ctl.ui import print_error


def is_single_agent(agent: Optional[str]) -> bool:
    return bool(agent and agent not in ("*", "all"))


def check_agent_name(agent: Optional[str]) -> None:
    """Exit on a name that could lead outside the agent folders."""
    if is_single_agent(agent) and (".." in agent or not re.fullmatch(r"[a-zA-Z0-9_.-]+", agent)):
        print_error(f"Invalid agent name '{agent}': must be an alphanumeric identifier.")
        sys.exit(1)


def chosen_agent_dirs(agent: str, config: dict) -> list[str]:
    """Skill folders for an explicit --agent: one agent's, or every known one."""
    agent_map = get_agent_dir_map(config)
    if is_single_agent(agent):
        return [agent_map.get(agent, f".{agent}/skills")]
    return list(dict.fromkeys(agent_map.values()))


def global_agent_dirs(agent: Optional[str], config: dict) -> list[str]:
    """Home-relative skill folders for a global install."""
    if agent:
        return chosen_agent_dirs(agent, config)
    agents = config.get("default_agents")
    if not agents:
        from skill_ctl.core.runner import get_detected_global_agents

        agents = get_detected_global_agents()
    agent_map = get_agent_dir_map(config)
    return list(dict.fromkeys(agent_map.get(a, f".{a}/skills") for a in agents))
