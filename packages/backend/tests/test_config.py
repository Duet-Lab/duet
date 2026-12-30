"""Tests for config.py - Configuration management (new architecture).

New architecture:
- ~/.org.ve68.duet (pointer) → duetDataPath, duetConfigPath, machine
- DuetConfig/settings.json → root_workspace_folders (@aliases)
- DuetConfig/{machine}.json → port, @alias mappings
"""

import json
import os
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from duet.core import config
from tests.fixtures import DuetDataBuilder


class TestPathGetters:
    """Tests for path getter functions."""

    def test_get_duet_data_path(self, duet_data: Path) -> None:
        """get_duet_data_path() returns path from pointer."""
        assert config.get_duet_data_path() == duet_data

    def test_get_duet_config_path(
        self, duet_data: Path, duet_data_builder: DuetDataBuilder, tmp_path: Path
    ) -> None:
        """get_duet_config_path() returns path from pointer."""
        # duet_data fixture uses DuetDataBuilder internally
        # DuetConfig is at tmp_path/DuetConfig
        expected = tmp_path / "DuetConfig"
        assert config.get_duet_config_path() == expected

    def test_get_machine(self, duet_data: Path) -> None:
        """get_machine() returns machine identifier from pointer."""
        # Default machine in DuetDataBuilder is "test_machine"
        assert config.get_machine() == "test_machine"

    def test_get_db_path(self, duet_data: Path) -> None:
        """get_db_path() returns correct path."""
        assert config.get_db_path() == duet_data / "data" / "entities.db"

    def test_get_log_path(self, duet_data: Path) -> None:
        """get_log_path() returns correct path."""
        assert config.get_log_path() == duet_data / "backend.log"

    def test_get_repos_path_exists(self, duet_data: Path) -> None:
        """get_repos_path() returns path if repos/ exists."""
        repos_path = duet_data / "repos"
        repos_path.mkdir()
        assert config.get_repos_path() == repos_path

    def test_get_repos_path_not_exists(self, duet_data: Path) -> None:
        """get_repos_path() returns None if repos/ doesn't exist."""
        assert config.get_repos_path() is None


class TestReadSettings:
    """Tests for read_settings()."""

    def test_reads_settings(self, duet_data: Path, tmp_path: Path) -> None:
        """read_settings() reads settings.json from DuetConfig."""
        result = config.read_settings()
        assert "root_workspace_folders" in result

    def test_raises_if_settings_not_found(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """read_settings() raises ConfigError if settings.json not found."""
        # Remove settings.json
        settings_path = tmp_path / "DuetConfig" / "settings.json"
        settings_path.unlink()
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="Settings file not found"):
            config.read_settings()

    def test_raises_on_invalid_json(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """read_settings() raises ConfigError on invalid JSON."""
        settings_path = tmp_path / "DuetConfig" / "settings.json"
        settings_path.write_text("{ invalid json }", encoding="utf-8")
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="Invalid JSON"):
            config.read_settings()


class TestReadMachineConfig:
    """Tests for read_machine_config()."""

    def test_reads_machine_config(self, duet_data: Path) -> None:
        """read_machine_config() reads {machine}.json from DuetConfig."""
        result = config.read_machine_config()
        assert "port" in result

    def test_raises_if_machine_config_not_found(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """read_machine_config() raises ConfigError if file not found."""
        # Remove machine config
        machine_config_path = tmp_path / "DuetConfig" / "test_machine.json"
        machine_config_path.unlink()
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="Machine config not found"):
            config.read_machine_config()


