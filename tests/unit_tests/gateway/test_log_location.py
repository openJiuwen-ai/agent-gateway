"""The location of the gateway's log directories can be changed in the logging section of the configuration."""

from __future__ import annotations

import logging
from contextlib import closing

import pytest

import agent_gateway.common.logging_setup as logging_setup
import agent_gateway.common.paths as paths
from agent_gateway.common import config
from agent_gateway.common.logging_yaml import normalize_logging_paths_yaml


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A data directory of this test's own; its config-gateway.yaml is the gateway's configuration file."""
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.setattr(paths, "get_config_file", lambda: tmp_path / "config" / "config-gateway.yaml")
    paths._forget_log_dirs()
    yield tmp_path
    paths._forget_log_dirs()


def _write(config, logging_text: str, *, encoding: str = "utf-8") -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"logging:\n{logging_text}", encoding=encoding)
    paths._forget_log_dirs()


def _shared_config(data_dir) -> object:
    return data_dir / "config" / "config.yaml"


def test_without_settings_the_directories_are_under_the_data_directory(data_dir, monkeypatch) -> None:
    def unexpected(_content):
        raise AssertionError("a configuration without location settings must not be parsed as YAML")

    monkeypatch.setattr(paths, "parse_logging_section", unexpected)
    _write(paths.get_config_file(), "  level: INFO\n  gateway: INFO\n")

    assert paths.get_logs_dir() == data_dir / "logs"
    assert paths.get_gateway_logs_dir() == data_dir / "logs" / "gateway"
    assert paths.get_agent_gateway_logs_dir() == data_dir / "logs" / "gateway" / "agent_gateway"
    assert paths.get_runtime_log_file() == data_dir / "logs" / "gateway" / "runtime.log"
    assert paths.get_async_dump_dir() == data_dir / "logs" / "async_dump"
    assert paths.get_run_dir() == data_dir / "run"


def test_empty_settings_as_in_the_templates_are_not_parsed_as_yaml(data_dir, monkeypatch) -> None:
    """The configuration template ships the keys with empty values; such a file names no directory."""

    def unexpected(_content):
        raise AssertionError("a configuration whose location settings are empty must not be parsed as YAML")

    monkeypatch.setattr(paths, "parse_logging_section", unexpected)
    lines = ["  level: INFO", '  unified_dir: ""', "  gateway:", '    dir: ""']

    for line_end in ("\n", "\r\n"):
        _write(paths.get_config_file(), line_end.join(lines) + line_end)

        assert paths.get_logs_dir() == data_dir / "logs", repr(line_end)
        assert paths.get_runtime_log_file() == data_dir / "logs" / "gateway" / "runtime.log", repr(line_end)


def test_settings_in_the_gateway_configuration_move_the_directories(data_dir) -> None:
    elsewhere = (data_dir / "elsewhere").as_posix()
    _write(paths.get_config_file(), f'  level: INFO\n  unified_dir: "{elsewhere}"\n')

    assert paths.get_logs_dir() == data_dir / "elsewhere"
    assert paths.get_gateway_logs_dir() == data_dir / "elsewhere" / "gateway"
    assert paths.get_agent_gateway_logs_dir() == data_dir / "elsewhere" / "gateway" / "agent_gateway"
    assert paths.get_runtime_log_file() == data_dir / "elsewhere" / "gateway" / "runtime.log"
    assert paths.get_async_dump_dir() == data_dir / "elsewhere" / "async_dump"
    assert paths.get_run_dir() == data_dir / "run"


def test_settings_in_the_shared_configuration_move_the_directories_too(data_dir) -> None:
    """config.yaml is the file JiuwenSwarm reads; a location written there moves the gateway's logs as well."""
    _write(paths.get_config_file(), "  level: INFO\n")
    _write(_shared_config(data_dir), '  level: INFO\n  unified_dir: "shared-location"\n')

    assert paths.get_logs_dir() == data_dir / "shared-location"
    assert paths.get_gateway_logs_dir() == data_dir / "shared-location" / "gateway"


def test_the_gateway_configuration_comes_before_the_shared_configuration(data_dir) -> None:
    _write(paths.get_config_file(), '  level: INFO\n  unified_dir: "of-the-gateway"\n')
    _write(_shared_config(data_dir), '  level: INFO\n  unified_dir: "shared-location"\n  gateway:\n    dir: "gateway-elsewhere"\n')

    assert paths.get_logs_dir() == data_dir / "of-the-gateway"
    # What the gateway's own file does not set comes from the shared file.
    assert paths.get_gateway_logs_dir() == data_dir / "gateway-elsewhere" / "gateway"


def test_the_dir_of_the_gateway_directory_moves_only_that_directory(data_dir) -> None:
    _write(paths.get_config_file(), '  level: INFO\n  gateway:\n    gateway: WARNING\n    dir: "gateway-elsewhere"\n')

    assert paths.get_logs_dir() == data_dir / "logs"
    assert paths.get_gateway_logs_dir() == data_dir / "gateway-elsewhere" / "gateway"
    assert paths.get_runtime_log_file() == data_dir / "gateway-elsewhere" / "gateway" / "runtime.log"


