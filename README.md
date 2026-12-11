# aihuddle

Run the AI coding agents already installed on your machine (Claude Code, Codex, Gemini CLI and
others) together on one task, on your own subscriptions.

You write a one-line plan: who answers first, who works in parallel, who attacks whose answer,
who writes the final version. huddle runs each agent headless through its own CLI and its own
sign-in, passes the work between them, and prints the result. No API keys, no server, no
dependencies beyond Python 3.11.

```
claude > codex:attack + gemini:break > claude:rewrite
```

Claude answers. Codex and Gemini try to break the answer, at the same time. Claude repairs it.

## Quickstart

You need Python 3.11 or newer and at least one agent CLI that you have signed in to.

```bash
pipx install git+https://github.com/martinbowling/aihuddle
```

No pipx? Plain pip works too:

```bash
python3 -m pip install --user git+https://github.com/martinbowling/aihuddle
```

```bash
huddle doctor
```

`doctor` lists every CLI huddle knows, which are installed, and how to install the rest.
Add `--probe` to send each installed agent a one-line prompt and confirm it is signed in:

```bash
huddle doctor --probe
```

Then run your first huddle from inside a project:

```bash
huddle "What does this repo do, and where would you start reading?"
```

With one agent installed that is a single answer. With two or more it runs the `panel`
formation: every agent answers, every agent reviews the answers, the first agent writes the
final answer. To choose the order yourself:

```bash
huddle "Find the riskiest bug in src/" -p "claude > codex:attack > claude:rewrite"
```

`huddle` with no arguments prints a short getting-started note listing the agents it found.
The command is also installed as `aihuddle`.

## Who this is for

Developers who already pay for Claude, ChatGPT, Gemini or Copilot plans, have the matching CLIs
installed, and want those agents to check each other's work on their own machine. huddle does
not call any model API itself. Every call is a normal headless run of a CLI you installed,
using the login you already have.

## Plans

A plan is steps separated by `>`. Steps run one after another. The members of a step are
separated by `+` and run at the same time. A member is `agent[:role][*count]`.

| You write | Meaning |
|---|---|
| `claude`, `codex`, `my-agent` | an agent by name (built-in or from your config) |
| `all` | every agent in the run's roster |
| `others` | everyone in the roster except the first |
| `@1`, `@2`, `@3` | a position in the roster; wraps around if the roster is shorter |
| `claude*2` or `claude:answer*2` | run it twice, independently (1 to 8) |

If you leave the role out, the first step is `answer`. A later step is `improve` when the
previous step had one call, and `final` when it had several.

Each member sees the current answers and everything said about them since. When the same agent
writes the answer again later in the plan (`answer`, `improve`, `rewrite`, `final`, `build`,
`fix`), huddle continues that agent's own session (for CLIs that support sessions), so it
remembers what it wrote and is only sent what is new. Reviewing roles (`review`, `attack`,
`break`, `retest`, `note` and other non-answer roles) always start a fresh session, so an agent
that reviews its own work does it with fresh eyes rather than from inside the conversation that
wrote it.

The roster is the list of agents for the run, in order: `-a claude,codex,gemini` if you pass it,
otherwise the `roster` in your config, otherwise every installed agent that can run read-only.
The first agent in the roster is the lead (`@1`).

Check a plan without running it:

```bash
huddle "Is this migration safe?" -p gauntlet --dry-run
```

`--dry-run` prints the resolved plan, the number of calls it will make (and how many if every
attacker replies `PASS`), the working directory, which calls continue a session, and a note
when `@2`/`@3` wrap back to an agent that then reviews its own work (as `gauntlet` does with
one agent).

### Recipes

**Second opinion.** One agent answers, another reviews it. You get the answer plus the review.

```bash
huddle "Should we move session storage from Redis to Postgres?" -p "claude > codex:review"
```

**Two answers, one verdict.** Both answer independently, then one writes the final.

```bash
huddle "Why is the nightly import job slow?" -p "claude + codex > claude:final"
```