class TestGetPort:
    """Tests for get_port()."""

    def test_returns_port(self, duet_data: Path) -> None:
        """get_port() returns port from machine config."""
        # Default port in DuetDataBuilder is 19680
        assert config.get_port() == 19680

    def test_custom_port(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """get_port() returns custom port."""
        builder = DuetDataBuilder(tmp_path)
        builder.with_port(12345)
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        assert config.get_port() == 12345

    def test_raises_if_port_not_set(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """get_port() raises ConfigError if port not set."""
        # Rewrite machine config without port
        machine_config_path = tmp_path / "DuetConfig" / "test_machine.json"
        machine_config_path.write_text(json.dumps({}), encoding="utf-8")
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="Port not set"):
            config.get_port()

    def test_raises_if_port_invalid_type(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """get_port() raises ConfigError if port is not integer."""
        machine_config_path = tmp_path / "DuetConfig" / "test_machine.json"
        machine_config_path.write_text(json.dumps({"port": "19680"}), encoding="utf-8")
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="must be an integer"):
            config.get_port()


class TestGetRootContextFolders:
    """Tests for get_root_workspace_folders()."""

    def test_returns_empty_list(self, duet_data: Path) -> None:
        """get_root_workspace_folders() returns empty list by default."""
        assert config.get_root_workspace_folders() == []

    def test_resolves_aliases(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """get_root_workspace_folders() resolves @aliases to absolute paths."""
        builder = DuetDataBuilder(tmp_path)
        builder.add_alias("@БАЗА", str(tmp_path / "БАЗА"))
        builder.add_alias("@МетаЛаб", str(tmp_path / "МетаЛаб"))
        builder.with_root_workspace_folders(["@БАЗА", "@МетаЛаб"])
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        result = config.get_root_workspace_folders()
        assert result == [str(tmp_path / "БАЗА"), str(tmp_path / "МетаЛаб")]

    def test_raises_if_not_set(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """get_root_workspace_folders() raises ConfigError if not set."""
        settings_path = tmp_path / "DuetConfig" / "settings.json"
        settings_path.write_text(json.dumps({
            "version": 3
        }), encoding="utf-8")
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="root_workspace_folders not set"):
            config.get_root_workspace_folders()

    def test_raises_if_invalid_type(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """get_root_workspace_folders() raises ConfigError if not a list."""
        settings_path = tmp_path / "DuetConfig" / "settings.json"
        settings_path.write_text(json.dumps({
            "root_workspace_folders": "@БАЗА"  # Should be list
        }), encoding="utf-8")
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="must be a list"):
            config.get_root_workspace_folders()

    def test_raises_on_unknown_alias(
        self, duet_data: Path, tmp_path: Path
    ) -> None:
        """get_root_workspace_folders() raises ConfigError if alias not found."""
        settings_path = tmp_path / "DuetConfig" / "settings.json"
        settings_path.write_text(json.dumps({
            "root_workspace_folders": ["@Unknown"]
        }), encoding="utf-8")
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="Failed to resolve"):
            config.get_root_workspace_folders()

    def test_picks_up_alias_added_at_runtime(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Regression: Host writes new @alias to {machine}.json when the user
        # adds a root workspace in the wizard, then appends it to settings.json.
        # If backend cached AliasResolver at startup, the next /scan blew up
        # with AliasNotFoundError until the process was restarted.
        builder = DuetDataBuilder(tmp_path)
        builder.add_alias("@БАЗА", str(tmp_path / "БАЗА"))
        builder.with_root_workspace_folders(["@БАЗА"])
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        assert config.get_root_workspace_folders() == [str(tmp_path / "БАЗА")]

        machine_config_path = tmp_path / "DuetConfig" / "test_machine.json"
        mc = json.loads(machine_config_path.read_text(encoding="utf-8"))
        mc["@Library"] = str(tmp_path / "Library")
        machine_config_path.write_text(json.dumps(mc), encoding="utf-8")

        settings_path = tmp_path / "DuetConfig" / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["root_workspace_folders"] = ["@БАЗА", "@Library"]
        settings_path.write_text(json.dumps(settings), encoding="utf-8")

        assert config.get_root_workspace_folders() == [
            str(tmp_path / "БАЗА"),
            str(tmp_path / "Library"),
        ]


class TestGetVersion:
    """Tests for get_version()."""

    def test_returns_version(self, duet_data: Path) -> None:
        """get_version() returns version from VERSION file."""
        # Default version in DuetDataBuilder is "test"
        assert config.get_version() == "test"

    def test_custom_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """get_version() returns custom version."""
        builder = DuetDataBuilder(tmp_path)
        builder.with_version("1.2.3")
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        assert config.get_version() == "1.2.3"

    def test_raises_if_version_file_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """get_version() raises ConfigError if VERSION file missing."""
        builder = DuetDataBuilder(tmp_path)
        builder.with_version(None)  # Don't create VERSION file
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        with pytest.raises(config.ConfigError, match="VERSION file not found"):
            config.get_version()


class TestGetAliases:
    """Tests for get_aliases()."""

    def test_returns_aliases(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """get_aliases() returns all @aliases from machine config."""
        builder = DuetDataBuilder(tmp_path)
        builder.add_alias("@БАЗА", "/path/to/база")
        builder.add_alias("@DuetData", "/path/to/data")
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        result = config.get_aliases()
        assert "@БАЗА" in result
        assert "@DuetData" in result
        assert result["@БАЗА"] == "/path/to/база"


class TestResolveAlias:
    """Tests for resolve_alias()."""

    def test_resolves_alias(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """resolve_alias() resolves @alias to path."""
        builder = DuetDataBuilder(tmp_path)
        builder.add_alias("@БАЗА", "/path/to/база")
        builder.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))
        config.reset_cache()

        assert config.resolve_alias("@БАЗА") == "/path/to/база"
        assert config.resolve_alias("@БАЗА/sub") == os.path.join("/path/to/база", "sub")

    def test_returns_absolute_unchanged(self, duet_data: Path) -> None:
        """resolve_alias() returns absolute paths unchanged."""
        assert config.resolve_alias("/absolute/path") == "/absolute/path"

    def test_raises_on_unknown_alias(self, duet_data: Path) -> None:
        """resolve_alias() raises ConfigError on unknown alias."""
        with pytest.raises(config.ConfigError, match="Failed to resolve"):
            config.resolve_alias("@Unknown")


class TestResetCache:
    """Tests for reset_cache()."""

    def test_resets_pointer_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """reset_cache() clears cached pointer data."""
        # Build first setup
        builder1 = DuetDataBuilder(tmp_path / "setup1")
        builder1.with_port(11111)
        builder1.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder1.pointer_path))
        config.reset_cache()

        assert config.get_port() == 11111

        # Build second setup
        builder2 = DuetDataBuilder(tmp_path / "setup2")
        builder2.with_port(22222)
        builder2.build()
        monkeypatch.setenv("DUET_POINTER_FILE", str(builder2.pointer_path))

        # Without reset, still returns old value
        assert config.get_port() == 11111

        # After reset, returns new value
        config.reset_cache()
        assert config.get_port() == 22222