def test_gateway_directory_suffix_uses_the_link_name(data_dir) -> None:
    target = data_dir / "volume"
    target.mkdir()
    link = data_dir / "gateway"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Creating symbolic links requires additional privileges on this Windows host")

    _write(paths.get_config_file(), "  gateway:\n    dir: gateway\n")

    assert paths.get_gateway_logs_dir() == link
    assert paths.get_runtime_log_file().resolve() == target / "runtime.log"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_windows_paths_in_both_config_files_are_used_for_logging(data_dir, encoding) -> None:
    unified_dir = r"\\host\share\new"
    gateway_dir = r"D:\logtest\new\temp"
    own_config = paths.get_config_file()
    shared_config = _shared_config(data_dir)
    _write(own_config, f'  unified_dir: "{unified_dir}"\n  gateway: {{gateway: DEBUG}}\n', encoding=encoding)
    _write(
        shared_config,
        f'  unified_dir: "C:/logs/lower-priority"\n  gateway: {{dir: "{gateway_dir}"}}\n',
        encoding=encoding,
    )
    originals = {path: path.read_bytes() for path in (own_config, shared_config)}

    assert paths._read_configured_log_dirs() == {
        "logs": paths._log_dir_path(unified_dir, "unified_dir"),
        "gateway": paths._log_dir_path(gateway_dir, "gateway.dir"),
    }
    for read in (config._read_with_retry, config.load_yaml_round_trip):
        assert read(own_config)["logging"]["unified_dir"] == unified_dir
        assert read(shared_config)["logging"]["gateway"]["dir"] == gateway_dir

    assert {path: path.read_bytes() for path in originals} == originals


def test_only_logging_directory_values_are_normalized() -> None:
    content = r"""model:
  dir: "C:\new\temp"
logging:
  # gateway: {dir: "D:\comment"}
  notes: |
    gateway: {dir: "D:\example"}
  gateway:
    dir: "D:\logtest"
    example: "C:\new\temp"
  worker: {dir: 'C:\new\temp'}
  channel: {dir: C:\new\temp}
"""
    expected = content.replace(r'dir: "D:\logtest"', r'dir: "D:\\logtest"')

    assert normalize_logging_paths_yaml(content) == expected


@pytest.mark.parametrize("directory", [r'"C:\\logs\\\u4e2d"', r'"\\\\server\\share\\logs"'])
def test_log_directories_keep_standard_yaml_escapes(directory) -> None:
    settings = f"logging:\n  unified_dir: {directory}\n"
    content = settings + r'  gateway: {dir: "D:\logtest"}'
    expected = settings + r'  gateway: {dir: "D:\\logtest"}'

    assert normalize_logging_paths_yaml(content) == expected


def test_a_directory_that_cannot_be_used_falls_back_to_the_default(data_dir, capsys) -> None:
    (data_dir / "blocked").write_text("a file where the directory should be", encoding="utf-8")
    _write(paths.get_config_file(), "  level: INFO\n  gateway:\n    dir: blocked\n")

    assert paths.get_gateway_logs_dir() == data_dir / "logs" / "gateway"
    assert paths.get_runtime_log_file() == data_dir / "logs" / "gateway" / "runtime.log"
    assert "cannot be used" in capsys.readouterr().err


def test_runtime_falls_back_when_its_gateway_subdirectory_is_blocked(data_dir) -> None:
    custom = data_dir / "gateway-elsewhere"
    custom.mkdir()
    (custom / "gateway").write_text("blocked", encoding="utf-8")
    _write(paths.get_config_file(), "  gateway:\n    dir: gateway-elsewhere\n")

    assert paths.get_gateway_logs_dir() == data_dir / "logs" / "gateway"
    assert paths.get_runtime_log_file() == data_dir / "logs" / "gateway" / "runtime.log"


@pytest.mark.parametrize("invalid_path", ["~unmapped_openjiuwen_test_user/logs", r"bad\0path"])
def test_a_malformed_directory_does_not_interrupt_startup(data_dir, capsys, invalid_path, monkeypatch) -> None:
    expanduser = paths.Path.expanduser

    def expand_known_homes(path):
        if path.parts[0] == "~unmapped_openjiuwen_test_user":
            raise RuntimeError("Could not determine home directory")
        return expanduser(path)

    monkeypatch.setattr(paths.Path, "expanduser", expand_known_homes)
    _write(paths.get_config_file(), f'  unified_dir: "{invalid_path}"\n')

    assert paths.get_logs_dir() == data_dir / "logs"
    assert paths.get_gateway_logs_dir() == data_dir / "logs" / "gateway"
    assert capsys.readouterr().err.count("cannot be used") == 1


def test_the_settings_are_read_once_until_the_caches_are_forgotten(data_dir) -> None:
    config = paths.get_config_file()
    _write(config, '  unified_dir: "bad\\0path"\n')
    assert paths.get_logs_dir() == data_dir / "logs"

    config.write_text('logging:\n  unified_dir: "elsewhere"\n', encoding="utf-8")
    assert paths.get_logs_dir() == data_dir / "logs"

    paths._forget_log_dirs()
    assert paths.get_logs_dir() == data_dir / "elsewhere"


