"""Execution runner for npx skills with environment handling."""

import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Optional, Union

from skill_ctl.core.config import load_config
from skill_ctl.core.constants import PRESETS_DIR


def _compact_preset(cwd: Optional[str], code: int, args: list[str]) -> None:
    if code or not args or args[0] not in ("add", "update"):
        return
    directory = Path(cwd) if cwd else Path.cwd()
    if directory.resolve().parent != PRESETS_DIR.resolve():
        return
    from skill_ctl.core.storage import remove_redundant_agent_folders

    try:
        remove_redundant_agent_folders([directory])
    except OSError as error:
        warnings.warn(f"Could not remove redundant preset folders: {error}", RuntimeWarning)


def get_detected_global_agents() -> list[str]:
    """Returns agents to target for global installation without creating unused directories in home.
    Always includes 'universal' (~/.agents/skills) which is used by Antigravity, Cursor, Codex, Cline, etc.
    Also includes 'claude-code' if ~/.claude exists.
    """
    agents = ["universal"]
    home = Path.home()
    if (home / ".claude").is_dir():
        agents.append("claude-code")
    if (home / ".codeium" / "windsurf").is_dir() or (home / ".windsurf").is_dir():
        agents.append("windsurf")
    if (home / ".hermes").is_dir():
        agents.append("hermes")
    return agents


_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
REGISTER_MJS = (
    _ASSETS_DIR / "register.mjs"
    if (_ASSETS_DIR / "register.mjs").exists()
    else Path(__file__).resolve().parent.parent / "register.mjs"
)


def run_npx_skills(
    args: list[str],
    cwd: Optional[str] = None,
    capture: bool = False,
    stream: bool = True,
) -> Union[int, tuple[int, str]]:
    """Executes npx skills with the given arguments in the given cwd."""
    cmd_args = list(args)
    env = dict(os.environ)

    # Opt-in only (`npx.pass_github_token: true`): `npx --yes skills` runs an unpinned npm
    # package, and the `gh` login usually carries broad scopes, so it must not be handed to
    # that process unless the user asked. A token already exported in the environment is
    # inherited as before. The upside is avoiding the 60 req/hr unauthenticated rate limit
    # that makes npx skills fall back to cloning whole repositories.
    if (
        "GITHUB_TOKEN" not in env
        and "GH_TOKEN" not in env
        and load_config().get("npx", {}).get("pass_github_token", False)
    ):
        try:
            from skill_ctl.commands.catalog import get_github_token

            gh_token = get_github_token()
            if gh_token:
                env["GITHUB_TOKEN"] = gh_token
                env["GH_TOKEN"] = gh_token
        except Exception:
            pass

    # For 'add' without -g/--global, target project scope (-p) and inject the loader
    # to avoid the redundant "Installation scope: Project / Global" prompt.
    #
    # The loader edits upstream's own source as Node reads it, so it is the one
    # thing here that can break when `npx skills` changes. Nothing depends on it
    # working: without it the scope question simply comes back, which is why
    # `npx.patch_scope_prompt: false` can switch it off for good.
    if cmd_args and cmd_args[0] in ("add", "update"):
        if "-g" not in cmd_args and "--global" not in cmd_args:
            if "-p" not in cmd_args and "--project" not in cmd_args:
                cmd_args.append("-p")
            patch = load_config().get("npx", {}).get("patch_scope_prompt", True)
            if patch and REGISTER_MJS.exists():
                loader_opt = f"--no-deprecation --import={REGISTER_MJS.resolve().as_uri()}"
                env["NODE_OPTIONS"] = f"{loader_opt} {env.get('NODE_OPTIONS', '')}".strip()
            elif patch:
                warnings.warn(
                    f"Loader missing at {REGISTER_MJS}; 'npx skills' may ask for scope.",
                    RuntimeWarning,
                )

    # Resolve npx via PATH ourselves: on Windows it is 'npx.cmd', and subprocess
    # does not consult PATHEXT, so a bare "npx" would never be found there.
    npx = shutil.which("npx")
    if npx is None:
        warnings.warn("'npx' not found on PATH. Install Node.js and retry.", RuntimeWarning)
        return (1, "") if capture else 1

    # If -y / --yes is not passed, ensure npx skills runs interactively by clearing
    # AI agent detection env vars so it prompts the user for agent selection.
    if "-y" not in cmd_args and "--yes" not in cmd_args:
        for k in (
            "ANTIGRAVITY_AGENT",
            "AI_AGENT",
            "CURSOR_AGENT",
            "CURSOR_TRACE_ID",
            "GEMINI_CLI",
            "CODEX_SANDBOX",
        ):
            env.pop(k, None)

    # `npx --yes` skips npm's own "Need to install skills@x. Ok to proceed?" prompt.
    # Without it, a captured (non-streamed) run hides that prompt and hangs forever.
    base = [npx, "--yes", "skills"]

    if capture:
        proc = subprocess.Popen(
            base + cmd_args,
            cwd=cwd,
            env=env,
            # Nobody can see or answer a prompt when output is hidden, so fail fast.
            stdin=None if stream else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        lines = []
        if proc.stdout:
            for line in iter(proc.stdout.readline, ""):
                if stream:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                lines.append(line)
        code = proc.wait()
        _compact_preset(cwd, code, cmd_args)
        return code, "".join(lines)

    code = subprocess.run(base + cmd_args, cwd=cwd, env=env).returncode
    _compact_preset(cwd, code, cmd_args)
    return code
