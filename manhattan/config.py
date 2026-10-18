"""Manhattan configuration.

Precedence, lowest to highest: dataclass defaults, TOML file, environment,
``/config set``. No setting can grant the agent a capability, and the model
endpoint stays within the loopback constraint of :mod:`manhattan.security`.
"""

from __future__ import annotations

from os import environ as os_environ
from tomllib import loads, TOMLDecodeError
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

from .security import require_local_endpoint

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG_FILE = PROJECT_ROOT / "config" / "agent.toml"
USER_CONFIG_FILE = Path.home() / ".config" / "manhattan" / "agent.toml"
STATE_DIR = Path.home() / ".local" / "state" / "manhattan"





class ConfigError(ValueError):
    """Raised for invalid configuration input."""





@dataclass
class ModelConfig:
    endpoint: str = "http://127.0.0.1:8080"
    name: str = "local"
    display_name: str = "GLM-4.7-Flash-Q4_K"
    context_tokens: int = 8192
    max_output_tokens: int = 2048
    temperature: float = 0.2
    top_p: float = 0.95
    # Generation can run for minutes on CPU inference.
    request_timeout: float = 600.0
    connect_timeout: float = 5.0

    @property
    def chat_url(self) -> str:
        return f"{self.endpoint}/v1/chat/completions"

    @property
    def props_url(self) -> str:
        return f"{self.endpoint}/props"





@dataclass
class AgentConfig:
    max_tool_rounds: int = 4
    # Budget ceilings for an 8192-token window; config/agent.toml sets the real
    # values. The gateway enforces its own, security-relevant bounds.
    tool_result_max_chars: int = 8_000
    search_limit: int = 5
    read_chars: int = 6_000
    context_warn_ratio: float = 0.85

    # Off by default. When on, writes are confined to projects/ and approved
    # diff by diff.
    workspace_enabled: bool = False

@dataclass
class UIConfig:
    """Presentation only. Nothing here affects the boundary."""

    markdown: bool = True
    color: bool = True
    spinner: bool = True
    context_meter: bool = True
    tool_details: bool = True
    stream_tail_lines: int = 8





@dataclass
class HistoryConfig:
    """Persistence settings. Both default to off: prompts and transcripts stay in memory."""

    persist_input: bool = False
    persist_session: bool = False
    max_input_entries: int = 1000
    state_dir: Path = field(default_factory=lambda: STATE_DIR)

    @property
    def input_history_file(self) -> Path:
        return self.state_dir / "input-history"

    @property
    def session_dir(self) -> Path:
        return self.state_dir / "sessions"





