import os

import pytest

# Ensure rich console and subprocesses do not wrap paths on narrow terminals (e.g. pytest-xdist workers)
os.environ["COLUMNS"] = "200"


@pytest.fixture(autouse=True)
def _isolated_catalog_cache(tmp_path, monkeypatch):
    """Isolate config, registry, and caches from other tests and the user's files."""
    from skill_ctl import catalog, config, picker, registry

    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.yaml")
    config.invalidate_config_cache()
    cache_root = tmp_path / "catalog-cache"
    monkeypatch.setattr(catalog, "CACHE_DIR", cache_root)
    monkeypatch.setattr(catalog, "QUERY_CACHE_DIR", cache_root / "queries")
    monkeypatch.setattr(catalog, "REPO_CACHE_DIR", cache_root / "repos")
    monkeypatch.setattr(catalog, "SKILL_CACHE_DIR", cache_root / "skills")
    monkeypatch.setattr(registry, "APPLIED_FILE", tmp_path / "applied.json")
    monkeypatch.setattr(picker, "METADATA_CACHE_FILE", tmp_path / ".metadata_cache.json")
    monkeypatch.setattr(picker, "_METADATA_CACHE", None)
    monkeypatch.setattr(picker, "_METADATA_CACHE_DIRTY", False)
    yield
    config.invalidate_config_cache()
