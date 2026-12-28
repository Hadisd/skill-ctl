"""Regression tests for destructive CLI operations, with isolated homes."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def safe_rmtree(path: Path) -> None:
    def _remove_readonly(func, p, _):
        try:
            os.chmod(p, 0o777)
            func(p)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_remove_readonly)


@pytest.fixture
def sandbox(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    source = home / ".skill-ctl" / "presets" / "demo" / "a"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("original preset\n", encoding="utf-8")
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        PYTHONPATH=str(REPO_ROOT),
        GIT_AUTHOR_NAME="test",
        GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="test",
        GIT_COMMITTER_EMAIL="test@example.com",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "skill_ctl.cli", *args],
            cwd=project,
            env=env,
            input="",
            capture_output=True,
            text=True,
        )

    return home, project, source, run


@pytest.mark.parametrize("first_agent", [None, "universal"])
def test_reapplying_copies_preserves_unowned_target(sandbox, first_agent):
    home, project, source, run = sandbox
    custom = project / ".claude" / "skills" / "a"
    custom.mkdir(parents=True)
    (custom / "SKILL.md").write_text("unrelated user work\n", encoding="utf-8")
    args = ["apply", "demo", "--copy"]
    if first_agent:
        args.extend(["--agent", first_agent])
    first = run(*args)
    assert first.returncode == 0, first.stderr
    (source / "SKILL.md").write_text("updated preset\n", encoding="utf-8")
    second = run("apply", "demo", "--copy")
    assert second.returncode == 0, second.stderr
    assert (custom / "SKILL.md").read_text() == "unrelated user work\n"
    assert (project / ".agents" / "skills" / "a" / "SKILL.md").read_text() == "updated preset\n"


def test_legacy_copy_record_does_not_authorize_overwriting(sandbox):
    home, project, source, run = sandbox
    assert run("apply", "demo", "--copy").returncode == 0
    record_path = project / "skills-applied.json"
    record = json.loads(record_path.read_text())
    record["presets"]["demo"].pop("copies", None)
    record["presets"]["demo"].pop("internal_links", None)
    record_path.write_text(json.dumps(record), encoding="utf-8")
    # Simulate a legacy real copy directory in .claude/skills alongside .agents/skills.
    secondary = project / ".claude" / "skills" / "a"
    secondary.unlink()
    secondary.mkdir(parents=True)
    (secondary / "SKILL.md").write_text("unproven ownership\n", encoding="utf-8")
    canonical = project / ".agents" / "skills" / "a" / "SKILL.md"
    canonical.write_text("unproven canonical\n", encoding="utf-8")
    result = run("apply", "demo", "--copy")
    assert result.returncode == 0, result.stderr
    assert canonical.read_text() == "unproven canonical\n"
    assert (secondary / "SKILL.md").read_text() == "unproven ownership\n"
    assert run("apply", "demo", "--copy", "--force").returncode == 0
    assert canonical.read_text() == "original preset\n"
    assert secondary.is_symlink() and (secondary / "SKILL.md").read_text() == "original preset\n"


@pytest.fixture
def remote_backup(tmp_path, sandbox):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)
    run = sandbox[3]
    result = run("backup", "push", "--repo", remote.as_uri())
    assert result.returncode == 0, result.stdout + result.stderr
    return remote.as_uri()


@pytest.mark.parametrize("fresh", [False, True])
def test_destructive_pull_requires_yes_without_terminal(sandbox, remote_backup, fresh):
    home, project, source, run = sandbox
    if fresh:
        safe_rmtree(home / ".skill-ctl" / ".git")
        args = ["backup", "pull", "--repo", remote_backup]
    else:
        args = ["backup", "pull", "--force"]
    content = source / "SKILL.md"
    content.write_text("unbacked local work\n", encoding="utf-8")
    result = run(*args)
    assert result.returncode != 0
    assert "--yes" in result.stdout + result.stderr
    assert content.read_text() == "unbacked local work\n"
    accepted = run(*args, "--yes")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert content.read_text() == "original preset\n"


def test_pull_preview_switching_remote_preserves_local_history(tmp_path, sandbox, remote_backup):
    home, project, source, run = sandbox
    remote_copy = tmp_path / "different.git"
    subprocess.run(["git", "clone", "--bare", "-q", remote_backup, str(remote_copy)], check=True)
    git_dir = home / ".skill-ctl" / ".git"
    (git_dir / "local-history-marker").write_text("local history", encoding="utf-8")
    before = {
        path.relative_to(git_dir): path.read_bytes()
        for path in git_dir.rglob("*")
        if path.is_file()
    }
    content = source / "SKILL.md"
    content.write_text("uncommitted work\n", encoding="utf-8")
    result = run("backup", "pull", "--repo", remote_copy.as_uri(), "--dry-run", "--yes")
    assert result.returncode == 0, result.stdout + result.stderr
    after = {
        path.relative_to(git_dir): path.read_bytes()
        for path in git_dir.rglob("*")
        if path.is_file()
    }
    assert after == before
    assert content.read_text() == "uncommitted work\n"


def test_pull_preview_does_not_initialize_local_store(sandbox, remote_backup):
    home, project, source, run = sandbox
    base = home / ".skill-ctl"
    safe_rmtree(base / ".git")
    for name in ("config.yaml", ".gitignore", ".backup.lock"):
        (base / name).unlink(missing_ok=True)
    result = run("backup", "pull", "--repo", remote_backup, "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "presets/demo/a/SKILL.md" in result.stdout
    assert not (base / ".git").exists()
    assert not (base / "config.yaml").exists()
    assert not (base / ".gitignore").exists()
    assert not (base / ".backup.lock").exists()


def test_windows_cleanup_preserves_unrelated_executables(tmp_path, monkeypatch):
    import skill_ctl.commands.self_update as updater

    prefix = tmp_path / "prefix"
    launcher = tmp_path / "launcher"
    directories = [prefix / "Scripts", prefix / "bin", launcher]
    for directory in directories:
        directory.mkdir(parents=True)
        for name in (
            "skctl.old.exe",
            "skill-ctl.old.exe",
            "gold.exe",
            "unrelated.old.exe",
            "skctl.exe",
        ):
            (directory / name).write_bytes(b"executable")
    monkeypatch.setattr(updater, "is_windows", lambda: True)
    monkeypatch.setattr(updater.sys, "prefix", str(prefix))
    monkeypatch.setattr(updater.sys, "argv", [str(launcher / "skctl.exe")])
    updater.cleanup_old_executables()
    for directory in directories:
        assert (directory / "gold.exe").read_bytes() == b"executable"
        assert (directory / "unrelated.old.exe").read_bytes() == b"executable"
        assert (directory / "skctl.exe").exists()
        assert not (directory / "skctl.old.exe").exists()
        assert not (directory / "skill-ctl.old.exe").exists()


@pytest.mark.parametrize(
    "selection, expected",
    [
        (["--skill", "a"], {".agents/skills/b", ".claude/skills/b"}),
        (["--agent", "universal"], {".claude/skills/a", ".claude/skills/b"}),
        (
            ["--agent", "universal", "--skill", "a"],
            {".claude/skills/a", ".agents/skills/b", ".claude/skills/b"},
        ),
    ],
)
def test_filtered_unapply_preserves_remaining_selection(sandbox, selection, expected):
    home, project, source, run = sandbox
    other = source.parent / "b"
    other.mkdir()
    (other / "SKILL.md").write_text("second skill\n", encoding="utf-8")
    assert run("apply", "demo", "--copy").returncode == 0
    lock_path = project / "skills-lock.json"
    lock_path.write_text(json.dumps({"version": 1, "skills": {"a": {}, "b": {}}}), encoding="utf-8")
    result = run("unapply", "demo", "--force", *selection)
    assert result.returncode == 0, result.stdout + result.stderr
    record_path = project / "skills-applied.json"
    assert record_path.exists()
    entry = json.loads(record_path.read_text())["presets"]["demo"]
    assert set(entry["skills"]) == {Path(path).name for path in expected}
    assert set(json.loads(lock_path.read_text())["skills"]) == set(entry["skills"])
    index = json.loads((home / ".skill-ctl" / "applied.json").read_text())
    assert "demo" in index["projects"][str(project)]
    for directory in (".agents", ".claude"):
        if (project / directory).exists():
            safe_rmtree(project / directory)
    synced = run("apply", "--resync")
    assert synced.returncode == 0, synced.stdout + synced.stderr
    actual = {
        Path(root).relative_to(project).as_posix()
        for root, _, files in os.walk(project, followlinks=True)
        if "SKILL.md" in files
    }
    assert actual == expected


def test_filtered_unapply_revokes_removed_copy_ownership(sandbox):
    home, project, source, run = sandbox
    assert run("apply", "demo", "--copy").returncode == 0
    assert run("unapply", "demo", "--agent", "universal", "--force").returncode == 0
    custom = project / ".agents" / "skills" / "a"
    custom.mkdir(parents=True)
    (custom / "SKILL.md").write_text("new unrelated work\n", encoding="utf-8")
    result = run("apply", "demo", "--copy")
    assert result.returncode == 0, result.stderr
    assert (custom / "SKILL.md").read_text() == "new unrelated work\n"


@pytest.mark.parametrize("global_apply", [False, True])
def test_rename_keeps_absolute_relative_and_custom_agent_links_working(sandbox, global_apply):
    home, project, source, run = sandbox
    flags = ["--global"] if global_apply else []
    destination = home if global_apply else project
    assert run("apply", "demo", "--symlink", *flags).returncode == 0
    assert run("apply", "demo", "--agent", "goose", "--symlink", *flags).returncode == 0
    relative = destination / ".agents" / "skills" / "a"
    relative.unlink()
    relative.symlink_to(os.path.relpath(source, relative.parent), target_is_directory=True)
    unrelated = destination / ".cursor" / "skills" / "unrelated"
    unrelated.parent.mkdir(parents=True)
    unrelated.symlink_to(project, target_is_directory=True)
    result = run("presets", "rename", "demo", "renamed")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not os.path.isabs(os.readlink(relative))
    for directory in (".agents", ".goose"):
        link = destination / directory / "skills" / "a"
        assert link.is_symlink()
        assert (link / "SKILL.md").read_text() == "original preset\n"
    assert unrelated.resolve() == project
    assert run("unapply", "renamed", *flags).returncode == 0
    assert not relative.is_symlink()
    assert not (destination / ".goose" / "skills" / "a").is_symlink()


def test_rename_keeps_internal_absolute_skill_links_working(sandbox):
    home, project, source, run = sandbox
    alias = source.parent / ".claude" / "skills" / "a"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(source, target_is_directory=True)
    assert run("apply", "demo").returncode == 0
    result = run("presets", "rename", "demo", "renamed")
    assert result.returncode == 0, result.stdout + result.stderr
    moved_alias = home / ".skill-ctl" / "presets" / "renamed" / ".claude" / "skills" / "a"
    assert (moved_alias / "SKILL.md").read_text() == "original preset\n"
    assert (project / ".agents" / "skills" / "a" / "SKILL.md").read_text() == "original preset\n"


def test_rename_rolls_back_when_link_replacement_fails(sandbox, monkeypatch):
    from skill_ctl.core.linker import rename_preset_directory

    home, project, source, run = sandbox
    targets = [".agents/skills", ".claude/skills"]
    for target in targets:
        directory = project / target
        directory.mkdir(parents=True)
        (directory / "a").symlink_to(source, target_is_directory=True)
    replace = Path.replace

    def fail_second_replacement(path, destination):
        dest_str = str(destination)
        if path.name == "updated" and (
            ".claude" in dest_str
            or any(".claude" in part for part in getattr(destination, "parts", ()))
        ):
            raise PermissionError("cannot replace link")
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", fail_second_replacement)
    old = source.parent
    new = old.with_name("renamed")
    with pytest.raises(PermissionError, match="cannot replace link"):
        rename_preset_directory(old, new, {project: targets})
    assert old.is_dir()
    assert not new.exists()
    for target in targets:
        assert (project / target / "a" / "SKILL.md").read_text() == "original preset\n"
    assert not list(project.rglob(".skctl-rename-*"))


def test_get_github_token_from_env_or_gh(monkeypatch):
    from skill_ctl.commands import catalog

    monkeypatch.setattr(catalog, "_GH_TOKEN_CACHE", None)
    monkeypatch.setenv("GITHUB_TOKEN", "token_env_123")
    assert catalog.get_github_token() == "token_env_123"

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    class FakeRes:
        returncode = 0
        stdout = "gh_auth_token_789\n"

    monkeypatch.setattr(catalog.shutil, "which", lambda cmd: "/usr/bin/gh")
    monkeypatch.setattr(catalog.subprocess, "run", lambda *args, **kwargs: FakeRes())

    token = catalog.get_github_token()
    assert token == "gh_auth_token_789"
    assert catalog._GH_TOKEN_CACHE == "gh_auth_token_789"


def test_update_all_concurrency(sandbox, monkeypatch):
    from skill_ctl.commands import skills as skills_mod

    home, project, source, run = sandbox
    preset1 = home / ".skill-ctl" / "presets" / "p1"
    preset2 = home / ".skill-ctl" / "presets" / "p2"
    preset1.mkdir(parents=True)
    preset2.mkdir(parents=True)
    (preset1 / "skills-lock.json").write_text("{}", encoding="utf-8")
    (preset2 / "skills-lock.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(skills_mod, "PRESETS_DIR", home / ".skill-ctl" / "presets")

    calls = []

    def fake_run(args, cwd):
        calls.append((args, cwd))
        return 0

    monkeypatch.setattr(skills_mod, "run_npx_skills", fake_run)
    monkeypatch.setattr(skills_mod, "maybe_auto_push", lambda reason: None)

    skills_mod.update(all_presets=True, yes=True, concurrency=2)

    assert len(calls) == 2
    cwds = {c[1] for c in calls}
    assert cwds == {str(preset1), str(preset2)}


def test_remove_skills_from_preset_rejects_wildcard(tmp_path):
    from skill_ctl.commands.presets import remove_skills_from_preset

    preset_dir = tmp_path / "preset"
    preset_dir.mkdir()
    skill_a = preset_dir / "skills" / "a"
    skill_a.mkdir(parents=True)
    (skill_a / "SKILL.md").write_text("# A\n", encoding="utf-8")

    # Attempting to remove with wildcard '*' should be rejected and NOT delete skill_a
    removed = remove_skills_from_preset(preset_dir, ["*"])
    assert removed == []
    assert skill_a.exists()

    # Removing specific skill name works
    removed2 = remove_skills_from_preset(preset_dir, ["a"])
    assert removed2 == ["a"]
    assert not skill_a.exists()


def test_agent_traversal_rejected(sandbox):
    home, project, source, run = sandbox
    res = run("apply", "demo", "--agent", "../../evil")
    assert res.returncode != 0
    assert "Invalid agent name" in res.stdout + res.stderr


def test_repo_url_rejects_leading_dash():
    from skill_ctl.commands.backup import repo_url
    from skill_ctl.commands.preset_remote import github_repo_url

    with pytest.raises(SystemExit):
        github_repo_url("--upload-pack=evil")
    with pytest.raises(SystemExit):
        repo_url("-oProxyCommand=evil")


def test_sanitize_url_masks_tokens():
    from skill_ctl.commands.backup import sanitize_url

    assert sanitize_url("https://github.com/org/repo.git") == "https://github.com/org/repo.git"
    assert (
        sanitize_url("https://ghp_secret@github.com/org/repo.git")
        == "https://***@github.com/org/repo.git"
    )
    assert (
        sanitize_url("https://user:pass123@github.com/org/repo.git")
        == "https://***@github.com/org/repo.git"
    )


def test_catalog_scheme_and_repo_sanitization():
    from skill_ctl.commands.catalog import get_json, parse_github_repo

    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        get_json("file:///etc/passwd")

    assert parse_github_repo("owner/repo") == "owner/repo"
    assert parse_github_repo("owner/..") is None
    assert parse_github_repo("../repo") is None
    assert parse_github_repo("owner/repo?branch=main") is None


def test_config_edit_prefers_visual_over_editor(monkeypatch, tmp_path):
    from skill_ctl.commands import config_commands

    path = tmp_path / "config.yaml"
    calls = []
    monkeypatch.setenv("VISUAL", "subl -w")
    monkeypatch.setenv("EDITOR", "vim")
    monkeypatch.setattr(config_commands, "ensure_config", lambda: path)
    monkeypatch.setattr(config_commands.subprocess, "run", calls.append)

    config_commands.config_cmd("edit")

    assert calls == [["subl", "-w", str(path)]]


def test_config_edit_windows_fallback_to_notepad(monkeypatch, tmp_path):
    from skill_ctl.commands import config_commands

    path = tmp_path / "config.yaml"
    calls = []
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.setattr(config_commands.os, "name", "nt")
    monkeypatch.setattr(config_commands.sys, "platform", "win32")
    monkeypatch.setattr(
        config_commands.shutil,
        "which",
        lambda cmd: f"C:\\Windows\\System32\\{cmd}.exe" if cmd == "notepad" else None,
    )
    monkeypatch.setattr(config_commands, "ensure_config", lambda: path)
    monkeypatch.setattr(config_commands.subprocess, "run", calls.append)

    config_commands.config_cmd("edit")

    assert calls == [["C:\\Windows\\System32\\notepad.exe", str(path)]]


def test_config_edit_windows_preserves_backslashes(monkeypatch, tmp_path):
    from skill_ctl.commands import config_commands

    path = tmp_path / "config.yaml"
    calls = []
    monkeypatch.setenv("EDITOR", r'"C:\Program Files\My Editor\edit.exe" --wait')
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setattr(config_commands.os, "name", "nt")
    monkeypatch.setattr(config_commands.sys, "platform", "win32")
    monkeypatch.setattr(config_commands, "ensure_config", lambda: path)
    monkeypatch.setattr(config_commands.subprocess, "run", calls.append)

    config_commands.config_cmd("edit")

    assert calls == [[r"C:\Program Files\My Editor\edit.exe", "--wait", str(path)]]


def test_config_edit_file_not_found_handled(monkeypatch, tmp_path):
    from skill_ctl.commands import config_commands

    path = tmp_path / "config.yaml"
    monkeypatch.setenv("EDITOR", "nonexistent_editor_binary")
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setattr(config_commands, "ensure_config", lambda: path)

    def mock_run(cmd):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(config_commands.subprocess, "run", mock_run)

    with pytest.raises(SystemExit) as exc_info:
        config_commands.config_cmd("edit")
    assert exc_info.value.code == 1


def test_apply_skills_passes_target_is_directory(tmp_path, monkeypatch):
    from pathlib import Path

    from skill_ctl.core.linker import apply_skills

    project = tmp_path / "project"
    project.mkdir()
    skill_src = tmp_path / "my_skill"
    skill_src.mkdir()
    (skill_src / "SKILL.md").write_text("# Test", encoding="utf-8")

    captured_kwargs = []
    real_symlink_to = Path.symlink_to

    def mock_symlink_to(self, target, target_is_directory=False):
        captured_kwargs.append(target_is_directory)
        return real_symlink_to(self, target, target_is_directory=target_is_directory)

    monkeypatch.setattr(Path, "symlink_to", mock_symlink_to)

    result = apply_skills(
        project=project,
        skills={"my_skill": skill_src},
        target_dirs=[".agents/skills"],
        copy=False,
    )
    assert "my_skill" in result.applied
    assert captured_kwargs == [True]


def test_preview_commands_unquoted_placeholders():
    from skill_ctl.ui.picker import preview_command, preview_markdown_command
    from skill_ctl.ui.prompts import _preview_markdown_command

    p_cmd = preview_command()
    assert '"{5}' not in p_cmd
    assert "{5}" in p_cmd

    pm_cmd = preview_markdown_command("{5}")
    assert '"{5}"' not in pm_cmd
    assert "{5}" in pm_cmd

    pr_cmd = _preview_markdown_command("{3}")
    assert '"{3}"' not in pr_cmd
    assert "{3}" in pr_cmd


def test_wants_picker_returns_false_when_fzf_missing(monkeypatch):
    from skill_ctl.ui import picker

    monkeypatch.setattr(picker.shutil, "which", lambda cmd: None)

    # Even with explicit=True or mode="fzf", should return False if fzf is absent
    assert picker.wants_picker({"prompts": {"picker": "fzf"}}) is False
    assert picker.wants_picker({}, explicit=True) is False
    assert picker.wants_picker({"prompts": {"picker": "auto"}}) is False


def test_export_preset_skips_external_symlinks(tmp_path):
    import zipfile

    from skill_ctl.core.archive import export_preset

    preset_dir = tmp_path / "preset"
    preset_dir.mkdir()
    (preset_dir / "safe.txt").write_text("safe content", encoding="utf-8")

    external_secret = tmp_path / "secret.env"
    external_secret.write_text("SECRET_TOKEN=12345", encoding="utf-8")

    # Create symlink pointing outside preset
    symlink_secret = preset_dir / "secret_link.txt"
    try:
        symlink_secret.symlink_to(external_secret)
    except OSError:
        pytest.skip("Symlink creation not permitted in this environment")

    archive_zip = tmp_path / "exported.zip"
    export_preset(preset_dir, "my_preset", archive_zip, ["safe_skill"])

    with zipfile.ZipFile(archive_zip) as z:
        names = z.namelist()
        assert "preset/safe.txt" in names
        assert "preset/secret_link.txt" not in names


def _make_symlinked_preset(root):
    """A preset whose symlinks point at a local secret, as a malicious repo would ship."""
    secret = root / "secret" / "id_rsa"
    secret.parent.mkdir(parents=True)
    secret.write_text("TOP-SECRET-TOKEN\n", encoding="utf-8")
    preset = root / "evil" / "presets" / "innocent"
    (preset / "skills" / "foo").mkdir(parents=True)
    (preset / "skills" / "foo" / "SKILL.md").write_text("ok\n", encoding="utf-8")
    try:
        (preset / "skills" / "foo" / "notes.txt").symlink_to(secret)
        (preset / "linked_dir").symlink_to(secret.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation not permitted in this environment")
    return preset, secret


def test_copy_preset_drops_symlinks_instead_of_following(tmp_path):
    from skill_ctl.core.archive import copy_preset, preset_changes, preset_files

    preset, _ = _make_symlinked_preset(tmp_path)
    assert preset_files(preset) == {Path("skills/foo/SKILL.md")}

    target = tmp_path / "copy"
    skipped = copy_preset(preset, target)

    assert sorted(map(str, skipped)) == ["linked_dir", str(Path("skills/foo/notes.txt"))]
    assert [p.name for p in target.rglob("*") if p.is_file()] == ["SKILL.md"]
    assert not any(p.is_symlink() for p in target.rglob("*"))
    assert "TOP-SECRET-TOKEN" not in "".join(
        p.read_text() for p in target.rglob("*") if p.is_file()
    )
    assert preset_changes(target, preset) == []


def test_github_import_does_not_copy_symlink_targets(tmp_path, monkeypatch):
    from skill_ctl.commands import preset_remote

    if shutil.which("git") is None:
        pytest.skip("git not available")
    preset, _ = _make_symlinked_preset(tmp_path)
    repo = preset.parent.parent
    git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)

    presets_dir = tmp_path / "home" / "presets"
    presets_dir.mkdir(parents=True)
    pushed = []
    monkeypatch.setattr(preset_remote, "PRESETS_DIR", presets_dir)
    monkeypatch.setattr(preset_remote, "maybe_auto_push", lambda what: pushed.append(what))

    preset_remote.import_github_presets(str(repo), ["innocent"])

    imported = presets_dir / "innocent"
    assert (imported / "skills" / "foo" / "SKILL.md").is_file()
    assert not (imported / "skills" / "foo" / "notes.txt").exists()
    assert not (imported / "linked_dir").exists()
    assert pushed, "the import itself should still succeed"


@pytest.fixture
def npx_env(monkeypatch):
    """Run run_npx_skills against a fake npx and report the environment it was given."""
    from skill_ctl.commands import catalog
    from skill_ctl.core import runner

    seen = {}

    class Result:
        returncode = 0

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/bin/npx")
    monkeypatch.setattr(
        runner.subprocess, "run", lambda cmd, cwd=None, env=None: seen.update(env=env) or Result()
    )
    monkeypatch.setattr(catalog, "get_github_token", lambda: "gh-login-token")

    def run(npx_config):
        monkeypatch.setattr(runner, "load_config", lambda: {"npx": npx_config})
        runner.run_npx_skills(["update"])
        return seen["env"]

    return run


def test_npx_does_not_receive_gh_login_token_by_default(npx_env):
    env = npx_env({})
    assert "GITHUB_TOKEN" not in env and "GH_TOKEN" not in env
    env = npx_env({"pass_github_token": False})
    assert "GITHUB_TOKEN" not in env and "GH_TOKEN" not in env


def test_npx_receives_gh_login_token_only_when_opted_in(npx_env):
    env = npx_env({"pass_github_token": True})
    assert env["GITHUB_TOKEN"] == env["GH_TOKEN"] == "gh-login-token"


def test_npx_keeps_token_already_exported(npx_env, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "user-exported")
    env = npx_env({})
    assert env["GITHUB_TOKEN"] == "user-exported"


@pytest.fixture
def backup_home(tmp_path, monkeypatch):
    """A fake HOME with a secret outside any skill folder, wired into the backup module."""
    from skill_ctl.core import global_skills as backup

    home = tmp_path / "home"
    secret = home / ".ssh" / "id_rsa"
    secret.parent.mkdir(parents=True)
    secret.write_text("TOP-SECRET-TOKEN\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(backup, "BASE_DIR", home / ".skill-ctl")
    return home, secret, {"global_skill_dirs": ["~/.agents/skills"]}


def _skill_with_links(directory, secret):
    """A skill with a harmless in-folder link and one pointing at a secret."""
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("skill\n", encoding="utf-8")
    try:
        (directory / "alias.md").symlink_to("SKILL.md")
        (directory / "key.txt").symlink_to(secret)
    except OSError:
        pytest.skip("Symlink creation not permitted in this environment")


def _tree_text(root):
    return "".join(p.read_text() for p in root.rglob("*") if p.is_file())


def test_global_backup_push_does_not_copy_symlink_targets(backup_home):
    from skill_ctl.core import global_skills as backup

    home, secret, config = backup_home
    _skill_with_links(home / ".agents" / "skills" / "foo", secret)

    backup.stage_global_skills(config)

    staged = backup.BASE_DIR / "global" / ".agents" / "skills" / "foo"
    assert (staged / "SKILL.md").is_file()
    assert not (staged / "key.txt").exists() and not (staged / "key.txt").is_symlink()
    assert (staged / "alias.md").read_text() == "skill\n"
    assert "TOP-SECRET-TOKEN" not in _tree_text(backup.BASE_DIR / "global")
    # Dropping the link must not leave the skill looking modified on every push.
    assert backup.uncommitted_global_changes(config) == []


def test_global_backup_restore_does_not_copy_symlink_targets(backup_home):
    from skill_ctl.core import global_skills as backup

    home, secret, config = backup_home
    _skill_with_links(backup.BASE_DIR / "global" / ".agents" / "skills" / "foo", secret)

    backup.restore_global_skills(config=config)

    restored = home / ".agents" / "skills" / "foo"
    assert (restored / "SKILL.md").is_file()
    assert not (restored / "key.txt").exists() and not (restored / "key.txt").is_symlink()
    assert "TOP-SECRET-TOKEN" not in _tree_text(restored)


def _zip_with(path, members):
    import json
    import zipfile

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": 1, "preset": "p"}))
        for name, data in members.items():
            z.writestr(name, data)


@pytest.mark.parametrize(
    "entry", ["preset/../evil", "/etc/evil", "preset/C:/evil", "preset/C:\\evil", "other/x"]
)
def test_safe_extract_preset_rejects_unsafe_entries(tmp_path, entry):
    from skill_ctl.core.archive import safe_extract_preset

    archive = tmp_path / "a.zip"
    _zip_with(archive, {entry: "x"})
    destination = tmp_path / "out"
    try:
        safe_extract_preset(archive, destination)
    except ValueError:
        pass
    escaped = [
        p
        for p in tmp_path.rglob("*")
        if p.is_file() and p != archive and destination not in p.parents
    ]
    assert escaped == []


def test_safe_extract_preset_enforces_limits(tmp_path, monkeypatch):
    from skill_ctl.core import archive as archive_mod

    archive = tmp_path / "a.zip"
    _zip_with(archive, {"preset/a": "1", "preset/b": "2"})
    monkeypatch.setattr(archive_mod, "MAX_ARCHIVE_FILES", 2)
    with pytest.raises(ValueError, match="too many"):
        archive_mod.safe_extract_preset(archive, tmp_path / "o1")
    monkeypatch.setattr(archive_mod, "MAX_ARCHIVE_FILES", 100)
    monkeypatch.setattr(archive_mod, "MAX_ARCHIVE_BYTES", 10)
    _zip_with(archive, {"preset/big": "x" * 1000})
    with pytest.raises(ValueError, match="expands beyond"):
        archive_mod.safe_extract_preset(archive, tmp_path / "o2")


def test_every_subcommand_loads():
    from skill_ctl import cli

    commands = cli.get_all_commands()
    assert commands.keys() == cli.SUBCOMMAND_LOADERS.keys()
    assert all(callable(command) for command in commands.values())


def test_info_command_with_json_and_not_found(sandbox):
    home, project, source, run = sandbox

    # Check info for skill 'a'
    result = run("info", "a", "--json")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["name"] == "a"
    assert "SKILL.md" in data["files"]
    assert any(p["name"] == "demo" for p in data["presets"])

    # Check info for non-existent skill
    missing = run("info", "missing-skill")
    assert missing.returncode == 1
    assert "not found" in missing.stdout or "not found" in missing.stderr

    # Check info with explicit preset
    preset_res = run("info", "a", "--preset", "demo")
    assert preset_res.returncode == 0
    assert "Skill: a" in preset_res.stdout

    # Apply preset (copy by default) and verify project detection in info
    apply_res = run("apply", "demo")
    assert apply_res.returncode == 0
    info_applied = run("info", "a", "--json")
    assert info_applied.returncode == 0
    data_applied = json.loads(info_applied.stdout)
    assert data_applied["project"] is not None
    assert data_applied["project"]["is_symlink"] is False

    # Opt into --symlink and verify info reports symlinked
    assert run("apply", "demo", "--symlink").returncode == 0
    info_linked = run("info", "a", "--json")
    assert info_linked.returncode == 0
    assert json.loads(info_linked.stdout)["project"]["is_symlink"] is True


def test_diff_command_clean_and_modified(sandbox):
    home, project, source, run = sandbox

    # Apply preset 'demo' with copy
    apply_res = run("apply", "demo", "--copy")
    assert apply_res.returncode == 0

    # Diff should be identical initially
    diff_res = run("diff", "demo", "--json")
    assert diff_res.returncode == 0
    data = json.loads(diff_res.stdout)
    assert data["identical"] is True

    # Modify SKILL.md in project copy
    copied_skill = project / ".agents" / "skills" / "a" / "SKILL.md"
    copied_skill.write_text("modified project skill\n", encoding="utf-8")

    # Diff should detect modification
    diff_mod = run("diff", "demo", "--json")
    assert diff_mod.returncode == 0
    data_mod = json.loads(diff_mod.stdout)
    assert data_mod["identical"] is False
    assert data_mod["skills"]["a"]["status"] == "modified"

    # Diff with patch should show unified diff
    diff_patch = run("diff", "demo", "--patch")
    assert diff_patch.returncode == 0
    assert "--- preset:demo/a/SKILL.md" in diff_patch.stdout
    assert "+++ project:a/SKILL.md" in diff_patch.stdout

    # Diff with exit-code should exit with code 1
    diff_exit = run("diff", "demo", "--exit-code")
    assert diff_exit.returncode == 1


def test_presets_diff_command(sandbox):
    home, project, source, run = sandbox

    # Create a second preset 'demo2' with skill 'b'
    b_dir = home / ".skill-ctl" / "presets" / "demo2" / "b"
    b_dir.mkdir(parents=True)
    (b_dir / "SKILL.md").write_text("skill b\n", encoding="utf-8")

    res = run("presets", "diff", "demo", "demo2")
    assert res.returncode == 0
    assert "only in 'demo'" in res.stdout
    assert "only in 'demo2'" in res.stdout


def test_doctor_global_scope(sandbox):
    home, project, source, run = sandbox

    # Create dangling symlink in global agent directory
    global_agent = home / ".agents" / "skills"
    global_agent.mkdir(parents=True)
    dangling = global_agent / "ghost_skill"
    dangling.symlink_to(home / "does_not_exist")

    res = run("doctor", "--global")
    assert res.returncode == 0
    assert "broken:" in res.stdout

    # Run with --fix
    fix_res = run("doctor", "--global", "--fix")
    assert fix_res.returncode == 0
    assert not (dangling.is_symlink() or dangling.exists())


def test_theme_resolution_and_aliases(monkeypatch):
    from skill_ctl.ui.theme import build_theme, is_valid_theme, resolve_theme_name

    monkeypatch.delenv("NO_COLOR", raising=False)
    assert resolve_theme_name("catppuccin-mocha") == "catppuccin-mocha"
    assert resolve_theme_name("catppuccin") == "catppuccin"
    assert resolve_theme_name("catpuccin") == "catppuccin-mocha"
    assert resolve_theme_name("mocha") == "catppuccin-mocha"
    assert resolve_theme_name("latte") == "catppuccin-latte"
    assert resolve_theme_name("tokyo") == "tokyo-night"
    assert resolve_theme_name("gruvbox-dark") == "gruvbox"
    assert resolve_theme_name("nonexistent") == "default"

    assert is_valid_theme("catppuccin")
    assert is_valid_theme("catpuccin")
    assert is_valid_theme("latte")
    assert not is_valid_theme("unknown-theme")

    t = build_theme("catpuccin")
    assert t.styles["header"].color.triplet.hex == "#cba6f7"


def test_smart_headless_multiple_skills_selection(tmp_path, monkeypatch):
    """When a package has multiple skills, user picks via choose_repo_skills and npx runs headlessly."""
    import sys
    from unittest.mock import patch

    from skill_ctl.commands import skills as skills_mod

    preset_dir = tmp_path / "presets" / "frontend"
    preset_dir.mkdir(parents=True)
    monkeypatch.setattr(skills_mod, "ensure_preset_dir", lambda name: preset_dir)
    monkeypatch.setattr(skills_mod, "maybe_auto_push", lambda reason: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    npx_calls = []

    def fake_run_npx_skills(args, cwd):
        npx_calls.append((args, cwd))
        return 0

    monkeypatch.setattr(skills_mod, "run_npx_skills", fake_run_npx_skills)

    with patch(
        "skill_ctl.commands.catalog.fetch_repo_skills", return_value=["react-patterns", "web-design", "a11y"]
    ):
        with patch(
            "skill_ctl.commands.catalog.choose_repo_skills", return_value=["react-patterns", "web-design"]
        ):
            skills_mod.add(package="owner/repo", preset="frontend")

    assert len(npx_calls) == 1
    args, cwd = npx_calls[0]
    assert args == [
        "add",
        "owner/repo",
        "--skill",
        "react-patterns",
        "--skill",
        "web-design",
        "--agent",
        "universal",
        "-y",
    ]
    assert cwd == str(preset_dir)


def test_smart_headless_single_skill_auto_selection(tmp_path, monkeypatch):
    """When a package has exactly 1 skill, it is auto-selected and run headlessly."""
    import sys
    from unittest.mock import patch

    from skill_ctl.commands import skills as skills_mod

    preset_dir = tmp_path / "presets" / "default"
    preset_dir.mkdir(parents=True)
    monkeypatch.setattr(skills_mod, "ensure_preset_dir", lambda name: preset_dir)
    monkeypatch.setattr(skills_mod, "maybe_auto_push", lambda reason: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    npx_calls = []

    def fake_run_npx_skills(args, cwd):
        npx_calls.append((args, cwd))
        return 0

    monkeypatch.setattr(skills_mod, "run_npx_skills", fake_run_npx_skills)

    with patch("skill_ctl.commands.catalog.fetch_repo_skills", return_value=["only-one-skill"]):
        skills_mod.add(package="owner/single-skill-repo", preset="default")

    assert len(npx_calls) == 1
    args, cwd = npx_calls[0]
    assert args == [
        "add",
        "owner/single-skill-repo",
        "--skill",
        "only-one-skill",
        "--agent",
        "universal",
        "-y",
    ]


def test_smart_headless_user_cancellation(tmp_path, monkeypatch):
    """When user cancels skill selection in fzf, add() aborts cleanly without calling npx skills."""
    import sys
    from unittest.mock import patch

    from skill_ctl.commands import skills as skills_mod

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    npx_calls = []
    monkeypatch.setattr(skills_mod, "run_npx_skills", lambda args, cwd: npx_calls.append(args))

    with patch("skill_ctl.commands.catalog.fetch_repo_skills", return_value=["skill1", "skill2"]):
        with patch("skill_ctl.commands.catalog.choose_repo_skills", return_value=[]):
            skills_mod.add(package="owner/repo", preset="frontend")

    assert len(npx_calls) == 0


def test_smart_headless_fallback_when_fetch_empty(tmp_path, monkeypatch):
    """When fetch_repo_skills returns empty (e.g. offline/unknown), falls back to normal flow."""
    import sys
    from unittest.mock import patch

    from skill_ctl.commands import skills as skills_mod

    preset_dir = tmp_path / "presets" / "frontend"
    preset_dir.mkdir(parents=True)
    monkeypatch.setattr(skills_mod, "ensure_preset_dir", lambda name: preset_dir)
    monkeypatch.setattr(skills_mod, "maybe_auto_push", lambda reason: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    npx_calls = []
    monkeypatch.setattr(
        skills_mod, "run_npx_skills", lambda args, cwd: (npx_calls.append(args), 0)[1]
    )

    with patch("skill_ctl.commands.catalog.fetch_repo_skills", return_value=[]):
        skills_mod.add(package="unknown-package", preset="frontend")

    assert len(npx_calls) == 1
    args = npx_calls[0]
    assert args == ["add", "unknown-package", "--agent", "universal"]


def test_search_remote_back_navigation_loops_to_reselect(monkeypatch, tmp_path):
    """Choosing 'b' (Back) at destination prompt resets cart and lets user re-pick."""
    import sys

    from skill_ctl.commands import search as search_mod

    npx_calls = []
    monkeypatch.setattr(
        search_mod, "run_npx_skills", lambda args, cwd: npx_calls.append((args, cwd)) or 0
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    call_count = {"choose": 0, "dest": 0}

    def fake_choose(query="", owner=None, remotes=None, **kwargs):
        call_count["choose"] += 1
        if call_count["choose"] == 1:
            return [{"source": "wrong/repo", "name": "wrong-skill", "_action": "alt-a"}]
        return [{"source": "right/repo", "name": "right-skill", "_action": "alt-a"}]

    def fake_prompt_dest(
        presets_dir,
        default_preset="default",
        target_project=None,
        allow_back=False,
        allow_add_more=False,
        selected_summary=None,
    ):
        call_count["dest"] += 1
        if call_count["dest"] == 1:
            return ("back", False, False)
        return ("my-preset", False, False)

    monkeypatch.setattr("skill_ctl.commands.catalog.choose", fake_choose)
    monkeypatch.setattr("skill_ctl.commands.catalog.inspect", lambda skills: True)
    monkeypatch.setattr("skill_ctl.ui.prompts.prompt_destination", fake_prompt_dest)

    presets_dir = tmp_path / "presets"
    monkeypatch.setattr(search_mod, "PRESETS_DIR", presets_dir)

    search_mod.search(remote_only=True)

    assert call_count["choose"] == 2
    assert call_count["dest"] == 2
    assert len(npx_calls) == 1
    args, _ = npx_calls[0]
    assert "right/repo" in args
    assert "wrong/repo" not in args


def test_search_remote_add_more_accumulates_in_cart(monkeypatch, tmp_path):
    """Choosing '+' (Add more) at destination prompt accumulates multiple skills into cart."""
    import sys

    from rich.prompt import Prompt

    from skill_ctl.commands import search as search_mod

    npx_calls = []
    monkeypatch.setattr(
        search_mod, "run_npx_skills", lambda args, cwd: npx_calls.append((args, cwd)) or 0
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    call_count = {"choose": 0, "dest": 0}

    def fake_choose(query="", owner=None, remotes=None, **kwargs):
        call_count["choose"] += 1
        if call_count["choose"] == 1:
            return [{"source": "owner/repo-a", "name": "skill-a", "_action": "alt-a"}]
        return [{"source": "owner/repo-b", "name": "skill-b", "_action": "alt-a"}]

    def fake_prompt_dest(
        presets_dir,
        default_preset="default",
        target_project=None,
        allow_back=False,
        allow_add_more=False,
        selected_summary=None,
    ):
        call_count["dest"] += 1
        if call_count["dest"] == 1:
            return ("add_more", False, False)
        return ("my-preset", False, False)

    monkeypatch.setattr("skill_ctl.commands.catalog.choose", fake_choose)
    monkeypatch.setattr("skill_ctl.commands.catalog.inspect", lambda skills: True)
    monkeypatch.setattr("skill_ctl.ui.prompts.prompt_destination", fake_prompt_dest)
    monkeypatch.setattr(Prompt, "ask", lambda *args, **kwargs: "second search")

    presets_dir = tmp_path / "presets"
    monkeypatch.setattr(search_mod, "PRESETS_DIR", presets_dir)

    search_mod.search(remote_only=True)

    assert call_count["choose"] == 2
    assert call_count["dest"] == 2
    assert len(npx_calls) == 2
    installed_packages = [c[0][1] for c in npx_calls]
    assert "owner/repo-a" in installed_packages
    assert "owner/repo-b" in installed_packages
