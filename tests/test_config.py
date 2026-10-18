"""Configuration loading, precedence, runtime settings and the boundary."""

from __future__ import annotations

import pytest

from manhattan.config import (
    Config,
    ConfigError,
    apply_setting,
    dump_toml,
    get_setting,
    load_config,
)
from manhattan.security import (
    AUTHORIZED_TOOLS,
    FORBIDDEN_TOOLS,
    SecurityViolation,
    require_local_endpoint,
)


def write_config(tmp_path, body: str):
    path = tmp_path / "agent.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_defaults_are_local_and_conservative():
    config = Config()

    assert config.model.endpoint == "http://127.0.0.1:8080"
    assert config.agent.max_tool_rounds == 4
    assert config.debug is False
    # Persistence is opt-in.
    assert config.history.persist_input is False
    assert config.history.persist_session is False


def test_missing_files_are_not_an_error(tmp_path):
    config = load_config(tmp_path / "absent.toml", environ={})

    assert config.model.endpoint == "http://127.0.0.1:8080"
    assert config.source_files == ()


def test_file_values_are_applied(tmp_path):
    path = write_config(
        tmp_path,
        """
        debug = true

        [model]
        context_tokens = 4096
        temperature = 0.5

        [agent]
        max_tool_rounds = 2

        [ui]
        markdown = false
        """,
    )

    config = load_config(path, environ={})

    assert config.debug is True
    assert config.model.context_tokens == 4096
    assert config.agent.max_tool_rounds == 2
    assert config.ui.markdown is False
    assert config.source_files == (path,)


def test_environment_overrides_the_file(tmp_path):
    path = write_config(tmp_path, "[model]\ncontext_tokens = 4096\n")

    config = load_config(
        path,
        environ={"MANHATTAN_CONTEXT_TOKENS": "16384", "MANHATTAN_DEBUG": "true"},
    )

    assert config.model.context_tokens == 16384
    assert config.debug is True


def test_unknown_keys_are_rejected(tmp_path):
    path = write_config(tmp_path, "[model]\nbackdoor = true\n")

    with pytest.raises(ConfigError):
        load_config(path, environ={})


def test_unknown_sections_are_rejected(tmp_path):
    path = write_config(tmp_path, "[network]\nallow = true\n")

    with pytest.raises(ConfigError):
        load_config(path, environ={})


@pytest.mark.parametrize(
    "body",
    [
        "[model]\nmax_output_tokens = 0\n",
        "[model]\ntemperature = 9.0\n",
        "[agent]\nmax_tool_rounds = -3\n",
    ],
)
def test_file_values_obey_the_runtime_bounds(tmp_path, body):
    path = write_config(tmp_path, body)

    with pytest.raises(ConfigError):
        load_config(path, environ={})


def test_wrong_types_are_rejected(tmp_path):
    path = write_config(tmp_path, '[model]\ncontext_tokens = "lots"\n')

    with pytest.raises(ConfigError):
        load_config(path, environ={})


def test_invalid_toml_is_reported_clearly(tmp_path):
    path = write_config(tmp_path, "[model\n")

    with pytest.raises(ConfigError):
        load_config(path, environ={})


def test_remote_endpoints_are_refused_at_load(tmp_path):
    path = write_config(tmp_path, '[model]\nendpoint = "http://10.0.0.5:8080"\n')

    with pytest.raises(SecurityViolation):
        load_config(path, environ={})


def test_remote_endpoint_from_the_environment_is_refused():
    with pytest.raises(SecurityViolation):
        load_config(None, environ={"MANHATTAN_ENDPOINT": "http://evil.example:8080"})


# -- runtime settings ----------------------------------------------------


def test_apply_setting_parses_and_validates():
    config = Config()

    assert apply_setting(config, "model.temperature", "0.9") == pytest.approx(0.9)
    assert apply_setting(config, "ui.color", "off") is False
    assert apply_setting(config, "agent.search_limit", "3") == 3
    assert get_setting(config, "agent.search_limit") == 3


@pytest.mark.parametrize(
    "key,value",
    [
        ("model.temperature", "5"),
        ("model.temperature", "hot"),
        ("agent.search_limit", "99"),
        ("ui.color", "maybe"),
        ("agent.read_chars", "10"),
    ],
)
def test_out_of_range_settings_are_refused(key, value):
    with pytest.raises(ConfigError):
        apply_setting(Config(), key, value)


