"""Exercise two-device sync using real Git repositories and isolated homes."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def device(tmp_path, name):
    home = tmp_path / name
    home.mkdir()
    return dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        PYTHONPATH=str(REPO_ROOT),
        GIT_AUTHOR_NAME="sync test",
        GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="sync test",
        GIT_COMMITTER_EMAIL="test@example.com",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )


def base(env):
    return Path(env["HOME"]) / ".skill-ctl"


def skill(env, name="tdd", content="# tdd\n"):
    path = base(env) / "presets" / "demo" / ".agents" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def git(env, *args):
    return subprocess.run(
        ["git", "-C", str(base(env)), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def run(env, *args, ok=True):
    result = subprocess.run(
        [sys.executable, "-m", "skill_ctl.cli", *args],
        env=env,
        cwd=env["HOME"],
        capture_output=True,
        text=True,
    )
    if ok:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0, result.stdout + result.stderr
    return result.stdout + result.stderr


@pytest.fixture
def remote(tmp_path):
    path = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(path)], check=True)
    return f"file://{path}"


def pair(tmp_path, remote):
    first, second = device(tmp_path, "first"), device(tmp_path, "second")
    skill(first)
    for env in (first, second):
        run(env, "backup", "init", "--repo", remote)
        run(env, "sync")
    # Both devices share history before editing independently.
    run(first, "sync")
    return first, second


def test_sync_initial_upload_fresh_restore_and_idempotence(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    assert (base(second) / "presets/demo/.agents/skills/tdd/SKILL.md").read_text() == "# tdd\n"
    head = git(first, "rev-parse", "HEAD")
    assert "Presets synced" in run(first, "sync")
    assert git(first, "rev-parse", "HEAD") == head
    assert git(first, "status", "--porcelain") == ""


def test_sync_merges_independent_edits_and_deletions(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    skill(first, "react", "# react\n")
    skill(second, "pytest", "# pytest\n")
    (base(second) / "presets/demo/.agents/skills/tdd/SKILL.md").unlink()
    run(first, "sync")
    run(second, "sync", "-m", "desktop changes")
    run(first, "sync")
    for env in (first, second):
        assert (base(env) / "presets/demo/.agents/skills/react/SKILL.md").read_text() == "# react\n"
        assert (
            base(env) / "presets/demo/.agents/skills/pytest/SKILL.md"
        ).read_text() == "# pytest\n"
        assert not (base(env) / "presets/demo/.agents/skills/tdd/SKILL.md").exists()
        assert git(env, "status", "--porcelain") == ""
    assert git(first, "rev-parse", "HEAD") == git(second, "rev-parse", "HEAD")
    assert "desktop changes" in git(second, "log", "--format=%s")


def test_sync_handles_utf8_paths_with_windows_default_encoding(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    name = "\u540d-skill"
    skill(first, name, "# Unicode filename\n")
    run(first, "sync")
    skill(second, "local-skill", "# local work\n")
    # Exercise the real Git subprocesses with Windows' CP1252 text default.
    # The UTF-8 filename includes 0x8d, which CP1252 cannot decode.
    bootstrap = (
        "import subprocess; subprocess._text_encoding = lambda: 'cp1252'; "
        "from skill_ctl.cli import main; main()"
    )
    result = subprocess.run(
        [sys.executable, "-c", bootstrap, "sync"],
        env=second,
        cwd=second["HOME"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Presets synced" in result.stdout
    assert (
        base(second) / f"presets/demo/.agents/skills/{name}/SKILL.md"
    ).read_text() == "# Unicode filename\n"
    run(first, "sync")
    assert (
        base(first) / "presets/demo/.agents/skills/local-skill/SKILL.md"
    ).read_text() == "# local work\n"


def test_git_capture_handles_invalid_utf8_output(tmp_path, remote, monkeypatch):
    from skill_ctl.core import backup_repo as backup

    first, _ = pair(tmp_path, remote)
    content = base(first) / "presets/demo/.agents/skills/tdd/SKILL.md"
    content.write_bytes(b"# title\ninvalid byte: \xff\n")
    git(first, "add", "presets")
    git(first, "commit", "-m", "non-UTF8 skill content")
    monkeypatch.setattr(backup, "BASE_DIR", base(first))
    result = backup.git(["show", "HEAD:presets/demo/.agents/skills/tdd/SKILL.md"], capture=True)
    assert result.returncode == 0
    assert result.stdout == "# title\ninvalid byte: \ufffd\n"


def test_sync_conflict_aborts_preserves_versions_and_can_be_resolved(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    skill(first, content="# laptop version\n")
    local = skill(second, content="# desktop version\n")
    run(first, "sync")
    remote_head = git(first, "rev-parse", "HEAD")
    output = run(second, "sync", ok=False)
    assert "Conflicting files" in output
    assert "merge was aborted" in output
    assert local.read_text() == "# desktop version\n"
    assert git(second, "status", "--porcelain") == ""
    assert (
        git(second, "show", "HEAD:presets/demo/.agents/skills/tdd/SKILL.md") == "# desktop version"
    )
    assert (
        git(second, "show", "origin/main:presets/demo/.agents/skills/tdd/SKILL.md")
        == "# laptop version"
    )
    assert not (base(second) / ".git/MERGE_HEAD").exists()
    assert git(second, "ls-remote", "origin", "refs/heads/main").split()[0] == remote_head

    # Retrying cannot silently choose a side or overwrite the backup.
    run(second, "sync", ok=False)
    merge = subprocess.run(
        ["git", "-C", str(base(second)), "merge", "--no-edit", "origin/main"],
        env=second,
        capture_output=True,
        text=True,
    )
    assert merge.returncode != 0
    run(second, "sync", ok=False)  # An unresolved manual merge is protected.
    local.write_text("# resolved version\n")
    git(second, "add", "presets")
    git(second, "commit", "-m", "resolve skill conflict")
    run(second, "sync")
    run(first, "sync")
    assert (
        base(first) / "presets/demo/.agents/skills/tdd/SKILL.md"
    ).read_text() == "# resolved version\n"


@pytest.mark.parametrize("args", [("sync", "--dry-run"), ("sync", "status")])
def test_preview_and_status_fetch_without_changing_contents_or_history(tmp_path, remote, args):
    first, second = pair(tmp_path, remote)
    skill(first, "react")
    run(first, "sync")
    skill(second, "pytest")
    git(second, "add", "presets")
    git(second, "commit", "-m", "local skill")
    local = skill(second, "pending", "# not committed\n")
    config = base(second) / "config.yaml"
    config.unlink()  # A read-only operation must not create or migrate it.
    head = git(second, "rev-parse", "HEAD")
    remote_head = git(second, "ls-remote", "origin", "refs/heads/main")
    dirty = git(second, "status", "--porcelain")
    output = run(second, *args)
    assert "1 incoming commit(s), 1 outgoing commit(s)" in output
    assert "react" in output and "pytest" in output and "pending" in output
    assert local.read_text() == "# not committed\n"
    assert not config.exists()
    assert not (base(second) / "presets/demo/.agents/skills/react").exists()
    assert git(second, "rev-parse", "HEAD") == head
    assert git(second, "ls-remote", "origin", "refs/heads/main") == remote_head
    assert git(second, "status", "--porcelain") == dirty


def test_sync_on_fresh_device_merges_existing_local_skills(tmp_path, remote):
    first = device(tmp_path, "first")
    skill(first, "react")
    run(first, "backup", "init", "--repo", remote)
    run(first, "sync")
    second = device(tmp_path, "second")
    skill(second, "pytest")
    run(second, "backup", "init", "--repo", remote)
    run(second, "sync")
    assert (base(second) / "presets/demo/.agents/skills/react/SKILL.md").exists()
    assert (base(second) / "presets/demo/.agents/skills/pytest/SKILL.md").exists()
    run(first, "sync")
    assert (base(first) / "presets/demo/.agents/skills/pytest/SKILL.md").exists()


def test_sync_keeps_machine_files_local_and_preserves_empty_presets(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    config = base(second) / "config.yaml"
    config.write_text("theme: light\n")
    (base(first) / "applied.json").write_text('{"projects": {}}')
    cache = base(first) / "cache"
    cache.mkdir()
    (cache / "private.json").write_text("{}")
    (base(first) / "presets/empty").mkdir()
    run(first, "sync")
    run(second, "sync")
    assert "theme: light" in config.read_text()
    assert not (base(second) / "applied.json").exists()
    assert not (base(second) / "cache/private.json").exists()
    assert (base(second) / "presets/empty").is_dir()
    assert git(first, "ls-files", "config.yaml", "applied.json", "cache", ".backup.lock") == ""


def test_sync_refuses_remote_machine_files(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    run(first, "backup", "push", "--config")
    config = base(second) / "config.yaml"
    before = config.read_bytes()
    head = git(second, "rev-parse", "HEAD")
    output = run(second, "sync", ok=False)
    assert "files outside presets" in output
    assert config.read_bytes() == before
    assert git(second, "rev-parse", "HEAD") == head


def test_sync_requires_configuration(tmp_path):
    env = device(tmp_path, "first")
    assert "backup init --repo" in run(env, "sync", "--dry-run", ok=False)
    assert not base(env).exists()


def test_sync_fetch_failure_leaves_uncommitted_skills_untouched(tmp_path, remote):
    first, _ = pair(tmp_path, remote)
    local = skill(first, content="# pending\n")
    head = git(first, "rev-parse", "HEAD")
    git(first, "remote", "set-url", "origin", f"file://{tmp_path}/missing.git")
    run(first, "sync", ok=False)
    assert local.read_text() == "# pending\n"
    assert git(first, "rev-parse", "HEAD") == head


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX lock verification")
def test_backup_and_sync_share_an_operation_lock(tmp_path, remote):
    import fcntl

    first, _ = pair(tmp_path, remote)
    with (base(first) / ".backup.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for args in (("sync",), ("backup", "push"), ("backup", "pull")):
            output = run(first, *args, ok=False)
            assert "Another backup or sync is running" in output


@pytest.mark.parametrize("shell", ["fish", "bash", "zsh", "powershell"])
def test_sync_is_in_completion_scripts(tmp_path, shell):
    output = run(device(tmp_path, "first"), "completion", shell)
    assert "sync" in output
    if shell == "fish":
        assert "-l dry-run" in output and "-l message" in output
    else:
        assert "--dry-run" in output and "--message" in output


def global_skill(env, name="caveman", content="# caveman\n"):
    path = Path(env["HOME"]) / ".agents" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.parametrize("download_first", [False, True])
def test_global_sync_preserves_draft_at_incoming_skill_path(tmp_path, remote, download_first):
    first, second = pair(tmp_path, remote)
    global_skill(first, "research")
    run(first, "sync", "-g")
    if download_first:
        run(second, "sync")

    draft = Path(second["HOME"]) / ".agents/skills/research/notes.md"
    draft.parent.mkdir(parents=True)
    draft.write_text("Local draft\n", encoding="utf-8")
    head = git(second, "rev-parse", "HEAD")

    preview = run(second, "sync", "-g", "--dry-run")
    output = run(second, "sync", "-g", ok=False)
    for message in (preview, output):
        assert "paths without SKILL.md" in message
        assert "research" in message
    assert draft.read_text(encoding="utf-8") == "Local draft\n"
    assert not draft.with_name("SKILL.md").exists()
    assert git(second, "rev-parse", "HEAD") == head

    saved = Path(second["HOME"]) / "research-draft"
    draft.parent.rename(saved)
    run(second, "sync", "-g")
    assert draft.with_name("SKILL.md").is_file()
    assert (saved / "notes.md").read_text(encoding="utf-8") == "Local draft\n"


def test_global_sync_does_not_delete_folder_after_local_skill_file_is_removed(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "research")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    installed = Path(second["HOME"]) / ".agents/skills/research/SKILL.md"
    installed.unlink()
    draft = installed.with_name("notes.md")
    draft.write_text("Local draft\n", encoding="utf-8")
    head = git(second, "rev-parse", "HEAD")

    output = run(second, "sync", "-g", ok=False)
    assert "paths without SKILL.md" in output
    assert draft.read_text(encoding="utf-8") == "Local draft\n"
    assert git(second, "rev-parse", "HEAD") == head


def test_sync_global_skills_two_way_add_merge_and_delete(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "caveman", "# caveman\n")
    global_skill(second, "humanizer", "# humanizer\n")

    # Device 1 and Device 2 independently sync with -g
    run(first, "sync", "-g")
    run(second, "sync", "--global")
    run(first, "sync", "-g")

    for env in (first, second):
        home = Path(env["HOME"])
        assert (home / ".agents/skills/caveman/SKILL.md").read_text(
            encoding="utf-8"
        ) == "# caveman\n"
        assert (home / ".agents/skills/humanizer/SKILL.md").read_text(
            encoding="utf-8"
        ) == "# humanizer\n"

    # Deleting a global skill on Device 2 and syncing removes it on Device 1 too
    shutil.rmtree(Path(second["HOME"]) / ".agents" / "skills" / "caveman")
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    assert not (Path(first["HOME"]) / ".agents" / "skills" / "caveman").exists()
    assert (Path(first["HOME"]) / ".agents" / "skills" / "humanizer" / "SKILL.md").is_file()


def test_sync_global_dry_run_and_status_do_not_modify_disk(tmp_path, remote):
    first, _ = pair(tmp_path, remote)
    global_skill(first, "pending-global", "# pending\n")
    head = git(first, "rev-parse", "HEAD")

    for args in (("sync", "--dry-run", "-g"), ("sync", "status", "-g")):
        output = run(first, *args)
        assert "global/.agents/skills/pending-global" in output
        assert not (base(first) / "global").exists()
        assert not (base(first) / "global-sync.json").exists()
        assert git(first, "rev-parse", "HEAD") == head


def put_global(env, rel_dir, name):
    path = Path(env["HOME"]) / rel_dir / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {name}\n", encoding="utf-8")


def test_sync_global_restores_agent_folder_missing_on_other_device(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    put_global(first, ".cursor/skills", "cur")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    assert (Path(first["HOME"]) / ".cursor/skills/cur/SKILL.md").is_file()
    assert (Path(second["HOME"]) / ".cursor/skills/cur/SKILL.md").is_file()


def test_sync_global_narrower_config_does_not_delete_other_device_skills(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    put_global(first, ".cursor/skills", "cur")
    run(first, "sync", "-g")
    cfg = base(second) / "config.yaml"
    cfg.write_text(
        cfg.read_text(encoding="utf-8") + '\nglobal_skill_dirs:\n  - "~/.agents/skills"\n',
        encoding="utf-8",
    )
    run(second, "sync", "-g")
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    assert (Path(first["HOME"]) / ".cursor/skills/cur/SKILL.md").is_file()
    assert not (Path(second["HOME"]) / ".cursor").exists()
    assert "global/.cursor" not in run(second, "sync", "status", "-g")

    cfg.write_text(cfg.read_text(encoding="utf-8") + '  - "~/.cursor/skills"\n', encoding="utf-8")
    run(second, "sync", "-g")
    assert (Path(second["HOME"]) / ".cursor/skills/cur/SKILL.md").is_file()


@pytest.mark.parametrize("download", [("sync",), ("backup", "pull", "-y")])
def test_enabling_global_sync_preserves_skills_downloaded_without_restoring(
    tmp_path, remote, download
):
    first, second = pair(tmp_path, remote)
    global_skill(first, "remote-only", "# Remote\n")
    run(first, "sync", "-g")
    run(second, *download)
    global_skill(second, "local-only", "# Local\n")
    assert "D\tglobal/.agents/skills/remote-only" not in run(second, "sync", "status", "-g")

    run(second, "sync", "-g")
    run(first, "sync", "-g")
    for env in (first, second):
        assert (
            Path(env["HOME"]) / ".agents/skills/remote-only/SKILL.md"
        ).read_text() == "# Remote\n"
        assert (Path(env["HOME"]) / ".agents/skills/local-only/SKILL.md").read_text() == "# Local\n"
        assert (base(env) / "global-sync.json").is_file()
        assert git(env, "ls-files", "global-sync.json") == ""


def test_global_sync_after_plain_sync_restores_remote_edits_and_deletions(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# Original\n")
    global_skill(first, "deleted", "# Delete me\n")
    lock = Path(first["HOME"]) / ".agents/.skill-lock.json"
    lock.write_text(json.dumps({"version": 1, "skills": {"shared": {"source": "old/repo"}}}))
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    global_skill(first, "shared", "# Updated remotely\n")
    lock.write_text(json.dumps({"version": 1, "skills": {"shared": {"source": "new/repo"}}}))
    shutil.rmtree(Path(first["HOME"]) / ".agents/skills/deleted")
    run(first, "sync", "-g")
    run(second, "sync")
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    for env in (first, second):
        assert (
            Path(env["HOME"]) / ".agents/skills/shared/SKILL.md"
        ).read_text() == "# Updated remotely\n"
        assert not (Path(env["HOME"]) / ".agents/skills/deleted").exists()
        metadata = json.loads((Path(env["HOME"]) / ".agents/.skill-lock.json").read_text())
        assert metadata["skills"]["shared"]["source"] == "new/repo"


def test_global_sync_preserves_both_versions_when_plain_sync_downloaded_conflicting_edits(
    tmp_path, remote
):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# Original\n")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    global_skill(first, "shared", "# Remote edit\n")
    run(first, "sync", "-g")
    global_skill(second, "shared", "# Local edit\n")
    global_skill(second, "aaa-local", "# Pending local skill\n")
    run(second, "sync")
    head = git(second, "rev-parse", "HEAD")

    output = run(second, "sync", "-g", ok=False)
    assert "changed both locally and in the backup" in output
    assert git(second, "rev-parse", "HEAD") == head
    assert (Path(second["HOME"]) / ".agents/skills/shared/SKILL.md").read_text() == "# Local edit\n"
    assert (base(second) / "global/.agents/skills/shared/SKILL.md").read_text() == "# Remote edit\n"
    assert not (base(second) / "global/.agents/skills/aaa-local").exists()


def test_global_sync_state_cannot_delete_parent_paths(tmp_path, remote):
    first, _ = pair(tmp_path, remote)
    home = Path(first["HOME"])
    (home / ".agents/skills").mkdir(parents=True)
    private = home / ".agents/private/keep.txt"
    private.parent.mkdir()
    private.write_text("Keep this file\n", encoding="utf-8")
    (base(first) / "global-sync.json").write_text(
        json.dumps({".agents/skills": {"../private": "invalid"}}), encoding="utf-8"
    )
    run(first, "sync", "-g")
    assert private.read_text() == "Keep this file\n"


def test_global_sync_keeps_skills_that_were_only_ever_local_at_restore(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared")
    run(first, "sync", "-g")
    draft = global_skill(second, "draft", "# Never backed up\n")
    run(second, "backup", "pull", "-g", "-y")

    run(second, "sync", "-g")
    assert draft.read_text(encoding="utf-8") == "# Never backed up\n"
    run(first, "sync", "-g")
    assert (Path(first["HOME"]) / ".agents/skills/draft/SKILL.md").is_file()


def test_global_sync_ignores_a_baseline_naming_skills_never_backed_up(tmp_path, remote):
    """Versions up to 0.2.10 recorded local-only skills as synced."""
    from skill_ctl.core.global_skills import _dir_digest

    first, _ = pair(tmp_path, remote)
    draft = global_skill(first, "draft", "# Never backed up\n")
    (base(first) / "global-sync.json").write_text(
        json.dumps({".agents/skills": {"draft": _dir_digest(draft.parent)}}), encoding="utf-8"
    )
    run(first, "sync", "-g")
    assert draft.is_file()
    run(first, "sync", "-g")
    assert git(first, "ls-files", "global/.agents/skills/draft/SKILL.md")


def test_global_sync_does_not_upload_extra_copies_through_a_linked_agent_folder(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    agents = Path(second["HOME"]) / ".agents/skills"
    agents.mkdir(parents=True)
    claude = Path(second["HOME"]) / ".claude/skills"
    claude.parent.mkdir()
    claude.symlink_to(agents, target_is_directory=True)
    global_skill(first, "shared")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    run(second, "sync", "-g")
    assert (claude / "shared/SKILL.md").is_file()
    assert git(second, "ls-files", "global/.claude") == ""


def test_global_sync_keeps_links_to_skills_stored_elsewhere(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    home = Path(first["HOME"])
    source = home / "dev/mine/SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text("# mine\n", encoding="utf-8")
    links = [home / rel / "mine" for rel in (".agents/skills", ".claude/skills")]
    for link in links:
        link.parent.mkdir(parents=True)
        link.symlink_to(source.parent, target_is_directory=True)

    run(first, "sync", "-g")
    assert all(link.is_symlink() and link.resolve() == source.parent for link in links)

    source.write_text("# mine, edited\n", encoding="utf-8")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    assert all(link.is_symlink() for link in links)
    installed = Path(second["HOME"]) / ".agents/skills/mine/SKILL.md"
    assert installed.read_text(encoding="utf-8") == "# mine, edited\n"

    # A remote edit replaces the link, never the files it points at.
    installed.write_text("# remote edit\n", encoding="utf-8")
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    assert (links[0] / "SKILL.md").read_text(encoding="utf-8") == "# remote edit\n"
    assert source.read_text(encoding="utf-8") == "# mine, edited\n"


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_global_restore_requires_approval_to_discard_local_edits(tmp_path, remote, change):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# Original\n")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    if change == "edit":
        global_skill(first, "shared", "# Remote edit\n")
    else:
        shutil.rmtree(Path(first["HOME"]) / ".agents/skills/shared")
    run(first, "sync", "-g")
    local = global_skill(second, "shared", "# Local edit\n")

    output = run(second, "backup", "pull", "-g", ok=False)
    assert "shared" in output and "--yes" in output
    assert local.read_text(encoding="utf-8") == "# Local edit\n"

    run(second, "backup", "pull", "-g", "-y")
    if change == "edit":
        assert local.read_text(encoding="utf-8") == "# Remote edit\n"


def test_global_restore_protects_folders_without_a_skill_file(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "research")
    run(first, "sync", "-g")
    draft = Path(second["HOME"]) / ".agents/skills/research/notes.md"
    draft.parent.mkdir(parents=True)
    draft.write_text("Local draft\n", encoding="utf-8")

    assert "research" in run(second, "backup", "pull", "-g", ok=False)
    assert draft.read_text(encoding="utf-8") == "Local draft\n"


def test_global_restore_updates_unedited_skills_without_asking(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# Original\n")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    local_only = global_skill(second, "local-only")
    global_skill(first, "shared", "# Updated\n")
    run(first, "sync", "-g")

    run(second, "backup", "pull", "-g")
    updated = Path(second["HOME"]) / ".agents/skills/shared/SKILL.md"
    assert updated.read_text(encoding="utf-8") == "# Updated\n"
    assert local_only.is_file()


def installed(env, name="shared"):
    return Path(env["HOME"]) / ".agents/skills" / name / "SKILL.md"


def test_global_push_keeps_skills_this_device_never_installed(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared")
    run(first, "sync", "-g")
    run(second, "sync")
    global_skill(second, "extra")
    assert "D\tglobal" not in run(second, "backup", "status", "-g")
    run(second, "backup", "push", "-g")
    run(first, "sync", "-g")
    assert installed(first).is_file()
    assert installed(first, "extra").is_file()


def test_global_push_does_not_revert_newer_downloaded_skills(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# v1\n")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    global_skill(first, "shared", "# v2\n")
    run(first, "sync", "-g")
    run(second, "sync")
    run(second, "backup", "push", "-g")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    assert installed(first).read_text(encoding="utf-8") == "# v2\n"
    assert installed(second).read_text(encoding="utf-8") == "# v2\n"


def test_global_push_uploads_local_edits_and_deletions(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# v1\n")
    global_skill(first, "old")
    run(first, "backup", "push", "-g")
    run(second, "sync", "-g")
    global_skill(first, "shared", "# v2\n")
    shutil.rmtree(installed(first, "old").parent)
    run(first, "backup", "push", "-g")
    run(second, "sync", "-g")
    assert installed(second).read_text(encoding="utf-8") == "# v2\n"
    assert not installed(second, "old").exists()


def test_global_push_does_not_bring_back_a_deleted_skill(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    shutil.rmtree(installed(first).parent)
    run(first, "sync", "-g")
    run(second, "sync")
    run(second, "backup", "push", "-g")
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    assert git(second, "ls-files", "global") == ""
    assert not installed(first).exists()


def test_global_push_stops_on_conflicts_unless_forced(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared", "# v1\n")
    global_skill(first, "other")
    run(first, "sync", "-g")
    run(second, "sync")
    local = global_skill(second, "shared", "# mine\n")
    head = git(second, "rev-parse", "HEAD")
    assert "global/.agents/skills/shared" in run(second, "backup", "push", "-g", ok=False)
    assert git(second, "rev-parse", "HEAD") == head
    assert local.read_text(encoding="utf-8") == "# mine\n"

    run(second, "backup", "push", "-g", "--force", "-y")
    run(first, "sync", "-g")
    assert installed(first).read_text(encoding="utf-8") == "# mine\n"
    assert installed(first, "other").is_file()


@pytest.mark.parametrize("command", [("sync", "-g"), ("backup", "push", "-g")])
def test_global_upload_includes_skills_an_old_baseline_wrongly_lists(tmp_path, remote, command):
    from skill_ctl.core.global_skills import _dir_digest

    first, _ = pair(tmp_path, remote)
    draft = global_skill(first, "draft")
    (base(first) / "global-sync.json").write_text(
        json.dumps({".agents/skills": {"draft": _dir_digest(draft.parent)}}), encoding="utf-8"
    )
    run(first, *command)
    assert git(first, "ls-files", "global/.agents/skills/draft/SKILL.md")


@pytest.mark.parametrize("command", [("sync", "-g"), ("backup", "push", "-g")])
def test_global_upload_accepts_edits_through_a_linked_agent_folder(tmp_path, remote, command):
    first, second = pair(tmp_path, remote)
    agents = Path(second["HOME"]) / ".agents/skills"
    agents.mkdir(parents=True)
    claude = Path(second["HOME"]) / ".claude/skills"
    claude.parent.mkdir()
    claude.symlink_to(agents, target_is_directory=True)
    global_skill(first, "shared", "# v1\n")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    global_skill(second, "shared", "# v2\n")
    run(second, *command)
    run(first, "sync", "-g")
    assert installed(first).read_text(encoding="utf-8") == "# v2\n"
    assert git(second, "ls-files", "global/.claude") == ""


def test_forced_global_pull_names_an_unpushed_skill_it_deletes(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    global_skill(first, "shared")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    global_skill(first, "other")
    run(first, "sync", "-g")
    global_skill(second, "draft")
    # The remote moved on, so the draft is committed locally but never uploaded.
    run(second, "backup", "push", "-g", ok=False)
    output = run(second, "backup", "pull", "-g", "--force", "-y")
    assert "draft" in output.partition("changes not in the backup")[2]


def test_skill_digest_matches_the_format_saved_by_earlier_versions(tmp_path):
    """Changing a digest makes every synced skill look edited after an upgrade."""
    import hashlib

    from skill_ctl.core.global_skills import _dir_digest

    root = tmp_path / "skill"
    names = ["SKILL.md", "a/x", "a-b/x", "a.b", "a b/x", "Z/x", "c", ".hidden/f", "한글/é.md"]
    ignored = ["node_modules/p/i.js", "sub/.git", "__pycache__/m", "m.pyc", "d.pyc/keep.txt"]
    for name in names + ignored:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode("utf-8") * 9)
    (root / "empty").write_bytes(b"")
    links = {"dir-link": "a", "file-link": "SKILL.md", "outside": "..", "broken": "missing"}
    try:
        for name, target in links.items():
            (root / name).symlink_to(target, target_is_directory=name == "dir-link")
    except OSError:
        links = {}

    expected = hashlib.sha256()
    kept = [*names, "empty", *(name for name in links if name != "outside")]
    for rel in sorted(Path(name) for name in kept):
        expected.update(rel.as_posix().encode("utf-8") + b"\0")
        if (root / rel).is_symlink():
            expected.update(b"symlink\0" + os.fsencode(os.readlink(root / rel)) + b"\0")
        else:
            expected.update(hashlib.sha256((root / rel).read_bytes()).digest())
    assert _dir_digest(root) == expected.hexdigest()


def test_sync_skips_the_push_when_there_is_nothing_to_send(tmp_path, remote):
    first, second = pair(tmp_path, remote)
    skill(first)
    run(first, "sync")
    run(second, "sync")
    trace = dict(second, GIT_TRACE=str(tmp_path / "trace.log"))
    run(trace, "sync")
    assert "git push" not in (tmp_path / "trace.log").read_text(encoding="utf-8")
    skill(second, content="# edited\n")
    run(trace, "sync")
    assert "git push" in (tmp_path / "trace.log").read_text(encoding="utf-8")
    run(first, "sync")
    assert skill_text(first) == "# edited\n"


def skill_text(env):
    path = base(env) / "presets/demo/.agents/skills/tdd/SKILL.md"
    return path.read_text(encoding="utf-8")


def test_global_entries_case_insensitive_and_skips_dot_and_nested_skills(tmp_path, monkeypatch):
    from skill_ctl.core import global_skills

    home = tmp_path / "home"
    base_dir = home / ".skill-ctl"
    # Real skill with nested example SKILL.md and a bogus directory named SKILL.md.
    skill_dir = base_dir / "global/.agents/skills/tool"
    (skill_dir / "examples/demo").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# tool\n", encoding="utf-8")
    (skill_dir / "examples/demo/SKILL.md").write_text("# nested\n", encoding="utf-8")
    (base_dir / "global/.agents/skills/not-a-skill/SKILL.md").mkdir(parents=True)

    monkeypatch.setattr(global_skills, "BASE_DIR", base_dir)
    by_dir = global_skills.backed_up_global_skills_by_dir()
    assert by_dir == {".agents/skills": {"tool": skill_dir}}

    entries = global_skills.global_entries(
        [
            "global/.agents/skills/lower/skill.md",
            "global/.codex/skills/.system/SKILL.md",
            "global/.agents/skills/valid/SKILL.md",
        ]
    )
    assert entries == {(".agents/skills", "lower"), (".agents/skills", "valid")}


def test_restore_global_preserves_matching_non_agents_dir_and_cross_dir_symlinks(
    tmp_path, monkeypatch
):
    from skill_ctl.core import global_skills

    home = tmp_path / "home"
    base_dir = home / ".skill-ctl"
    config = {
        "global_skill_dirs": [
            str(home / ".agents/skills"),
            str(home / ".claude/skills"),
        ]
    }
    # 1. Matching real dir in .claude/skills keeps its local .git metadata across restores.
    staged_only_claude = base_dir / "global/.claude/skills/solo"
    staged_only_claude.mkdir(parents=True)
    (staged_only_claude / "SKILL.md").write_text("# solo\n", encoding="utf-8")
    local_solo = home / ".claude/skills/solo"
    (local_solo / ".git").mkdir(parents=True)
    (local_solo / ".git/HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (local_solo / "SKILL.md").write_text("# solo\n", encoding="utf-8")

    # 2. Backup has V1 in .agents and V2 in .claude; locally .agents/skills/shared symlinks to .claude/skills/shared (V1).
    for rel, text in ((".agents/skills", "# v1\n"), (".claude/skills", "# v2\n")):
        d = base_dir / "global" / rel / "shared"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(text, encoding="utf-8")
    local_claude_shared = home / ".claude/skills/shared"
    local_claude_shared.mkdir(parents=True)
    (local_claude_shared / "SKILL.md").write_text("# v1\n", encoding="utf-8")
    (home / ".agents/skills").mkdir(parents=True)
    try:
        (home / ".agents/skills/shared").symlink_to(local_claude_shared, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")

    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(global_skills, "BASE_DIR", base_dir)

    global_skills.restore_global_skills(config=config)

    assert (local_solo / ".git/HEAD").is_file(), "unchanged non-.agents skill should not be wiped"
    assert (home / ".agents/skills/shared/SKILL.md").read_text(encoding="utf-8") == "# v1\n"
    assert (home / ".claude/skills/shared/SKILL.md").read_text(encoding="utf-8") == "# v2\n"
    assert global_skills.uncommitted_global_changes(config) == []


@pytest.fixture
def preset_devices(tmp_path, remote):
    """Two synced devices; the first has preset 'demo' copied into its global folders."""
    first, second = pair(tmp_path, remote)
    run(first, "apply", "demo", "-g", "-a", "universal")
    run(first, "apply", "demo", "-g", "-a", "claude")
    return first, second


def preset_copy(env, name="tdd"):
    return Path(env["HOME"]) / ".agents" / "skills" / name


def test_global_sync_does_not_upload_preset_copies(preset_devices):
    first, second = preset_devices
    assert preset_copy(first).is_dir() and not preset_copy(first).is_symlink()
    run(first, "backup", "push", "-g")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    assert not (base(first) / "global").exists()
    assert not preset_copy(second).exists()

    # An edited copy is still the preset's, but the edit must not be silently unprotected.
    (preset_copy(first) / "SKILL.md").write_text("# edited\n", encoding="utf-8")
    assert "Not backed up" in run(first, "sync", "-g")
    assert not (base(first) / "global").exists()
    assert (preset_copy(first) / "SKILL.md").read_text(encoding="utf-8") == "# edited\n"


def test_applying_and_removing_a_preset_never_touches_another_devices_skill(preset_devices):
    first, second = preset_devices
    preset_copy(second).mkdir(parents=True)
    (preset_copy(second) / "SKILL.md").write_text("# standalone\n", encoding="utf-8")
    run(second, "sync", "-g")

    assert "Kept existing preset copy" in run(first, "sync", "-g")
    assert (preset_copy(first) / "SKILL.md").read_text(encoding="utf-8") == "# tdd\n"
    run(second, "sync", "-g")
    assert (preset_copy(second) / "SKILL.md").read_text(encoding="utf-8") == "# standalone\n"

    # The standalone skill disappearing from the backup must not take the preset's copy along.
    shutil.rmtree(preset_copy(second))
    run(second, "sync", "-g")
    run(first, "sync", "-g")
    assert preset_copy(first).is_dir()


def test_preset_copies_an_older_version_uploaded_stay_in_the_backup(preset_devices):
    first, second = preset_devices
    applied = base(first) / "applied.json"
    record = applied.read_text(encoding="utf-8")
    applied.unlink()  # Without a record the copy is uploaded, as versions up to 0.2.13 did.
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    assert preset_copy(second).is_dir()

    applied.write_text(record, encoding="utf-8")
    for env in (first, second, first):
        run(env, "sync", "-g")
        assert preset_copy(env).is_dir()
    assert (base(second) / "global/.agents/skills/tdd").is_dir()


def test_forced_global_pull_replaces_a_preset_copy_and_its_record(preset_devices):
    first, second = preset_devices
    preset_copy(second).mkdir(parents=True)
    (preset_copy(second) / "SKILL.md").write_text("# standalone\n", encoding="utf-8")
    run(second, "sync", "-g")
    (preset_copy(first) / "SKILL.md").write_text("# edited\n", encoding="utf-8")

    refused = run(first, "backup", "pull", "-g", "--force", ok=False)
    assert "requires confirmation" in refused
    output = run(first, "backup", "pull", "-g", "--force", "--yes")
    assert "changes not in the backup" in output
    assert (preset_copy(first) / "SKILL.md").read_text(encoding="utf-8") == "# standalone\n"

    # It is a standalone skill from here on: edits sync, and unapply leaves it alone.
    (preset_copy(first) / "SKILL.md").write_text("# standalone v2\n", encoding="utf-8")
    run(first, "sync", "-g")
    run(second, "sync", "-g")
    assert (preset_copy(second) / "SKILL.md").read_text(encoding="utf-8") == "# standalone v2\n"
    run(first, "unapply", "demo", "-g", "--yes", "--force")
    assert preset_copy(first).is_dir()
