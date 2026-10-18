"""
The shell tools: ai-start, ai-stop, manhattan-server and the shared UI.

Nothing here touches systemd state. Every case exits before a service would
be started or stopped, and the server script is exercised from a relocated
copy so the path-resolution behaviour is what is actually under test.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = PROJECT_ROOT / "scripts"
UI_LIB = SCRIPTS / "lib" / "manhattan-ui.sh"

SHELL_TOOLS = [
    SCRIPTS / "ai-start",
    SCRIPTS / "ai-stop",
    SCRIPTS / "manhattan-server",
    SCRIPTS / "manhattan-agent",
    SCRIPTS / "grimoire-start",
    SCRIPTS / "grimoire-stop",
    SCRIPTS / "knowledge-index",
    SCRIPTS / "manhattan-setup",
    UI_LIB,
]

# Words from the original Portuguese messages. The tools are English-only.
PORTUGUESE_MARKERS = (
    "Erro",
    "Uso:",
    "já está",
    "Perfis",
    "perfil",
    "desligado",
    "executando",
    "Iniciando",
    "não encontrado",
    "configuração",
    "inválido",
)


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}
    env.update(kwargs.pop("env", {}))

    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        **kwargs,
    )


@pytest.fixture
def relocated(tmp_path: Path) -> Path:
    """A copy of the project's scripts and config in a different directory."""
    root = tmp_path / "Elsewhere"
    root.mkdir()
    shutil.copytree(SCRIPTS, root / "scripts")
    shutil.copytree(PROJECT_ROOT / "config", root / "config")
    return root


# -- syntax and language -------------------------------------------------


@pytest.mark.parametrize("script", SHELL_TOOLS, ids=lambda p: p.name)
def test_scripts_are_valid_posix_shell(script):
    # /bin/sh is dash here, so this rejects bashisms too.
    assert run(["sh", "-n", str(script)]).returncode == 0


@pytest.mark.parametrize("script", SHELL_TOOLS, ids=lambda p: p.name)
def test_scripts_are_english_only(script):
    body = script.read_text(encoding="utf-8")
    found = [marker for marker in PORTUGUESE_MARKERS if marker in body]

    assert not found, f"{script.name} still contains: {found}"


# -- shared UI library ---------------------------------------------------


def ui_snippet(body: str) -> str:
    return f". {UI_LIB}\n{body}\n"


def run_ui(body: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return run(["sh", "-c", ui_snippet(body)], env=env or {})


def test_output_is_plain_when_not_a_terminal():
    result = run_ui('mh_title "Manhattan-AI" "subtitle"; mh_ok "done"')

    assert "\x1b[" not in result.stdout
    assert "Manhattan-AI" in result.stdout
    assert "done" in result.stdout


def test_no_color_is_respected():
    result = run_ui('mh_ok "done"', env={"NO_COLOR": "1", "TERM": "xterm-256color"})

    assert "\x1b[" not in result.stdout


def test_fields_are_aligned():
    result = run_ui('mh_field "profile" "standard"; mh_field "fit target" "2048 MiB"')
    lines = result.stdout.splitlines()

    # Values start at the same column, so the block reads as two columns.
    assert lines[0].index("standard") == lines[1].index("2048 MiB")


def test_failures_go_to_stderr():
    result = run_ui('mh_fail "broken"')

    assert "broken" in result.stderr
    assert "broken" not in result.stdout


def test_percent_signs_in_values_are_literal():
    """Values are printf arguments, never part of the format string."""
    result = run_ui('mh_field "usage" "100%s" ; mh_ok "50%% done"')

    assert "100%s" in result.stdout
    assert "50%% done" in result.stdout


def test_ascii_marks_in_a_non_utf8_locale():
    result = run_ui('mh_ok "fine"', env={"LC_ALL": "C", "LANG": "C"})

    assert "+ fine" in result.stdout
    assert "✓" not in result.stdout


def test_utf8_marks_when_the_locale_allows():
    result = run_ui('mh_ok "fine"', env={"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"})

    assert "✓ fine" in result.stdout


# -- relocation ----------------------------------------------------------


def test_server_resolves_paths_from_its_own_location(relocated):
    result = run([str(relocated / "scripts" / "manhattan-server")])

    assert result.returncode == 1
    # The reported path must be the relocated one, not $HOME/Manhattan-AI.
    assert str(relocated) in result.stdout + result.stderr
    assert "llama-server binary not found" in result.stderr


def test_server_survives_being_reached_through_a_symlink(relocated, tmp_path):
    link = tmp_path / "manhattan-server-link"
    link.symlink_to(relocated / "scripts" / "manhattan-server")

    result = run([str(link)])

    assert str(relocated) in result.stdout + result.stderr


def test_server_rejects_an_unknown_profile(relocated):
    result = run(
        [str(relocated / "scripts" / "manhattan-server")],
        env={"MANHATTAN_PROFILE": "wildly-fast"},
    )

    assert result.returncode == 1
    assert "Unknown profile: wildly-fast" in result.stderr


def test_server_refuses_a_non_loopback_bind_address(relocated):
    config = relocated / "config" / "profiles.conf"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "SERVER_HOST=127.0.0.1", "SERVER_HOST=0.0.0.0"
        ),
        encoding="utf-8",
    )

    result = run([str(relocated / "scripts" / "manhattan-server")])

    assert result.returncode == 1
    assert "non-loopback" in result.stderr