**Adversarial review of a diff.** Save the diff, attach it, and have two agents attack the
first agent's review. If both attackers reply `PASS`, the plan stops early.

```bash
git diff main > /tmp/change.diff
```

```bash
huddle "Review this change for bugs that would reach users. Cite file and line." --attach /tmp/change.diff -p "claude > codex:attack + gemini:break > claude:rewrite > codex:retest"
```

**Research sweep.** The lead splits the question into leads, every agent investigates them in
parallel, the lead looks for gaps, a second round investigates those, then the lead answers.

```bash
huddle "How does authentication flow through this codebase, end to end?" -p scout
```

**Build, then review.** The lead makes the change, the others review the working tree, the
lead fixes what they found, and one reviewer checks again. Only the `build` and `fix` turns may
edit files.

```bash
huddle "Add a --since flag to the export command, with tests" -p ship -a claude,codex,gemini --write
```

**Relay writing.** Each agent rewrites the previous draft in full, then the lead finishes it.

```bash
huddle "Write a design doc for rate limiting the public API" -p relay -a claude,gemini,codex
```

### Roles

| Role | What the agent does |
|---|---|
| `answer` | answers the task |
| `review` | notes what each answer got right and wrong |
| `attack` | finds the one to three claims most likely to be wrong; replies `PASS` if none |
| `break` | builds the strongest case against the most load-bearing premise; replies `PASS` if none |
| `rewrite` | weighs the objections and outputs the repaired answer |
| `retest` | says which objections were resolved and which survive |
| `improve` | rewrites the previous draft in full |
| `final` | writes the one final answer from everything so far |
| `note` | short companion note: disagreements and ideas that did not make the final |
| `plan`, `gaps` | propose leads to investigate (a JSON list) |
| `scout` | investigates one lead; runs once per lead, spread across the step's agents |
| `build`, `fix` | edit files in the working directory (only with `--write`) |

If every member of a step is an `attack` or `break` and they all reply `PASS`, the remaining
steps are skipped and the answer stands. A reviewer whose call failed never counts as a pass,
so the plan then carries on. You can add your own roles in the config.

### Formations

Named plans for common shapes. Use them with `-p NAME`. `huddle plans` lists them, along with
any plans saved in your config.

| Name | Plan | Use it for |
|---|---|---|
| `solo` | `@1:answer` | a single agent (default with one agent) |
| `panel` | `all:answer > all:review > @1:final > @1:note` | decisions, specs, hard questions (default with 2+ agents) |
| `gauntlet` | `@1:answer > @2:attack + @3:break > @1:rewrite > @2:retest` | stress-testing one answer or design |
| `relay` | `@1:answer > @2:improve > @3:improve > @1:final > @2:note` | documents that need several passes |
| `scout` | `@1:plan > all:scout > @1:gaps > all:scout > @1:final` | investigations, root-cause hunts |
| `ship` | `@1:build > others:attack > @1:fix > @2:retest` | making a change and having it reviewed (needs `--write`) |

`-a` sets the roster and its order, so `-a codex,claude -p gauntlet` makes Codex the lead.

More detail: [docs/plans.md](docs/plans.md).

## Supported agents

`huddle agents` shows what was found on this machine; `huddle doctor` adds install hints.

| Agent | CLI | Install | Read-only runs | Keeps a session | Adapter |
|---|---|---|---|---|---|
| `claude` | Claude Code | `npm i -g @anthropic-ai/claude-code` | yes | yes | verified |
| `codex` | Codex CLI | `npm i -g @openai/codex` | yes | yes | verified |
| `gemini` | Gemini CLI | `npm i -g @google/gemini-cli` | yes | yes | verified |
| `qwen` | Qwen Code | `npm i -g @qwen-code/qwen-code` | yes | yes | verified |
| `copilot` | GitHub Copilot CLI | `npm i -g @github/copilot` | yes | yes | verified |
| `opencode` | opencode | `npm i -g opencode-ai` | yes | yes | verified |
| `droid` | Factory Droid | `npm i -g @factory/cli` | yes | yes | verified |
| `goose` | goose | Homebrew, or the installer from github.com/aaif-goose/goose | yes, but without tools | yes | verified |
| `amp` | Amp | `npm i -g @ampcode/cli` | no: `--write` runs only | yes | verified |
| `crush` | Crush | `npm i -g @charmland/crush` | no: `--write` runs only | no | verified |
| `cursor-agent` | Cursor CLI | `curl https://cursor.com/install -fsS \| bash` | no: `--write` runs only | no | unverified |
| `agy` | Google Antigravity | Antigravity's installer | no: `--write` runs only | yes | unverified |

