"""Guard the unnecessary work removed from local search and picker startup."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def make_skill(path, name="alpha"):
    path.mkdir(parents=True)
    (path / "SKILL.md").write_bytes(
        f"---\nname: {name}\ndescription: Sample skill.\n---\n".encode()
    )
    return path


def test_cached_regular_skills_do_not_resolve_paths_again(tmp_path, monkeypatch):
    from skill_ctl.ui import picker

    skill = make_skill(tmp_path / "skill")
    expected = picker.skill_meta(skill)
    picker._save_metadata_cache()
    monkeypatch.setattr(picker, "_METADATA_CACHE", None)
    original = Path.resolve

    def resolve(path, *args, **kwargs):
        if path == skill / "SKILL.md":
            pytest.fail("A valid cached skill should not resolve every parent again")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert picker.skill_meta(skill) == expected


def test_cached_string_paths_need_no_path_objects(tmp_path, monkeypatch):
    from skill_ctl.ui import picker

    skill = make_skill(tmp_path / "skill")
    expected = picker.skill_meta(skill)

    def no_path(*args, **kwargs):
        pytest.fail("A cached string path does not need a Path object")

    monkeypatch.setattr(picker, "Path", no_path)
    assert picker.skill_meta(str(skill)) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses its junction-aware resolver")
def test_cold_scan_resolves_shared_ancestors_once(tmp_path, monkeypatch):
    from skill_ctl.ui import picker

    skills = [make_skill(tmp_path / "skills" / f"skill-{number}") for number in range(4)]
    original = os.path.realpath
    calls = []

    def resolve(path, *args, **kwargs):
        calls.append(os.fspath(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", resolve)
    for skill in skills:
        assert picker.skill_meta(str(skill))[0] == "alpha"
    assert calls == [str(tmp_path / "skills")]


@pytest.mark.parametrize("replace_old_root", [False, True])
def test_cached_parent_resolution_survives_root_retarget_and_rename(tmp_path, replace_old_root):
    from skill_ctl.ui import picker

    first = make_skill(tmp_path / "one" / "skills" / "skill", "alpha")
    second = make_skill(tmp_path / "two" / "skills" / "skill", "bravo")
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(first.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks unavailable")
    assert picker.skill_meta(str(alias / "skill"))[0] == "alpha"
    alias.unlink()
    alias.symlink_to(second.parent, target_is_directory=True)
    assert picker.skill_meta(str(alias / "skill"))[0] == "bravo"
    second.parent.parent.rename(tmp_path / "moved")
    if replace_old_root:
        make_skill(second, "other")
    alias.unlink()
    alias.symlink_to(tmp_path / "moved" / "skills", target_is_directory=True)
    assert picker.skill_meta(str(alias / "skill"))[0] == "bravo"
    assert str((alias / "skill" / "SKILL.md").resolve()) in picker._METADATA_CACHE


def test_metadata_resolver_falls_back_when_inode_ids_are_unavailable(tmp_path):
    from types import SimpleNamespace

    from skill_ctl.ui import picker

    skill = make_skill(tmp_path / "skill")
    filename = str(skill / "SKILL.md")
    assert picker._resolve_skill_file(filename, SimpleNamespace(st_ino=0)) == str(
        (skill / "SKILL.md").resolve()
    )


def test_string_scan_keeps_path_api_and_storage_priority(tmp_path):
    from skill_ctl.core.skillscan import get_preset_skill_paths, get_preset_skills

    agent = make_skill(tmp_path / ".agents" / "skills" / "alpha")
    make_skill(tmp_path / ".claude" / "skills" / "alpha")
    claude = make_skill(tmp_path / ".claude" / "skills" / "beta")
    direct = make_skill(tmp_path / "gamma")
    make_skill(tmp_path / "alpha")
    expected = {"alpha": agent, "beta": claude, "gamma": direct}
    assert get_preset_skill_paths(tmp_path) == {name: str(path) for name, path in expected.items()}
    assert get_preset_skills(tmp_path) == expected
    assert get_preset_skill_paths(tmp_path / "missing") == {}


@pytest.mark.parametrize("path_type", [Path, str])
def test_cache_checks_file_identity_when_a_path_becomes_a_link(tmp_path, path_type):
    from skill_ctl.ui import picker

    first = make_skill(tmp_path / "first", "alpha")
    second = make_skill(tmp_path / "second", "bravo")
    before = (first / "SKILL.md").stat()
    os.utime(second / "SKILL.md", ns=(before.st_atime_ns, before.st_mtime_ns))
    assert picker.skill_meta(path_type(first))[0] == "alpha"
    (first / "SKILL.md").unlink()
    try:
        (first / "SKILL.md").symlink_to(second / "SKILL.md")
    except OSError:
        pytest.skip("Symlinks unavailable")
    assert picker.skill_meta(path_type(first))[0] == "bravo"


@pytest.mark.parametrize("path_type", [Path, str])
def test_aliases_share_the_canonical_metadata_entry(tmp_path, path_type):
    from skill_ctl.ui import picker

    canonical = make_skill(tmp_path / "canonical")
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(canonical, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks unavailable")
    assert picker.skill_meta(path_type(alias)) == picker.skill_meta(path_type(canonical))
    assert len(picker._METADATA_CACHE) == 1


def test_collect_batches_metadata_writes_before_opening_picker(tmp_path, monkeypatch):
    import json

    from skill_ctl.commands import search
    from skill_ctl.ui import picker

    presets = tmp_path / "presets"
    for number in range(3):
        make_skill(presets / f"preset-{number}" / ".agents" / "skills" / "alpha")
    monkeypatch.setattr(search, "PRESETS_DIR", presets)
    monkeypatch.setattr(search, "get_global_skills", lambda config: [])
    rows = search.collect(None)
    assert len(rows) == 3
    assert not picker.METADATA_CACHE_FILE.exists()
    monkeypatch.setattr(picker.shutil, "which", lambda name: None)
    monkeypatch.setattr("skill_ctl.ui.prompts.prompt_skills", lambda *args, **kwargs: [])
    assert picker.pick(rows) == []
    assert len(json.loads(picker.METADATA_CACHE_FILE.read_text(encoding="utf-8"))) == 3


@pytest.mark.parametrize(
    "module, forbidden",
    [
        ("skill_ctl.ui.picker_filter", ["rich.console", "skill_ctl.commands.catalog"]),
        ("skill_ctl.ui.picker", ["skill_ctl.commands.catalog", "urllib.request", "rich.theme"]),
        ("skill_ctl.commands.search", ["skill_ctl.commands.catalog", "skill_ctl.commands.presets"]),
    ],
)
def test_local_search_imports_only_local_dependencies(tmp_path, module, forbidden):
    code = (
        f"import importlib,sys; importlib.import_module({module!r}); "
        f"assert not set({forbidden!r}) & sys.modules.keys(), "
        f"set({forbidden!r}) & sys.modules.keys()"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path)),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_console_export_survives_direct_submodule_import(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import importlib; importlib.import_module('skill_ctl.ui.console'); "
            "from skill_ctl.ui import console; assert callable(console.print)",
        ],
        env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path)),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("query", ["", "dbds", "!database"])
def test_standalone_picker_reload_preserves_order(tmp_path, query):
    import json
    import shutil

    from skill_ctl.ui import picker_filter

    if query and not shutil.which("fzf"):
        pytest.skip("fzf unavailable")
    lines = [
        "tutorial\ttools\t-\tdbds\t/path with spaces/一",
        "database-design\ttools\t-\tBuild schemas\t/path/二",
    ]
    snapshot = tmp_path / "rows.json"
    snapshot.write_text(json.dumps(lines), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-S", picker_filter.__file__, str(snapshot), query],
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == picker_filter.prioritize_names(lines, query)


def test_picker_narrows_name_filter_without_changing_order(monkeypatch):
    from skill_ctl.ui import picker_filter

    lines = [
        "tutorial\ttools\t-\tdatabase\t/first",
        "database-design\ttools\t-\tBuild schemas\t/second",
        "unrelated\ttools\t-\tOther work\t/third",
        "different\ttools\t-\tOther work\t/fourth",
        "other\ttools\t-\tOther work\t/fifth",
    ]
    inputs = []

    def run(args, **kwargs):
        from subprocess import CompletedProcess

        inputs.append(kwargs["input"].splitlines())
        matches = lines[:2] if args[args.index("--nth") + 1] == "1..4" else lines[1:2]
        return CompletedProcess(args, 0, "\n".join(matches), "")

    monkeypatch.setattr(subprocess, "run", run)
    assert picker_filter.prioritize_names(lines, "database") == [lines[1], lines[0], *lines[2:]]
    assert inputs == [lines, lines[:2]]


def test_picker_needs_only_one_filter_for_a_single_positive_match(monkeypatch):
    from skill_ctl.ui import picker_filter

    lines = ["alpha\tt\t-\tFirst\t/a", "beta\tt\t-\tSecond\t/b"]
    calls = []

    def run(args, **kwargs):
        from subprocess import CompletedProcess

        calls.append(args)
        return CompletedProcess(args, 0, lines[1] + "\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert picker_filter.prioritize_names(lines, "beta") == lines[::-1]
    assert len(calls) == 1


@pytest.mark.parametrize(
    "query",
    [
        "needle",
        "dbds",
        "database",
        "tutorial",
        "absent",
        "'base",
        "^database",
        "design$",
        "!database",
        "database !schema",
        "^beta | schema$",
        "'needle | ^database",
        "!needle | dbds",
        "!absent",
        "!base$",
        "^tutorial$",
        "東京",
    ],
)
def test_picker_optimization_preserves_fzf_extended_matching(query):
    import shutil

    from skill_ctl.ui import picker_filter

    fzf = shutil.which("fzf")
    if not fzf:
        pytest.skip("fzf unavailable")
    lines = [
        "\x1b[31mtutorial\x1b[0m\ttools\t-\tneedle dbds\t/one",
        "database-design\ttools\t-\tBuild schemas\t/two",
        "alpha\ttools\t-\tdatabase query docs\t/three",
        "beta\ttools\t-\tFirst needle\t/four",
        "東京\ttools\t-\tneedle\t/five",
        "alpha\ttools\t-\tdatabase query docs\t/six",
    ]
    env = dict(os.environ, FZF_DEFAULT_OPTS="")
    env.pop("FZF_DEFAULT_OPTS_FILE", None)

    def original_pass(fields):
        result = subprocess.run(
            [
                fzf,
                "--ansi",
                "--delimiter",
                "\t",
                "--with-nth",
                "1,2,3,4",
                "--nth",
                fields,
                "--filter",
                query,
            ],
            input="\n".join(lines),
            capture_output=True,
            encoding="utf-8",
            env=env,
            shell=sys.platform == "win32" and fzf.lower().endswith((".cmd", ".bat")),
        )
        assert result.returncode in (0, 1), result.stderr
        return result.stdout.splitlines()

    # Compare with the original two full-list passes, including their tie ordering.
    all_matches = original_pass("1..4")
    if all_matches:
        ranks = {line: (1, index) for index, line in enumerate(all_matches)}
        ranks.update({line: (0, index) for index, line in enumerate(original_pass("1"))})
        expected = sorted(
            lines, key=lambda line: ranks.get(picker_filter.ANSI_ESCAPE.sub("", line), (2, 0))
        )
    else:
        expected = lines
    assert picker_filter.prioritize_names(lines, query) == expected


@pytest.mark.parametrize("use_c_loader", [True, False])
def test_fast_yaml_loaders_preserve_safe_parsing(tmp_path, monkeypatch, use_c_loader):
    import yaml

    from skill_ctl.core import config
    from skill_ctl.ui import picker

    if use_c_loader and not hasattr(yaml, "CSafeLoader"):
        pytest.skip("C YAML loader unavailable")
    if not use_c_loader:
        monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    config_text = 'theme: "tokyo-night"\nprompts: {picker: numbers}\nbackup: {auto_push: false}\n'
    config.CONFIG_FILE.write_text(config_text, encoding="utf-8")
    assert config.read_config_file() == yaml.safe_load(config_text)

    skill = make_skill(tmp_path / "skill")
    block = 'name: "café"\ndescription: "A quoted \\"mark\\" for café.\n  More text."\nupdated: 2026-01-01'
    (skill / "SKILL.md").write_text(f"---\n{block}\n---\n", encoding="utf-8")
    expected = yaml.safe_load(block)
    assert picker.parse_skill_meta(skill) == (
        expected["name"],
        " ".join(expected["description"].split()),
        "2026-01-01",
    )

    unsafe = 'description: "quoted"\nmetadata: !!python/tuple [1, 2]\n'
    (skill / "SKILL.md").write_text(f"---\n{unsafe}---\n", encoding="utf-8")
    assert picker.parse_skill_meta(skill) == ("skill", "", None)
    config.CONFIG_FILE.write_text(unsafe, encoding="utf-8")
    config.invalidate_config_cache()
    with pytest.warns(RuntimeWarning, match="Could not parse"):
        assert config.read_config_file() == {}