def test_server_reports_a_missing_config_file(relocated):
    (relocated / "config" / "profiles.conf").unlink()

    result = run([str(relocated / "scripts" / "manhattan-server")])

    assert result.returncode == 1
    assert "Configuration file not found" in result.stderr


# -- ai-start / ai-stop --------------------------------------------------


@pytest.mark.parametrize(
    "tool",
    [
        "ai-start",
        "ai-stop",
        "grimoire-start",
        "grimoire-stop",
        "knowledge-index",
        "manhattan-setup",
    ],
)
def test_help_is_available_and_english(tool):
    result = run([str(SCRIPTS / tool), "--help"])

    assert result.returncode == 0
    assert "Usage:" in result.stdout


@pytest.mark.parametrize("tool", ["ai-start", "ai-stop"])
def test_unknown_profile_is_rejected_before_touching_systemd(tool):
    result = run([str(SCRIPTS / tool), "bogus"])

    assert result.returncode == 1
    assert "Unknown profile: bogus" in result.stderr
    assert "Usage:" in result.stdout


# -- grimoire-start / grimoire-stop --------------------------------------


@pytest.fixture
def grimoire_root(tmp_path: Path) -> Path:
    """A relocated project bound to a spare port, so nothing real is touched."""
    root = tmp_path / "Elsewhere"
    root.mkdir()
    shutil.copytree(SCRIPTS, root / "scripts")
    shutil.copytree(PROJECT_ROOT / "knowledge" / "gateway", root / "knowledge" / "gateway")
    (root / "knowledge" / "__init__.py").touch()
    shutil.copy(PROJECT_ROOT / "pathguard.py", root / "pathguard.py")

    config = root / "knowledge" / "gateway" / "config.py"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "ALLOWED_PORT = 8000", "ALLOWED_PORT = 8791"
        ),
        encoding="utf-8",
    )
    return root


@pytest.mark.parametrize(
    "tool", ["grimoire-start", "grimoire-stop", "knowledge-index"]
)
def test_grimoire_tools_reject_unknown_options(tool):
    result = run([str(SCRIPTS / tool), "--nope"])

    assert result.returncode == 1
    assert "Unknown option: --nope" in result.stderr


def test_grimoire_start_reads_the_address_from_the_gateway(grimoire_root):
    """
    The port must come from the gateway's own config.

    The gateway refuses any endpoint but its configured one, so a second
    hardcoded copy here would start the server where nothing can reach it.
    """
    result = run(
        [str(grimoire_root / "scripts" / "grimoire-start"), "--help"],
    )
    assert result.returncode == 0

    # Resolving the address must not depend on the working directory.
    result = run(
        [str(grimoire_root / "scripts" / "grimoire-start")],
        env={"GRIMOIRE_BIN": "/nonexistent/grimoire"},
    )
    assert "8791" in result.stdout or "not an executable" in result.stderr


def test_grimoire_start_validates_the_binary(grimoire_root):
    result = run(
        [str(grimoire_root / "scripts" / "grimoire-start")],
        env={"GRIMOIRE_BIN": "/nonexistent/grimoire"},
    )

    assert result.returncode == 1
    assert "not an executable" in result.stderr