class TestUserName:
    """The user-name rule shared with Host and the roll helper (DUE043, design section 2)."""

    def test_missing_field_defaults_without_writing(self, duet_data):
        path = config.get_duet_config_path() / "settings.json"
        before = path.read_bytes()
        assert config.get_user_name() == "Human"
        assert path.read_bytes() == before

    @pytest.mark.parametrize("value, expected", [
        ("Andrei", "Andrei"),
        ("  Андрей Латышев  ", "Андрей Латышев"),
        ("\tAndrei\n", "Andrei"),
        ("Human", "Human"),
        ("я" * 100, "я" * 100),
        ("😀" * 100, "😀" * 100),
        ("\u00a0Andrei", "\u00a0Andrei"),
    ])
    def test_accepts_names_from_the_shared_table_and_rereads(self, duet_data, value, expected):
        path = config.get_duet_config_path() / "settings.json"
        settings = json.loads(path.read_text(encoding="utf-8"))
        assert config.get_user_name() == "Human"
        settings["user_name"] = value
        path.write_text(json.dumps(settings), encoding="utf-8")
        assert config.get_user_name() == expected

    @pytest.mark.parametrize("value", [
        None, 3, [], {},
        "", "  ", "я" * 101,
        "User", "  User ",
        "A\nB", "A\tB", "A\x7fB",
        "\u0085Andrei", "\u001cAndrei",
        "\ufeffAndrei", "An\u200bdrei",
        "A`B", "A <!-- message-roll:",
    ])
    def test_rejects_names_from_the_shared_table(self, duet_data, value):
        path = config.get_duet_config_path() / "settings.json"
        settings = json.loads(path.read_text(encoding="utf-8"))
        settings["user_name"] = value
        path.write_text(json.dumps(settings), encoding="utf-8")
        with pytest.raises(config.ConfigError, match="user_name"):
            config.get_user_name()


@pytest.mark.parametrize("contents", ["[]", "null", "3", '"text"'])
def test_user_name_rejects_non_object_settings(duet_data, contents):
    path = config.get_duet_config_path() / "settings.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(config.ConfigError, match="settings.json must be an object"):
        config.get_user_name()
    assert path.read_text(encoding="utf-8") == contents
