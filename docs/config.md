# Config

The config is optional. Without one, huddle uses every installed agent that can run read-only,
and the `panel` plan (or `solo` with one agent).

## Where it is read from

1. `~/.config/aihuddle/config.toml` (global)
2. `huddle.toml` in the working directory (`-C DIR`, default the current directory)

Both are read if present. For top-level tables (`[agents]`, `[roles]`, `[plans]`) the project
file's entries are added to the global ones and replace any with the same name; other keys
(`roster`, `default_plan`) in the project file replace the global ones.

`--config FILE` reads that file only, and it is an error if it does not exist.

A file that is not valid TOML, or a key with a value of the wrong type (`roster = "claude"`
instead of a list, a role that is a number), stops the run with an error naming the file and
the key. An unknown top-level key is a warning, so a typo such as `rosterr` does not go unnoticed.

Write a starter file listing the agents found on this machine:

```bash
huddle init
```

```bash
huddle init --global
```

`init` will not overwrite an existing file unless you add `--force`.

## Top-level keys

| Key | Type | Meaning |
|---|---|---|
| `roster` | list of agent names | the agents a run uses when you do not pass `-a`, in order; the first is the lead |
| `default_plan` | string | the plan used when you do not pass `-p`: a formation, a saved plan name, or a plan string |

Every agent in `roster` should be installed. One that is not (or one that only joins `--write`
runs, in a run without `--write`) is skipped with a warning, and `huddle doctor` lists it. An
error in `default_plan` names the file it came from.

## Agents

Each `[agents.NAME]` table defines an agent you can use in rosters and plans. A name may
contain letters, digits, `_`, `.` and `-`, and may reuse a built-in name to replace it. `all`
and `others` are plan selectors, so they cannot be agent names.

### A built-in CLI under another name

| Key | Meaning |
|---|---|
| `cli` | the built-in it is based on: `claude`, `codex`, `gemini`, `qwen`, `copilot`, `opencode`, `droid`, `goose`, `amp`, `crush`, `cursor-agent`, `agy` |
| `model` | passed with that CLI's model flag |
| `effort` | passed with that CLI's effort flag, where it has one |
| `instructions` | standing instructions, added to every prompt that starts a new session with this agent |

Other keys in such a table are ignored.

```toml
[agents.claude-fast]
cli = "claude"
model = "sonnet"

[agents.reviewer]
cli = "codex"
effort = "high"
instructions = "You review code. Cite file and line for every claim."
```

### Any other command

| Key | Default | Meaning |
|---|---|---|
| `command` | required | argv list. `{prompt}` anywhere in it is replaced by the prompt; without it the prompt is sent on stdin |
| `model` | `""` | value for `{model}` in `model_args` |
| `model_args` | `[]` | added only when `model` is set, e.g. `["--model", "{model}"]` |
| `read_args` | `[]` | added on read-only turns; this is how huddle holds the command to read-only |
| `write_args` | `[]` | added on `--write` turns of writing roles (`build`, `fix`, custom roles with `writes = true`) |
| `output` | `"text"` | `"text"` uses stdout as the answer; `"json:a.b"` reads that dotted field from the last JSON object on stdout |
| `readonly_ok` | `true` if `read_args` is set, else `false` | whether the command can join read-only turns. Without `read_args` huddle cannot restrict it, so it only joins `--write` runs and only takes writing roles. Set `true` yourself only for a tool that cannot edit files (a chat-only CLI, say) |
| `instructions` | `""` | standing instructions |
| `effort`, `install`, `note` | `""` | shown by `huddle agents --json` / `doctor`; `effort` is not passed to the command |

A non-zero exit status is a failed call. Command agents do not keep sessions, so they are sent
the full context every turn.

```toml
[agents.mytool]
command = ["mytool", "--quiet", "{prompt}"]
model_args = ["--model", "{model}"]
model = "large"
read_args = ["--read-only"]
write_args = ["--allow-edits"]
output = "json:result"
```

## Roles

A role is a string (its instructions) or a table.

```toml
[roles]
security = "Look for security holes: injection, secrets in code, unchecked input. Rank them by impact."

[roles.perf]
prompt = "Find the slowest path in the work above and measure or estimate its cost. Reply PASS if nothing matters."
gate = true

[roles.docs]
prompt = "Update the documentation to match the code changes above."
kind = "answer"
writes = true
```

| Key | Default | Meaning |
|---|---|---|
| `prompt` | required | the instructions |
| `kind` | `"aux"` | `"answer"` if its output is a candidate final answer; `"aux"` if it comments on one |
| `sees` | `"work"` | `"work"`: the latest answers and comments since; `"all"`: every earlier call; `"none"`: nothing |
| `writes` | `false` | may edit files; plans using it need `--write` |
| `gate` | `false` | if every member of a step is a gate and all reply `PASS`, the plan stops |
| `leads` | `false` | output is a JSON list of leads for a following fan-out step |
| `fanout` | `false` | runs once per lead instead of once per member |

A role with the same name as a built-in replaces it.

## Plans

```toml
[plans]
careful = "claude > codex:attack + gemini:security > claude:rewrite"
quick = "@1 > @2:review"
```

Run a saved plan with `-p careful`. `huddle plans` lists formations and your saved plans.

## Environment variables

| Variable | Meaning |
|---|---|
| `AIHUDDLE_HOME` | where runs are saved (default `~/.aihuddle`; runs go in its `runs/`) |
| `AIHUDDLE_RETRY_DELAY` | seconds before a failed call is retried (default 5) |
| `AIHUDDLE_PROGRESS_EVERY` | seconds between "still running" lines when stderr is not a terminal (default 30) |

## Examples

See [../examples/](../examples/) for complete files: a solo developer, a review-heavy team, and
a research setup.