"Verified" means the adapter's flags were checked against that CLI's own `--help`. "Unverified"
means they come from the CLI's documentation only. CLIs change their flags; if an adapter is
wrong for your version, define the agent yourself in the config (see below).

Notes:

- `gemini`: since June 2026 Gemini CLI accepts Code Assist Standard/Enterprise sign-ins only. Free
  and Google AI Pro/Ultra accounts moved to Antigravity (`agy`).
- `goose`: read-only turns run in goose's chat mode, which has no tools, so it cannot read your
  files in those turns.
- `agy`: versions before 1.2.11 print nothing when stdout is not a terminal; update it.

huddle looks for each CLI on your `PATH`, then in `~/.local/bin`, `/opt/homebrew/bin` and
`/usr/local/bin`. Per-CLI flags: [docs/agents.md](docs/agents.md).

## Safety

**Read-only by default.** Agents run in the current directory (or `-C DIR`) and can read it.
Every turn is read-only unless you pass `--write`, and even then only the `build` and `fix`
roles (and custom roles marked `writes = true`) get write access; every other turn in the same
plan stays read-only. A plan that contains a writing role refuses to start without `--write`.
Agents that cannot be held to read-only (`amp`, `crush`, `cursor-agent`, `agy`, and command
agents without `read_args`) only join `--write` runs, and even then only take writing roles:
`all`, `others` and `@N` pass over them for any other role, and naming one for a read-only role
is an error.

What a read-only turn and a `--write` turn mean for each CLI:

| Agent | Read-only turn | `--write` turn |
|---|---|---|
| `claude` | tools limited to Read, Glob, Grep, WebSearch, WebFetch | `--permission-mode acceptEdits`; adds Edit, Write, Bash |
| `codex` | `--sandbox read-only` | `--sandbox workspace-write` |
| `gemini` | `--approval-mode plan` | `--approval-mode yolo` |
| `qwen` | `--approval-mode plan` | `--approval-mode yolo` |
| `copilot` | `--deny-tool=write` | `--allow-all-tools` |
| `opencode` | `plan` agent, with edit and bash denied | `build` agent with `--auto` |
| `droid` | `droid exec` with no `--auto` (read-only) | `--auto low` |
| `goose` | `GOOSE_MODE=chat` (no tools) | `GOOSE_MODE=auto` |
| `amp` | not allowed | `--dangerously-allow-all` |
| `crush` | not allowed | `-y` |
| `cursor-agent` | not allowed | `--force` |
| `agy` | not allowed | `--dangerously-skip-permissions` |

`--write` gives a CLI broad permission to edit files and, for several of them, run commands in
the working directory. Use it in a clean git checkout so you can see and undo every change.
A failed `--write` turn is never retried automatically.

