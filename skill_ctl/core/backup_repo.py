"""Git repository and locking shared by the backup and sync commands."""

import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from typing import Optional

from skill_ctl.core.config import ensure_config
from skill_ctl.core.constants import BASE_DIR
from skill_ctl.ui import print_error, print_success, print_warn

BRANCH = "main"

GITIGNORE = """# Ignore all root-level entries by default so cache, machine config, and future files stay local
/*

# Whitelist only presets, global skills, and gitignore
!/.gitignore
!/presets/
!/global/

# Ignore noise within presets and global
node_modules/
__pycache__/
*.pyc
.DS_Store
"""


def git(args: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    """Run git inside ~/.skill-ctl."""
    if shutil.which("git") is None:
        print_error("'git' not found on PATH. Install git and retry.")
        sys.exit(1)
    return subprocess.run(
        ["git", "-C", str(BASE_DIR)] + args,
        capture_output=capture,
        text=True,
        # Git's raw UTF-8 paths must not use Windows' locale-dependent codec.
        encoding="utf-8",
        errors="replace",
    )


def has_repo() -> bool:
    return (BASE_DIR / ".git").is_dir()


@contextmanager
def backup_lock():
    """Serialize backup and sync operations, including background pushes."""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    with (BASE_DIR / ".backup.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)

            def acquire():
                return msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                return msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                return fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                return fcntl.flock(lock, fcntl.LOCK_UN)

        try:
            acquire()
        except OSError:
            print_error("Another backup or sync is running. Try again when it finishes.")
            raise SystemExit(1)
        try:
            yield
        finally:
            if sys.platform == "win32":
                lock.seek(0)
            release()


def sanitize_url(url: Optional[str]) -> str:
    """Mask embedded credentials in a git URL to prevent logging secrets."""
    if not url:
        return ""
    return re.sub(r"://[^/]+@", "://***@", url)


def remote_url() -> Optional[str]:
    if not has_repo():
        return None
    result = git(["remote", "get-url", "origin"], capture=True)
    return result.stdout.strip() if result.returncode == 0 else None


def repo_url(repo: str) -> str:
    """Accept a full URL, 'owner/name', or a bare name (which needs gh to create)."""
    if not repo or repo.startswith("-"):
        print_error(f"Invalid repository '{repo}': cannot start with '-'.")
        sys.exit(1)
    if "://" in repo or repo.startswith("git@"):
        return repo
    if repo.count("/") == 1:
        return f"https://github.com/{repo}.git"
    print_error(f"Cannot tell who owns '{repo}'. Pass owner/name or a full URL.")
    sys.exit(1)


def ensure_local_repo() -> None:
    """Make ~/.skill-ctl a git repo, without touching any remote."""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    ensure_config()
    if not has_repo():
        if git(["init", "-b", BRANCH]).returncode != 0:
            sys.exit(1)
        print_success(f"Initialized git repository at {BASE_DIR}")
    gitignore = BASE_DIR / ".gitignore"
    if (
        not gitignore.exists()
        or "!/presets/" not in gitignore.read_text(encoding="utf-8")
        or "!/global/" not in gitignore.read_text(encoding="utf-8")
    ):
        gitignore.write_text(GITIGNORE, encoding="utf-8")


def keep_empty_presets() -> None:
    """Give every empty preset a .gitkeep, since git stores no empty directories.

    A preset you made but have not filled yet would otherwise vanish on restore.
    """
    presets_dir = BASE_DIR / "presets"
    if not presets_dir.is_dir():
        return
    for preset in presets_dir.iterdir():
        if not preset.is_dir():
            continue
        if any(p.is_file() for p in preset.rglob("*")):
            continue
        try:
            (preset / ".gitkeep").touch()
        except OSError as e:
            print_warn(f"Could not mark empty preset '{preset.name}': {e}")


def set_remote(url: str) -> None:
    verb = "set-url" if remote_url() else "add"
    if git(["remote", verb, "origin", url]).returncode != 0:
        sys.exit(1)


def untrack_if_tracked(*rel_paths: str) -> None:
    """Drop files or directories from the next commit without deleting them from disk.

    Handles backups made before config.yaml/applied.json/cache were gitignored:
    once tracked, `git add -A` keeps re-adding a file regardless of
    .gitignore, so it must be explicitly untracked once.
    """
    res = git(["ls-files", "--", *rel_paths], capture=True)
    if res.returncode == 0 and res.stdout.strip():
        git(["rm", "-r", "--cached", "-q", "--ignore-unmatch", "--", *rel_paths])


def commit_presets(message: str, include_config: bool = False, presets_only: bool = False) -> None:
    """Record local preset changes while keeping machine-specific files local."""
    from skill_ctl.core.storage import remove_redundant_agent_folders

    presets_dir = BASE_DIR / "presets"
    if presets_dir.is_dir():
        remove_redundant_agent_folders(presets_dir.iterdir())
    keep_empty_presets()
    local_only = ["applied.json", "cache", ".metadata_cache.json"]
    untrack_if_tracked(*local_only, *([] if include_config else ["config.yaml"]))
    if include_config:
        if git(["add", "-f", "config.yaml"]).returncode != 0:
            sys.exit(1)
    if git(["add", "-A"]).returncode != 0:
        sys.exit(1)
    if presets_only:
        paths = git(["ls-files", "-z"], capture=True)
        if paths.returncode != 0:
            sys.exit(paths.returncode)
        for path in paths.stdout.split("\0"):
            if (
                path
                and path != ".gitignore"
                and not path.startswith("presets/")
                and not path.startswith("global/")
            ):
                if git(["rm", "--cached", "-q", "--", path]).returncode != 0:
                    sys.exit(1)

    staged = git(["diff", "--cached", "--quiet"]).returncode
    if staged == 0:
        print_warn("Nothing changed since the last backup.")
    elif staged != 1:
        sys.exit(staged)
    elif git(["commit", "-m", message]).returncode != 0:
        sys.exit(1)