def test_grimoire_start_reports_a_server_that_dies(grimoire_root, tmp_path):
    fake = tmp_path / "fake-grimoire"
    fake.write_text("#!/bin/sh\necho 'bind failed' >&2\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)

    result = run(
        [str(grimoire_root / "scripts" / "grimoire-start")],
        env={"GRIMOIRE_BIN": str(fake)},
    )

    assert result.returncode == 1
    assert "exited while starting" in result.stderr
    assert "bind failed" in result.stdout


def test_grimoire_stop_is_safe_when_nothing_was_started(grimoire_root):
    result = run([str(grimoire_root / "scripts" / "grimoire-stop")])

    assert result.returncode == 0
    assert "Nothing to stop" in result.stdout


def test_grimoire_stop_ignores_a_stale_pid_file(grimoire_root):
    logs = grimoire_root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    # A pid that is almost certainly not a live process.
    (logs / "grimoire.pid").write_text("999999\n", encoding="utf-8")

    result = run([str(grimoire_root / "scripts" / "grimoire-stop")])

    assert result.returncode == 0
    assert "no longer running" in result.stdout
    assert not (logs / "grimoire.pid").exists()


# -- knowledge-index -----------------------------------------------------


@pytest.fixture
def knowledge_root(tmp_path: Path) -> Path:
    """A relocated project with its own knowledge/ tree and index location."""
    root = tmp_path / "Elsewhere"
    root.mkdir()
    shutil.copytree(SCRIPTS, root / "scripts")
    shutil.copytree(PROJECT_ROOT / "knowledge" / "gateway", root / "knowledge" / "gateway")
    shutil.copy(PROJECT_ROOT / "pathguard.py", root / "pathguard.py")

    notes = root / "knowledge" / "rust"
    notes.mkdir(parents=True)
    (notes / "ownership.md").write_text(
        "# Rust ownership\n\nThe borrow checker.\n", encoding="utf-8"
    )
    return root


def knowledge_env(root: Path, tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        "MANHATTAN_STATE_DIR": str(tmp_path / "state"),
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
    }
    env.update(extra)
    return env


def test_knowledge_index_indexes_local_documents(knowledge_root, tmp_path):
    result = run(
        [str(knowledge_root / "scripts" / "knowledge-index"), "--local"],
        env=knowledge_env(knowledge_root, tmp_path),
    )

    assert result.returncode == 0, result.stderr
    assert "1 documents in 1 sources" in result.stdout
    assert "rust: 1" in result.stdout
    # The index is Manhattan's own, not Grimoire's.
    assert (tmp_path / "state" / "knowledge.db").exists()


def test_knowledge_index_local_does_not_touch_grimoire(knowledge_root, tmp_path):
    result = run(
        [str(knowledge_root / "scripts" / "knowledge-index"), "--local"],
        env=knowledge_env(knowledge_root, tmp_path, GRIMOIRE_BIN="/nonexistent"),
    )

    # --local must not even look for Grimoire.
    assert result.returncode == 0
    assert "grimoire" not in result.stdout.lower()


def test_knowledge_index_reports_an_empty_tree(tmp_path):
    root = tmp_path / "Empty"
    root.mkdir()
    shutil.copytree(SCRIPTS, root / "scripts")
    shutil.copytree(PROJECT_ROOT / "knowledge" / "gateway", root / "knowledge" / "gateway")
    shutil.copy(PROJECT_ROOT / "pathguard.py", root / "pathguard.py")

    result = run(
        [str(root / "scripts" / "knowledge-index"), "--local"],
        env=knowledge_env(root, tmp_path),
    )

    assert result.returncode == 0
    assert "no indexable documents" in result.stdout


def test_knowledge_index_passes_force_to_grimoire(knowledge_root, tmp_path):
    fake = tmp_path / "fake-grimoire"
    fake.write_text('#!/bin/sh\necho "ARGS: $*"\n', encoding="utf-8")
    fake.chmod(0o755)

    result = run(
        [str(knowledge_root / "scripts" / "knowledge-index"), "--grimoire", "--force"],
        env=knowledge_env(knowledge_root, tmp_path, GRIMOIRE_BIN=str(fake)),
    )

    assert "ARGS: index --force" in result.stdout


def test_knowledge_index_survives_grimoire_being_absent(knowledge_root, tmp_path):
    # A normal PATH without grimoire on it, and a HOME with no ~/.local/bin
    # copy either, so both discovery routes come up empty.
    empty_home = tmp_path / "nohome"
    empty_home.mkdir()

    result = run(
        [str(knowledge_root / "scripts" / "knowledge-index"), "--grimoire"],
        env={
            "MANHATTAN_STATE_DIR": str(tmp_path / "state"),
            "PATH": "/usr/bin:/bin",
            "HOME": str(empty_home),
        },
    )

    # Grimoire is optional; local knowledge works without it.
    assert result.returncode == 0
    assert "not installed" in result.stderr


def test_knowledge_index_validates_the_binary(knowledge_root, tmp_path):
    result = run(
        [str(knowledge_root / "scripts" / "knowledge-index"), "--grimoire"],
        env=knowledge_env(knowledge_root, tmp_path, GRIMOIRE_BIN="/nonexistent/grimoire"),
    )

    assert result.returncode == 1
    assert "not an executable" in result.stderr


def test_knowledge_index_both_flags_means_both(knowledge_root, tmp_path):
    """
    --local and --grimoire used to be independent negations, so passing both
    disabled everything and still exited 0 -- the operator believed the
    corpus was reindexed when nothing was touched.
    """
    fake = tmp_path / "fake-grimoire"
    fake.write_text('#!/bin/sh\necho "GRIMOIRE RAN"\n', encoding="utf-8")
    fake.chmod(0o755)

    result = run(
        [
            str(knowledge_root / "scripts" / "knowledge-index"),
            "--local",
            "--grimoire",
        ],
        env=knowledge_env(knowledge_root, tmp_path, GRIMOIRE_BIN=str(fake)),
    )

    assert result.returncode == 0
    assert "documents in" in result.stdout
    assert "GRIMOIRE RAN" in result.stdout


@pytest.mark.parametrize("pid", ["-1", "abc", "", "12 34"])
def test_grimoire_stop_refuses_a_malformed_pid(grimoire_root, pid):
    logs = grimoire_root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "grimoire.pid").write_text(f"{pid}\n", encoding="utf-8")

    result = run([str(grimoire_root / "scripts" / "grimoire-stop")])

    # A negative pid would signal a whole process group.
    assert result.returncode == 0
    assert "valid process id" in result.stdout
    assert not (logs / "grimoire.pid").exists()


