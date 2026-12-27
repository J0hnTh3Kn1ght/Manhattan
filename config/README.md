# config/

Every setting, where it comes from and what it actually changes.

Two files, split by who reads them. [`agent.toml`](agent.toml) is the agent, in TOML. [`profiles.conf`](profiles.conf) is the model server, in shell syntax, because shell scripts source it directly.

- [Where settings come from](#where-settings-come-from)
- [agent.toml](#agenttoml)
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

`/config save` writes to `~/.config/manhattan/agent.toml`, never to the repository file, so an update never fights your preferences. It also refuses to write `agent.workspace_enabled`, deliberately. See [`workspace/`](../workspace/) for why.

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
| `max_output_tokens` | Ceiling on one answer. Reasoning and whole-file writes both count against it |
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
| `tool_result_max_chars` | Ceiling on one tool result |
| `search_limit` | Results per knowledge search |
| `read_chars` | How much of a file comes into context at once |
| `context_warn_ratio` | Past this share of the window, old tool results get trimmed from what the model sees |
| `workspace_enabled` | Whether the agent can write at all |

The three size ceilings are tuned for a 32768-token window. If you raise `CTX_SIZE`, raise these with it, and the other way round. Each result is additionally capped by the room actually left in the conversation, so these are an upper bound rather than a promise.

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

Both off by default. `persist_input` keeps your prompt history between sessions, `persist_session` keeps transcripts. Nothing is written to disk unless you turn them on, and when you do, the files are local and owner-only.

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
| `CTX_SIZE` | The context window |
| `THREADS` | CPU threads for inference |
| `LOAD_MODE` | How the model is loaded |
| `MODEL_FILE` | The active model. Relative to the project unless absolute. Rewritten by `manhattan-setup` |

`CTX_SIZE` lives here and only here. The agent asks the server for its window and believes the answer, so `model.context_tokens` in `agent.toml` only applies while the server has not reported one. Bear in mind what the window costs you. GLM-4.7-Flash uses MLA, so its KV cache runs about 53 KB per token, which is roughly 1.7 GB at 32768.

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
"manhattan.user" = "color(75)"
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
| `manhattan.user` | Your own messages |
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
