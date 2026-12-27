"""Manhattan configuration.

Precedence, lowest to highest: dataclass defaults, TOML file, environment,
``/config set``. No setting can grant the agent a capability, and the model
endpoint stays within the loopback constraint of :mod:`manhattan.security`.
"""

from __future__ import annotations

from os import environ as os_environ
from tomllib import loads, TOMLDecodeError
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from knowledge.gateway.config import DEFAULT_LIMIT, MAX_LIMIT, MAX_TOOL_READ_CHARS, MIN_TOOL_READ_CHARS
from pathguard import STATE_DIR

from .security import require_local_endpoint

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG_FILE = PROJECT_ROOT / "config" / "agent.toml"
USER_CONFIG_FILE = Path.home() / ".config" / "manhattan" / "agent.toml"





class ConfigError(ValueError):
    """Raised for invalid configuration input."""





def _server_endpoint() -> str:
    """Where manhattan-server listens: SERVER_HOST and SERVER_PORT from config/profiles.conf.

    The server's own settings are the one place to change its address; the
    loopback check still applies when the configuration is loaded.
    """
    settings = {"SERVER_HOST": "127.0.0.1", "SERVER_PORT": "8080"}

    try:
        lines = (PROJECT_ROOT / "config" / "profiles.conf").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []

    for line in lines:
        key, separator, value = line.partition("=")

        if separator and key.strip() in settings:
            settings[key.strip()] = value.strip().strip("\"'")

    host = settings["SERVER_HOST"]
    host = f"[{host}]" if ":" in host else host

    return f"http://{host}:{settings['SERVER_PORT']}"





@dataclass
class ModelConfig:
    endpoint: str = field(default_factory=_server_endpoint)
    name: str = "local"
    # Shown only while the server is offline; manhattan-setup writes the real name.
    display_name: str = "local model"
    # Stands in until llama-server reports its own window, and while it is unreachable.
    context_tokens: int = 8192
    max_output_tokens: int = 2048
    temperature: float = 0.2
    top_p: float = 0.95
    # Generation can run for minutes on CPU inference.
    request_timeout: float = 600.0
    connect_timeout: float = 5.0
    # Tokenizer-dependent: GLM-class models average 3.6-4.0 on mixed text.
    chars_per_token: float = 3.8
    tool_call_marker: str = "<tool_call>"

    @property
    def chat_url(self) -> str:
        return f"{self.endpoint}/v1/chat/completions"

    @property
    def props_url(self) -> str:
        return f"{self.endpoint}/props"





@dataclass
class AgentConfig:
    max_tool_rounds: int = 4
    # Safe for any model; config/agent.toml tunes them for the installed one.
    # Each result is also capped by the room left in the window, and the
    # gateway enforces its own, security-relevant bounds.
    tool_result_max_chars: int = 8_000
    search_limit: int = DEFAULT_LIMIT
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
    diff_preview_lines: int = 40
    theme: dict[str, str] = field(default_factory=dict)
    prompt_style: dict[str, str] = field(default_factory=dict)





@dataclass
class HardwareConfig:
    """GPU, VRAM, RAM and CPU bars under the prompt and the working indicator."""

    enabled: bool = False
    interval: float = 2.0
    # Use a sensor's own critical limit when the driver publishes one; the
    # levels below apply otherwise.
    auto_levels: bool = True
    gpu_warn: float = 85.0
    gpu_hot: float = 95.0
    cpu_warn: float = 80.0
    cpu_hot: float = 90.0
    usage_warn: int = 75
    usage_hot: int = 90





