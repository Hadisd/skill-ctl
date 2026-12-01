"""Stored presets keep shared skills without duplicate agent directories."""

import io
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest


def skill(path, text="# skill\n"):
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(text, encoding="utf-8")
    return path


def link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks unavailable")


@pytest.fixture
def storage(tmp_path, monkeypatch):
    from skill_ctl.core import registry

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(registry, "APPLIED_FILE", home / ".skill-ctl/applied.json")
    return home / ".skill-ctl/presets"


def test_remove_only_proven_duplicate_skills(storage):
    from skill_ctl.core.storage import remove_redundant_agent_folders

    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    alias = preset / ".claude/skills/tool"
    link(alias, canonical)
    copied = preset / ".cursor/skills/tool"
    shutil.copytree(canonical, copied)
    changed = skill(preset / ".hermes/skills/tool", "my custom version\n")
    unique = skill(preset / ".claude/skills/unique")
    (preset / "skills-lock.json").write_text('{"skills": {}}', encoding="utf-8")
    assert set(remove_redundant_agent_folders([preset])) == {alias, copied}
    assert not (preset / ".cursor").exists()
    assert (canonical / "SKILL.md").read_text(encoding="utf-8") == "# skill\n"
    assert (changed / "SKILL.md").read_text(encoding="utf-8") == "my custom version\n"
    assert unique.is_dir()
    assert (preset / "skills-lock.json").read_text(encoding="utf-8") == '{"skills": {}}'
    assert remove_redundant_agent_folders([preset]) == []


@pytest.mark.parametrize("extended_prefix", [False, True])
def test_preserve_referenced_legacy_paths(storage, tmp_path, monkeypatch, extended_prefix):
    from skill_ctl.core import registry
    from skill_ctl.core.storage import remove_redundant_agent_folders

    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    alias = preset / ".claude/skills/tool"
    link(alias, canonical)
    project = tmp_path / "project"
    destination = project / ".claude/skills/tool"
    link(destination, alias)
    if extended_prefix:
        original_readlink = Path.readlink

        def readlink(path):
            target = original_readlink(path)
            if target.is_absolute() and not str(target).startswith(("\\\\?\\", "\\??\\")):
                return Path("\\\\?\\" + str(target))
            return target

        monkeypatch.setattr(Path, "readlink", readlink)
    registry.record_apply(project, "demo", ["tool"], [".claude/skills"], "symlink")
    with pytest.warns(RuntimeWarning, match="Kept referenced preset path"):
        assert remove_redundant_agent_folders([preset]) == []
    assert (destination / "SKILL.md").is_file()
    destination.unlink()
    link(destination, canonical)
    assert remove_redundant_agent_folders([preset]) == [alias]


def test_custom_global_directory_links_preserve_their_legacy_target(storage, monkeypatch):
    from skill_ctl.core import storage as storage_module

    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    alias = preset / ".claude/skills/tool"
    link(alias, canonical)
    global_dir = Path.home() / "shared-skills"
    link(global_dir, alias.parent)
    monkeypatch.setattr(
        storage_module, "load_config", lambda: {"global_skill_dirs": [str(global_dir)]}
    )
    with pytest.warns(RuntimeWarning, match="Kept referenced preset path"):
        assert storage_module.remove_redundant_agent_folders([preset]) == []
    assert (global_dir / "tool/SKILL.md").is_file()


def test_directory_alias_and_unknown_extra_files(storage):
    from skill_ctl.core.storage import remove_redundant_agent_folders

    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    link(preset / ".claude/skills", canonical.parent)
    link(preset / ".cursor/skills/tool", canonical)
    settings = preset / ".cursor/settings.json"
    settings.write_text("keep me", encoding="utf-8")
    removed = remove_redundant_agent_folders([preset])
    assert preset / ".claude/skills" in removed
    assert not (preset / ".claude").exists()
    assert settings.read_text(encoding="utf-8") == "keep me"
    assert (canonical / "SKILL.md").is_file()


