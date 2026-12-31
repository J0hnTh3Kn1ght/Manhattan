# config/

Every setting, where it comes from and what it actually changes.

Two files, split by who reads them. [`agent.toml`](agent.toml) is the agent, in TOML. [`profiles.conf`](profiles.conf) is the model server, in shell syntax, because shell scripts source it directly.

- [Where settings come from](#where-settings-come-from)
- [agent.toml](#agenttoml)
- [Sessions and history](#sessions-and-history)
- [profiles.conf](#profilesconf)
- [Theming the terminal](#theming-the-terminal)
- [Pinned commits](#pinned-commits)

---

## Where settings come from

Lowest to highest, later ones winning:

```
built-in defaults
  -> config/agent.toml                  the repository file, read-only in practice
    -> ~/.config/manhattan/agent.toml   yours, written by /config save
      -> MANHATTAN_* variables          one-off overrides
        -> /config set                  this session only
```

```
/config              show everything
/config get ui.color
/config set model.temperature 0.4
/config save         write the current values to your user file
/reset               reload from disk, discarding session changes
```

`/config save` writes to `~/.config/manhattan/agent.toml`, never to the repository file, so an update never fights your preferences. `/reset` throws away everything a session changed and reloads from disk.

### Not everything is settable from the prompt

This trips people up, so it is worth stating plainly. There are three tiers.

**Settable at runtime.** Twenty-seven keys, the ones `/config` lists. Sampling, the UI toggles, the hardware thresholds, `agent.search_limit`, `agent.read_chars`, `agent.max_tool_rounds`, both history flags and `debug`. These are the ones `/config set` accepts and `/config save` writes.

**File only.** Valid in `agent.toml`, rejected by `/config set` with `Unknown setting`. These are `agent.workspace_enabled`, `agent.tool_result_max_chars`, `agent.context_warn_ratio`, `ui.stream_tail_lines`, `model.display_name`, `model.request_timeout`, `model.connect_timeout`, and the two style tables `[ui.theme]` and `[ui.prompt_style]`. Change them in the file and start a new session.

**Frozen for the life of the process.** `model.endpoint`, `model.name` and `history.state_dir` are validated once at load and then fixed. `/config set` refuses them with a message saying so, and `/reset` will not move them either. The endpoint is on that list because it is the one value that could point the agent off your machine, and a value like that should not be changeable by anything that happens during a session.

`agent.workspace_enabled` sits in the file-only tier on purpose, and `/config save` never saves it as on. If you turned it off, a save keeps it off. See [`workspace/`](../workspace/) for the reasoning.

### A stale config file is a hard failure

An unknown key in `agent.toml` raises `ConfigError` and the agent will not start. Not a warning, not a skip. So an `agent.toml` copied from another machine, or kept from an older version that had a setting this one has retired, fails loudly with the offending key named.

That is the intended behaviour. A config file that silently ignores half of what you wrote is worse than one that tells you. If it happens, the message names the key, so delete that line and you are moving again.

### Values are range-checked

| Setting | Accepts |
| --- | --- |
| `model.temperature` | 0.0 to 2.0 |
| `model.top_p` | 0.0 to 1.0 |
| `model.max_output_tokens` | 64 to 32768 |
| `model.chars_per_token` | 1.0 to 10.0 |
| `agent.max_tool_rounds` | 0 to 50 |
| `agent.search_limit` | 1 to 8 |
| `agent.read_chars` | 1000 to 40000 |
| `ui.diff_preview_lines` | 5 to 10000 |
| `hardware_monitoring.interval` | 0.5 to 30.0 seconds |
| `hardware_monitoring.*_warn`, `*_hot` | 20.0 to 150.0 for temperatures, 1 to 100 for percentages |

Out of range is rejected at the point you set it, in the file or at the prompt, rather than quietly clamped. You find out immediately instead of wondering why nothing changed.

The environment variables that exist:

| Variable | Sets |
| --- | --- |
| `MANHATTAN_ENDPOINT` | `model.endpoint`, still subject to the loopback check |
| `MANHATTAN_MODEL` | `model.name` |
| `MANHATTAN_CONTEXT_TOKENS` | `model.context_tokens` |
| `MANHATTAN_TEMPERATURE` | `model.temperature` |
| `MANHATTAN_MAX_TOOL_ROUNDS` | `agent.max_tool_rounds` |
| `MANHATTAN_DEBUG` | `debug` |
| `MANHATTAN_COLOR` | `ui.color` |
| `MANHATTAN_STATE_DIR` | Where all state is written. Handy for an isolated test run |
| `MANHATTAN_CONFIG` | Use this file instead of looking in the usual places |
| `NO_COLOR` | Respected, as it should be |

No setting can grant the agent a capability. The most a value does is take one away.

## agent.toml

**`[model]`**

| Setting | Does |
| --- | --- |
| `name` | A label only. llama-server serves whatever it was started with |
| `display_name` | What the UI calls it |
| `max_output_tokens` | Ceiling on one answer, which also stays within a quarter of the window. Reasoning and whole-file writes both count against it |
| `temperature`, `top_p` | Sampling. 0.2 is a reasonable default for technical work |
| `request_timeout` | 600 seconds, because a long answer on CPU is slow, not broken |
| `connect_timeout` | 5 seconds. The server is on loopback, so it answers or it is not there |
| `chars_per_token` | Feeds the context meter until the server reports real usage. GLM-class models land between 3.6 and 4.0 |
| `tool_call_marker` | How the model opens a tool call. `<tool_call>` for GLM and Qwen, `[TOOL_CALLS]` for Mistral |

`tool_call_marker` is the one that bites when you switch model families. It is the text the agent withholds when the model emits a tool call on a round where no tools are available. Get it wrong and you will see the raw marker printed as if it were prose. `manhattan-setup` writes both this and `chars_per_token` from its own table when it recognises the model file name, so switching with `model install` usually handles it for you.

**`[agent]`**

| Setting | Does |
| --- | --- |
| `max_tool_rounds` | Tool rounds per turn before the model has to answer without tools, 0 to 50 |
| `tool_result_max_chars` | Ceiling on one tool result, project files included, in characters |
| `search_limit` | Results per knowledge search |
| `read_chars` | How much of a knowledge document comes into context at once |
| `context_warn_ratio` | Past this share of the window, old tool results get trimmed from what the model sees |
| `workspace_enabled` | Whether the agent can write at all |

You do not have to tune the size ceilings to your window, because the agent does it. One result takes at most an eighth of the window, a search less than half of that, and never more than the room actually left in the conversation. The ceilings only start to matter from about 85000 tokens up. Lower them if you want results smaller than that.

**`[ui]`**

| Setting | Does |
| --- | --- |
| `markdown` | Render Markdown, or print plain text |
| `color` | Colour at all |
| `spinner` | The thinking indicator |
| `context_meter` | The context gauge |
| `tool_details` | Show what each tool call was given |
| `stream_tail_lines` | How many lines of the unfinished tail stay in the live region |
| `diff_preview_lines` | Diff lines shown before an approval question |

**`[hardware_monitoring]`**

GPU, VRAM, RAM and CPU bars under the prompt, with `/hardware` for the full reading. `interval` is in seconds, 0.5 to 30. The `warn` and `hot` values are the yellow and red thresholds, and `auto_levels` lets them be derived instead of set by hand.

This reads `/proc` and `/sys` directly and never spawns a process. On amdgpu you get load, VRAM, power and temperature. NVIDIA's proprietary driver exposes none of that through sysfs, so there you get RAM and CPU and nothing else. Set `enabled = false` if you would rather have the screen space.

**`[history]`**

Both off by default, which means nothing from a conversation reaches your disk until you say so. See [Sessions and history](#sessions-and-history) below.

## Sessions and history

Two separate things, two separate switches, both off out of the box.

```toml
[history]
persist_input = false     # prompt recall between sessions
persist_session = false   # conversation transcripts
```

Either can be turned on from inside a session and kept:

```
/config set history.persist_session true
/config save
```

### What happens once transcripts are on

**It saves after every turn, not only when you quit.** That is worth knowing, because the obvious design would be to write once on exit, and then a closed terminal window or a dropped SSH connection would cost you the conversation. The per-turn write makes the shutdown save a formality rather than the only chance.

**`/history save`** writes immediately if you want to be sure. **`/history load [n|last|timestamp]`** replaces the live conversation with a saved one.

`/history load` with no argument lists what is on disk, numbered. You can load by that number, by `last`, or by the timestamp the save message printed at you, in whatever form you have it. Punctuation is ignored and either half of the name is enough, so `20261227-133240`, `20261227133240` and `133240` all find the same session. A date that covers several sessions is refused rather than guessed at.

Loading does something small and important on the way in. A transcript saved mid turn can end on a tool call whose result never arrived, and sending that back to the server is rejected. So the load drops any dangling tool call before the conversation becomes live again. You can load a transcript from a session you killed halfway through a search and just carry on.

### Where the files are

| Path | Holds |
| --- | --- |
| `~/.local/state/manhattan/sessions/<timestamp>.json` | One transcript per session |
| `~/.local/state/manhattan/input-history` | Prompt recall |

One file per session, named for the time the session started, so repeated saves within a session overwrite that one file rather than piling up copies. Listing them is `/history load` with no number.

Permissions are not an afterthought here. The directory is created `0700` and the file is opened with mode `0600` before a single byte goes in, rather than written and then chmodded. A transcript of a security engagement is never briefly world-readable, not even for a millisecond.

### Moving all of it somewhere else

```sh
MANHATTAN_STATE_DIR=/mnt/encrypted/manhattan manhattan-agent
```

That relocates the transcripts, the prompt history, the knowledge index and the workspace backups in one go. Useful for pointing everything at an encrypted volume, or for an isolated test run that leaves your real state alone.

`history.state_dir` is frozen, so this is an environment variable or a config file edit. `/config set` will not move it mid session, which is deliberate, since half your state landing in one place and half in another is not a state anyone wants to debug.

### With both off

`/history` still works and still shows the whole conversation, because that lives in memory. `/history save` tells you persistence is off instead of silently doing nothing. `/status` reports `Persistence: off (nothing written to disk)`. Close the terminal and it is gone, which for some of what this tool gets used for is the correct default.

## profiles.conf

Shell syntax, `KEY=value`, no spaces around the `=`, because the server scripts source this file.

| Setting | Does |
| --- | --- |
| `STANDARD_FIT_TARGET` | VRAM kept free on `standard`, in MiB |
| `SAFE_FIT_TARGET` | Same, for `safe` |
| `PERFORMANCE_FIT_TARGET` | Same, for `performance` |
| `ACTIVE_PROFILE` | Which one `ai-start` uses when given no argument |
| `SERVER_HOST` | Loopback only. Any other host is refused at startup |
| `SERVER_PORT` | Where the agent looks for the server |
| `CTX_SIZE` | The context window, or `auto` to fit it to the machine |
| `CTX_MIN` | The window `auto` starts from, 32768 |
| `CTX_MAX` | The largest window `auto` will pick, 131072 |
| `THREADS` | CPU threads for inference, or `auto` for one per physical core |
| `LOAD_MODE` | How the model is loaded |
| `MODEL_FILE` | The active model. Relative to the project unless absolute. Rewritten by `manhattan-setup` |

`CTX_SIZE` lives here and only here. The agent asks the server for its window and believes the answer, so `model.context_tokens` in `agent.toml` only applies while the server has not reported one.

With `auto`, the window is worked out every time the server starts, so it follows a new graphics card or a different model without you touching anything:

| Your machine | Window |
| --- | --- |
| The model fits on a dedicated card | The largest one that fits beside it, up to `CTX_MAX` |
| A dedicated card, but the model spills into RAM | `CTX_MIN`, because a bigger window would push more of the model off the card |
| Integrated graphics, an Intel card or no GPU | `CTX_MIN`, halved down to 8192 at the lowest while the model and the window do not fit in free RAM |

`ai-logs` shows the number it picked. Set one yourself and it is used as it is. The usual reasons are an Intel card with room to spare, or plenty of RAM and the patience to use it. Bear in mind what a window costs. GLM-4.7-Flash uses MLA, so its KV cache runs about 53 KB per token, which is roughly 1.7 GB at 32768. A long conversation is also slower to read, on any hardware.

`LOAD_MODE` is a real trade and worth understanding:

| Value | Behaviour |
| --- | --- |
| `none` | Copies the CPU-side part of the model into memory the GPU reads directly. Prompts process faster when the model does not fit in VRAM, but that RAM stays occupied and limits how far `CTX_SIZE` can go |
| `auto` | Lets the server decide, which usually means mmap. Restarts in seconds, slower prompt processing |
| `mmap` | Forces mapping the file |

If restarts feel unbearably slow, `auto` is the setting you want. If long prompts feel slow, `none` is.

## Theming the terminal

Two tables, two different syntaxes, because two different libraries do the drawing.

`[ui.theme]` takes [rich](https://rich.readthedocs.io/) style strings:

```toml
[ui.theme]
"manhattan.label" = "bold color(39)"
"manhattan.notice" = "italic color(245)"
```

`[ui.prompt_style]` takes prompt_toolkit style strings:

```toml
[ui.prompt_style]
"prompt" = "bold #00afff"
```

Both are read at startup, and anything you leave out keeps its default, so you can override one entry and ignore the rest.

| Entry | Paints |
| --- | --- |
| `manhattan.label` | Section labels and headings |
| `manhattan.tool` | Tool calls |
| `manhattan.detail` | Secondary detail under a line |
| `manhattan.status` | Status lines |
| `manhattan.notice` | Notices |
| `manhattan.ok` | Success |
| `manhattan.fail` | Failure |
| `manhattan.key` | Key names in help |
| `manhattan.approve` | The `y` in a write approval |
| `manhattan.decline` | The `n` |
| `manhattan.inspect` | The `d` |

The default palette is blue, which is not an accident. The project is named after Dr. Manhattan.

Colour switches itself off when stdout is not a terminal, when `TERM` is `dumb`, when `NO_COLOR` is set or when `MANHATTAN_COLOR=0`. The shell scripts honour the same rules, so piping any of this into a file gives you clean text.

## Pinned commits

| File | Pins |
| --- | --- |
| [`llama-cpp-commit.txt`](llama-cpp-commit.txt) | The llama.cpp commit that gets cloned and built |
| [`grimoire-commit.txt`](grimoire-commit.txt) | The Grimoire commit that gets installed |

Both are pinned rather than tracking a branch, so an install today builds the same thing an install last month did. `manhattan-setup update` moves llama.cpp onto the newly pinned commit and rebuilds only when that commit actually changed, which is why most updates do not cost you a rebuild.
