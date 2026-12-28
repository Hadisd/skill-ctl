import os

import pytest

# Ensure rich console and subprocesses do not wrap paths on narrow terminals (e.g. pytest-xdist workers)
os.environ["COLUMNS"] = "200"


@pytest.fixture(autouse=True)
def _isolated_storage(tmp_path, monkeypatch):
    """Give every test its own config, registry, cache, and backup paths."""
    from skill_ctl.commands import catalog
    from skill_ctl.core import backup_repo, config, global_skills, registry
    from skill_ctl.ui import picker

    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    config.invalidate_config_cache()
    cache_root = tmp_path / "catalog-cache"
    monkeypatch.setattr(catalog, "CACHE_DIR", cache_root)
    monkeypatch.setattr(catalog, "QUERY_CACHE_DIR", cache_root / "queries")
    monkeypatch.setattr(catalog, "REPO_CACHE_DIR", cache_root / "repos")
    monkeypatch.setattr(catalog, "SKILL_CACHE_DIR", cache_root / "skills")
    monkeypatch.setattr(registry, "APPLIED_FILE", tmp_path / "applied.json")
    backup_dir = tmp_path / "backup"
    monkeypatch.setattr(backup_repo, "BASE_DIR", backup_dir)
    monkeypatch.setattr(global_skills, "BASE_DIR", backup_dir)
    monkeypatch.setattr(picker, "METADATA_CACHE_FILE", tmp_path / ".metadata_cache.json")
    monkeypatch.setattr(picker, "_METADATA_CACHE", None)
    monkeypatch.setattr(picker, "_METADATA_CACHE_DIRTY", False)
    yield
    config.invalidate_config_cache()