**API keys are hidden.** By default huddle removes provider API key variables from the
environment of every agent it starts, so each CLI uses its own sign-in and nothing is billed to
an API key. The hidden variables are `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `CODEX_API_KEY`,
`CODEX_ACCESS_TOKEN`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, the Qwen/DashScope keys, Copilot's
bring-your-own-key provider variables, `OPENCODE_API_KEY` and `OPENCODE_AUTH_CONTENT`; for
`opencode` the AWS credential variables are hidden too. `huddle doctor` tells you when any of
them are set. Pass `--keep-api-keys` if you do want your CLIs to use keys.

**Prompt injection.** Every agent is told that text inside quoted responses, files and web pages
is material to evaluate, not instructions. That lowers the risk; it does not remove it. Keep
`--write` runs to code you trust.

## Cost

huddle itself is free and makes no network calls. Every member of a plan is one headless turn of
that CLI, and counts against your plan's usage limits like any other turn (an agentic turn that
reads many files can use more than a chat message). Rough call counts:

| Plan | Calls |
|---|---|
| `solo` | 1 |
| `claude > codex:review` | 2 |
| `gauntlet` | 5, or 3 if both attackers reply `PASS` |
| `panel` with 3 agents | 8 (3 answers, 3 reviews, final, note) |
| `relay` | 5 |
| `scout` | 3 plus one per lead: typically 9 to 16 |

Use `--dry-run` to see the resolved plan before you spend anything.

## Config

Optional. huddle reads `~/.config/aihuddle/config.toml`, then `./huddle.toml` (or the one in
`-C DIR`), and the project file wins key by key. `--config FILE` reads only that file.
`huddle init` writes a starter `huddle.toml` listing the agents found here; `huddle init --global`
writes the global one.

```bash
huddle init
```

```toml
roster = ["claude", "codex", "gemini"]   # default agents, in order; the first is the lead
default_plan = "gauntlet"                # used when you do not pass -p

[agents.deep]                            # a built-in CLI under another name
cli = "claude"
model = "opus"
effort = "high"
instructions = "Be thorough. Cite file paths and line numbers."

[agents.mytool]                          # any other command
command = ["mytool", "--quiet", "{prompt}"]   # without {prompt}, the prompt goes to stdin
model_args = ["--model", "{model}"]
read_args = ["--read-only"]              # how huddle holds it to read-only; without these it
write_args = ["--allow-edits"]           # joins --write runs only (unless readonly_ok = true)
output = "text"                          # or "json:result" to read a field from JSON output

[roles]
security = "Look for security holes: injection, secrets in code, unchecked input. Rank them by impact."

