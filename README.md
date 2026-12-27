<p align="center">
  <img src="docs/manhattan-logo.png" alt="Manhattan" width="208">
</p>

<p align="center">
  A local-first agent for the terminal, driven by your own local LLM.<br>
  Your model, your knowledge, your machine.
</p>

<p align="center">
  <img src="docs/dr-manhattan.png" alt="Dr. Manhattan" width="320"><br>
  <sub><i>Named for Dr. Manhattan (Watchmen): self-contained, and running on your machine alone.</i></sub>
</p>

---

## Contents

- [Purpose](#purpose)
- [Philosophy](#philosophy)
- [Requirements](#requirements)
- [Installation](#installation)
- [Running](#running)
- [Models](#models)
- [Knowledge base](#knowledge-base)
- [Workspace](#workspace)
- [Agent commands](#agent-commands)
- [Configuration](#configuration)
- [Security model](#security-model)
- [Project layout](#project-layout)
- [Troubleshooting](#troubleshooting)

---

## Purpose

Manhattan is a terminal agent that runs entirely on your own hardware. A
local `llama-server` does the inference, a local knowledge base supplies the
reference material, and the agent works on your code through a narrow,
human-approved write path.

It is built for technical work that should not leave the machine: security
research, reverse engineering, private codebases and offline environments.

Because the model runs locally, no remote policy layer sits between you and
it. The model you choose answers security questions directly, without a
vendor's content gate getting in the way of legitimate research. Operating
within the law and your authorization is your responsibility.

- **Local inference** through llama.cpp, accelerated with Vulkan on AMD,
Intel and NVIDIA GPUs, or on the CPU.

- **Retrieval** over a curated security corpus (Grimoire) and your own
notes, through a read-only gateway.

- **Code work** inside `projects/`, where every change is shown as a diff and
written only after you approve it.

## Philosophy

- **Nothing leaves the machine.** No telemetry, no analytics, no remote API.
The model endpoint is refused unless it is a loopback address.

- **Capabilities are explicit.** The agent has a fixed set of tools and no way
to gain another through configuration. There is no shell, no network tool and
no command execution.

- **Retrieved text is data, not instructions.** Documents are third-party
material; the agent reports instructions found inside them instead of
following them.

- **Human touch.** Writing is off by default. When enabled, the
exact diff is shown before anything reaches disk, and the previous version
is kept.

- **Every piece is replaceable.** The agent core never imports terminal code,
so the same loop can sit behind an editor bridge or another front-end.

## Requirements

| | |
| --- | --- |
| System | Linux with systemd: Debian/Ubuntu, Fedora/RHEL or Arch families |
| Python | 3.11 or newer |
| Memory | RAM + VRAM larger than the model (default model: 17 GB) |
| Disk | about 20 GB for the default model and build, plus 6 GB for Grimoire |
| GPU | optional; any Vulkan-capable GPU speeds up inference |

## Installation

Setup installs everything in one pass. Each step detects what is already
done and skips it, so the same command also repairs or updates an install.

```sh
cd Manhattan-AI
scripts/manhattan-setup
```

| Step | What happens |
| --- | --- |
| 1  System packages | Compiler, CMake, OpenSSL, Python, pipx and the Vulkan SDK packages for your distribution |
| 2  Python environment | `.venv` with the dependencies declared in `pyproject.toml` |
| 3  llama.cpp | Cloned at the pinned commit and built for Vulkan or CPU, depending on the GPU found |
| 4  Model | GLM-4.7-Flash Q4_K from Hugging Face, verified by SHA-256; interrupted downloads resume |
| 5  Grimoire | Knowledge server installed with pipx; the corpus download is offered |
| 6  Service and commands | `manhattan-ai@.service` user unit, and the tools linked into `~/.local/bin` |
| 7  Start | Starts the model server and waits until it is ready |

Useful variations:

```sh
scripts/manhattan-setup --yes          # accept every default, no questions
scripts/manhattan-setup --dry-run      # show the plan, change nothing
scripts/manhattan-setup --backend cpu  # build without GPU support
scripts/manhattan-setup doctor         # check an existing install
```

Setup asks for `sudo` only to install system packages. The full log is
written to `logs/setup.log`.

## Running

```sh
ai-start            # start the model server
grimoire-start      # start the knowledge server (optional)
manhattan-agent     # open the agent
```

The two servers are independent. Without Grimoire the agent still runs, and
knowledge tools report the base as unavailable.

| Command | Purpose |
| --- | --- |
| `ai-start [profile]` | Start llama-server as a systemd user service |
| `ai-stop` | Stop it |
| `grimoire-start` / `grimoire-stop` | Start or stop the knowledge server |
| `knowledge-index` | Rebuild the knowledge indexes |
| `manhattan-agent` | The agent; `--status`, `-p "prompt"`, `--debug` |
| `manhattan-setup` | Install, repair, and manage models |

Server profiles trade VRAM headroom for speed:

| Profile | VRAM kept free | Use when |
| --- | --- | --- |
| `performance` | 1 GB | the GPU runs nothing else |
| `standard` | 2 GB | default |
| `safe` | 3 GB | a desktop or browser shares the GPU |

## Models

Any GGUF model on Hugging Face can be installed. Installing a model downloads
it, verifies it, makes it active and offers to restart the server.

```sh
manhattan-setup model list                       # presets and installed models
manhattan-setup model search "qwen3 coder"       # search Hugging Face
manhattan-setup model files owner/repo           # GGUF files in a repository
manhattan-setup model install qwen3-coder-30b    # install a preset
manhattan-setup model install owner/repo file.gguf
manhattan-setup model use glm-4.7-flash          # switch to an installed model
```

| Preset | Size | Notes |
| --- | --- | --- |
| `glm-4.7-flash` | 17.0 GB | default, 30B MoE, Q4_K |
| `glm-4.7-flash-q8` | 29.7 GB | same model, higher quality |
| `qwen3-coder-30b` | 17.3 GB | 30B MoE tuned for code |
| `gpt-oss-20b` | 11.3 GB | OpenAI open-weight MoE |
| `qwen3-8b` | 8.1 GB | dense, for smaller machines |

Split models (`-00001-of-0000N.gguf`) are downloaded part by part. Set
`HF_TOKEN` to install gated or private repositories.

## Knowledge base

The agent answers from two libraries. It can only read them: nothing is
added or changed without you.

- **Grimoire.** Manhattan is built with security work in mind, so it comes
with Grimoire: an offline library of cybersecurity references, such as
HackTricks, PayloadsAllTheThings and the OWASP guides.

- **Your notes.** Your own documents, kept in `knowledge/`. When both
libraries have an answer, your notes come first.

### Adding knowledge

| You have | Put it in | Then run |
| --- | --- | --- |
| Notes and text documents | `knowledge/<folder>/` | `knowledge-index --local` |
| PDFs | Grimoire's `custom/` folder | `knowledge-index --grimoire` |
| A git repository | Grimoire's `sources.yaml` | `grimoire update` |

New files are found only after the command runs. `knowledge-index` alone
refreshes both libraries.

**Your notes.** One folder per topic; the folder name becomes the source the
agent cites.

```
knowledge/
  rust/          source "rust"
  my-notes/      source "my-notes"
```

Markdown, reStructuredText, AsciiDoc, YAML, JSON, CSV and plain text are
indexed. PDFs placed here are skipped: give them to Grimoire instead.

**Grimoire.** Its files live in `~/.local/share/grimoire/`. There are two
ways in:

- **Drop files** (Markdown or PDF) into `custom/`, then run
`knowledge-index --grimoire`.

- **Register a git repository** in `sources.yaml`, then run
`grimoire update` to download and index it:

```yaml
- name: my-wiki
  title: My Wiki
  repo: https://github.com/me/my-wiki
  category: custom
```

For a folder already on your machine, write `type: local` and
`path: /home/me/wiki` instead of `repo:`.

## Workspace

With `workspace_enabled = true` in `config/agent.toml`, the agent can list,
read and write files inside `projects/<name>/`. Each project is one folder.

- Every write is shown as a diff. `y` approves, `d` shows the full diff, and
anything else declines.

- The previous version is kept in `~/.local/state/manhattan/workspace-backups`.

- Symlinks, `.git`, `.venv`, secrets (`.env`, keys) and binaries are refused.

- Only text formats are writable: source code, configuration and
documentation.

- Writing is not executing. The agent cannot run what it writes.

## Agent commands

| Command | Purpose |
| --- | --- |
| `/help [command]` | Commands and key bindings |
| `/clear` | Start a fresh conversation |
| `/reset` | Clear and reload the configuration |
| `/history [n\|save]` | Inspect the session or save a transcript |
| `/model` | Model and sampling parameters |
| `/context` | Context window usage |
| `/tools` | Available tools |
| `/knowledge search <query>` | Search the knowledge base directly |
| `/knowledge read <source> <path>` | Read one document |
| `/config [set\|get\|save]` | Show or change settings |
| `/status` | Backend, knowledge and session status |
| `/debug [on\|off]` | Tool arguments, timings and token counts |
| `/exit` | Leave |

| Key | Action |
| --- | --- |
| `Enter` | Send |
| `Alt+Enter`, `Ctrl+J` | New line |
| `Tab` | Complete a command |
| `Up`, `Down` | Previous prompts |
| `Ctrl+C` | Interrupt the turn; twice at the prompt to exit |
| `Ctrl+D` | Exit |

## Configuration

| File | Holds |
| --- | --- |
| `config/agent.toml` | Agent settings: output limit, tool rounds, UI, workspace |
| `config/profiles.conf` | Server settings: profiles, port, context size, threads, active model |
| `~/.config/manhattan/agent.toml` | Personal overrides, written by `/config save` |

Settings load in this order, later ones winning: built-in defaults,
`config/agent.toml`, the user file, `MANHATTAN_*` environment variables,
then `/config set` for the current session.

The server is set once, in `profiles.conf`: the agent connects to its
`SERVER_HOST` and `SERVER_PORT`, and reads the context window (`CTX_SIZE`) from
the server itself. `model.context_tokens` only applies while the server does
not report one.

Prompt history and transcripts are not written to disk unless you enable
`history.persist_input` or `history.persist_session`.

## Security model

| | Allowed | Refused |
| --- | --- | --- |
| Model endpoint | loopback only | any other address, at startup |
| Knowledge | read documents | write, re-index, non-document files |
| Workspace | read and write text in `projects/`, with approval | anything outside `projects/`, links, secrets, binaries |
| Execution | | shell, subprocess, network, git, any unlisted tool |

- Tool names are checked against a fixed list before dispatch. A
hallucinated tool is reported to the model as unavailable and the turn
continues.

- Every path goes through one resolver (`pathguard.py`), which refuses
traversal, symlinks and control characters.

- The model's internal reasoning is never displayed; the UI only shows that
reasoning is happening.

## Project layout

```
manhattan/
  agent/            conversation, model transport, tools, agent loop
  cli/              terminal interface, rendering, commands, approval
knowledge/
  gateway/          read-only access to Grimoire and local notes
  <source>/         your own documents
workspace/          the approved write path into projects/
pathguard.py        shared path validation
config/             agent and server settings, pinned commits
scripts/            setup, server and tool launchers
projects/           folders the agent may work on
docs/               images used by this document
```

Created by setup and not part of the source: `.venv/`, `llama.cpp/`,
`models/`, `logs/` and `knowledge/offensive-security/grimoire/`.

Dependencies flow one way, `cli` to `agent` to `gateway`. The agent core
knows nothing about terminals. Shell tools are POSIX `sh` with English-only
output.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Anything looks wrong | `manhattan-setup doctor` |
| Server does not start | `journalctl --user -u manhattan-ai@standard -f` |
| Out of memory while loading | `ai-start safe`, or a smaller model |
| No GPU detected | `vulkaninfo --summary`; rebuild with `manhattan-setup --rebuild` |
| Context is full | `/clear`, or lower `agent.read_chars` |
| Knowledge unavailable | `grimoire-start`, then `knowledge-index` |
| `~/.local/bin` commands not found | add `export PATH="$HOME/.local/bin:$PATH"` to your shell profile |