@dataclass
class Config:
    model: ModelConfig = field(default_factory=ModelConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    debug: bool = False
    source_files: tuple[Path, ...] = ()





# ----------------------------------------------------------------------
# Runtime-settable keys
#
# Only keys that are safe to change mid-session. The endpoint is absent: it is
# validated at load time and fixed for the life of the process.
# ----------------------------------------------------------------------





def _as_bool(raw: str) -> bool:
    value = raw.strip().lower()

    if value in {"1", "true", "yes", "on"}:
        return True

    if value in {"0", "false", "no", "off"}:
        return False

    raise ConfigError(f"Expected a boolean, got {raw!r}.")



def _bounded_int(low: int, high: int) -> Callable[[str], int]:
    def parse(raw: str) -> int:
        try:
            value = int(raw)
        except ValueError as exc:
            raise ConfigError(f"Expected an integer, got {raw!r}.") from exc

        if not low <= value <= high:
            raise ConfigError(f"Value must be between {low} and {high}.")

        return value

    return parse



def _bounded_float(low: float, high: float) -> Callable[[str], float]:
    def parse(raw: str) -> float:
        try:
            value = float(raw)
        except ValueError as exc:
            raise ConfigError(f"Expected a number, got {raw!r}.") from exc

        if not low <= value <= high:
            raise ConfigError(f"Value must be between {low} and {high}.")

        return value

    return parse





@dataclass(frozen=True)
class Setting:
    key: str
    section: str | None
    attribute: str
    parse: Callable[[str], Any]
    description: str





SETTINGS: tuple[Setting, ...] = (
    Setting("model.temperature", "model", "temperature", _bounded_float(0.0, 2.0), "Sampling temperature."),
    Setting("model.top_p", "model", "top_p", _bounded_float(0.0, 1.0), "Nucleus sampling cutoff."),
    Setting("model.max_output_tokens", "model", "max_output_tokens", _bounded_int(64, 32_768), "Maximum tokens generated per model call."),
    Setting("model.context_tokens", "model", "context_tokens", _bounded_int(512, 1_048_576), "Context window used for accounting (must match llama-server)."),
    Setting("agent.max_tool_rounds", "agent", "max_tool_rounds", _bounded_int(0, 12), "Maximum tool rounds per turn."),
    Setting("agent.search_limit", "agent", "search_limit", _bounded_int(1, 8), "Default knowledge_search result limit."),
    Setting("agent.read_chars", "agent", "read_chars", _bounded_int(1_000, 16_000), "Default knowledge_read size."),
    Setting("ui.markdown", "ui", "markdown", _as_bool, "Render assistant Markdown."),
    Setting("ui.color", "ui", "color", _as_bool, "Use colour in the terminal."),
    Setting("ui.spinner", "ui", "spinner", _as_bool, "Show the working indicator."),
    Setting("ui.context_meter", "ui", "context_meter", _as_bool, "Show context usage next to the prompt."),
    Setting("ui.tool_details", "ui", "tool_details", _as_bool, "Show tool arguments and result summaries."),
    Setting("history.persist_input", "history", "persist_input", _as_bool, "Persist prompt history to disk (local only)."),
    Setting("history.persist_session", "history", "persist_session", _as_bool, "Persist conversation transcripts to disk (local only)."),
    Setting("debug", None, "debug", _as_bool, "Developer/debug output."),
)

SETTINGS_BY_KEY: dict[str, Setting] = {setting.key: setting for setting in SETTINGS}

FROZEN_KEYS: frozenset[str] = frozenset({"model.endpoint", "model.name", "history.state_dir"})



def get_setting(config: Config, key: str) -> Any:
    setting = SETTINGS_BY_KEY.get(key)

    if setting is None:
        raise ConfigError(f"Unknown setting: {key}")

    target = config if setting.section is None else getattr(config, setting.section)
    return getattr(target, setting.attribute)



def apply_setting(config: Config, key: str, raw_value: str) -> Any:
    """Parse and apply one runtime setting; returns the applied value."""
    if key in FROZEN_KEYS:
        raise ConfigError(f"{key} is fixed for the lifetime of the process and cannot be changed from the CLI.")

    setting = SETTINGS_BY_KEY.get(key)

    if setting is None:
        raise ConfigError(f"Unknown setting: {key}")

    value = setting.parse(raw_value)
    target = config if setting.section is None else getattr(config, setting.section)
    setattr(target, setting.attribute, value)

    return value



# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------



def _coerce(section: Any, key: str, value: Any) -> Any:
    field_types = {f.name: f.type for f in fields(section)}
    declared = field_types.get(key)

    if declared in {"int", int}:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{key} must be an integer.")
        return value

    if declared in {"float", float}:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{key} must be a number.")
        return float(value)

    if declared in {"bool", bool}:
        if not isinstance(value, bool):
            raise ConfigError(f"{key} must be a boolean.")
        return value

    if declared in {"str", str}:
        if not isinstance(value, str):
            raise ConfigError(f"{key} must be a string.")
        return value

    return value



def _apply_table(section: Any, table: dict[str, Any], prefix: str) -> None:
    known = {f.name for f in fields(section)}

    for key, value in table.items():
        if key not in known:
            raise ConfigError(f"Unknown configuration key: {prefix}{key}")

        if key == "state_dir":
            setattr(section, key, Path(str(value)).expanduser())
            continue

        value = _coerce(section, key, value)
        setting = SETTINGS_BY_KEY.get(f"{prefix}{key}")

        # The bounds /config set and the environment enforce.
        if setting is not None:
            try:
                value = setting.parse(str(value))
            except ConfigError as exc:
                raise ConfigError(f"{prefix}{key}: {exc}") from exc

        setattr(section, key, value)



def _load_file(config: Config, path: Path) -> None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Unable to read {path}: {exc}") from exc

    try:
        data = loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, TOMLDecodeError) as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc

    sections = {"model": config.model, "agent": config.agent, "ui": config.ui, "history": config.history}

    for key, value in data.items():
        if key in sections:
            if not isinstance(value, dict):
                raise ConfigError(f"[{key}] must be a table.")
            _apply_table(sections[key], value, f"{key}.")
        elif key == "debug":
            if not isinstance(value, bool):
                raise ConfigError("debug must be a boolean.")
            config.debug = value
        else:
            raise ConfigError(f"Unknown configuration section: {key}")



