# Runs, resuming and JSON output

## Where runs are saved

Every run gets a directory under `~/.aihuddle/runs/` named `YYYYMMDD-HHMMSS-PID`. Move the
whole tree with `AIHUDDLE_HOME=/path` or `--out-dir /path` (runs then go in `/path/runs/`).

| File | Written | Contents |
|---|---|---|
| `run.json` | at the start | task, resolved plan, agents, working directory, options |
| `events.jsonl` | as each call finishes | one JSON line per call, with its prompt, output or error, and session id |
| `calls/<tag>.md` | as each call finishes | that call's prompt and output; a failed call is `<tag>.FAILED.md` |
| `prompts/<tag>.md` | only for prompts over 100 KB | the prompt, for CLIs that take it as an argument |
| `stopped.json` | if the run stops early | why, and whether it was interrupted |
| `report.md` | at the end | task, final answer, notes, failed calls, then every call in order |
| `report.json` | at the end | the same object `--json` prints |

A call's tag is `<step>.<n>-<agent>-<role>`, for example `2.1-codex-attack`.

## Listing and reading past runs

```bash
huddle runs
```

Shows the 20 newest runs with their status: `done`, `done (early)` (every attacker replied
`PASS`, so later steps were skipped), `failed` (finished with no answer, or stopped by an error)
or `unfinished` (interrupted or still running). A follow-up run shows its follow-up text rather
than the whole carried-over task. `--limit 0` shows all. `--json` gives each run's `status`,
`stopped_early`, `continues` and `follow_up`.

```bash
huddle show
```

Prints the newest finished run's answer and notes. Pass a run id, a unique prefix of one, or a
run directory to pick another. `--calls` prints every successful call instead; that also works
on an unfinished run if you name it. `--json` prints the run's summary, task, finals, notes, errors and calls.

## Follow-ups

```bash
huddle continue "Now write a test that proves it"
```

Starts a new run whose task contains the earlier task, the earlier final answer, and your
follow-up. Defaults: the newest finished run, the `solo` plan with that run's lead agent, and
that run's working directory and config. Name an earlier run first to pick it; `-p`, `-a`,
`-C`, `--write`, `--attach` and the other run options all work. The follow-up can also come
from `-f FILE` or stdin; text piped in alongside a follow-up is added to it. The new run
records which run it continues (`continues` and `follow_up` in `run.json`), and the progress
header and `--dry-run` print it.

The first word names a run only if it is a run directory or looks like a run id: eight digits
and a dash (`20261211-1803`, or more of the id). Any other first word, such as the `2` in
`huddle continue 2 more tests`, is part of the follow-up. A run id with no follow-up after it
is an error, as is one that matches no run or several.

```bash
huddle continue 20261211-1803 "Compare that with the approach in the vendor SDK" -p panel
```

## Resuming

```bash
huddle resume
```

Finishes an interrupted or failed run: calls already saved are reused, and only what is missing
runs again, with the same resolved steps, agents and options. With no argument it picks the
newest unfinished run; if every run has finished it says so and exits 0. Pass a run id, a
unique prefix of one, or a run directory to pick one:

```bash
huddle resume ~/.aihuddle/runs/20261211-180331-16996
```

Ctrl-C, SIGTERM and SIGHUP all stop every agent process, save what finished, and print the
resume command. A run also stops if every call in one step fails; fix the cause (sign in, raise
`--timeout`) and resume.

## JSON output

```bash
huddle "Is this regex safe?" --json -q
```

prints one object on stdout:

| Key | Meaning |
|---|---|
| `ok` | true if there is a final answer |
| `plan` | the resolved plan |
| `agents` | the agents that took part |
| `run_dir` | where the run is saved |
| `finals` | list of `{tag, step, agent, role, text}`: the final answer(s) |
| `notes` | calls after the final answer (`note`, `retest`, reviews) |
| `calls` | every successful call, in plan order |
| `errors` | failed calls: `{tag, agent, role, error}` |
| `stopped_early` | why the plan stopped before its last step, or `""` |
| `resumed_calls` | how many calls were reused from an earlier attempt |
| `seconds` | wall time |

If the run is interrupted, `--json` prints `{"ok": false, "error", "run_dir", "plan"}`.

`--dry-run --json` prints the resolved plan, agents and steps without running anything, with
`cwd`, `calls` (calls the plan makes, not counting scout calls), `calls_if_passed` (if every
attacker replies `PASS`, else `null`), `plus_one_per_lead` (true when scout steps add one call
per lead), `sessions` (calls that continue an earlier session) and `notes`.
`huddle agents --json`, `huddle doctor --json`, `huddle plans --json`, `huddle runs --json` and
`huddle show --json` are machine-readable too.

Exit status: 0 on success, 1 on an error or a run with no answer, 2 on a usage error (an
unknown option or a bad value such as `--attach-limit lots`), 130 after Ctrl-C.
`huddle doctor` exits 1 when no agent is ready (or, with `--probe`, working).