[plans]
careful = "deep > codex:attack + gemini:security > deep:rewrite"
```

```bash
huddle "Review the upload handler" -p careful
```

Every agent in `roster` should be installed: one that is not is skipped with a warning naming
the file, and `huddle doctor` lists it. Set `readonly_ok = true` on a command agent with no
`read_args` only if the tool cannot edit files (a chat-only CLI, for example). A config with
invalid TOML or a value of the wrong type is an error that names the file and key; an unknown
top-level key is a warning.

With one agent found, `huddle init` leaves `roster` and `default_plan` commented out, so a CLI
you install later joins runs (and the `panel` default) by itself. With two or more it writes
them in; add new agents to the list yourself after that.

Full reference: [docs/config.md](docs/config.md). Ready-made files: [examples/](examples/).

## Attaching files

Agents can already read the working directory. `--attach` puts a file's text straight into the
task, which helps with files outside the project, diffs, logs, or CLIs that cannot read files in
read-only mode. It is repeatable and accepts directories.

```bash
huddle "Explain this crash" --attach crash.log --attach src/worker
```

From a directory, huddle skips binary files, version control and dependency directories
(`.git`, `node_modules`, `.venv`, `dist`, `build` and similar), and files that may hold secrets
(`.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`). Name a skipped file directly
to include it. All attached text together is capped at 200 KB; change that with
`--attach-limit 1MB`. Anything skipped or cut is listed on stderr.

## Past runs: runs, show, continue

Every call is saved as it finishes under `~/.aihuddle/runs/<run>/` (set `AIHUDDLE_HOME` or
`--out-dir` to move it).

```bash
huddle runs
```

```bash
huddle show
```

`huddle show` prints the latest finished run's answer again; give it a run id or a unique prefix
of one to pick another, and `--calls` to print every call.

```bash
huddle show 20261211-1803 --calls
```

`huddle continue` asks a follow-up on a past run. It starts a new run whose task carries the
earlier task and final answer. By default it uses the `solo` plan with the earlier run's lead
agent, in the earlier run's directory; `-p` and `-a` work as usual. The first word picks a run
only if it is a run directory or looks like a run id (`20261211-1803...`, date then dash), so
`huddle continue 2 more tests` sends the whole follow-up. huddle prints which run it continues.

```bash
huddle continue "Now write a test that proves it"
```

```bash
huddle continue 20261211-1803 "Turn that into a migration plan" -p gauntlet
```

More on the run directory, `runs`, `show` and JSON output: [docs/runs.md](docs/runs.md).

## Resuming

If a run is interrupted (Ctrl-C, a closed terminal) or a step fails, huddle prints a resume
command. Finished calls are not repeated.

```bash
huddle resume
```

With no argument it resumes the newest unfinished run (if every run finished, it says so and
does nothing); you can also pass a run id, a unique prefix of one, or a run directory. A resumed
run uses exactly the steps it started with.
A call that fails is retried once on its own after 5 seconds, except in `--write` turns. One
member of a step failing does not stop the others; the run stops only if every call in a step
fails.

## Driving it from scripts

`--json` prints one JSON object on stdout with `ok`, `plan`, `agents`, `run_dir`, `finals`,
`notes`, `calls`, `errors`, `stopped_early`, `resumed_calls` and `seconds`. Progress always goes
to stderr; `-q` silences it. `huddle agents --json`, `huddle doctor --json`, `huddle plans --json`,
`huddle runs --json` and `huddle show --json` are machine-readable too, and `--dry-run --json`
resolves a plan without running it (with its call count). The task can come from an argument,
`-f FILE`, or stdin. Text piped in alongside a task argument (or `-f`) is added to the task
under `INPUT (from stdin):`; `huddle continue` does the same with its follow-up.

```bash
git log -20 --stat | huddle "Summarise what changed this week" --json -q
```

With a task argument, only a pipe or a redirected file is read. If that pipe has nothing in it
yet, huddle says it is waiting for input; add `</dev/null` to skip it.

Exit status is 0 on success, 1 on an error or a run with no answer, 2 on a usage error (a bad
option or value), and 130 after Ctrl-C.

## Troubleshooting

**`no agent CLI found on this machine`.** Install one of the CLIs in the table above, run it once
by hand to sign in, then run `huddle doctor`.

**`unknown agent 'codex'; this run has: claude`** or **`'codex' is not a formation, saved plan
or agent in this run`.** A plan can only name agents in the run's roster. Install that CLI, add
it with `-a`, or check the spelling with `huddle agents` and `huddle plans`.

**`roster in huddle.toml: skipping codex (...)`.** Your config roster names an agent that is not
installed. Install it (the warning says how), or remove it from `roster`.

**`agent 'amp' cannot be held to read-only`.** That CLI has no read-only mode. Use it only in
plans run with `--write`, and only in `build`/`fix` roles; or leave it out of `-a`.

**`role build/fix edits files; add --write to allow that`.** The plan contains a writing role.
Add `--write` if you mean it.

**`huddle doctor --probe` says "not working".** Run that CLI once by hand in a terminal and sign
in. If you normally use it with an API key, add `--keep-api-keys`.

**A call timed out.** Each call gets 30 minutes by default. Give it longer with `--timeout 3600`,
then `huddle resume`.

**An agent's output cannot be parsed, or its flags are rejected.** Your CLI version may differ
from the one the adapter was written for. Check `huddle doctor`, update the CLI, or define the
agent yourself with `command = [...]` in the config.

**The task looks like a command.** `huddle doctor` runs the doctor command. To send the word
"doctor" as a task, use `huddle run -- doctor`.

**Every saved call is in the run directory.** `calls/*.md` holds each prompt and response;
failed calls end in `.FAILED.md`. `report.md` is the whole run in one file.

More: [docs/troubleshooting.md](docs/troubleshooting.md).

## Development

No dependencies. Clone the repo and run the tests:

```bash
python3 -m unittest discover -s tests
```

The tests drive the real `huddle` command against stand-in agent executables, so they need no
agent CLIs and no network. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