_ENV_MAP: tuple[tuple[str, str], ...] = (
    ("MANHATTAN_ENDPOINT", "model.endpoint"),
    ("MANHATTAN_MODEL", "model.name"),
    ("MANHATTAN_CONTEXT_TOKENS", "model.context_tokens"),
    ("MANHATTAN_TEMPERATURE", "model.temperature"),
    ("MANHATTAN_MAX_TOOL_ROUNDS", "agent.max_tool_rounds"),
    ("MANHATTAN_DEBUG", "debug"),
    ("MANHATTAN_COLOR", "ui.color"),
)



def _apply_env(config: Config, environ: dict[str, str]) -> None:
    for variable, key in _ENV_MAP:
        if variable not in environ:
            continue

        raw = environ[variable]

        if key == "model.endpoint":
            config.model.endpoint = raw.strip().rstrip("/")
            continue

        if key == "model.name":
            config.model.name = raw.strip()
            continue

        apply_setting(config, key, raw)



def load_config(path: Path | None = None, *, environ: dict[str, str] | None = None) -> Config:
    """Build the effective configuration. ``path`` overrides file discovery."""
    environ = dict(os_environ if environ is None else environ)
    config = Config()

    if path is not None:
        candidates = [path]
    elif "MANHATTAN_CONFIG" in environ:
        candidates = [Path(environ["MANHATTAN_CONFIG"]).expanduser()]
    else:
        candidates = [DEFAULT_CONFIG_FILE, USER_CONFIG_FILE]

    loaded: list[Path] = []

    for candidate in candidates:
        if candidate.is_file():
            _load_file(config, candidate)
            loaded.append(candidate)

    _apply_env(config, environ)

    config.model.endpoint = require_local_endpoint(config.model.endpoint)
    config.source_files = tuple(loaded)

    return config



def _toml_value(value: Any) -> str:
    """Render a scalar as TOML, escaping strings so a value cannot inject keys."""
    if isinstance(value, bool):
        return "true" if value else "false"

    if isinstance(value, (int, float)):
        return str(value)

    text = str(value)
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")

    return f'"{escaped}"'



def dump_toml(config: Config) -> str:
    """Serialize the runtime-settable keys, and only those, back to TOML."""
    lines: list[str] = [
        "# Manhattan-AI agent configuration.",
        "# Written by /config save. Local-only settings; the model endpoint",
        "# must remain a loopback address.",
        "",
        f"debug = {'true' if config.debug else 'false'}",
        "",
    ]

    sections: tuple[tuple[str, Any, tuple[str, ...]], ...] = (
        (
            "model",
            config.model,
            ("endpoint", "name", "display_name", "context_tokens", "max_output_tokens", "temperature", "top_p", "request_timeout", "connect_timeout"),
        ),
        ("agent", config.agent, ("max_tool_rounds", "tool_result_max_chars", "search_limit", "read_chars", "context_warn_ratio")),
        ("ui", config.ui, ("markdown", "color", "spinner", "context_meter", "tool_details", "stream_tail_lines")),
        (
            "history",
            config.history,
            (
                "persist_input",
                "persist_session",
                "max_input_entries",
                # Fixed at runtime, but kept so a save does not move transcripts.
                "state_dir",
            ),
        ),
    )

    for name, section, keys in sections:
        lines.append(f"[{name}]")

        for key in keys:
            value = getattr(section, key)

            lines.append(f"{key} = {_toml_value(value)}")

        lines.append("")

    return "\n".join(lines)
