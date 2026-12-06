"""Reproductions for the filesystem and memory issues found in the audit."""

import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest


def make_skill(path, content="# skill\n"):
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_bytes(content.encode("utf-8"))
    return path


def symlink(path, target):
    try:
        path.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is unavailable")


@pytest.mark.parametrize("linked_root", ["presets", "preset"])
def test_import_rejects_symlinked_roots(tmp_path, monkeypatch, capsys, linked_root):
    from skill_ctl.commands import preset_remote

    if shutil.which("git") is None:
        pytest.skip("git is unavailable")
    private = make_skill(tmp_path / "private")
    (private / "private-file.txt").write_text("FAKE_SECRET", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    if linked_root == "presets":
        source = tmp_path / "outside-presets"
        source.mkdir()
        symlink(source / "demo", private)
        symlink(repo / "presets", source)
    else:
        (repo / "presets").mkdir()
        symlink(repo / "presets/demo", private)
    git = ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@t"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "fixture"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    destination = tmp_path / "installed"
    monkeypatch.setattr(preset_remote, "PRESETS_DIR", destination)
    monkeypatch.setattr(preset_remote, "maybe_auto_push", lambda *_: pytest.fail("unsafe import"))
    with pytest.raises(SystemExit) as error:
        preset_remote.import_github_presets(str(repo), ["demo"])
    assert error.value.code == 1
    assert not destination.exists()
    output = capsys.readouterr()
    assert "private-file.txt" not in output.out + output.err


def test_copy_preset_rejects_linked_source(tmp_path):
    from skill_ctl.core.archive import copy_preset

    source = make_skill(tmp_path / "private")
    link = tmp_path / "link"
    symlink(link, source)
    with pytest.raises(ValueError, match="symlink"):
        copy_preset(link, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("action", ["apply", "unapply", "preview"])
def test_project_operations_do_not_follow_external_parent_links(
    tmp_path, monkeypatch, capsys, action
):
    from skill_ctl.commands import preset_apply as presets
    from skill_ctl.core.linker import apply_skills

    project = tmp_path / "project"
    project.mkdir()
    source = make_skill(tmp_path / "presets/demo/tool")
    external = make_skill(tmp_path / "outside/skills/tool", "private original\n")
    symlink(project / ".agents", tmp_path / "outside")
    if action == "apply":
        result = apply_skills(project, {"tool": source}, [".agents/skills"], True, force=True)
        assert not result.applied
        assert result.kept == [".agents/skills/tool"]
    elif action == "preview":
        presets.preview_apply(
            project, "demo", {"tool": source}, [".agents/skills"], True, True, set()
        )
        assert "escapes project boundary" in capsys.readouterr().out
    else:
        monkeypatch.setattr(presets, "PRESETS_DIR", tmp_path / "presets")
        presets.unapply_one("demo", project, None, True, {"apply_targets": [".agents/skills"]})
    assert (external / "SKILL.md").read_text(encoding="utf-8") == "private original\n"
    assert (source / "SKILL.md").is_file()


def test_apply_and_unapply_allow_internal_parent_links(tmp_path, monkeypatch):
    from skill_ctl.commands import preset_apply as presets
    from skill_ctl.core.linker import apply_skills

    project = tmp_path / "project"
    project.mkdir()
    source = make_skill(tmp_path / "presets/demo/tool")
    internal = project / "shared"
    internal.mkdir()
    symlink(project / ".agents", internal)
    result = apply_skills(project, {"tool": source}, [".agents/skills"], False)
    assert result.applied == {"tool": source}
    monkeypatch.setattr(presets, "PRESETS_DIR", tmp_path / "presets")
    presets.unapply_one("demo", project, None, False, {"apply_targets": [".agents/skills"]})
    assert not (internal / "skills/tool").is_symlink()
    assert (project / ".agents").is_symlink()


def test_global_sync_preserves_directory_link_edits(tmp_path, monkeypatch):
    from skill_ctl.core import global_skills as backup

    home = tmp_path / "home"
    skill = make_skill(home / ".cursor/skills/tool")
    for version in ("v1", "v2"):
        (skill / version).mkdir()
        (skill / version / "run.py").write_text(version, encoding="utf-8")
    symlink(skill / "bin", "v1")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(backup, "BASE_DIR", home / ".skill-ctl")
    config = {"global_skill_dirs": [str(home / ".cursor/skills")]}
    backup.stage_global_skills(config, sync=True)
    backup.restore_global_skills(config=config)
    (skill / "bin").unlink()
    symlink(skill / "bin", "v2")
    assert backup.uncommitted_global_changes(config, sync=True) == ["M\tglobal/.cursor/skills/tool"]
    backup.stage_global_skills(config, sync=True)
    backup.restore_global_skills(config=config)
    assert os.readlink(skill / "bin") == "v2"
    assert backup.uncommitted_global_changes(config, sync=True) == []


def test_documented_string_remotes_search_both_providers(monkeypatch):
    from skill_ctl.commands import catalog
    from skill_ctl.core import config

    cfg = {"search_remotes": ["skills.sh", "skillsmp"]}
    monkeypatch.setattr(catalog, "load_config", lambda: {})
    monkeypatch.setattr(catalog, "get_search_remotes", lambda: config.get_search_remotes(cfg))
    called = []

    def provider(label):
        def search(*args, **kwargs):
            called.append(label)
            return [{"name": f"tool-{label}", "source": "owner/repo"}]

        return search

    monkeypatch.setattr(catalog, "search_skills_sh", provider("skills.sh"))
    monkeypatch.setattr(catalog, "search_skillsmp", provider("skillsmp"))
    assert len(catalog.search("tool")) == 2
    assert sorted(called) == ["skills.sh", "skillsmp"]


def test_diff_compares_git_named_files_but_skips_git_metadata(tmp_path):
    from skill_ctl.commands.diff import diff_directories

    left, right = tmp_path / "left", tmp_path / "right"
    for root, content in ((left, "old"), (right, "new")):
        for name in (".gitignore", ".github/workflow.yml", ".git/config", "nested/.git/config"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    result = diff_directories(left, right)
    assert not result["identical"]
    assert {item["path"] for item in result["modified"]} == {".gitignore", ".github/workflow.yml"}


@pytest.mark.parametrize("manifest", [None, [], "text", 12, True])
def test_invalid_manifest_types_produce_controlled_import_errors(tmp_path, capsys, manifest):
    from skill_ctl.commands.preset_remote import preset_import

    archive = tmp_path / "invalid.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("manifest.json", json.dumps(manifest))
    with pytest.raises(SystemExit) as error:
        preset_import(str(archive))
    assert error.value.code == 1
    output = capsys.readouterr()
    assert "Cannot import" in output.out + output.err


def test_metadata_reads_are_bounded(tmp_path):
    import tracemalloc

    from skill_ctl.ui.picker import parse_skill_meta

    skill = make_skill(tmp_path / "large", "---\nname: large\ndescription: sample\n---\n")
    with (skill / "SKILL.md").open("ab") as output:
        output.write(b"x" * (4 * 1024 * 1024))
    tracemalloc.start()
    try:
        assert parse_skill_meta(skill)[:2] == ("large", "sample")
        assert tracemalloc.get_traced_memory()[1] < 1024 * 1024
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_diff_summaries_do_not_build_patches(tmp_path, monkeypatch, line_ending):
    from skill_ctl.commands import diff

    left = make_skill(tmp_path / "left", "old" + line_ending)
    right = make_skill(tmp_path / "right", "new" + line_ending)
    with monkeypatch.context() as context:
        context.setattr(
            diff.difflib, "unified_diff", lambda *a, **kw: pytest.fail("unrequested patch")
        )
        result = diff.diff_directories(left, right)
    assert result["modified"] == [
        {"path": "SKILL.md", "binary": False, "added": 1, "deleted": 1, "diff": []}
    ]
    patch = diff.diff_directories(left, right, include_patch=True)
    assert f"-old{line_ending}+new{line_ending}" in "".join(patch["modified"][0]["diff"])


@pytest.mark.parametrize("scope", ["project", "presets"])
@pytest.mark.parametrize("output", ["patch", "json"])
def test_diff_commands_preserve_requested_patches(tmp_path, monkeypatch, capsys, scope, output):
    from skill_ctl.commands import diff

    presets = tmp_path / "presets"
    project = tmp_path / "project"
    make_skill(presets / "demo/.agents/skills/tool", "old\n")
    make_skill(presets / "other/.agents/skills/tool", "new\n")
    make_skill(project / ".agents/skills/tool", "new\n")
    monkeypatch.setattr(diff, "PRESETS_DIR", presets)
    kwargs = {"patch": output == "patch", "json_output": output == "json"}
    if scope == "project":
        diff.diff_cmd(preset="demo", project=str(project), **kwargs)
    else:
        diff.diff_presets("demo", "other", **kwargs)
    text = capsys.readouterr().out
    if output == "json":
        change = json.loads(text)["skills"]["tool"]["details"]["modified"][0]
        assert change["added"] == change["deleted"] == 1
        assert "-old\n+new\n" in "".join(change["diff"])
    else:
        assert "-old" in text and "+new" in text


def test_binary_diff_and_hashing_use_bounded_memory(tmp_path):
    import tracemalloc

    from skill_ctl.commands.diff import diff_directories
    from skill_ctl.core.archive import file_digest

    left, right = make_skill(tmp_path / "left"), make_skill(tmp_path / "right")
    for root, value in ((left, b"a"), (right, b"b")):
        with (root / "asset.bin").open("wb") as output:
            output.write(b"\0" + value * (4 * 1024 * 1024))
    tracemalloc.start()
    try:
        assert file_digest(left / "asset.bin") != file_digest(right / "asset.bin")
        result = diff_directories(left, right)
        assert result["modified"][0]["binary"]
        assert tracemalloc.get_traced_memory()[1] < 1024 * 1024
    finally:
        tracemalloc.stop()


def test_metadata_cache_evicts_deleted_paths_and_limits_entries(tmp_path, monkeypatch):
    from skill_ctl.ui import picker

    monkeypatch.setattr(picker, "MAX_METADATA_CACHE_ENTRIES", 3, raising=False)
    for number in range(6):
        picker.skill_meta(make_skill(tmp_path / f"skill-{number}"))
    picker._save_metadata_cache()
    saved = json.loads(picker.METADATA_CACHE_FILE.read_text(encoding="utf-8"))
    assert len(saved) == 3
    assert len(picker._METADATA_CACHE) == 3
    for path in saved:
        Path(path).unlink()
    monkeypatch.setattr(picker, "_METADATA_CACHE", None)
    assert picker._load_metadata_cache() == {}
    picker._save_metadata_cache()
    assert json.loads(picker.METADATA_CACHE_FILE.read_text(encoding="utf-8")) == {}


def test_metadata_cache_limits_serialized_size(tmp_path, monkeypatch):
    from skill_ctl.ui import picker

    monkeypatch.setattr(picker, "MAX_METADATA_CACHE_BYTES", 1200, raising=False)
    for number in range(6):
        picker.skill_meta(
            make_skill(
                tmp_path / f"skill-{number}",
                f"---\nname: s{number}\ndescription: {'x' * 500}\n---\n",
            )
        )
    picker._save_metadata_cache()
    assert picker.METADATA_CACHE_FILE.stat().st_size <= 1200
    assert len(picker._METADATA_CACHE) < 6
    picker.METADATA_CACHE_FILE.write_text(" " * 1201, encoding="utf-8")
    monkeypatch.setattr(picker, "_METADATA_CACHE", None)
    assert picker._load_metadata_cache() == {}
