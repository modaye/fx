"""FxAppSettings 与目录可见性策略测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.services.directory_visibility import reload_directory_visibility_policy
from fx.settings import FxAppSettings, reload_app_settings
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> None:
    reload_app_settings()
    reload_directory_visibility_policy()
    yield
    reload_app_settings()
    reload_directory_visibility_policy()


class TestFxAppSettings:
    def test_defaults_hide_only_the_shipped_pattern(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("FX_DEBUG", raising=False)
        monkeypatch.delenv("FX_HIDDEN_FOLDERS", raising=False)
        monkeypatch.delenv("FX_HIDDEN_DIRECTORY_PATTERNS", raising=False)
        cfg = reload_app_settings()
        assert cfg.debug is False
        assert cfg.hidden_folders == []
        assert cfg.hidden_directory_patterns == ["^隐.*"]

    def test_default_pattern_can_be_cleared_by_env(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("FX_HIDDEN_DIRECTORY_PATTERNS", "")
        assert reload_app_settings().hidden_directory_patterns == []

    def test_load_from_config_toml(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text(
            'debug = true\nhidden_folders = [".private"]\nhidden_directory_patterns = ["^\\\\."]\n',
            encoding="utf-8",
        )
        cfg = reload_app_settings()
        assert cfg.debug is True
        assert ".private" in cfg.hidden_folders
        assert cfg.hidden_directory_patterns

    def test_env_overrides_toml(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "config.toml").write_text("debug = true\n", encoding="utf-8")
        monkeypatch.setenv("FX_DEBUG", "false")
        cfg = reload_app_settings()
        assert cfg.debug is False

    def test_dotenv_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".env").write_text("FX_DEBUG=true\nFX_HIDDEN_FOLDERS=dev_only\n", encoding="utf-8")
        cfg = reload_app_settings()
        assert cfg.debug is True
        assert "dev_only" in cfg.hidden_folders


class TestDirectoryVisibilityPolicy:
    def test_hidden_folder_hides_subtree(
        self,
        vfs: VirtualFsService,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        parent = vfs.create_folder(ROOT_NODE_ID, "public")
        hidden = vfs.create_folder(parent.id, ".private")
        vfs.create_file(hidden.id, "secret.txt", b"x")

        monkeypatch.setenv("FX_HIDDEN_FOLDERS", ".private")
        monkeypatch.setenv("FX_DEBUG", "false")
        reload_app_settings()
        policy = reload_directory_visibility_policy()

        kids = policy.filter_nodes(vfs.list_children_ordered(parent.id), vfs)
        assert [n.name for n in kids] == []

        assert policy.is_obscured(hidden.id, vfs)
        assert policy.is_obscured(
            vfs.list_children_ordered(hidden.id)[0].id,
            vfs,
        )

    def test_debug_shows_all(
        self,
        vfs: VirtualFsService,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        parent = vfs.create_folder(ROOT_NODE_ID, "public")
        vfs.create_folder(parent.id, ".private")
        monkeypatch.setenv("FX_HIDDEN_FOLDERS", ".private")
        monkeypatch.setenv("FX_DEBUG", "true")
        reload_app_settings()
        policy = reload_directory_visibility_policy()
        kids = policy.filter_nodes(vfs.list_children_ordered(parent.id), vfs)
        assert len(kids) == 1