def test_security_relevant_keys_cannot_be_set_at_runtime():
    config = Config()

    with pytest.raises(ConfigError):
        apply_setting(config, "model.endpoint", "http://127.0.0.1:9999")

    assert config.model.endpoint == "http://127.0.0.1:8080"


def test_unknown_settings_are_refused():
    with pytest.raises(ConfigError):
        apply_setting(Config(), "shell.enabled", "true")


def test_dump_round_trips_through_the_loader(tmp_path):
    config = Config()
    config.model.temperature = 0.42
    config.agent.max_tool_rounds = 2
    config.ui.markdown = False
    config.debug = True

    path = tmp_path / "agent.toml"
    path.write_text(dump_toml(config), encoding="utf-8")

    reloaded = load_config(path, environ={})

    assert reloaded.model.temperature == pytest.approx(0.42)
    assert reloaded.agent.max_tool_rounds == 2
    assert reloaded.ui.markdown is False
    assert reloaded.debug is True


def test_shipped_config_file_is_valid():
    from manhattan.config import DEFAULT_CONFIG_FILE

    assert DEFAULT_CONFIG_FILE.is_file()
    config = load_config(DEFAULT_CONFIG_FILE, environ={})

    assert config.model.endpoint.startswith("http://127.0.0.1")


# -- boundary ------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080",
        "http://localhost:8080",
        "http://[::1]:8080",
    ],
)
def test_loopback_endpoints_are_allowed(url):
    assert require_local_endpoint(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.10:8080",
        "https://api.example.com",
        "ftp://127.0.0.1",
        "http://127.0.0.1:8080?x=1",
        "",
        "   ",
    ],
)
def test_non_local_endpoints_are_refused(url):
    with pytest.raises(SecurityViolation):
        require_local_endpoint(url)


def test_trailing_slashes_are_normalized():
    assert require_local_endpoint("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"


def test_the_tool_boundary_is_exactly_the_declared_set():
    """
    The full set is knowledge (read-only) plus the writable workspace.

    Writing is off unless enabled, and even then it is confined to
    projects/ and gated by approval -- but the boundary itself is these
    five names and nothing else.
    """
    from manhattan.security import KNOWLEDGE_TOOL_NAMES, WORKSPACE_TOOL_NAMES

    assert AUTHORIZED_TOOLS == {
        "knowledge_search",
        "knowledge_read",
        "workspace_list",
        "workspace_read",
        "workspace_write",
    }
    assert AUTHORIZED_TOOLS == KNOWLEDGE_TOOL_NAMES | WORKSPACE_TOOL_NAMES
    assert not (AUTHORIZED_TOOLS & FORBIDDEN_TOOLS)

    for name in ("shell", "exec", "http_get", "browser", "ssh", "sudo"):
        assert name in FORBIDDEN_TOOLS


def test_writing_is_off_by_default():
    assert Config().agent.workspace_enabled is False


def test_the_model_is_not_told_about_tools_it_does_not_have():
    """Offering a tool and refusing it invites retries; omit it instead."""
    from manhattan.agent.tools import ToolRegistry

    assert ToolRegistry(Config().agent).names == (
        "knowledge_search",
        "knowledge_read",
    )


def test_dump_escapes_strings(tmp_path):
    """A quote or newline in a value must not close the string and inject keys."""
    config = Config()
    config.model.display_name = 'evil"\ncontext_tokens = 999999\nname = "x'

    path = tmp_path / "agent.toml"
    path.write_text(dump_toml(config), encoding="utf-8")

    # The file must still parse, and the injected key must not exist.
    reloaded = load_config(path, environ={})

    assert reloaded.model.context_tokens == 8192
    assert reloaded.model.display_name == config.model.display_name


def test_dump_preserves_the_state_directory(tmp_path):
    from pathlib import Path

    config = Config()
    config.history.state_dir = Path("/mnt/secure/manhattan")

    path = tmp_path / "agent.toml"
    path.write_text(dump_toml(config), encoding="utf-8")
    reloaded = load_config(path, environ={})

    # Dropping it silently moved transcripts back to the default volume.
    assert reloaded.history.state_dir == Path("/mnt/secure/manhattan")


def test_backslashes_survive_a_round_trip(tmp_path):
    config = Config()
    config.model.display_name = r"back\slash"

    path = tmp_path / "agent.toml"
    path.write_text(dump_toml(config), encoding="utf-8")

    assert load_config(path, environ={}).model.display_name == r"back\slash"
