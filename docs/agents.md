# Agents

huddle drives each agent through its own command-line interface, headless, with the sign-in
you already set up for it. This page lists exactly how each built-in agent is invoked, so you
can check it against your installed version.

```bash
huddle agents
```

```bash
huddle doctor --probe
```

## Finding the CLIs

For each built-in agent huddle looks for the executable on `PATH`, then in `~/.local/bin`,
`/opt/homebrew/bin` and `/usr/local/bin`. `huddle agents --json` shows the path it found, the
version, whether it keeps sessions, whether it can be held to read-only, and whether its adapter
is verified.

## Built-in agents

| Agent | Executable | Install | Prompt sent via | Sessions | Adapter |
|---|---|---|---|---|---|
| `claude` | `claude` | `npm i -g @anthropic-ai/claude-code` | stdin | yes | verified |
| `codex` | `codex` | `npm i -g @openai/codex` | stdin | yes | verified |
| `gemini` | `gemini` | `npm i -g @google/gemini-cli` | argument | yes | verified |
| `qwen` | `qwen` | `npm i -g @qwen-code/qwen-code` | argument | yes | verified |
| `copilot` | `copilot` | `npm i -g @github/copilot` | argument | yes | verified |
| `opencode` | `opencode` | `npm i -g opencode-ai` | stdin | yes | verified |
| `droid` | `droid` | `npm i -g @factory/cli` | argument | yes | verified |
| `goose` | `goose` | Homebrew, or the installer from github.com/aaif-goose/goose | argument | yes (named sessions) | verified |
| `amp` | `amp` | `npm i -g @ampcode/cli` | argument | yes | verified |
| `crush` | `crush` | `npm i -g @charmland/crush` | stdin | no | verified |
| `cursor-agent` | `cursor-agent` | `curl https://cursor.com/install -fsS \| bash` | argument | no | unverified |
| `agy` | `agy` | Google Antigravity's installer | argument | yes | unverified |

Verified: the flags were checked against the CLI's `--help`. Unverified: from documentation only.

A prompt passed as an argument is limited by the operating system. When a prompt is over
100 KB and the CLI takes it as an argument, huddle writes it to `prompts/<call>.md` in the run
directory and tells the agent to read that file instead.

## Exact invocations

`{model}` and `{effort}` appear only when set in your config. `<id>` is a session id from an
earlier turn of the same agent in the same run.

| Agent | Read-only turn | `--write` turn | Resume a session |
|---|---|---|---|
| `claude` | `claude -p --output-format json --tools Read,Glob,Grep,WebSearch,WebFetch --allowedTools (same)` | `--permission-mode acceptEdits --allowedTools Read,Glob,Grep,Edit,Write,Bash,WebSearch,WebFetch` | `--resume <id>` |
| `codex` | `codex exec --json --skip-git-repo-check -c web_search="live" --sandbox read-only -` | `--sandbox workspace-write` | `codex exec resume ... -c sandbox_mode=... <id> -` |
| `gemini` | `gemini --skip-trust -o json --approval-mode plan -p PROMPT` | `--approval-mode yolo` | `--resume <id>` |
| `qwen` | `qwen -o json --approval-mode plan PROMPT` | `--approval-mode yolo` | `--resume <id>` |
| `copilot` | `copilot --output-format json --deny-tool=write -p PROMPT` | `--allow-all-tools` | `--resume=<id>` |
| `opencode` | `opencode run --format json --agent plan` with edit and bash denied | `--agent build --auto` | `--session <id>` |
| `droid` | `droid exec -o json PROMPT` | `--auto low` | `-s <id>` |
| `goose` | `goose run -q --output-format json -t PROMPT` with `GOOSE_MODE=chat` | `GOOSE_MODE=auto` | `--name <name> --resume` |
| `amp` | not allowed | `amp --stream-json --dangerously-allow-all -x PROMPT` | `amp threads continue <id>` |
| `crush` | not allowed | `crush run -q -y` | none |
| `cursor-agent` | not allowed | `cursor-agent -p --output-format json --force PROMPT` | none |
| `agy` | not allowed | `agy --output-format json --dangerously-skip-permissions --print=PROMPT` | `--conversation <id>` |

Model and effort flags: `claude --model/--effort`, `codex -m` and `model_reasoning_effort`,
`gemini -m`, `qwen -m`, `copilot --model/--reasoning-effort`, `opencode -m/--variant`,
`droid -m/-r`, `goose --model`, `amp --model/--effort`, `crush -m/--reasoning-effort`,
`cursor-agent --model`, `agy --model`.

Session ids are kept only within one run (and its resume). Codex and Claude sessions that will
not be reused are started as ephemeral (`--ephemeral`, `--no-session-persistence`).

## Agents that cannot run read-only

`amp`, `crush`, `cursor-agent` and `agy` have no mode huddle can rely on to keep them from
editing files. They are left out of the default roster, and naming them in a run without
`--write` is an error. In a `--write` run they can take any role. Turns that are not `build` or
`fix` run without the write flag and with a read-only instruction in the prompt, but huddle
cannot guarantee these CLIs honour it.

`goose` runs read-only turns in chat mode, which has no tools: it answers from the prompt alone
and cannot open your files. Use `--attach` if a goose reviewer needs to see code.

## API keys

Before starting any agent huddle removes these variables from its environment, so the CLI falls
back to its own sign-in:

```
ANTHROPIC_API_KEY  OPENAI_API_KEY  CODEX_API_KEY  CODEX_ACCESS_TOKEN  GEMINI_API_KEY  GOOGLE_API_KEY
DASHSCOPE_API_KEY  QWENCLOUD_API_KEY  QWENCLOUD_TOKEN_PLAN_API_KEY  BAILIAN_TOKEN_PLAN_API_KEY
COPILOT_PROVIDER_API_KEY  COPILOT_PROVIDER_BEARER_TOKEN  COPILOT_PROVIDER_BASE_URL
COPILOT_PROVIDER_TYPE  COPILOT_PROVIDERS_CONFIG  OPENCODE_API_KEY  OPENCODE_AUTH_CONTENT
```

For `opencode` only, also `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`,
`AWS_PROFILE` and `AWS_BEARER_TOKEN_BEDROCK`, because with no sign-in opencode would otherwise
bill Amazon Bedrock. Pass `--keep-api-keys` to leave them all in place.

## Your own agents

Any built-in under another name, with its own model, effort and standing instructions:

```toml
[agents.deep]
cli = "claude"
model = "opus"
effort = "high"
instructions = "Be thorough. Cite file paths and line numbers."
```

Any other command, or a built-in whose adapter does not match your version:

```toml
[agents.mytool]
command = ["mytool", "--quiet", "{prompt}"]
model_args = ["--model", "{model}"]
read_args = ["--read-only"]
write_args = ["--allow-edits"]
output = "json:result.text"
readonly_ok = true
```

See [config.md](config.md#agents) for every key.

## Timeouts, retries and stopping

Each call gets `--timeout` seconds (default 1800). A call that runs over is killed with its
whole process tree and is not retried. A call that fails or returns no text is retried once
after 5 seconds, except a `--write` turn, which is never repeated automatically. Ctrl-C or SIGTERM stops every
running agent and its child processes, saves the run, and prints a `huddle resume` command.