def test_the_level_of_gateway_and_channel_is_read_from_inside_their_sections(data_dir, monkeypatch) -> None:
    """gateway and channel are the names of directories too; written as a section, the level is inside it."""
    _write(
        paths.get_config_file(),
        "  level: INFO\n  gateway:\n    gateway: WARNING\n    dir: \"\"\n  channel: ERROR\n",
    )
    monkeypatch.setattr(logging_setup, "get_config_file", lambda: paths.get_config_file())

    levels = logging_setup._resolve_logging_levels(None)

    assert levels.gateway == logging.WARNING
    assert levels.channel == logging.ERROR
    assert paths.get_gateway_logs_dir() == data_dir / "logs" / "gateway"


def test_saving_a_level_keeps_the_directory_written_in_the_section_of_the_same_name(data_dir, monkeypatch) -> None:
    """gateway is a level key and the name of a log directory; saving the level keeps the directory."""
    import asyncio

    from agent_gateway.common import config as gateway_config
    from agent_gateway.config.logging import access

    config = paths.get_config_file()
    _write(config, '  level: INFO\n  gateway:\n    dir: "gateway-elsewhere"\n')
    monkeypatch.setattr(access, "get_logging_config_repository", lambda: None)
    monkeypatch.setattr(gateway_config, "CONFIG_YAML_PATH", config)
    monkeypatch.setattr(logging_setup, "update_gateway_log_levels", lambda **_kwargs: None)

    asyncio.run(access.merge_logging_levels_in_config({"gateway": "DEBUG"}))

    assert paths.parse_logging_section(config.read_text(encoding="utf-8"))["gateway"] == {
        "dir": "gateway-elsewhere",
        "files": {"gateway.log": "DEBUG"},
    }
    monkeypatch.setattr(logging_setup, "get_config_file", lambda: config)
    assert logging_setup._resolve_logging_levels(None).gateway == logging.DEBUG
    assert paths.get_gateway_logs_dir() == data_dir / "gateway-elsewhere" / "gateway"


@pytest.mark.parametrize("use_repository", [False, True], ids=["direct-yaml", "yaml-repository"])
async def test_saving_yaml_levels_keeps_their_location_and_reloads_them(data_dir, monkeypatch, use_repository) -> None:
    from agent_gateway.common import config as gateway_config
    from agent_gateway.config.logging import LoggingConfigRepository, YamlSectionCodec, access
    from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry

    config = paths.get_config_file()
    _write(config, (
        "  level: INFO\n"
        "  harness: WARNING\n"
        "  server:\n    dir: server-logs\n    agent_server: WARNING\n    permissions: ERROR\n"
        "  gateway:\n    dir: gateway-logs\n    files:\n"
        "      gateway: WARNING\n      runtime.log: WARNING\n      permissions.log: WARNING\n"
    ))
    monkeypatch.setattr(gateway_config, "CONFIG_YAML_PATH", config)
    monkeypatch.setattr(gateway_config, "get_config_file", lambda: config)
    monkeypatch.setattr(logging_setup, "get_config_file", lambda: config)
    monkeypatch.setattr(access, "_repo", None)
    if use_repository:
        registry = StoreRegistry()
        registry.register("logging_config", StoreLayout(file=FileLayout(
            path=str(config), format="yaml", yaml_pointer="/logging",
        )))
        access.set_logging_config_repository(
            LoggingConfigRepository(FilePersistentBackend(registry=registry), YamlSectionCodec()),
        )

    root = logging.getLogger("gateway")
    monkeypatch.setattr(root, "handlers", [])
    old_level = root.level
    with closing(logging.FileHandler(data_dir / "permissions.log")) as permissions_log:
        root.addHandler(permissions_log)
        try:
            await access.merge_logging_levels_in_config({
                "agent_server": "ERROR", "permissions": "DEBUG", "gateway": "INFO",
            })
            assert permissions_log.level == logging.DEBUG
            assert (await access.get_logging_body_in_config())["harness"] == "WARNING"
            await access.merge_logging_levels_in_config({"harness": "DEBUG"})
        finally:
            root.removeHandler(permissions_log)
            root.setLevel(old_level)

    saved = paths.parse_logging_section(config.read_text(encoding="utf-8"))
    assert saved == {
        "level": "INFO",
        "harness": "DEBUG",
        "server": {"dir": "server-logs", "agent_server": "ERROR", "permissions": "ERROR"},
        "gateway": {"dir": "gateway-logs", "files": {
            "gateway": "INFO", "runtime.log": "WARNING", "permissions.log": "DEBUG",
        }},
    }
    assert await access.get_logging_body_in_config() == saved
    levels = logging_setup._resolve_logging_levels(None)
    assert (levels.agent_server, levels.permissions, levels.gateway) == (logging.ERROR, logging.DEBUG, logging.INFO)
