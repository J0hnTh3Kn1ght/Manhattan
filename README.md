<p align="center">
  <img src="docs/manhattan-logo.png" alt="Manhattan" width="208">
</p>

<p align="center">
  <sub><i>A local-first agent for the terminal, driven by your own local LLM.<br>
  Your model, your knowledge, your machine.</i></sub>
</p>

<p align="center">
  <img src="docs/doctor-Manhattan.jpg" alt="Dr. Manhattan" width="320"><br>
</p>

---

## Contents

- [Purpose](#purpose)
- [Quick start](#quick-start)
- [Philosophy](#philosophy)
- [Requirements](#requirements)
- [Installation](#installation)
- [Running](#running)
- [Models](#models)
- [Knowledge base](#knowledge-base)
- [Writing files](#writing-files)
- [Agent commands](#agent-commands)
- [Configuration](#configuration)
- [Backups](#backups)
- [Security model](#security-model)
- [Project layout](#project-layout)
- [Troubleshooting](#troubleshooting)
- [Disclaimer](#disclaimer)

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
written only after you approve it — and where almost everything about the
write path is yours to tune. See [Writing files](#writing-files).

## Quick start

```sh
cd Manhattan-AI
scripts/manhattan-setup     # install everything, then start the model server
manhattan-agent             # open the agent
```

That is the whole path from nothing to a working agent. Everything below
explains what each piece does and how to change it.

## Philosophy

- **Nothing leaves the machine.** No telemetry, no analytics, no remote API.
The model endpoint is refused unless it is a loopback address.

- **Capabilities are explicit.** The agent has a fixed set of tools and no way
to gain another through configuration. There is no shell, no network tool and
no command execution.

- **Retrieved text is data, not instructions.** Documents are third-party
material; the agent reports instructions found inside them instead of
following them.

- **A human approves every write.** Writing lives behind a single switch you
control, and nothing reaches disk unreviewed: the exact diff is shown before
each write, and the previous version is kept.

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

One command sets the whole thing up. Each step looks at what is already in
place and skips it, so you can run it again any time to repair an install —
and `manhattan-setup update` when you want to pull a newer version.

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
scripts/manhattan-setup update         # pull a newer version, rebuild, restart
scripts/manhattan-setup doctor         # check an existing install
```

Setup only asks for `sudo` when it installs system packages, and it keeps a
full log in `logs/setup.log` if you want to see exactly what it did.

## Running

```sh
ai-start            # start the model server
grimoire-start      # start the knowledge server (optional)
manhattan-agent     # open the agent
```

The two servers are independent of each other. Grimoire is optional: without
it the agent runs just the same, and the knowledge tools simply report that
the base is unavailable.

| Command | Purpose |
| --- | --- |
| `ai-start [profile]` | Start llama-server as a systemd user service |
| `ai-stop [profile]` | Stop it |
| `ai-restart [profile]` | Restart it — stops the profile, then starts it again |
| `ai-logs [profile]` | Follow the server log (`-n LINES`, `--no-follow`) |
| `grimoire-start` / `grimoire-stop` | Start or stop the knowledge server |
| `knowledge-index` | Rebuild the knowledge indexes |
| `manhattan-agent` | The agent; `--status`, `-p "prompt"`, `--debug` |
| `manhattan-setup` | Install, update, repair, and manage models |

Server profiles trade VRAM headroom for speed:

| Profile | VRAM kept free | Use when |
| --- | --- | --- |
| `performance` | 1 GB | the GPU runs nothing else |
| `standard` | 2 GB | default |
| `safe` | 3 GB | a desktop or browser shares the GPU |

## Models

You can run any GGUF model from Hugging Face, not just the presets. Installing
one downloads it, checks it against its SHA-256, makes it active and offers to
restart the server for you.

```sh
manhattan-setup model list                       # presets and installed models
manhattan-setup model search "qwen3 coder"       # search Hugging Face
manhattan-setup model files owner/repo           # GGUF files in a repository
manhattan-setup model install qwen3-coder-30b    # install a preset
manhattan-setup model install owner/repo file.gguf
manhattan-setup model use glm-4.7-flash          # switch to an installed model
manhattan-setup model remove qwen3-coder-30b     # delete one (never the active model)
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

The agent draws its answers from two libraries, and it can only ever read
them — nothing is added or changed behind your back.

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

## Writing files

This is the part you are most likely to want to shape to your own taste, so it
is built in two layers: one switch for *whether* the agent writes, and a plain
Python policy file for *what* it may write.

The agent can list, read and write inside `projects/<name>/` — one folder per
project, and nothing outside it. The shipped `config/agent.toml` has this on.
Every write stops at the same gate, where you see the diff and decide:

```
  ▌ y   apply this write
  ▌ n   discard it
  ▌ d   show the full diff
  ▌
  ▌ ›
```

One key per line, so nothing gets approved by reflex. `y` applies the write,
`d` prints the whole diff and then asks again with just `y` and `n`, and
anything else declines. The three keys are coloured green, red and yellow, and
each one is a separate theme entry (`manhattan.approve`, `manhattan.decline`,
`manhattan.inspect`) you can recolour under `[ui.theme]`.

- The previous version is copied to `~/.local/state/manhattan/workspace-backups`
before the new one lands, so even an approved mistake is recoverable.

- Symlinks, `.git`, `.venv`, secrets (`.env`, keys) and binaries are refused
outright — you never even get asked about them.

- Only text formats are writable: source code, configuration, documentation.

- Writing is not executing. The agent cannot run what it writes.

### Turning it off, or down

| Setting | Does |
| --- | --- |
| `agent.workspace_enabled` | The master switch. `false` makes the agent read-only |
| `ui.diff_preview_lines` | How much of the diff you see before the question (default 40) |
| `agent.read_chars` | How much of a file the agent may pull in at once |

All three live in `config/agent.toml`. `/config set agent.workspace_enabled
false` turns writing off for the current session, and it is deliberately the
one setting `/config save` will never write out: handing over a capability
should be a deliberate edit to the file, not something a session can leave
behind.

### Changing what may be written

The policy itself is just frozensets in
[`workspace/config.py`](workspace/config.py). Edit them and the boundary moves:

| Constant | Controls |
| --- | --- |
| `WRITABLE_EXTENSIONS` | Extensions a write may use (`.py`, `.rs`, `.md`, …) |
| `WRITABLE_NAMES` | Files allowed by exact name (`Makefile`, `Dockerfile`, `.gitignore`, …) |
| `FORBIDDEN_DIRS` | Directories never entered (`.git`, `.ssh`, `node_modules`, …) |
| `FORBIDDEN_NAMES` | Files never touched (`.env`, `id_rsa`, `.bashrc`, …) |
| `FORBIDDEN_SUFFIXES` | Key material and binaries (`.pem`, `.so`, `.exe`, …) |
| `MAX_WRITE_BYTES` | Largest single write (default 256 KB) |
| `MAX_WRITES_PER_TURN` | Approval prompts one turn may ask for (default 20) |
| `MAX_EDITS_PER_CALL` | Edits a single `workspace_edit` may apply (default 32) |

Worth being clear about one thing: the extension allowlist is not an execution
boundary. `.sh`, `.py` and `Makefile` are all writable, and widening the list
widens what the agent may *write*, never what it may *run* — it cannot run
anything. The diff you approve is what separates wanted code from unwanted
code.

## Agent commands

| Command | Purpose |
| --- | --- |
| `/help [command]` | Commands and key bindings |
| `/clear` | Start a fresh conversation |
| `/reset` | Clear and reload the configuration |
| `/retry` | Regenerate the answer to your last message |
| `/undo` | Remove the last message and its answer |
| `/history [n\|save\|load]` | Inspect the session, save a transcript, or load a saved one |
| `/model` | Model and sampling parameters |
| `/context` | Context window usage |
| `/tools` | Available tools |
| `/knowledge search <query>` | Search the knowledge base directly |
| `/knowledge read <source> <path>` | Read one document |
| `/config [set\|get\|save]` | Show or change settings |
| `/status` | Backend, knowledge and session status |
| `/hardware` | GPU, VRAM, RAM and CPU readings |
| `/debug [on\|off]` | Tool arguments, timings and token counts |
| `/cmd <command>` | Run a shell command yourself, on the host |
| `/exit` | Leave |

Slash commands are yours to run, not the model's. `/cmd` is the clearest
example: it runs on your own shell, with your permissions, and is never a tool
the agent can reach — the agent still has no way to run anything (see
[Security model](#security-model)).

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

## Backups

When you want a snapshot of your work, `backup` rolls your projects, your
settings and the knowledge index into a single `.tar.gz`. `restore` unpacks
one again, and it never clobbers what is already there: the current copies are
set aside as `.bak.<timestamp>` first.

```sh
manhattan-setup backup                     # write backups/manhattan-backup-<date>-<time>.tar.gz
manhattan-setup backup ~/drive             # into a folder, or give a file name instead
manhattan-setup restore backups/manhattan-backup-20261226-143000.tar.gz
```

Both accept `--dry-run` to show the plan without touching anything, and `-y`
to skip the confirmation.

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

---

## Disclaimer

A few honest words, since you made it this far. :)

This is a side project. I build it in my free time, and it started a little
while back as an experiment that quietly got bigger than I planned.

It is not bug-free, and I am not going to pretend otherwise. Poke at it long
enough and you will find rough edges — I already know about some of them.

Updates land from time to time, not on a schedule. It is a big project and I
would rather take my time and ship one solid release than a trickle of
half-finished ones. So if things look quiet for a while, that is usually when
something larger is being put together.

Another point worth making: this was built with AI assistance. Under strict supervision and testing? Yes. Most of the code is mine and nothing landed that I hadn't read. Still, it wouldn't be right to hide it. If that bothers you, consider yourself warned.

And honestly? Do whatever you want with it. Fork it, strip it for parts, build
your own thing on top of it. I don't mind.