def test_copies_with_different_links_or_extra_files_are_kept(storage):
    from skill_ctl.core.storage import remove_redundant_agent_folders

    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    copied = preset / ".claude/skills/tool"
    shutil.copytree(canonical, copied)
    (copied / "notes.txt").write_text("unique", encoding="utf-8")
    assert remove_redundant_agent_folders([preset]) == []
    (copied / "notes.txt").unlink()
    link(copied / "alias", "missing")
    assert remove_redundant_agent_folders([preset]) == []


def test_matching_relative_link_text_does_not_prove_a_copy_is_redundant(storage):
    from skill_ctl.core.storage import remove_redundant_agent_folders

    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    copied = preset / ".claude/skills/tool"
    shutil.copytree(canonical, copied)
    for folder, text in ((canonical, "shared config"), (copied, "custom Claude config")):
        (folder.parent.parent / "settings.json").write_text(text, encoding="utf-8")
        try:
            (folder / "config.json").symlink_to(Path("../../settings.json"))
        except OSError:
            pytest.skip("Symlinks unavailable")
    assert remove_redundant_agent_folders([preset]) == []
    assert (copied / "config.json").read_text(encoding="utf-8") == "custom Claude config"


def test_cleanup_preserves_shared_skills_and_external_agent_directories(storage, tmp_path):
    from skill_ctl.core.storage import remove_redundant_agent_folders

    preset = storage / "demo"
    source = skill(preset / ".agents/skills/tool")
    nested = skill(preset / ".agents/skills/skills/tool")
    other = skill(tmp_path / "outside/skills/tool")
    link(preset / ".external", tmp_path / "outside")
    link(preset / ".claude/skills", preset / ".claude/skills")
    assert remove_redundant_agent_folders([preset]) == []
    for path in (source, nested, other):
        assert (path / "SKILL.md").is_file()


@pytest.mark.parametrize("capture", [False, True])
def test_preset_installs_remove_aliases_but_project_installs_keep_them(
    storage, monkeypatch, capture
):
    from skill_ctl.core import runner

    monkeypatch.setattr(runner, "PRESETS_DIR", storage)
    monkeypatch.setattr(runner, "load_config", lambda: {"npx": {"patch_scope_prompt": False}})
    monkeypatch.setattr(runner.shutil, "which", lambda _: "/fake/npx")
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(
        runner.subprocess,
        "Popen",
        lambda *a, **kw: SimpleNamespace(stdout=io.StringIO("installed\n"), wait=lambda: 0),
    )
    preset = storage / "demo"
    canonical = skill(preset / ".agents/skills/tool")
    link(preset / ".claude/skills/tool", canonical)
    runner.run_npx_skills(["add", "owner/repo"], cwd=str(preset), capture=capture, stream=False)
    assert not (preset / ".claude").exists()
    project = storage.parent.parent / "project"
    canonical = skill(project / ".agents/skills/tool")
    link(project / ".claude/skills/tool", canonical)
    runner.run_npx_skills(["add", "owner/repo"], cwd=str(project), capture=capture, stream=False)
    assert (project / ".claude/skills/tool").is_symlink()


def test_preset_add_uses_shared_agent_even_with_agent_defaults(storage, monkeypatch):
    from skill_ctl.commands import skills

    args_seen = []
    monkeypatch.setattr(skills, "ensure_preset_dir", lambda _: storage / "demo")
    monkeypatch.setattr(skills, "load_config", lambda: {"default_agents": ["claude-code"]})
    monkeypatch.setattr(skills, "run_npx_skills", lambda args, **kw: args_seen.append(args) or 0)
    monkeypatch.setattr(skills, "maybe_auto_push", lambda *_: None)
    skills.add(package="owner/repo", preset="demo", agent="claude-code", all_skills=True, yes=True)
    assert "claude-code" not in args_seen[0]
    assert "--all" not in args_seen[0]
    assert args_seen[0][args_seen[0].index("--agent") + 1] == "universal"
    assert args_seen[0][args_seen[0].index("--skill") + 1] == "*"