@dataclass
class HistoryConfig:
    """Persistence settings. Both default to off: prompts and transcripts stay in memory."""

    persist_input: bool = False
    persist_session: bool = False
    state_dir: Path = STATE_DIR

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
    hardware_monitoring: HardwareConfig = field(default_factory=HardwareConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    debug: bool = False
    source_files: tuple[Path, ...] = ()





# ----------------------------------------------------------------------
# Runtime-settable keys
#
# Only keys that are safe to change mid-session.
# ----------------------------------------------------------------------





def _as_bool(raw: str) -> bool:
    value = raw.strip().lower()

    if value in {"1", "true", "yes", "on"}:
        return True

    if value in {"0", "false", "no", "off"}:
        return False

    raise ConfigError(f"Expected a boolean, got {raw!r}.")



def _bounded(kind: type[int] | type[float], low: float, high: float) -> Callable[[str], Any]:
    """Parse ``kind`` and refuse values outside ``[low, high]``."""

    def parse(raw: str) -> Any:
        try:
            value = kind(raw)
        except ValueError as exc:
            raise ConfigError(f"Expected {'an integer' if kind is int else 'a number'}, got {raw!r}.") from exc

        if not low <= value <= high:
            raise ConfigError(f"Value must be between {low} and {high}.")

        return value

    return parse



def _text(raw: str) -> str:
    value = raw.strip()

    if not value:
        raise ConfigError("Expected a non-empty string.")

    return value





@dataclass(frozen=True)
class Setting:
    """A runtime-settable key: ``section.attribute``, or a bare top-level name."""

    key: str
    parse: Callable[[str], Any]
    description: str

    def target(self, config: Config) -> Any:
        section = self.key.rpartition(".")[0]
        return getattr(config, section) if section else config

    @property
    def attribute(self) -> str:
        return self.key.rpartition(".")[2]





SETTINGS: tuple[Setting, ...] = (
    Setting("model.temperature", _bounded(float, 0.0, 2.0), "Sampling temperature."),
    Setting("model.top_p", _bounded(float, 0.0, 1.0), "Nucleus sampling cutoff."),
    Setting("model.max_output_tokens", _bounded(int, 64, 32_768), "Maximum tokens generated per model call."),
    Setting("model.chars_per_token", _bounded(float, 1.0, 10.0), "Characters per token for context estimates (tokenizer-dependent)."),
    Setting("model.tool_call_marker", _text, "Text that opens a tool call in this model's output."),
    Setting("model.context_tokens", _bounded(int, 512, 1_048_576), "Context window assumed while llama-server does not report one."),
    Setting("agent.max_tool_rounds", _bounded(int, 0, 50), "Maximum tool rounds per turn."),
    Setting("agent.search_limit", _bounded(int, 1, MAX_LIMIT), "Default knowledge_search result limit."),
    Setting("agent.read_chars", _bounded(int, MIN_TOOL_READ_CHARS, MAX_TOOL_READ_CHARS), "Default knowledge_read size."),
    Setting("ui.markdown", _as_bool, "Render assistant Markdown."),
    Setting("ui.color", _as_bool, "Use colour in the terminal."),
    Setting("ui.spinner", _as_bool, "Show the working indicator."),
    Setting("ui.context_meter", _as_bool, "Show context usage next to the prompt."),
    Setting("ui.tool_details", _as_bool, "Show tool arguments and result summaries."),
    Setting("ui.diff_preview_lines", _bounded(int, 5, 10_000), "Diff lines shown before a write approval."),
    Setting("hardware_monitoring.enabled", _as_bool, "Show GPU, VRAM, RAM and CPU temperature bars."),
    Setting("hardware_monitoring.interval", _bounded(float, 0.5, 30.0), "Seconds between hardware readings."),
    Setting("hardware_monitoring.auto_levels", _as_bool, "Derive temperature levels from each sensor's critical limit."),
    Setting("hardware_monitoring.gpu_warn", _bounded(float, 20.0, 150.0), "GPU temperature shown as a warning, in °C."),
    Setting("hardware_monitoring.gpu_hot", _bounded(float, 20.0, 150.0), "GPU temperature shown as critical, in °C."),
    Setting("hardware_monitoring.cpu_warn", _bounded(float, 20.0, 150.0), "CPU temperature shown as a warning, in °C."),
    Setting("hardware_monitoring.cpu_hot", _bounded(float, 20.0, 150.0), "CPU temperature shown as critical, in °C."),
    Setting("hardware_monitoring.usage_warn", _bounded(int, 1, 100), "Load, VRAM and RAM percent shown as a warning."),
    Setting("hardware_monitoring.usage_hot", _bounded(int, 1, 100), "Load, VRAM and RAM percent shown as critical."),
    Setting("history.persist_input", _as_bool, "Persist prompt history to disk (local only)."),
    Setting("history.persist_session", _as_bool, "Persist conversation transcripts to disk (local only)."),
    Setting("debug", _as_bool, "Developer/debug output."),
)

SETTINGS_BY_KEY: dict[str, Setting] = {setting.key: setting for setting in SETTINGS}

#: Validated at load time and fixed for the life of the process: neither
#: /config set nor /reset may change them.
FROZEN_KEYS: frozenset[str] = frozenset({"model.endpoint", "model.name", "history.state_dir"})



def config_sections(config: Config) -> dict[str, Any]:
    """The TOML tables by name: every dataclass-valued field of :class:`Config`."""
    return {item.name: getattr(config, item.name) for item in fields(config) if is_dataclass(getattr(config, item.name))}



def get_setting(config: Config, key: str) -> Any:
    setting = SETTINGS_BY_KEY.get(key)

    if setting is None:
        raise ConfigError(f"Unknown setting: {key}")

    return getattr(setting.target(config), setting.attribute)



def apply_setting(config: Config, key: str, raw_value: str) -> Any:
    """Parse and apply one runtime setting; returns the applied value."""
    if key in FROZEN_KEYS:
        raise ConfigError(f"{key} is fixed for the lifetime of the process and cannot be changed from the CLI.")

    setting = SETTINGS_BY_KEY.get(key)

    if setting is None:
        raise ConfigError(f"Unknown setting: {key}")

    value = setting.parse(raw_value)
    setattr(setting.target(config), setting.attribute, value)

    return value



# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------



def _coerce(section: Any, key: str, value: Any) -> Any:
    """Check a TOML value against the field's declared type (a string, under postponed annotations)."""
    declared = {item.name: item.type for item in fields(section)}[key]

    if declared == "dict[str, str]":
        if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
            raise ConfigError(f"{key} must be a table of strings.")

        return dict(value)

    expected = {"int": (int, "an integer"), "float": ((int, float), "a number"), "bool": (bool, "a boolean"), "str": (str, "a string")}.get(declared)

    if expected is None:
        return value

    types, label = expected

    # bool subclasses int: true must not pass for a number.
    if not isinstance(value, types) or (isinstance(value, bool) and declared != "bool"):
        raise ConfigError(f"{key} must be {label}.")

    return float(value) if declared == "float" else value



def _apply_table(section: Any, table: dict[str, Any], prefix: str) -> None:
    known = {f.name for f in fields(section)}

    for key, value in table.items():
        # Written by /config save in older versions; ignored so those files still load.
        if f"{prefix}{key}" in {"history.max_input_entries"}:
            continue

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

    sections = config_sections(config)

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
    # The same variable places the workspace backups and the knowledge index.
    ("MANHATTAN_STATE_DIR", "history.state_dir"),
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

        if key == "history.state_dir":
            # Empty means unset; Path("") would be the current directory.
            if raw.strip():
                config.history.state_dir = Path(raw).expanduser()

            continue

        apply_setting(config, key, raw)



def load_files(paths: Iterable[Path]) -> Config:
    """What the given files produce on their own, before the environment is applied."""
    config = Config()
    config.source_files = tuple(paths)

    for path in config.source_files:
        _load_file(config, path)

    return config



def load_config(path: Path | None = None, *, environ: dict[str, str] | None = None) -> Config:
    """Build the effective configuration. ``path`` overrides file discovery."""
    environ = dict(os_environ if environ is None else environ)

    if path is not None:
        candidates = [path]
    elif "MANHATTAN_CONFIG" in environ:
        candidates = [Path(environ["MANHATTAN_CONFIG"]).expanduser()]
    else:
        candidates = [DEFAULT_CONFIG_FILE, USER_CONFIG_FILE]

    config = load_files(candidate for candidate in candidates if candidate.is_file())
    _apply_env(config, environ)
    config.model.endpoint = require_local_endpoint(config.model.endpoint)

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



def dump_toml(config: Config, baseline: Config | None = None) -> str:
    """Serialize the configuration to TOML; with ``baseline``, only what differs from it.

    /config save passes the shipped config/agent.toml as the baseline, so the
    user file holds the operator's own changes and never pins what
    manhattan-setup writes there when the model changes.
    """
    lines: list[str] = [
        "# Manhattan agent configuration.",
        "# Written by /config save. Local-only settings; the model endpoint",
        "# must remain a loopback address.",
        "",
    ]

    def changed(section: str | None, key: str, value: Any) -> bool:
        if baseline is None:
            return True

        target = getattr(baseline, section) if section else baseline
        return getattr(target, key) != value

    if changed(None, "debug", config.debug):
        lines += [f"debug = {_toml_value(config.debug)}", ""]

    # workspace_enabled grants a capability, so a save never carries it; the
    # style tables are written as sub-tables below. state_dir is fixed at
    # runtime but kept, so a save does not move transcripts.
    skipped = {"workspace_enabled", "theme", "prompt_style"}

    for name, section in config_sections(config).items():
        values = [f"{item.name} = {_toml_value(getattr(section, item.name))}" for item in fields(section) if item.name not in skipped and changed(name, item.name, getattr(section, item.name))]

        if values:
            lines += [f"[{name}]", *values, ""]

    for name in ("theme", "prompt_style"):
        table = getattr(config.ui, name)

        if table and changed("ui", name, table):
            lines += [f"[ui.{name}]", *(f"{_toml_value(key)} = {_toml_value(value)}" for key, value in table.items()), ""]

    return "\n".join(lines)
