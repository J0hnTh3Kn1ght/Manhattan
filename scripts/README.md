# scripts/

Everything you type outside the agent. Installing it, starting it, pointing it at a different model, backing it up and working out why it will not come up.

All of these are POSIX `sh` with English-only output, and they share one presentation library so the colours and status marks look the same everywhere.

- [Installation](#installation)
- [Running](#running)
- [Server profiles](#server-profiles)
- [Models](#models)
- [Updating](#updating)
- [Backups](#backups)
- [The commands](#the-commands)
- [Troubleshooting](#troubleshooting)

---

## Installation

One command does the whole thing.

```sh
cd Manhattan
scripts/manhattan-setup
```

Each step looks at what is already in place and skips it, so running it again is how you repair a half-finished install rather than something to be nervous about.

| Step | What happens |
| --- | --- |
| 1  System packages | Compiler, CMake, OpenSSL, Python, pipx and the Vulkan SDK packages for your distribution |
| 2  Python environment | A `.venv` with the dependencies declared in `pyproject.toml` |
| 3  llama.cpp | Cloned at the pinned commit and built for Vulkan or CPU, depending on the GPU it finds |
| 4  Model | GLM-4.7-Flash Q4_K from Hugging Face, or Qwen3 8B when RAM plus VRAM is under 20 GB, verified against its SHA-256. An interrupted download resumes |
| 5  Grimoire | The knowledge server, installed with pipx. Downloading the corpus is offered, not forced |
| 6  Service and commands | The `manhattan-ai@.service` user unit, and the tools linked into `~/.local/bin` |
| 7  Start | Starts the model server and waits until it reports ready |

Useful variations:

```sh
scripts/manhattan-setup --yes          # accept every default, ask nothing
scripts/manhattan-setup --dry-run      # print the plan, change nothing
scripts/manhattan-setup --backend cpu  # build without GPU support
scripts/manhattan-setup --skip-model   # everything except the download
scripts/manhattan-setup doctor         # check an install that already exists
```

`sudo` is asked for exactly once, when system packages go in, and nowhere else. A full log of what happened is left in `logs/setup.log` if you want to read it back.

If `manhattan-agent` comes back as "command not found" after all that, `~/.local/bin` is not on your `PATH`. Add this to your shell profile:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

## Running

```sh
ai-start            # start the model server
grimoire-start      # start the knowledge server (optional)
manhattan-agent     # open the agent
```

The two servers do not know about each other and do not need each other. Grimoire is genuinely optional. Without it the agent runs exactly the same, your own notes in `knowledge/` still answer, and the Grimoire half of a search politely reports that the library is not up.

`ai-start` runs llama-server as a systemd user service, which means it survives you closing the terminal and comes back with `systemctl --user`. It prints a live stage line while the model loads, because reading 17 GB off a cold page cache takes a couple of minutes and silence looks like a hang.

Keeping an eye on it:

```sh
ai-logs                    # follow the server log
ai-logs -n 200 --no-follow # the last 200 lines, then exit
manhattan-agent --status   # is the backend up, is knowledge reachable
```

## Server profiles

A profile is one number: how much VRAM to leave alone. The server then fits as many model layers onto the GPU as the rest allows, and picks the context window from what is left. [`config/`](../config/#profilesconf) has the details.

| Profile | VRAM kept free | Pick it when |
| --- | --- | --- |
| `performance` | 1 GB | the GPU is doing nothing else |
| `standard` | 2 GB | the default, and the right answer most of the time |
| `safe` | 3 GB | a desktop session or a browser is sharing the card |

```sh
ai-start safe       # start on a specific profile
ai-restart          # restart whatever is configured as active
ai-restart safe     # switch to another profile
```

All profiles share one port, so only one runs at a time and `ai-start` refuses to start a second. The targets live in [`config/profiles.conf`](../config/) if you want different numbers.

## Models

Any GGUF on Hugging Face works, not just the presets. Installing one downloads it, checks it against its SHA-256, makes it the active model and offers to restart the server for you.

```sh
manhattan-setup model list                       # presets and what is installed
manhattan-setup model search "qwen3 coder"       # search Hugging Face
manhattan-setup model files owner/repo           # which GGUF files a repo holds
manhattan-setup model install qwen3-coder-30b    # install a preset
manhattan-setup model install owner/repo file.gguf
manhattan-setup model use glm-4.7-flash          # switch to one already on disk
manhattan-setup model remove qwen3-coder-30b     # delete one, never the active one
```

| Preset | Size | Notes |
| --- | --- | --- |
| `glm-4.7-flash` | 17.0 GB | The default. 30B MoE at Q4_K, a good balance on 8 GB of VRAM |
| `glm-4.7-flash-q8` | 29.7 GB | Same model, less quantization damage, needs the memory to match |
| `qwen3-coder-30b` | 17.3 GB | 30B MoE tuned for code |
| `gpt-oss-20b` | 11.3 GB | OpenAI open-weight MoE, lighter |
| `qwen3-8b` | 8.1 GB | Dense and small, for a machine that cannot hold the others |

Split models (`-00001-of-0000N.gguf`) download part by part and are reassembled for you. Set `HF_TOKEN` in the environment to reach gated or private repositories.

Switching model families usually means switching two settings in [`config/agent.toml`](../config/), `model.tool_call_marker` and `model.chars_per_token`. `manhattan-setup` writes both from its own table when it recognises the file name, so this mostly takes care of itself.

## Updating

```sh
manhattan-setup update
```

Pulls the project, moves llama.cpp onto the newly pinned commit and rebuilds only if that commit actually changed, refreshes the service file and the command links, then offers to restart a running server. It takes `--rebuild`, `--backend`, `--jobs` and `--dry-run`.

Your config, your projects and your knowledge index are not touched.

## Backups

`backup` rolls `projects/`, `config/` and the knowledge index into one `.tar.gz`.

```sh
manhattan-setup backup                     # into backups/manhattan-backup-<date>-<time>.tar.gz
manhattan-setup backup ~/drive             # into a directory, or give a file name instead
manhattan-setup restore backups/manhattan-backup-20261226-143000.tar.gz
```

`restore` will not quietly overwrite your current work. Whatever is already there gets set aside as `.bak.<timestamp>` before the archive unpacks. Both accept `--dry-run` to show the plan and `-y` to skip the confirmation.

## The commands

| Command | What it is for |
| --- | --- |
| `manhattan-agent` | The agent. Takes `--status`, `-p "prompt"` for one shot, and `--debug` |
| `manhattan-setup` | Install, update, repair, manage models, back up and restore |
| `ai-start [profile]` | Start llama-server as a systemd user service |
| `ai-stop [profile]` | Stop it |
| `ai-restart [profile]` | Stop the running profile, then start this one |
| `ai-logs [profile]` | Follow the server log. `-n LINES`, `--no-follow` |
| `grimoire-start` | Start the knowledge server |
| `grimoire-stop` | Stop the one it started, and report an instance it does not own instead of killing it |
| `knowledge-index` | Rebuild the knowledge indexes. `--local`, `--grimoire`, or both by default |
| `manhattan-server` | What the systemd unit actually executes. You are not meant to call this one by hand |

`lib/manhattan-ui.sh` is the shared presentation layer the rest source for titles, fields, steps and warnings. It is sourced, never executed.

## Troubleshooting

| Symptom | First thing to try |
| --- | --- |
| Something is off and you are not sure what | `manhattan-setup doctor` |
| The server will not start | `journalctl --user -u manhattan-ai@standard -f` |
| Out of memory while the model loads | `ai-start safe`, a lower `CTX_MIN` in [`config/profiles.conf`](../config/), or a smaller model |
| No GPU detected | `vulkaninfo --summary`, then `manhattan-setup --rebuild` |
| Loading takes minutes every time | Expected on a cold cache. `LOAD_MODE=auto` trades prompt speed for fast restarts |
| The context meter fills up fast | `/clear`, or set a larger `CTX_SIZE` if your memory allows it |
| Knowledge is unavailable | `grimoire-start`, then `knowledge-index` |
| Search finds nothing you know is there | Nothing indexes automatically. Run `knowledge-index` |
| `~/.local/bin` commands not found | Put `export PATH="$HOME/.local/bin:$PATH"` in your shell profile |
| The model writes `<tool_call>` as plain text | Wrong `model.tool_call_marker` for that family. See [`config/`](../config/) |

`doctor` is the one worth reaching for first. It checks the environment, the build, the model file, the service and the links, and tells you which step to re-run.