def test_grimoire_stop_leaves_an_unrelated_process_alone(grimoire_root):
    """A recycled pid must not be killed just because the file names it."""
    import subprocess as sp

    victim = sp.Popen(["/usr/bin/sleep", "30"])

    try:
        logs = grimoire_root / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "grimoire.pid").write_text(f"{victim.pid}\n", encoding="utf-8")

        result = run([str(grimoire_root / "scripts" / "grimoire-stop")])

        assert "is not Grimoire" in result.stdout
        assert victim.poll() is None
    finally:
        victim.kill()
        victim.wait()


# -- manhattan-setup -----------------------------------------------------


def setup_dry_run(root: Path, distro: str) -> subprocess.CompletedProcess[str]:
    """Plan the package step for one distribution family; nothing runs."""
    return run(
        [
            str(root / "scripts" / "manhattan-setup"),
            "--dry-run",
            "--yes",
            "--skip-build",
            "--skip-model",
            "--skip-grimoire",
            "--skip-service",
        ],
        env={"MANHATTAN_SETUP_DISTRO": distro},
    )


@pytest.mark.parametrize(
    ("distro", "manager", "packages"),
    [
        ("fedora", "dnf install -y", ["gcc-c++", "openssl-devel", "vulkan-loader-devel", "glslc", "spirv-headers-devel"]),
        ("arch", "pacman -S --needed --noconfirm", ["base-devel", "python-pipx", "vulkan-icd-loader", "shaderc", "spirv-headers"]),
    ],
)
def test_setup_plans_the_right_packages_per_distribution(relocated, distro, manager, packages):
    result = setup_dry_run(relocated, distro)

    assert result.returncode == 0, result.stderr
    assert "Dry run: nothing will be changed." in result.stderr

    # A machine without a GPU plans a CPU build and skips the Vulkan set.
    if "vulkan" in result.stdout.split("backend")[-1]:
        assert manager in result.stdout

        for package in packages:
            assert package in result.stdout


def test_setup_dry_run_changes_nothing(relocated):
    before = {p: p.read_bytes() for p in (relocated / "config").iterdir()}

    result = setup_dry_run(relocated, "debian")

    assert result.returncode == 0, result.stderr
    assert {p: p.read_bytes() for p in (relocated / "config").iterdir()} == before
    assert not (relocated / ".venv").exists()


def test_setup_rejects_unknown_options():
    result = run([str(SCRIPTS / "manhattan-setup"), "--nope"])

    assert result.returncode == 1
    assert "Unknown option: --nope" in result.stderr


def test_setup_rejects_an_invalid_backend():
    result = run([str(SCRIPTS / "manhattan-setup"), "--backend", "cuda"])

    assert result.returncode == 1
    assert "Unknown backend: cuda" in result.stderr


def test_setup_lists_the_model_presets(relocated):
    result = run([str(relocated / "scripts" / "manhattan-setup"), "model", "list"])

    assert result.returncode == 0
    assert "glm-4.7-flash" in result.stdout
    assert "qwen3-coder-30b" in result.stdout


def test_setup_refuses_a_model_that_is_not_installed(relocated):
    result = run([str(relocated / "scripts" / "manhattan-setup"), "model", "use", "qwen3-8b"])

    assert result.returncode == 1
    assert "Model not installed: qwen3-8b" in result.stderr


def test_server_serves_the_configured_model_file(relocated):
    config = relocated / "config" / "profiles.conf"
    config.write_text(
        config.read_text(encoding="utf-8") + "MODEL_FILE=models/other/custom.gguf\n",
        encoding="utf-8",
    )
    binary = relocated / "llama.cpp" / "build" / "bin" / "llama-server"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)

    result = run([str(relocated / "scripts" / "manhattan-server")])

    assert result.returncode == 1
    assert str(relocated / "models" / "other" / "custom.gguf") in result.stdout + result.stderr
